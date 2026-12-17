"""接收宿主支援紀錄的產生者（資格四維的第三維；規格在 sle_speace 的 research-qualification-producers）。

為什麼要有這個檔案：「接收宿主支援」那一維只讀一份 JSON（本檔的 `verify_record` 是最小讀取端）。
任何人都能自己寫一份說「支援」，讀取端查得出格式對不對，查不出有沒有人真的驗過。
本檔把產生者收在一個地方：**只有三個宿主的 L1（逐檔 hash）與 L2（結構檢查：技能可被發現、hook 設定可解析
且引用的腳本可編譯——不證明宿主真的啟動過並載入這份外掛）真的跑過、而且安裝處那份
契約檔與被驗 commit（必須就是工作樹 HEAD）逐位元組相同，才寫得出紀錄**。驗不過就不寫，並把該宿主
那份還亮著的舊紀錄標撤回——留檔不刪（留證據），但留通行證更糟。

邊界（照 change 的 design.md §2／§3）：
  - 支援紀錄（`~/.sle/qualification/support/`）：本檔寫。代理用宿主工具寫不進去，見
    `hooks/pre_tool_use_qualification_guard.py`。
  - 授權紀錄（`~/.sle/qualification/grants/`）：只由使用者手簽，本檔只印位置、永不寫它。
  - 讀取端是本檔的 `verify_record`（`--check` 現算）；寫入端不判狀態、不執行 `verify_command`。

上限（誠實記帳，不是漏掉）：九個欄位仍是寫的人自己填，`verify_command` 從不執行，真正的支點是
「L1∧L2 不過就寫不出來」與「誰能寫那個目錄」；那個守門擋得住宿主工具的寫檔呼叫，擋不住 shell 重定向。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import release as R
import release_verify as RV

QUAL_ROOT = Path.home() / ".sle" / "qualification"   # 一個地方放兩類紀錄，hook 守的就是這整顆
SUPPORT_DIRNAME = "support"
GRANTS_DIRNAME = "grants"                              # 使用者手簽區：本檔只讀不寫
SUPPORT_TTL_DAYS = 14                                  # 安裝處會被升級與改快取，支援紀錄不能永生
_FULL_SHA = re.compile(r"[0-9a-f]{40}:")
CONTRACT_REL ="skills/research-run/references/scientific-hypothesis-lifecycle-v1.md"

CONTRACT_ID = "scientific-hypothesis-lifecycle/v1"   # 契約 id／version 的正本（寫入端與下面的讀取端共用，不留第二份）
CONTRACT_VERSION = "1.0.0"
REQUIRED_FIELDS = ("contract_id", "contract_version", "host", "file", "file_sha256", "verify_command", "verified_at",
                   "expires_at", "plugin_version", "verified_commit", "manifest_file", "manifest_sha256")


def verify_record(rec: object, *, host: str, contract: bytes, commit: str | None = None,
                  now: datetime | None = None) -> tuple[str, str]:
    """最小讀取端：一份支援紀錄 → (狀態, 成因)。只讀不寫；狀態 ok／unknown／revoked／expired／incompatible。

    只比四件事（欄位、契約 digest、commit、安裝處兩檔現況），沒有外部簽章：寫入權與 hook 才是支點（見本檔開頭）。
    `contract` 是本機隨版契約的位元組；`commit` 給了就要求紀錄綁的就是它。
    """
    if not isinstance(rec, dict):
        return "unknown", "紀錄不是 JSON 物件"
    for f in REQUIRED_FIELDS:
        if not rec.get(f) or not isinstance(rec[f], str):
            return "unknown", f"紀錄缺 {f} 欄或型別不是字串，第三者無從重驗"
    if rec.get("revoked_at"):
        return "revoked", f"紀錄已被撤回（revoked_at={str(rec['revoked_at'])[:40]}）"
    try:
        if datetime.fromisoformat(rec["expires_at"]) < (now or datetime.now(timezone.utc)):
            return "expired", f"效期已過（expires_at={rec['expires_at'][:40]}）；重跑本檔重簽"
    except ValueError:
        return "unknown", f"expires_at 讀不出時間（{rec['expires_at'][:40]}）"
    if rec["contract_id"] != CONTRACT_ID or rec["contract_version"] != CONTRACT_VERSION:
        return "incompatible", f"簽的是 {rec['contract_id']}/{rec['contract_version']}，現行契約是 {CONTRACT_ID}/{CONTRACT_VERSION}"
    if rec["host"] != host:
        return "incompatible", f"紀錄是宿主 {rec['host'][:20]} 的，問的是 {host}；一份宿主紀錄不得共用"
    if rec["file_sha256"] != RV.sha(contract):
        return "incompatible", "紀錄的契約 digest 與本機隨版契約不同"
    if commit is not None and rec["verified_commit"] != commit:
        return "incompatible", f"紀錄綁的是 {rec['verified_commit'][:7]}，現行 commit 是 {commit[:7]}"
    for key, shakey, what in (("file", "file_sha256", "被驗契約檔"), ("manifest_file", "manifest_sha256", "安裝處 manifest")):
        try:
            got = Path(rec[key]).read_bytes()
        except OSError:
            return "incompatible", f"{what}現在讀不到（{rec[key][:80]}）"
        if RV.sha(got) != rec[shakey]:
            return "incompatible", f"{what}現況與簽發時不同（安裝處可能已被別版蓋掉）"
    return "ok", f"{host} 紀錄與 {rec['verified_commit'][:7]} 的隨版契約相符"



def contract_bytes(cwd: Path, commit: str) -> tuple[bytes | None, str | None]:
    """被驗 commit 裡那份隨版契約的位元組，並把「沒有這顆檔」與「讀不了」分開回（第 8 輪審查 R8-M03）。

    兩者過去都是 None：讀取失敗被念成「這個 commit 根本沒有契約」，於是支援維直接跳過比對，
    而不是回報查不了——那是把缺證據講成不需要證據。
    """
    return R.git_blob(cwd, f"{commit}:{CONTRACT_REL}")


def qual_root(qual_dir: Path | None = None) -> Path:
    return qual_dir or QUAL_ROOT


def support_path(host: str, qual_dir: Path | None = None) -> Path:
    return qual_root(qual_dir) / SUPPORT_DIRNAME / f"support-{host}.json"


def grants_dir(qual_dir: Path | None = None) -> Path:
    return qual_root(qual_dir) / GRANTS_DIRNAME


def _revoke(host: str, qual_dir: Path | None, why: str, now: datetime,
            version: str | None = None) -> bool:
    """把該宿主那份還亮著的舊紀錄標成撤回（不刪檔）：留著它，這次驗不過也會被讀取端判成 ok。

    2026-11-29 兩席網頁審查同點名的 Major：舊寫法「驗不過就什麼都不動」，於是上一次的綠燈紀錄
    會一直撐著那一維到效期為止。留檔是為了留證據（誰、何時、為何失效），不是留通行證。

    2026-11-30 審查 R3-M04 補的邊界：只撤「本次要簽的這一個 `plugin_version`」自己的舊紀錄。
    B 版來源超標不代表 A 版的 L1／L2 失效；照宿主名亂撤會用無關候補的失敗打掉仍合法的研究交接。
    不帶 version（呼叫端沒版號可給）時退回舊行為：寧可多撤，也不留一張撐著的綠燈。
    """
    p = support_path(host, qual_dir)
    if not p.is_file():
        return False
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return False                      # 讀不起來的檔案本來就不會被判 ok，不碰它
    if not isinstance(rec, dict) or rec.get("revoked_at"):
        return False
    if version is not None and rec.get("plugin_version") != version:
        return False                      # 那是另一版的證據，本次核驗沒有資格撤它
    rec["revoked_at"] = now.isoformat()
    rec["revoked_reason"] = why
    _atomic_write(p, rec)
    return True


def _atomic_write(p: Path, rec: dict) -> None:
    """原子換檔：中途斷掉不會留半截 JSON 讓讀取端判 unknown；暫存檔名唯一，兩個寫者不會互蓋。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _record_support(cwd: Path, version: str, commit: str, hosts: list[str], results: dict,
                    home: Path, local: Path, qual_dir: Path | None = None,
                    manifest_before: dict[str, str | None] | None = None) -> dict:
    """把「這次真的驗過這個宿主」記成一份 JSON；條件不成立就回 not_written 並講卡在哪一步。

    results 是 `release_verify.run_verify` 的輸出（本函數不自己跑核驗，避免重複掃一次 git）。
    驗不過時不刪舊檔，但會把它標撤回——不然上一次的綠燈會一直撐著那一維。
    函數名底線開頭：它假定 results 與 commit 是同一次核驗的產物，只在模組內由 write() 叫。
    """
    # 2026-11-30 審查 R4-M01：results 是別人傳進來的 dict，以前完全不讀它的 `_meta`，於是「拿 A commit
    # 的核驗結果去簽 B commit 的支援紀錄」在本函數內查不出來（呼叫方只要傳錯就成立）。
    # run_verify 一定寫 _meta（commit／version／rev），缺欄或值對不上就是這份結果不是這個 commit 的產物：
    # 缺證，不簽也不撤（跟來源維缺欄同一個道理，見下方 R3-M03／R3-M04 的註解）。
    meta = results.get("_meta")
    if not isinstance(meta, dict) or not meta.get("commit") or not meta.get("version"):
        return {h: {"status": "not_written",
                    "why": "核驗結果未帶身分（_meta 缺 commit／version）：無法證明這份結果就是 "
                           f"{commit[:7]} 與 {version}，不簽發，也不撤回任何紀錄"}
                for h in hosts}
    if meta["commit"] != commit or meta["version"] != version:
        return {h: {"status": "not_written",
                    "why": f"核驗結果的身分不符：_meta 記 {meta['version']}/{str(meta['commit'])[:7]}，"
                           f"要簽的是 {version}/{commit[:7]}，不簽發，也不撤回任何紀錄"}
                for h in hosts}

    head = R.git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
    if head != commit:
        # L1／L2 讀的是工作樹 HEAD 的內容（release_verify 那邊寫死），拿別的 commit 來簽紀錄
        # 等於替一份沒被驗過的碼背書。要驗別的 commit，先把它 checkout 成 HEAD。
        return {h: {"status": "not_written",
                    "why": f"被驗的 commit {commit[:7]} 不是工作樹 HEAD {head[:7]}"} for h in hosts}
    want, werr = contract_bytes(cwd, commit)
    if werr:
        # 讀不了 ≠ 沒有契約：這種時候不能簽，也不能念成「這個 commit 不需要比對基準」
        return {h: {"status": "not_written", "why": f"{commit[:7]} 的隨版契約讀不起來（{werr}）"} for h in hosts}
    if want is None:
        return {h: {"status": "not_written", "why": f"{commit[:7]} 裡找不到 {CONTRACT_REL}"} for h in hosts}
    roots = RV.host_roots(version, home, local)
    now = datetime.now(timezone.utc)
    # 紀錄裡登記的 verify_command 是完整 verify：來源長度契約紅時，那條命令此刻會 exit 1。
    # 「紀錄 ok」與「它所登記的命令會紅」分岔就是 2026-11-29 兩席審查的 D-01。擋在產生者這一處，
    # 不在 land／verify 各複製一份長度閘門（同一個判定有兩個入口遲早會漂）。
    src = results.get("source")
    sl = src.get("length") if isinstance(src, dict) else None
    if not isinstance(sl, dict) or "status" not in sl:
        # 缺證：核驗結果根本沒跑過來源維（或欄位畸形）。這跟「跑過、紅燈」不是一件事——
        # 紅燈代表有證據說這一版不合格，可以撤回自己那版的舊綠燈；缺欄什麼都沒證明，
        # 拿它去撤另一張仍合法的紀錄，等於拿「沒證據」當成「有證據」（2026-11-30 審查 R3-M03／R3-M04）。
        return {h: {"status": "not_written",
                    "why": "核驗結果未回報來源維（沒有 source.length 這一節）：缺證，"
                           "不簽發，也不撤回任何紀錄"}
                for h in hosts}
    if sl.get("status") not in ("ok", "fail"):
        # 2026-11-30 審查 R4-m03：只有明確的 `fail` 才是「有證據說這一版不合格」。
        # status 是 None 或認不得的值時，這份結果跟缺欄一樣什麼都沒證明，照舊撤回就是拿「沒證據」撤綠燈。
        return {h: {"status": "not_written",
                    "why": f"來源維回報了判讀不了的狀態 {sl.get('status')!r}：缺證，不簽發，也不撤回任何紀錄"}
                for h in hosts}
    if sl.get("status") != "ok":
        why = f"來源長度契約 {sl.get('status')}：{'；'.join(sl.get('problems', []))[:200]}"
        return {h: {"status": "not_written", "why": why,
                    "revoked_stale": _revoke(h, qual_dir, f"{commit[:7]} {why}", now, version)}
                for h in hosts}
    out: dict = {}
    for h in hosts:
        r = results.get(h, {})
        inst, loaded = r.get("installed", {}), r.get("loaded", {})
        why = None
        if inst.get("status") != "ok" or loaded.get("status") != "ok":
            why = f"L1={inst.get('status')} L2={loaded.get('status')}"
        else:
            installed_file = roots[h] / CONTRACT_REL
            manifest = roots[h] / R.VERSIONED[0]      # 紀錄自報的安裝處 manifest 路徑（判準見下方 read_install_file）
            # 兩檔都走與讀取端同一支判準（第 6 輪審查 R6-M05）：以前是 is_file＋無限 read_bytes，
            # symlink 會把連結那頭的內容簽進紀錄、超大檔或 I/O 例外會直接讓整支 write() 跳出去
            # ——連「撤銷該宿主舊紀錄」都執行不到，等於用一次例外換掉一整維的撤回。
            st_c, got, why_c = R.read_install_file(roots[h], CONTRACT_REL)
            st_m, got_manifest, why_m = R.read_install_file(roots[h], R.VERSIONED[0])
            if st_c != "ok":
                why = f"安裝處的隨版契約讀不起來：{why_c}"
            elif got != want:
                why = "安裝處那份契約與被驗 commit 的位元組不同"
            elif st_m != "ok":
                why = (f"安裝處 manifest 讀不起來：{why_m}：記不出「安裝處當前是哪一版」，"
                       "跨版共用目錄的宿主就查不出被蓋版")
            elif manifest_before is not None and manifest_before.get(h) != RV.sha(got_manifest):
                # 2026-11-30 第 5 輪審查 R5-M02 的競爭窗口：L1／L2 跑完與簽發之間安裝處被升級的話，
                # 隨版契約檔常常逐位元組相同（比對查不出），只有 manifest 會動。變過就是不簽，
                # 而不是把新版那份 manifest 的摘要記到舊版的紀錄上（那等於親手拆掉跨版偵測）。
                why = (f"安裝處 manifest 在核驗期間被換掉（核驗前 {str(manifest_before.get(h))[:16]}…"
                       f"／簽發前 {RV.sha(got_manifest)[:16]}…）：這份紀錄要背書的安裝副本已經不是現在這份")
        if why:
            out[h] = {"status": "not_written", "why": why,
                      "revoked_stale": _revoke(h, qual_dir, f"{commit[:7]} 這次核驗未過：{why}", now, version)}
            continue
        rec = {"host": h,
               "contract_id": CONTRACT_ID,
               "contract_version": CONTRACT_VERSION,
               "plugin_version": version,
               "verified_commit": commit,
               "file": installed_file.as_posix(),
               "file_sha256": RV.sha(got),
               # 2026-11-30 審查 R4-M03：agy 的安裝路徑不含版號，跨版共用同一個目錄（release_verify.host_roots）。
               # 隨版契約檔常常逐位元組相同，光比它就查不出「安裝處其實被別版蓋掉了」，所以連安裝處的 manifest 一起記。
               # 比對在讀取端（`verify_record`）：每宿主只有一份紀錄檔，在這裡撤舊的馬上會被自己蓋掉。
               "manifest_file": manifest.as_posix(),
               "manifest_sha256": RV.sha(got_manifest),
               # 2026-11-30 審查 R4-M04：這條命令是「日後重驗同一件事」用的，以前不帶 --rev，
               # 日後 HEAD 一動，它驗的就是別的碼，綠燈與它所背書的 commit 分岔。
               # home／local 也一併釘死：不帶的話重驗會讀當下預設位置，可能根本不是被驗的那份安裝副本。
               "verify_command": (f'python -B "{(R.ROOT / "scripts" / "release.py").as_posix()}" verify --level all'
                                  f' --host {h} --rev {commit} --home "{home}" --local "{local}"'),
               "verified_at": now.isoformat(),
               "expires_at": (now + timedelta(days=SUPPORT_TTL_DAYS)).isoformat()}
        p = support_path(h, qual_dir)
        _atomic_write(p, rec)
        out[h] = {"status": "ok", "file": p.as_posix(), "expires_at": rec["expires_at"]}
    return out


def write(cwd: Path, commit: str, hosts: list[str] | None = None, home: Path | None = None,
          local: Path | None = None, qual_dir: Path | None = None) -> dict:
    """跑一次全量核驗（L1 安裝副本逐檔比對＋L2 安裝結構檢查，免費、不連網、不跑 L3），通過的宿主才寫支援紀錄。

    用詞固定為「安裝副本與安裝結構核驗」，不寫成「載入」：L2 查的是技能檔有沒有被發現、hook 有沒有註冊，
    宿主真的載入完成屬 L3，只能引用 `record-live` 登記的實呼證據（第 7 輪審查 R7-m02；純文字，不新增機制）。

    這張紀錄是**點時核驗**（point-in-time），不是安裝交易的證明：取樣、核驗、簽發是三次分開的讀，
    中間只要安裝處被換掉且換回來的是同樣的 bytes（ABA），兩次取樣都看不出來（第 6 輪審查 R6-M02，
    自測 ⑨b 把這個上限釘成測試）。要宣稱「簽發當時的安裝副本不可能被換過」，需要安裝層的交易鎖或
    不可變版本目錄，那是 RELEASE.md 邊界條文裡另一件事，不在這支腳本的承諾內。
    """
    hosts = list(hosts or RV.HOSTS)
    probe, perr = contract_bytes(cwd, commit)
    if perr:
        return {h: {"status": "not_written", "why": f"{commit[:7]} 的隨版契約讀不起來（{perr}）"} for h in hosts}
    if probe is None:
        # 先花一次 git 問有沒有契約檔：沒有就別去掃四個安裝根（release 的 self-check 用暫存 repo 跑 land，
        # 那些 repo 沒有這個檔，先問一次省掉近百次 git 子行程）。
        return {h: {"status": "not_written", "why": f"{commit[:7]} 裡找不到 {CONTRACT_REL}"} for h in hosts}
    home = home or Path.home()
    local = local or Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    version = R.read_json(R.VERSIONED[0], cwd, commit)["version"]
    # 2026-11-30 第 5 輪審查 R5-M02：核驗要跑一段時間，中途安裝處可能被升級。隨版契約檔常常逐位元組相同，
    # 換版時它不動、只有 manifest 會動，所以先在核驗之前拍一份安裝處 manifest 指紋，簽發前再讀一次比對；
    # 不同就不簽（把新版那份摘要記到舊版紀錄上，等於親手拆掉跨版偵測）。
    roots = RV.host_roots(version, home, local)
    # 取樣走與讀取端同一支判準（第 6 輪審查 R6-M05）：不認連結、有上限、I/O 失敗分類成狀態而非拋例外。
    before = {}
    for h in hosts:
        st, data, _why = R.read_install_file(roots[h], R.VERSIONED[0])
        before[h] = RV.sha(data) if st == "ok" else None
    # 2026-11-30 審查 R4-M01：以前不傳 rev，run_verify 自己取 HEAD；一旦 commit 參數與 HEAD 不同，
    # 簽出去的紀錄就對不上任何被驗過的碼（下方的 head 守門只是事後擋，_meta 核對才是查得出的那一道）。
    res = RV.run_verify(cwd, "all", hosts, False, home, local, record=False, rev=commit)
    return _record_support(cwd, version, commit, hosts, res, home, local, qual_dir, manifest_before=before)


def readback_hint(host: str, qual_dir: Path | None = None) -> str:
    """給使用者一條能把這維真的核起來的命令（缺件時輸出要講得出補法，不能只講缺）。"""
    me = Path(__file__).resolve().as_posix()
    return (f'python -B "{me}" --check --hosts {host}'
            + (f' --qual-dir "{Path(qual_dir).as_posix()}"' if qual_dir else ""))


def check(hosts: list[str], qual_dir: Path | None = None) -> dict:
    """讀回現況：每宿主的支援紀錄對照工作樹 HEAD 與隨版契約，回 {宿主: (狀態, 成因)}。只讀不寫。"""
    commit = R.git("rev-parse", "HEAD", cwd=R.ROOT).stdout.strip()
    want, err = contract_bytes(R.ROOT, commit)
    out = {}
    for h in hosts:
        p = support_path(h, qual_dir)
        if want is None:
            out[h] = ("unknown", f"HEAD 的隨版契約讀不到（{err or CONTRACT_REL}）")
        elif not p.is_file():
            out[h] = ("missing", f"{p} 不存在；用 {resign_hint(h, qual_dir)} 產出")
        else:
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                out[h] = ("unknown", f"{p} 讀不起來或不是 JSON")
                continue
            out[h] = verify_record(rec, host=h, contract=want, commit=commit)
    return out


def resign_hint(host: str, qual_dir: Path | None = None) -> str:
    """給「補好之後要重跑哪一條」的命令：讀回命令只證現況，把這一維重新簽起來要靠這條。

    2026-11-30 審查 R3-m03：缺件訊息只給讀回命令，使用者照做會一直看到同一張缺件單，
    看不出「修好之後該按哪裡」。兩條都要給，分工寫在訊息裡。
    """
    me = Path(__file__).resolve().as_posix()
    return (f'python -B "{me}" --hosts {host}'
            + (f' --qual-dir "{Path(qual_dir).as_posix()}"' if qual_dir else ""))


@contextlib.contextmanager
def _fast_blobs():
    """只在 self-check 期間把 R.git_blob 換成「完整 40 位 commit sha 才快取＋常駐 cat-file --batch」的版本。

    只動讀取的取得方式：rev 是完整 sha 的 blob 內容不可變，才快取成功結果；`HEAD:`／分支名等可變 spec、
    以及一切失敗（missing／錯誤）都原樣交回 R.git_blob，所以錯誤訊息與 missing 語意不變。
    """
    real, real_git, cache, procs = R.git_blob, R.git, {}, {}

    def fast_git(*args, cwd, input=None, env=None):
        # 同上：只快取「帶完整 sha、成功」的唯讀子命令（ls-tree／show／rev-parse <sha>）；HEAD 之類可變的一律現讀
        if input is not None or env or args[0] not in ("ls-tree", "show", "rev-parse")                 or not any(re.fullmatch(r"[0-9a-f]{40}(:.*)?", a) for a in args):
            return real_git(*args, cwd=cwd, input=input, env=env)
        key = ("git", str(cwd), args)
        if key not in cache:
            r = real_git(*args, cwd=cwd)
            if r.returncode != 0:
                return r
            cache[key] = r
        return cache[key]

    def batch(cwd, spec):
        p = procs.get(cwd)
        if p is None or p.poll() is not None:
            p = procs[cwd] = subprocess.Popen(["git", "cat-file", "--batch"], cwd=cwd, stdin=subprocess.PIPE,
                                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p.stdin.write(spec.encode("utf-8") + b"\n")
        p.stdin.flush()
        head = p.stdout.readline().split()
        if len(head) == 3 and head[1] == b"blob":
            data = p.stdout.read(int(head[2]))
            p.stdout.read(1)
            return data
        if head[-1:] != [b"missing"]:      # 非預期輸出：程序狀態不可信，丟掉重開
            p.kill()
            procs.pop(cwd, None)
        return None

    def fast(cwd, spec):
        if cwd != R.ROOT or not _FULL_SHA.match(spec):   # 其他 cwd（臨時 repo）不留常駐程序，免得佔住暫存目錄
            return real(cwd, spec)
        key = (str(cwd), spec)
        if key not in cache:
            data = batch(cwd, spec)
            if data is None:
                return real(cwd, spec)
            cache[key] = data
        return cache[key], None

    R.git_blob, R.git = fast, fast_git
    try:
        yield
    finally:
        R.git_blob, R.git = real, real_git
        for p in procs.values():
            p.kill()


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--self-check":
        with _fast_blobs():
            return self_check()
    hosts, qual_dir = None, None
    if "--hosts" in argv:
        hosts = [h for h in argv[argv.index("--hosts") + 1].split(",") if h]
        bad = [h for h in hosts if h not in RV.HOSTS]
        if bad:
            print(f"[qualification] 不認識的宿主 {bad}；可用：{list(RV.HOSTS)}", file=sys.stderr)
            return 2
        if not hosts:
            # 空清單會讓後面「全數寫入」的判定變成 0==0 → exit 0，等於什麼都沒做卻報成功
            print(f"[qualification] --hosts 是空的；可用：{list(RV.HOSTS)}", file=sys.stderr)
            return 2
    if "--qual-dir" in argv:
        qual_dir = Path(argv[argv.index("--qual-dir") + 1])
    if "--check" in argv:
        res = check(hosts or list(RV.HOSTS), qual_dir)
        for h, (st, why) in res.items():
            print(f"[qualification] {h}: {st}（{why}）")
        return 0 if all(st == "ok" for st, _ in res.values()) else 1
    commit = R.git("rev-parse", "HEAD", cwd=R.ROOT).stdout.strip()
    out = write(R.ROOT, commit, hosts, qual_dir=qual_dir)
    for h, v in out.items():
        print(f"[qualification] {h}: {v['status']}"
              + (f" → {v['file']}（效期到 {v['expires_at'][:10]}）" if v["status"] == "ok"
                 else f"（{v['why']}；"
                      + ("該宿主的舊紀錄已標撤回，" if v.get("revoked_stale") else "保持缺件，")
                      + f"修好後重新簽發：{resign_hint(h, qual_dir)}；"
                      + f"查現況：{readback_hint(h, qual_dir)}）"))
    #  exit 講真話：0＝全數寫入、3＝只寫入一部分（部分成功不是成功）、1＝一個都沒寫。
    #  舊寫法 any() 讓「四家過一家」也回 0，叫它的人會以為四家都發布好了。
    ok_n = sum(1 for v in out.values() if v["status"] == "ok")
    return 0 if ok_n == len(out) else (3 if ok_n else 1)


def self_check() -> int:
    """兩個方向都驗：合法綠燈路徑必須寫得出來且讀取端判 ok；三種「其實沒驗過」必須一個字都不寫。"""
    import inspect
    import tempfile

    # 本檔靠 record=False 叫核驗別自己落盤；他線改掉這個參數時，這裡先紅，不要等 land 的時候才靜默失敗
    assert "record" in inspect.signature(RV.run_verify).parameters, \
        "release_verify.run_verify 沒有 record 參數——本檔的 write() 會 TypeError，支援維永遠寫不出來"
    version = "9.9.9-selfcheck"
    commit = R.git("rev-parse", "HEAD", cwd=R.ROOT).stdout.strip()   # 產生者只認工作樹 HEAD（見 _record_support）
    want, want_err = R.git_blob(R.ROOT, f"{commit}:{CONTRACT_REL}")
    assert want_err is None, f"隨版契約讀不起來（{want_err}）——本 self-check 無法判定"
    assert want is not None, f"HEAD 裡找不到隨版契約 {CONTRACT_REL}——本 self-check 的前提不見了"
    home, local = Path("home"), Path("local")
    good = {"installed": {"status": "ok"}, "loaded": {"status": "ok"}}
    with tempfile.TemporaryDirectory() as td:
        tmp, qual = Path(td) / "q", Path(td) / "qual"
        def install(host: str, data: bytes | None, ver: str | None = None) -> Path:
            root = RV.host_roots(ver or version, tmp / home, tmp / local)[host]
            f = root / CONTRACT_REL
            f.parent.mkdir(parents=True, exist_ok=True)
            if data is not None:
                f.write_bytes(data)
                # 安裝處一定要有一份講得出版號的 manifest：產生者靠它記「安裝處當前是哪一版」，
                # 缺了它就是不簽發（不是跳過比對），見 _record_support 的 got_manifest 那一支。
                man = root / R.VERSIONED[0]
                man.parent.mkdir(parents=True, exist_ok=True)
                man.write_text(
                    json.dumps({"name": "sle", "version": ver or version}, ensure_ascii=False), encoding="utf-8")
            return f

        NO_SOURCE = object()   # 「這筆結果沒回報來源維」與「回報了 ok」是兩件事，不能用同一個 None 表達

        def results(source=None, meta=None, **per_host):
            """合法輸入的 fixture：來源維與身分欄（_meta）都是簽發必要條件，缺席的案例要明確表達。

            少了 source 就是「缺證」，會被 _record_support 擋下（2026-11-30 審查 R3-M03）；
            少了 _meta 或它記的 commit／version 對不上，是「憑證不是這個 commit 的產物」（R4-M01）。
            要驗來源紅就傳 source=；要抽掉來源維傳 source=NO_SOURCE；要抽掉身分欄傳 meta=False。
            這裡刻意不讓 per_host 裡同名的 key 悄悄蓋掉預設值，
            否則「以為自己在測來源紅燈、其實測的是 ok」會變成一種新的假綠。
            """
            out = dict(per_host)
            if source is not NO_SOURCE:
                out["source"] = source or {"length": {"status": "ok", "problems": []}}
            if meta is not False:
                out["_meta"] = meta or {"commit": commit, "version": version, "rev": "HEAD"}
            return out

        def reader(rec_path: Path, host: str = "claude", root: Path | None = None):
            """拿本檔的最小讀取端（verify_record）逐欄重算，確認「產生端寫得出來的」與「消費端判得出的」是同一件事。

            host 由呼叫端給（R3-m02）：拿 claude 的身份去讀 Codex 那張紀錄，宿主比對那關根本沒走到。
            """
            return verify_record(json.loads(rec_path.read_text(encoding="utf-8")), host=host, contract=want, commit=commit)

        # ① 合法路徑：L1∧L2 過、位元組相符 → 寫得出來，而且讀取端逐欄重算判 ok（產生與消費必須對得上）
        install("claude", want)
        res = _record_support(R.ROOT, version, commit, ["claude"], results(claude=good),
                             tmp / home, tmp / local, qual)
        assert res["claude"]["status"] == "ok", res
        rec = json.loads(support_path("claude", qual).read_text(encoding="utf-8"))
        assert {rec["contract_id"], rec["contract_version"]} == {CONTRACT_ID, CONTRACT_VERSION}, rec
        assert rec["host"] == "claude" and rec["file_sha256"] == RV.sha(want), rec
        assert "verify --level all --host claude" in rec["verify_command"], rec
        assert datetime.fromisoformat(rec["expires_at"]) > datetime.now(timezone.utc), rec
        # 綁定被驗的那份碼：這兩欄缺了，紀錄就對不回任何 commit／版號（讀取端缺欄就判 unknown）
        assert rec["verified_commit"] == commit and rec["plugin_version"] == version, rec
        st, why = reader(support_path("claude", qual))
        assert st == "ok", (st, why)
        hint = readback_hint("claude", qual)  # 補法要真的能把剛剛那份讀成 ok，不能只講缺件
        assert "--check --hosts claude" in hint and f'--qual-dir "{qual.as_posix()}"' in hint, hint
        assert check(["claude"], qual)["claude"][0] == "ok", check(["claude"], qual)   # 讀回命令的函式本身也判 ok
        # ② L1 不過（這次核驗沒過）→ 不寫新紀錄，而且把該宿主那份還亮著的舊紀錄標撤回。
        #    舊行為是「什麼都不動」，於是上一次的綠燈會一路撐到效期（2026-11-29 審查 Major）。
        #    留檔不刪：誰、何時、為何失效要查得到。
        install("codex", want)
        res = _record_support(R.ROOT, version, commit, ["codex"], results(codex=good),
                             tmp / home, tmp / local, qual)
        assert res["codex"]["status"] == "ok", res          # 先有一張合法的舊紀錄
        old = support_path("codex", qual)
        before = json.loads(old.read_text(encoding="utf-8"))
        # 用紀錄自己的宿主讀（R3-m02）：以前這裡固定拿 claude 讀 Codex 那張，宿主那關等於沒走到
        assert reader(old, "codex")[0] == "ok", reader(old, "codex")
        assert reader(old, "claude")[0] != "ok", "拿別的宿主身份讀得到 ok——宿主比對沒生效"
        hint = resign_hint("codex", qual)                   # 補法要給兩條：重簽與查現況（R3-m03）
        assert "--hosts codex" in hint and f'--qual-dir "{qual.as_posix()}"' in hint, hint
        assert hint != readback_hint("codex", qual), "兩條命令同一條，使用者照做會原地打轉"
        res = _record_support(R.ROOT, version, commit, ["codex"],
                             results(codex={"installed": {"status": "fail", "diff": ["x.md"]},
                                            "loaded": {"status": "ok"}}),
                             tmp / home, tmp / local, qual)
        assert res["codex"]["status"] == "not_written" and "L1=fail" in res["codex"]["why"], res
        assert res["codex"]["revoked_stale"] is True, res
        after = json.loads(old.read_text(encoding="utf-8"))
        assert old.is_file() and after["host"] == before["host"], "撤回把證據一起刪了"
        assert after["revoked_at"] and "L1=fail" in after["revoked_reason"], after
        assert reader(old, "codex")[0] == "revoked", reader(old, "codex")   # 讀取端真的把它當成撤回
        # ②b 三宿主 L1／L2 全綠、唯獨來源長度契約紅 → 一樣不寫並撤回舊紀錄。
        #      這份紀錄登記的 verify_command 是完整 verify，那個時候它會 exit 1（審查席 D-01 的口徑分離）。
        install("codex", want)
        res = _record_support(R.ROOT, version, commit, ["codex"], results(codex=good),
                             tmp / home, tmp / local, qual)
        assert res["codex"]["status"] == "ok", res          # 先有一張合法的
        # 合法輸入也要過得去：來源維被回報、而且回報 ok 時，新閘門不得順手把整張紀錄擋掉
        res = _record_support(R.ROOT, version, commit, ["codex"],
                             results(codex=good), tmp / home, tmp / local, qual)
        assert res["codex"]["status"] == "ok", f"來源維回報 ok 時不該擋：{res}"
        res = _record_support(R.ROOT, version, commit, ["codex"],
                             results(codex=good,
                                     source={"length": {"status": "fail", "problems": ["技能 rigor 全文 2600 碼元，超過上限 2500"]}}),
                             tmp / home, tmp / local, qual)
        assert res["codex"]["status"] == "not_written" and "來源長度契約" in res["codex"]["why"], res
        assert res["codex"]["revoked_stale"] is True, res
        assert reader(support_path("codex", qual), "codex")[0] == "revoked", "來源紅了卻留下一張 ok 的紀錄當證據"
        # ③ 裝的地方被動過（契約位元組不同）→ 不寫
        install("agy", want + b"\r\n# tampered")
        res = _record_support(R.ROOT, version, commit, ["agy"], results(agy=good), tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "not_written" and "位元組不同" in res["agy"]["why"], res
        assert not support_path("agy", qual).exists()
        # ④ 只跑過 L1（沒查載入）→ 不算通過，不寫
        install("agy", want)
        res = _record_support(R.ROOT, version, commit, ["agy"],
                             results(agy={"installed": {"status": "ok"}}),
                             tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "not_written" and "L2=None" in res["agy"]["why"], res
        assert not support_path("agy", qual).exists()
        # ⑤ 拿別的 commit 來簽 → 全不寫：L1／L2 讀的是工作樹 HEAD，替別的 rev 簽等於替沒驗過的碼背書
        # 身分欄要與傳進來的 commit 一致，否則先被 R4-M01 那道攔掉，就走不到這一關的「不是工作樹 HEAD」
        res = _record_support(R.ROOT, version, "1" * 40, ["claude"],
                             results(claude=good, meta={"commit": "1" * 40, "version": version, "rev": "HEAD"}),
                             tmp / home, tmp / local, qual)
        assert res["claude"]["status"] == "not_written" and "不是工作樹 HEAD" in res["claude"]["why"], res
        # ⑥ commit 裡沒有契約檔 → 不寫（不能靠「沒有基準就跳過比對」放行）。
        #    用一個真的 repo（HEAD 就是它自己，繞過 ⑤ 那一關）才走得到這一支。
        repo2 = Path(td) / "repo2"
        repo2.mkdir()
        for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", "-C", str(repo2), *a], check=True, capture_output=True)
        (repo2 / "README.md").write_text("沒有契約檔\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo2), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo2), "commit", "-q", "-m", "c"], check=True, capture_output=True)
        head2 = R.git("rev-parse", "HEAD", cwd=repo2).stdout.strip()
        res = _record_support(repo2, version, head2, ["claude"],
                             results(claude=good, meta={"commit": head2, "version": version, "rev": "HEAD"}),
                             tmp / home, tmp / local, qual)
        assert res["claude"]["status"] == "not_written" and CONTRACT_REL in res["claude"]["why"], res
        # ⑦ 核驗結果被刪掉 source 欄（缺證）→ 不簽發，而且「一張紀錄都不動」。
        #    這是 2026-11-30 網頁席 R3-M03／R3-M04 的根因：舊寫法 `if sl and ...` 讓缺欄直接跳過閘門，
        #    結果正式 write() 照樣簽 ok；改成必要條件後若連撤回一起觸發，又會拿「沒證據」去撤別人的綠燈。
        install("agy", want)
        res = _record_support(R.ROOT, version, commit, ["agy"], results(agy=good), tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "ok", res            # 先有一張合法的
        old_agy = support_path("agy", qual)
        sha_before = RV.sha(old_agy.read_bytes())
        res = _record_support(R.ROOT, version, commit, ["agy"],
                             results(agy=good, source=NO_SOURCE), tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "not_written" and "缺證" in res["agy"]["why"], res
        assert "revoked_stale" not in res["agy"], f"缺證不該碰別人的紀錄：{res}"
        assert RV.sha(old_agy.read_bytes()) == sha_before, "缺證卻改動了既有紀錄（留檔也不該改）"
        assert reader(old_agy, "agy")[0] == "ok", reader(old_agy, "agy")
        # ⑦b 同一個道理用在身分欄上（2026-11-30 審查 R4-M01）：_meta 缺席、commit 不符、version 不符，
        #     三種都只代表「這份結果證明不了這個 commit」→ 不簽發，也一張紀錄都不動。
        for name, bad_meta in (
            ("缺 _meta", False),
            ("commit 不符", {"commit": "2" * 40, "version": version, "rev": "HEAD"}),
            ("version 不符", {"commit": commit, "version": "0.0.0-other", "rev": "HEAD"}),
        ):
            res = _record_support(R.ROOT, version, commit, ["agy"],
                                 results(agy=good, meta=bad_meta), tmp / home, tmp / local, qual)
            assert res["agy"]["status"] == "not_written", f"{name}：身分不可信卻簽出去了：{res}"
            assert "身分" in res["agy"]["why"] or "_meta" in res["agy"]["why"], f"{name}：出口沒講成因：{res}"
            assert "revoked_stale" not in res["agy"], f"{name}：身分不可信卻去撤別人的紀錄：{res}"
            assert RV.sha(old_agy.read_bytes()) == sha_before, f"{name}：動到了仍合法的紀錄"
            assert reader(old_agy, "agy")[0] == "ok", f"{name}：把合法紀錄讀成非 ok：{reader(old_agy, 'agy')}"
        # ⑦c 來源維回報了判讀不了的狀態（None／認不得的字串）＝跟缺欄一樣沒證明任何事 → 不簽也不撤（R4-m03）。
        for st_bad in (None, "unknown", "ok-ish"):
            res = _record_support(R.ROOT, version, commit, ["agy"],
                                 results(agy=good, source={"length": {"status": st_bad, "problems": ["x"]}}),
                                 tmp / home, tmp / local, qual)
            assert res["agy"]["status"] == "not_written", f"status={st_bad!r} 卻簽發：{res}"
            assert "判讀不了" in res["agy"]["why"], f"status={st_bad!r} 的成因沒講：{res}"
            assert "revoked_stale" not in res["agy"], f"status={st_bad!r} 卻去撤別人的紀錄：{res}"
            assert RV.sha(old_agy.read_bytes()) == sha_before, f"status={st_bad!r} 動到了仍合法的紀錄"
        # ⑦d 反方向：明確 fail 就該撤（少了這列，上面三支「不撤」也能被永不過撤的寫法全綠）
        res = _record_support(R.ROOT, version, commit, ["agy"],
                             results(agy=good, source={"length": {"status": "fail", "problems": ["技能超標"]}}),
                             tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "not_written" and res["agy"]["revoked_stale"] is True, \
            f"明確 fail 卻沒撤舊綠燈：{res}"
        # 還原：⑧ 之後的案例以「agy 有一張合法綠燈」為基準
        res = _record_support(R.ROOT, version, commit, ["agy"], results(agy=good), tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "ok", res
        # ⑧ 跨版本負對照：A 版合法、B 版來源紅 → 只能撤 B，A 仍亮著（R3-M04）。
        ver_b = "9.9.8-selfcheck-b"
        # 這一個案例只講「B 版核驗失敗」：核驗是唯讀的，裝檔是另一個動作，所以安裝處保持 A 版那份。
        # 「B 真的裝上去蓋掉共用目錄」是另一件事，由下面的 ⑧b 驗。
        install("agy", want)
        res = _record_support(R.ROOT, ver_b, commit, ["agy"],
                             results(agy=good, meta={"commit": commit, "version": ver_b, "rev": "HEAD"},
                                     source={"length": {"status": "fail",
                                                        "problems": ["技能 research-run 12600 碼元，超過上限 12500"]}}),
                             tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "not_written" and "來源長度契約" in res["agy"]["why"], res
        assert res["agy"]["revoked_stale"] is False, f"B 版失敗卻撤回了 A 版的紀錄：{res}"
        assert reader(old_agy, "agy")[0] == "ok", "無關候选的失敗打掉了仍合法的研究交接"
        # ⑧b 共用安裝目錄被別版蓋掉（agy 的安裝路徑不含版號）→ 讀取端必須查得出來（R4-M03）。
        #     這支反例的關鍵是「契約檔位元組故意保持相同」：那正是只比契約檔時看不見的覆蓋。
        #     agy 每宿主只有一份紀錄檔，所以防線放在讀取端，不在產生者（產生者撤完馬上會被自己蓋掉）。
        install("agy", want, ver_b)      # 同一個目錄：manifest 換成 B 版，契約檔位元組不變
        st_b, why_b = reader(old_agy, "agy")
        assert st_b == "incompatible", f"安裝處已被別版蓋掉，A 版紀錄卻還判 {st_b}：{why_b}"
        assert "蓋掉" in why_b, f"成因沒講清是被別版覆蓋：{why_b}"
        install("agy", want)             # 還原成 A 版的安裝處
        assert reader(old_agy, "agy")[0] == "ok", "還原後讀不回來——比對寫錯方向，不是寫窄"
        # 反方向（守門別太窄）：安裝處根本沒有 manifest 時，產生者要拒絕簽發，而不是跳過這一維的比對
        root_agy = RV.host_roots(version, tmp / home, tmp / local)["agy"]
        (root_agy / R.VERSIONED[0]).unlink()
        res = _record_support(R.ROOT, version, commit, ["agy"],
                             results(agy=good, meta={"commit": commit, "version": version, "rev": "HEAD"}),
                             tmp / home, tmp / local, qual)
        assert res["agy"]["status"] == "not_written" and R.VERSIONED[0] in res["agy"]["why"], \
            f"安裝處無 manifest 卻照樣簽發：{res}"
        assert not (root_agy / R.VERSIONED[0]).exists()
        # ⑧c 核驗與簽發之間安裝處被升級（2026-11-30 第 5 輪審查 R5-M02 的競爭窗口）：核驗前拍的 manifest
        #    指紋與簽發前讀到的不同，就是不簽——把新版那份摘要記到舊版紀錄上，等於親手拆掉跨版偵測。
        #    反方向同要：指紋一致必須照樣 ok，否則這條守門只是把正常流程一起擋死。
        install("agy", want)  # 還原 A 版安裝處（上一支把 manifest 移除了）
        live_agy = RV.sha((root_agy / R.VERSIONED[0]).read_bytes())
        res = _record_support(R.ROOT, version, commit, ["agy"], results(agy=good),
                             tmp / home, tmp / local, qual, manifest_before={"agy": live_agy})
        assert res["agy"]["status"] == "ok", f"指紋一致卻不簽（守門太窄）：{res}"
        res = _record_support(R.ROOT, version, commit, ["agy"], results(agy=good),
                             tmp / home, tmp / local, qual, manifest_before={"agy": "0" * 64})
        assert res["agy"]["status"] == "not_written" and "核驗期間被換掉" in res["agy"]["why"], res
        assert reader(old_agy, "agy")[0] == "revoked", "TOCTOU 拒簽時同版舊綠燈要一起撤，否則紅了還撐著 ok"
        # ⑨ 正式 write() 端到端，走**真的** run_verify（2026-11-30 審查 R4-M05：以前整個换成 lambda，
        #    等於把「產生者與核驗端的身分到底閉不閉合」這件想驗的事自己拿掉了）。
        #    安裝副本用 HEAD 的 git archive（與 release_verify 自測同一種做法），才量得到真的 L1／L2。
        #    跑完務必還原，否則後面的 self-check 會被污染。
        import shutil
        import tarfile
        ver_w = R.read_json(R.VERSIONED[0], R.ROOT, commit)["version"]
        qual_w = Path(td) / "qual-write"
        roots_w = RV.host_roots(ver_w, tmp / home, tmp / local)
        subprocess.run(["git", "archive", "-o", str(tmp / "w.tar"), commit], cwd=R.ROOT, check=True,
                       capture_output=True)
        for h in ("claude", "codex"):
            shutil.rmtree(roots_w[h], ignore_errors=True)
            roots_w[h].mkdir(parents=True)
            with tarfile.open(tmp / "w.tar") as tf:
                tf.extractall(roots_w[h])
        real = RV.run_verify
        seen: dict = {}

        def spy(*a, **k):            # 只記錄參數後轉呼真實作：驗的是 write() 有沒有把 commit 傳下去
            seen.clear()
            seen.update(k)
            return real(*a, **k)

        try:
            RV.run_verify = spy
            out = write(R.ROOT, commit, ["claude", "codex"], tmp / home, tmp / local, qual_w)
            assert all(v["status"] == "ok" for v in out.values()), f"合法安裝應簽發：{out}"
            assert seen.get("rev") == commit, f"write() 沒把被驗的 commit 傳給核驗端（傳了 {seen.get('rev')!r}）：紀錄會簽到沒驗過的碼"
            assert seen.get("record") is False, f"write() 沒管落盤（record={seen.get('record')!r}）：產生者會順手改掉正式狀態"
            for h in ("claude", "codex"):
                assert reader(support_path(h, qual_w), h, qual_w)[0] == "ok", (h, reader(support_path(h, qual_w), h, qual_w))
            # 缺 source 欄 → 不簽發也不落盤（保留 ⑦ 的口徑，但這次 _meta 是真的）
            def no_source(*a, **k):
                r = real(*a, **k)
                r.pop("source", None)
                return r
            sha_w = {h: RV.sha(support_path(h, qual_w).read_bytes()) for h in ("claude", "codex")}
            RV.run_verify = no_source
            out = write(R.ROOT, commit, ["claude", "codex"], tmp / home, tmp / local, qual_w)
            assert all(v["status"] == "not_written" and "缺證" in v["why"] for v in out.values()), out
            # 這一段先跑過合法路徑（上面已簽好兩張），所以查的是「缺證不改動既有紀錄」，不是「不存在」
            for h in ("claude", "codex"):
                assert RV.sha(support_path(h, qual_w).read_bytes()) == sha_w[h], f"缺證改動了已簽好的紀錄：{h}"
                assert reader(support_path(h, qual_w), h, qual_w)[0] == "ok", f"缺證把已簽好的讀成非 ok：{h}"
            # 身分欄被換成別的 commit → 不簽發，而且不碰已經簽好的那兩張
            def wrong_id(*a, **k):
                r = real(*a, **k)
                r["_meta"] = {"commit": "3" * 40, "version": ver_w, "rev": "HEAD"}
                return r
            RV.run_verify = wrong_id
            sha_w = {h: RV.sha(support_path(h, qual_w).read_bytes()) for h in ("claude", "codex")}
            out = write(R.ROOT, commit, ["claude", "codex"], tmp / home, tmp / local, qual_w)
            assert all(v["status"] == "not_written" for v in out.values()), f"身分不符仍簽發：{out}"
            assert all("revoked_stale" not in v for v in out.values()), f"身分不符卻去撤別人的紀錄：{out}"
            for h in ("claude", "codex"):
                assert RV.sha(support_path(h, qual_w).read_bytes()) == sha_w[h], f"{h}：無關的失敗動了已簽好的紀錄"
                assert reader(support_path(h, qual_w), h, qual_w)[0] == "ok", h
            # ⑨b 第 6 輪審查 R6-M02：在 run_verify **返回之後**、簽發之前動手換安裝處。
            #    ⑧c 是把 manifest_before 直接灌進 _record_support，那隻證「比較與撤回分支」會動；
            #    這裡走真的 write()，量的是「取樣→核驗→簽發」這段窗口實際擋住什麼。三個方向：
            #    ①事後換 manifest → 必須拒簽 ②事後換安裝副本（非 manifest 檔）→ 必須拒簽
            #    ③ABA（換掉再換回同樣的 bytes）→ 現行判準查不出來，這是**已聲明的上限**，
            #      所以這條斷言「如實放行」，把上限釘成測試而不是口頭承諾；要堵住需要安裝層的交易鎖。
            orig_man = {h: (roots_w[h] / R.VERSIONED[0]).read_bytes() for h in ("claude", "codex")}
            orig_copy = {h: (roots_w[h] / CONTRACT_REL).read_bytes() for h in ("claude", "codex")}

            def _restore_install():
                for h in ("claude", "codex"):
                    (roots_w[h] / R.VERSIONED[0]).write_bytes(orig_man[h])
                    (roots_w[h] / CONTRACT_REL).write_bytes(orig_copy[h])

            def swap_manifest(*a, **k):
                r = real(*a, **k)
                for h in ("claude", "codex"):
                    (roots_w[h] / R.VERSIONED[0]).write_text('{"name": "sle", "version": "9.9.9-swapped"}',
                                                             encoding="utf-8")
                return r

            RV.run_verify = swap_manifest
            out = write(R.ROOT, commit, ["claude", "codex"], tmp / home, tmp / local, qual_w)
            assert all(v["status"] == "not_written" and "核驗期間被換掉" in v["why"] for v in out.values()), \
                f"核驗後換掉安裝處 manifest 卻照樣簽發：{out}"
            _restore_install()

            def swap_copy(*a, **k):
                r = real(*a, **k)
                for h in ("claude", "codex"):
                    (roots_w[h] / CONTRACT_REL).write_bytes("# 換過的安裝副本\n".encode("utf-8"))
                return r

            RV.run_verify = swap_copy
            out = write(R.ROOT, commit, ["claude", "codex"], tmp / home, tmp / local, qual_w)
            assert all(v["status"] == "not_written" and "位元組不同" in v["why"] for v in out.values()), \
                f"核驗後換掉安裝副本卻照樣簽發：{out}"
            _restore_install()

            def aba(*a, **k):
                r = real(*a, **k)
                for h in ("claude", "codex"):
                    m = roots_w[h] / R.VERSIONED[0]
                    keep = m.read_bytes()
                    m.write_text('{"name": "sle", "version": "9.9.9-aba"}', encoding="utf-8")
                    m.write_bytes(keep)
                return r

            RV.run_verify = aba
            out = write(R.ROOT, commit, ["claude", "codex"], tmp / home, tmp / local, qual_w)
            assert all(v["status"] == "ok" for v in out.values()), \
                f"ABA 竟然擋住了（代表判準已換代，這段說明與 RELEASE.md 要一起改）：{out}"
            _restore_install()
            # 收尾：還原成只記錄參數的包裝並重簽一次，證明「換代之後能重簽回來」，也留合法基準給後面。
            RV.run_verify = spy
            out = write(R.ROOT, commit, ["claude", "codex"], tmp / home, tmp / local, qual_w)
            assert all(v["status"] == "ok" for v in out.values()), f"安裝處還原後重簽不成功：{out}"
        finally:
            RV.run_verify = real
        (tmp / "w.tar").unlink(missing_ok=True)
    print("qualification_records self-check：全部情境通過")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
