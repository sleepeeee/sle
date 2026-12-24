#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""sle_policy.py — SLE 政策的唯一解析入口（預設 < 全域 < 專案 < 單次覆寫）。

層級（後者蓋前者，逐鍵合併）：
  defaults  scripts/sle_policy_defaults.json   隨 plugin 發布，唯讀；外掛更新只換這層
  global    ~/.sle/policy.json                 使用者偏好（SLE_POLICY_GLOBAL 可改路徑）；外掛更新不碰
  project   <專案根>/.rsx/policy.json          專案覆寫（專案根＝--cwd 往上找到 .rsx 或 openspec）
  run       --set key=JSON（可重複）／環境變數 SLE_POLICY_SET（JSON 物件） 單次覆寫，不落檔

子命令：show／get／explain／set／unset／restore／validate／migrate／wizard
輸出一律 JSON（wizard 除外）；退出碼 0＝成功、2＝政策或參數無效（不默默忽略）。
硬限制（HARD_LIMITS）不是政策鍵，任何層都無法放寬。
退役鍵（RETIRED_KEYS）：舊設定檔仍帶著也不報錯，解析時略過並在輸出的 `retired_keys` 提示「已退役、無作用，可刪」；
未知的非退役鍵仍拒絕（退出碼 2）。`git.*` 只是給宿主規則讀的偏好，沒有機械讀者。
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import fnmatch
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULTS_PATH = HERE / "sle_policy_defaults.json"
SCHEMA_VERSION = 1
import council_shared  # 席位名單的唯一正本；政策不再自己維護第二份

_DEF_SEATS = json.loads(DEFAULTS_PATH.read_text(encoding="utf-8"))["council"]["seats"]
# 名單來自席位登記表；預設檔還沒有項目的新席位不受政策管制（自檢斷言「登記表＝受管制名單」，所以在 source repo 不會漏）
WEB_PROVIDERS = tuple(p for p in council_shared.WEB_SEATS if p in _DEF_SEATS)
PROVIDERS = tuple(p for p in tuple(council_shared.CLI_ARMS) + tuple(council_shared.WEB_SEATS) if p in _DEF_SEATS)
# 不是政策鍵：任何層都放寬不了；呼叫端不得因政策 allow 就略過。
HARD_LIMITS = ("force_push", "history_rewrite", "delete_remote_branch", "commit_out_of_scope_files",
               "commit_or_push_secrets", "bypass_review_release_land_or_ledger", "unauthorized_remote")
# 退役提示用：下列鍵已沒有任何讀者。舊設定檔仍帶著時照常解析、略過它並提示（不報錯、不改使用者檔案）；
# `*` 可跨層（fnmatch），所以 council.dispatch.* 涵蓋任意深度。實作時以 grep 確認這些鍵在存活程式內沒有讀者。
RETIRED_KEYS = (
    "governance.*", "research.*", "consent.cli_fallback",
    "council.dispatch.*", "council.review.*", "council.retry.*", "council.conversation.*", "council.fallback.*",
    "council.seats.*.required", "council.seats.*.fallback",
)
ENUMS = {
    "git.commit": ("auto", "ask", "never"),
    "git.push": ("auto", "ask", "never"),
    "history.write": ("ask", "auto", "never"),
    "consent.web_transfer": ("unasked", "allow", "deny"),
    "consent.paid_resources": ("unasked", "allow", "deny"),
    "autonomy.mode": ("interactive", "assisted", "autonomous"),
}


class PolicyError(Exception):
    pass


def defaults() -> dict:
    return json.loads(DEFAULTS_PATH.read_text(encoding="utf-8"))


def global_path() -> Path:
    return Path(os.environ.get("SLE_POLICY_GLOBAL") or Path.home() / ".sle" / "policy.json")


_ISOLATED = "self-check-no-global.json"


@contextlib.contextmanager
def isolated_global():
    """別支自檢用：全域政策指到不存在的臨時檔、清掉單次覆寫，使用者的設定不影響結果；子行程跟著。"""
    keys = ("SLE_POLICY_GLOBAL", "SLE_POLICY_SET", "SLE_POLICY_CWD")
    old = {k: os.environ.pop(k, None) for k in keys}
    try:
        with tempfile.TemporaryDirectory() as td:
            os.environ["SLE_POLICY_GLOBAL"] = str(Path(td) / _ISOLATED)
            yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def assert_isolated() -> None:
    assert global_path().name == _ISOLATED, f"自檢不得讀使用者的全域政策：{global_path()}"


def project_root(cwd: str | Path) -> Path:
    p = Path(cwd).resolve()
    for q in (p, *p.parents):
        if (q / ".rsx").is_dir() or (q / "openspec").is_dir():
            return q
    return p


def project_path(cwd: str | Path) -> Path:
    return project_root(cwd) / ".rsx" / "policy.json"


def _read_layer(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PolicyError(f"{path} 讀不到或不是 JSON：{e}")
    if not isinstance(d, dict):
        raise PolicyError(f"{path} 頂層必須是物件")
    return migrate_data(d, path)


def migrate_data(d: dict, path: Path | None = None) -> dict:
    """設定檔遷移鏈：沒有 schema_version 視為 v0（只缺戳記）；比現行新的拒收（不降級解讀）。
    之後 schema 改版就在 MIGRATIONS 加一個 {from_version: fn}；舊使用者檔升級時偏好原樣保留。"""
    v = d.get("schema_version", 0)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise PolicyError(f"{path or '設定'} 的 schema_version 無效：{v!r}")
    if v > SCHEMA_VERSION:
        raise PolicyError(f"{path or '設定'} 是 schema v{v}，本版只懂到 v{SCHEMA_VERSION}；請升級 SLE，不默默忽略")
    out = copy.deepcopy(d)
    if isinstance(out.get("git"), dict):
        out["git"].pop("autopilot", None)  # 已移除的舊鍵：讀得進來、不報未知鍵，也不再生效
        if not out["git"]:
            out.pop("git")  # 只剩舊鍵時別留下空物件，否則 validate 會把空 git 當未知葉子
    while v < SCHEMA_VERSION:
        out = MIGRATIONS[v](out)
        v += 1
    out["schema_version"] = SCHEMA_VERSION
    return out


MIGRATIONS: dict = {0: lambda d: d}  # v0→v1 只補戳記


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def _is_models(p: str) -> bool:
    return p == "council.models" or p.startswith("council.models.")  # 精確比對：council.modelsX 不是 models 子樹


def _leaves(d: dict, pre: str = ""):
    for k, v in d.items():
        p = f"{pre}.{k}" if pre else k
        if isinstance(v, dict) and v and not _is_models(p):
            yield from _leaves(v, p)
        else:
            yield p, v


def _walk(d: dict, pre: str = ""):
    """到最深的純量／陣列葉（含 council.models 內部），給來源追蹤用。"""
    for k, v in d.items():
        p = f"{pre}.{k}" if pre else k
        if isinstance(v, dict) and v:
            yield from _walk(v, p)
        else:
            yield p, v


def _get(d: dict, key: str):
    cur = d
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(key)
        cur = cur[part]
    return cur


def _set(d: dict, key: str, val) -> None:
    parts = key.split(".")
    cur = d
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
        if not isinstance(cur, dict):
            raise PolicyError(f"{key} 的上層不是物件")
    cur[parts[-1]] = val


def _del(d: dict, key: str) -> bool:
    parts = key.split(".")
    cur = d
    chain = [d]
    for part in parts[:-1]:
        cur = cur.get(part)
        if not isinstance(cur, dict):
            return False
        chain.append(cur)
    hit = cur.pop(parts[-1], _MISSING) is not _MISSING
    for parent, part, child in reversed(list(zip(chain, parts, chain[1:]))):  # 刪空的上層，免得留下空物件被當未知鍵
        if not child:
            parent.pop(part, None)
    return hit


_MISSING = object()


def validate_models(d: dict) -> None:
    """council.models 的結構驗證（原 council_arms._load_policy 的檢查，搬到這裡成唯一份）。"""
    def pair(r):
        return isinstance(r, (list, tuple)) and len(r) == 2 and all(isinstance(x, str) and x.strip() for x in r)

    def ladder(x):
        return isinstance(x, list) and bool(x) and all(pair(r) for r in x)
    try:
        q = d["quota"]
        assert all(isinstance(q[k], float) and not isinstance(q[k], bool) for k in ("saver_below", "gemini_low_below")) \
            and 0 < q["gemini_low_below"] <= q["saver_below"] <= 1, "quota 門檻需為 0<gemini_low<=saver<=1 的小數"
        assert pair(d["claude_default"]) and isinstance(d["gemini_fallback"], str) and d["gemini_fallback"].strip(), "claude_default／gemini_fallback 格式錯"
        assert ladder(d["codex_default_ladder"]) and len(d["codex_default_ladder"]) >= 2, "codex_default_ladder 至少兩級、每級 [model, effort]"
        assert set(d) == {"quota", "claude_default", "gemini_fallback", "codex_default_ladder", "tiers"}, f"council.models 只允許 quota／claude_default／gemini_fallback／codex_default_ladder／tiers，多或少：{sorted(set(d) ^ {'quota', 'claude_default', 'gemini_fallback', 'codex_default_ladder', 'tiers'})}"
        assert set(q) == {"saver_below", "gemini_low_below"}, "quota 只允許 saver_below／gemini_low_below"
        assert set(d["tiers"]) == {"easy", "normal", "hard", "saver"}, "tiers 必須剛好是 easy／normal／hard／saver"
        assert all(set(t) == {"claude", "codex_ladder", "gemini"} for t in d["tiers"].values()), "每個 tier 只允許 claude／codex_ladder／gemini"
        for k, t_ in d["tiers"].items():
            assert isinstance(t_["gemini"], str) and t_["gemini"].strip(), f"{k}.gemini 不可空"
            assert t_["claude"] is None or pair(t_["claude"]), f"{k}.claude 須為 null 或 [model, effort]"
            assert t_["codex_ladder"] is None or ladder(t_["codex_ladder"]), f"{k}.codex_ladder 須為 null 或 [[model, effort]…]"
    except (AssertionError, KeyError, TypeError) as e:
        raise PolicyError(f"council.models 無效：{e!r}")


def validate(eff: dict) -> list[str]:
    """回傳錯誤清單（空＝有效）。未知鍵、型別不符、列舉外的值、不支援的組合都列出，不默默忽略。"""
    errs: list[str] = []
    ref = dict(_leaves(defaults()))
    got = dict(_leaves(eff))
    for k in got:
        if k == "_doc" or k == "schema_version":
            continue
        if k not in ref and not _is_models(k):
            errs.append(f"未知政策鍵 {k}")
    for k, rv in ref.items():
        if k in ("_doc", "schema_version") or _is_models(k):
            continue
        if k not in got:
            errs.append(f"缺少政策鍵 {k}")
            continue
        v = got[k]
        if type(v) is not type(rv):
            errs.append(f"{k} 型別應為 {type(rv).__name__}，收到 {type(v).__name__}")
        elif k in ENUMS and v not in ENUMS[k]:
            errs.append(f"{k} 只能是 {ENUMS[k]}，收到 {v!r}")
        elif isinstance(v, int) and not isinstance(v, bool) and v < 0:
            errs.append(f"{k} 不可為負數")
    try:
        validate_models(eff["council"]["models"])
    except (PolicyError, KeyError) as e:
        errs.append(str(e))
    if errs:
        return errs
    if not all(isinstance(x, str) for x in eff["setup"]["acknowledged"]):
        errs.append("setup.acknowledged 只能是字串清單")
    return errs


def validate_layer(content: dict) -> list[str]:
    """單層檢查：每個出現的鍵都必須是已知鍵、型別與列舉正確。合併後才驗會讓高層的合法值蓋掉低層的壞值，所以逐層再驗一次。"""
    errs: list[str] = []
    ref = dict(_leaves(defaults()))
    for k, v in _leaves(content):
        if k in ("_doc", "schema_version") or _is_models(k):
            continue
        if k not in ref:
            errs.append(f"未知政策鍵 {k}")
        elif type(v) is not type(ref[k]):
            errs.append(f"{k} 型別應為 {type(ref[k]).__name__}，收到 {type(v).__name__}")
        elif k in ENUMS and v not in ENUMS[k]:
            errs.append(f"{k} 只能是 {ENUMS[k]}，收到 {v!r}")
        elif isinstance(v, int) and not isinstance(v, bool) and v < 0:
            errs.append(f"{k} 不可為負數")
    co = content.get("council")
    if co is not None and not isinstance(co, dict):
        errs.append("council 必須是物件")
    elif isinstance(co, dict) and "models" in co:  # models 子樹：把這層疊在預設上單獨驗，避免高層合法值蓋掉低層壞值
        cm = co["models"]
        if not isinstance(cm, dict):
            errs.append("council.models 必須是物件")
        else:
            try:
                validate_models(_merge(copy.deepcopy(defaults()["council"]["models"]), copy.deepcopy(cm)))
            except (PolicyError, AttributeError, TypeError) as e:
                errs.append(f"council.models 無效：{e}")
    return errs


def _parse_set(items) -> dict:
    out: dict = {}
    for it in items or []:
        if "=" not in it:
            raise PolicyError(f"--set 要 key=JSON，收到 {it!r}")
        k, v = it.split("=", 1)
        try:
            val = json.loads(v)
        except ValueError:
            val = v
        _set(out, k.strip(), val)
    return out


def is_retired(key: str) -> bool:
    """key（含只剩退役子鍵的上層）是否屬於 RETIRED_KEYS。"""
    return any(fnmatch.fnmatchcase(key, p) or fnmatch.fnmatchcase(key + ".x", p) for p in RETIRED_KEYS)


def without_retired(content: dict) -> tuple[dict, list[str]]:
    """回 (去掉退役鍵的副本, 被去掉的鍵)。在未知鍵檢查之前消耗退役鍵；刪空的上層一併移除。"""
    out, hit = copy.deepcopy(content), []
    for k, _ in list(_walk(out)):
        if k not in ("_doc", "schema_version") and is_retired(k) and _del(out, k):
            hit.append(k)
    return out, hit


def retired_report(found: dict) -> list[dict]:
    """found＝{鍵: [層名…]} → 輸出用清單（每個退役鍵一筆）。"""
    return [{"key": k, "layers": v, "note": "已退役、無作用，可刪；不影響派席、輪數或 Git 行為"} for k, v in sorted(found.items())]


def layers(cwd: str | Path | None = None, sets=None, retired: dict | None = None) -> list[tuple[str, str, dict]]:
    """[(層名, 來源描述, 內容)]，由低到高。各層已去掉退役鍵；給 retired（dict）時把 {鍵: [層名]} 記進去。"""
    ls = [("defaults", str(DEFAULTS_PATH), defaults()),
          ("global", str(global_path()), _read_layer(global_path()))]
    if cwd is not None:
        pp = project_path(cwd)
        ls.append(("project", str(pp), _read_layer(pp)))
    env = os.environ.get("SLE_POLICY_SET", "").strip()
    run: dict = {}
    if env:
        try:
            run = json.loads(env)
        except ValueError as e:
            raise PolicyError(f"SLE_POLICY_SET 不是 JSON：{e}")
        if not isinstance(run, dict):
            raise PolicyError("SLE_POLICY_SET 頂層必須是 JSON 物件")
    run = _merge(run, _parse_set(sets))
    if run:
        run = migrate_data(run, None)  # run 層也要過 schema_version 檢查（99 之類直接拒）；補上戳記後再當一般層合併
        run.pop("schema_version", None)
    ls.append(("run", "--set／SLE_POLICY_SET", run))
    out = []
    for name, src, content in ls:
        if name != "defaults":
            content, hit = without_retired(content)
            for k in hit:
                if retired is not None:
                    retired.setdefault(k, []).append(name)
        out.append((name, src, content))
    return out


def resolve(cwd=None, sets=None) -> dict:
    """回 {policy, provenance, sha, locked, sources, retired_keys}。無效政策丟 PolicyError（不降級成預設）；
    退役鍵（任何層）略過並列在 retired_keys。"""
    eff: dict = {}
    prov: dict[str, str] = {}
    found: dict = {}
    snap = layers(cwd, sets, found)  # 只讀一次：合併、逐層驗證、sources 都用同一份快照，不會被中途改檔拆成不同版本
    for name, src, content in snap:
        for k, _ in _walk(content):
            if k != "_doc" and k != "schema_version":
                prov[k] = name
        _merge(eff, content)
    gdeny = [k for k, v in (snap[1][2].get("consent") or {}).items() if v == "deny"]  # 全域層的拒絕不能被專案層（隨 repo 帶來）改成同意；要改只能改全域或本次 --set
    run_c = snap[-1][2].get("consent") or {}
    for k in gdeny:
        if isinstance(eff.get("consent"), dict) and k not in run_c:
            eff["consent"][k] = "deny"
    # 外送同意只認全域層或本次 --set：隨 repo 帶來的專案層不能把它開成 allow
    if prov.get("consent.web_transfer") == "project" and (eff.get("consent") or {}).get("web_transfer") == "allow":
        g = (snap[1][2].get("consent") or {}).get("web_transfer") or (snap[0][2].get("consent") or {}).get("web_transfer", "unasked")
        eff["consent"]["web_transfer"] = g
        prov["consent.web_transfer"] = "global" if (snap[1][2].get("consent") or {}).get("web_transfer") else "defaults"
    for name, src, content in snap:
        if name != "defaults" and content:
            bad = validate_layer(content)
            if bad:
                raise PolicyError(f"{name} 層（{src}）無效：" + "；".join(bad))
    errs = validate(eff)
    if errs:
        raise PolicyError("政策無效：" + "；".join(errs))
    sha = hashlib.sha256(json.dumps(eff, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"policy": eff, "provenance": prov, "sha": sha, "locked": False,
            "sources": {n: s for n, s, c in snap if c}, "retired_keys": retired_report(found)}


def models(cwd=None) -> dict:
    """council_arms 載入用：生效的 council.models（預設＋全域＋專案＋SLE_POLICY_SET）。"""
    return resolve(cwd)["policy"]["council"]["models"]


def _guard_plugin_root(cwd) -> None:
    root = project_root(cwd)
    here = Path(cwd).resolve()  # 也直接檢查傳入的 cwd：project_root 可能往上爬到無關祖先（例如家目錄的 .rsx），那時只看 root 會漏
    if root == HERE.parent or HERE.parent in root.parents or here == HERE.parent or HERE.parent in here.parents or (root / "scripts" / "sle_policy.py").is_file():
        raise PolicyError(f"--cwd 指到 plugin 本體 {root}：政策檔與鎖不可寫進 source repo（指向目標專案目錄，見 AGENTS.md）")


def _guard_dest(path: Path) -> None:
    rp = path.resolve()  # 所有寫入入口（set／unset／restore／migrate）共用：目的檔不可落在 plugin 本體內（含 SLE_POLICY_GLOBAL 指過去）
    if rp == HERE.parent or HERE.parent in rp.parents:
        raise PolicyError(f"拒絕寫入 plugin 本體內的檔案 {rp}（政策檔屬於使用者或專案，不屬於 source repo）")


def _guard_all(*paths: Path) -> None:
    """每個實際會被寫的檔（主檔、備份、暫存）都要過守門，且不得是 symlink（write_text 會跟著連結寫到別處）。"""
    for q in paths:
        _guard_dest(q)
        if q.is_symlink():
            raise PolicyError(f"拒絕寫入符號連結 {q}（會寫到連結指向的檔案）")


def _write_layer(path: Path, data: dict) -> None:
    pv, tmp = _prev_path(path), path.with_suffix(".json.tmp")
    _guard_all(path, pv, tmp)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        pv.parent.mkdir(parents=True, exist_ok=True)
        pv.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _prev_path(path: Path) -> Path:
    """上一版備份：專案層放 .rsx/run/policy/（ignored，不讓 .rsx/ 根目錄多一個白名單外檔）；全域層放原檔旁。"""
    if path.parent.name == ".rsx":
        return path.parent / "run" / "policy" / (path.name + ".prev")
    return path.with_suffix(".json.prev")


def _scope_path(scope: str, cwd) -> Path:
    if scope == "global":
        return global_path()
    if scope == "project":
        if cwd is None:
            raise PolicyError("project 範圍需要 --cwd")
        _guard_plugin_root(cwd)
        return project_path(cwd)
    raise PolicyError("--scope 只能是 global 或 project")


def _edit(scope, cwd, mutate) -> dict:
    path = _scope_path(scope, cwd)
    cur = _read_layer(path)
    mutate(cur)
    # 先在記憶體算出新的生效政策並驗證，無效就不寫檔
    eff: dict = {}
    errs: list[str] = []
    for name, src, content in layers(cwd if scope == "project" or cwd else None):
        if name == scope:
            content = without_retired(cur)[0]  # 退役鍵可寫入（無作用），不參與驗證
        if name != "defaults" and content:  # 套用本次修改後，每一層都要單獨合格（其他層本來就壞的也要擋，否則寫入成功但之後 resolve 全拒）
            errs += [f"{name} 層：{e}" for e in validate_layer(content)]
        _merge(eff, content)
    errs += validate(eff)
    if errs:
        raise PolicyError("拒絕寫入，結果無效：" + "；".join(errs))
    cur["schema_version"] = SCHEMA_VERSION
    _write_layer(path, cur)
    return {"path": str(path), "written": True}


def wizard(scope: str, cwd) -> int:
    """互動式：逐項列出常用鍵，Enter 保留、輸入值（JSON）修改；寫入前驗證。"""
    keys = [k for k, _ in _leaves(defaults()) if not k.startswith("council.models") and k not in ("_doc", "schema_version")]
    r = resolve(cwd if scope == "project" else None)
    changes = {}
    print(f"範圍：{scope}　（Enter＝保留，輸入 JSON 值＝修改，q＝結束）")
    for k in keys:
        cur = _get(r["policy"], k)
        opt = f" 選項{ENUMS[k]}" if k in ENUMS else ""
        ans = input(f"{k} = {json.dumps(cur, ensure_ascii=False)}{opt} → ").strip()
        if ans == "q":
            break
        if ans:
            try:
                changes[k] = json.loads(ans)
            except ValueError:
                changes[k] = ans
    if not changes:
        print("沒有變更")
        return 0

    def mut(d):
        for k, v in changes.items():
            _set(d, k, v)
    print(json.dumps(_edit(scope, cwd, mut), ensure_ascii=False))
    return 0


def self_check() -> int:
    import contextlib, io, subprocess, tempfile
    def spawn(*args, env=None, stdin=None):
        """真的起一個行程：只留給「入口本身」要驗的地方。"""
        return subprocess.run([sys.executable, str(Path(__file__)), *args], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", env={**os.environ, **(env or {})})
    def cli(*args, env=None):
        """同一行程呼叫 main()，環境變數用完還原。起 60 多個行程要好幾秒，行為跟子行程一樣。"""
        keep = dict(os.environ)
        os.environ.update(env or {})
        buf = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                try:
                    rc = main(list(args))
                except SystemExit as e:  # argparse 不認得的子指令
                    rc = e.code
        finally:
            os.environ.clear()
            os.environ.update(keep)
        buf.flush()
        text = buf.buffer.getvalue().decode("utf-8")
        return rc, (json.loads(text) if text.strip() else None)
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); proj = td / "proj"; (proj / ".rsx").mkdir(parents=True)
        (td / "empty" / ".rsx").mkdir(parents=True)
        # 公開預設網頁席位未同意（不送內容）；自檢先寫一份「已同意」的全域層
        WEB = {"setup": {"confirmed": True}, "consent": {"web_transfer": "allow", "paid_resources": "allow"},
               "council": {"seats": {"chatgpt": {"enabled": True}, "gemini_web": {"enabled": True}}}}
        WEB_ON = json.dumps(WEB)
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        G = {"SLE_POLICY_GLOBAL": str(td / "g.json"), "SLE_POLICY_SET": ""}
        C = ["--cwd", str(proj)]
        assert validate(defaults()) == [], "預設層必須有效"
        assert not any(is_retired(k) for k, _ in _leaves(defaults())), "預設檔不得含退役鍵"
        # 1 層級優先序與來源
        rc, _ = cli("set", "git.push", '"ask"', "--scope", "global", env=G); assert rc == 0
        rc, o = cli("explain", "git.push", *C, env=G); assert o["effective"] == "ask" and o["from"] == "global"
        rc, _ = cli("set", "git.push", '"never"', "--scope", "project", *C, env=G); assert rc == 0
        rc, o = cli("explain", "git.push", *C, env=G); assert o["effective"] == "never" and o["from"] == "project" and o["per_layer"]["defaults"] == "ask"
        rc, o = cli("get", "git.push", *C, "--set", 'git.push="auto"', env=G); assert o == "auto", "單次覆寫最高"
        rc, o = cli("get", "git.push", *C, env=G); assert o == "never", "單次覆寫不落檔"
        rc, _ = cli("unset", "git.push", "--scope", "project", *C, env=G); assert rc == 0
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        # 2 無效政策一律拒絕（未知的非退役鍵、列舉外）
        for bad, why in (("git.nope", "未知鍵"), ("git.push", "列舉外")):
            rc, o = cli("set", bad, '"xx"', "--scope", "global", env=G); assert rc == 2, why
        rc, o = cli("validate", *C, "--set", "council.nope=1", env=G); assert rc == 2 and "council.nope" in o["error"], "未知的非退役鍵仍退出碼 2"
        rc, o = cli("set", "council.seats.chatgpt.enabled", '"maybe"', "--scope", "global", env=G); assert rc == 2
        # 3 切換即生效（不改程式）：席位啟閉、模型與思考強度
        rc, o = cli("get", "council.seats.chatgpt.enabled", *C, "--set", "council.seats.chatgpt.enabled=false", env=G); assert o is False
        rc, o = cli("get", "council.models.tiers.hard.claude", *C, "--set", 'council.models.tiers.hard.claude=["sonnet","max"]', env=G); assert o == ["sonnet", "max"], "模型與思考強度可由設定切換"
        rc, o = cli("get", "council.models.tiers", *C, "--set", 'council.models.tiers.easy.claude=["x"]', env=G); assert rc == 2, "壞模型表必須被拒"
        # 3b 外送同意：專案層（隨 repo 帶來）不能把 consent.web_transfer 開成 allow；全域層與本次 --set 可以
        (td / "g0.json").write_text("{}", encoding="utf-8")
        G0 = {"SLE_POLICY_GLOBAL": str(td / "g0.json"), "SLE_POLICY_SET": ""}  # 全域層沒同意
        rc, _ = cli("set", "consent.web_transfer", '"allow"', "--scope", "project", *C, env=G0); assert rc == 0
        rc, o = cli("get", "consent.web_transfer", *C, env=G0); assert o == "unasked", "專案層不能開外送"
        rc, o = cli("get", "consent.web_transfer", *C, "--set", 'consent.web_transfer="allow"', env=G0); assert o == "allow", "本次 --set 可以"
        rc, o = cli("get", "consent.web_transfer", *C, env=G); assert o == "allow", "全域層同意時照常生效"
        rc, _ = cli("unset", "consent.web_transfer", "--scope", "project", *C, env=G0); assert rc == 0
        # 4 退役鍵：全域層、專案層、單次覆寫（SLE_POLICY_SET 與 --set）各自帶 governance.mode 與
        #   council.dispatch.chatgpt.review → resolve／get／validate／show 成功、列 retired_keys、exit 0
        # 退役提示測試用：下列舊鍵名只為驗證「帶舊鍵不報錯、只提示」
        RET = {"governance": {"mode": "guarded"}, "research": {"min_seats": 2}, "consent": {"cli_fallback": "allow"},
               "council": {"dispatch": {"chatgpt": {"review": "merged"}}, "review": {"max_rounds": {"plan": 3}},
                           "seats": {"chatgpt": {"required": True, "fallback": "absent"}}}}
        want = {"governance.mode", "research.min_seats", "consent.cli_fallback", "council.dispatch.chatgpt.review",
                "council.review.max_rounds.plan", "council.seats.chatgpt.required", "council.seats.chatgpt.fallback"}
        (td / "gret.json").write_text(json.dumps(_merge(copy.deepcopy(WEB), copy.deepcopy(RET))), encoding="utf-8")
        cases = {
            "global": ({"SLE_POLICY_GLOBAL": str(td / "gret.json"), "SLE_POLICY_SET": ""}, ["--cwd", str(td / "empty")], [], None),
            "project": (G, C, [], {**RET, "schema_version": 1}),
            "env": ({**G, "SLE_POLICY_SET": json.dumps(RET)}, C, [], None),
            "set": (G, C, ["--set", 'governance.mode="trust"', "--set", 'council.dispatch.chatgpt.review="merged"'], None),
        }
        for lname, (env, args_c, extra, proj_layer) in cases.items():
            pj = proj / ".rsx" / "policy.json"
            if proj_layer:
                pj.write_text(json.dumps(proj_layer), encoding="utf-8")
            else:
                pj.unlink(missing_ok=True)
            rc, o = cli("validate", *args_c, *extra, env=env)
            assert rc == 0 and o["valid"] and o["retired_keys"], (lname, rc, o)
            keys = {x["key"] for x in o["retired_keys"]}
            assert {"governance.mode", "council.dispatch.chatgpt.review"} <= keys, (lname, keys)
            if lname != "set":
                assert want <= keys, (lname, want - keys)
            assert all("無作用" in x["note"] and x["layers"] for x in o["retired_keys"]), o
            rc, o = cli("show", *args_c, *extra, env=env)
            assert rc == 0 and o["retired_keys"] and "governance" not in o["policy"] and "dispatch" not in o["policy"]["council"], lname
            rc, o = cli("get", "council.seats.chatgpt.enabled", *args_c, *extra, env=env); assert rc == 0 and o is True, lname
            rc, o = cli("get", "governance.mode", *args_c, *extra, env=env); assert rc == 0 and o is None, "退役鍵 get 成功、無生效值"
            os.environ["SLE_POLICY_GLOBAL"] = env["SLE_POLICY_GLOBAL"]; os.environ["SLE_POLICY_SET"] = env["SLE_POLICY_SET"]
            r = resolve(args_c[1], sets=extra[1::2] or None)
            assert r["retired_keys"] and "governance" not in r["policy"], lname
            rc, o = cli("validate", *args_c, *extra, "--set", "council.nope=1", env=env); assert rc == 2, (lname, "含退役鍵時未知的非退役鍵仍 exit 2")
        pj = proj / ".rsx" / "policy.json"
        pj.write_text(json.dumps({"schema_version": 1, **RET}), encoding="utf-8")
        rc, o = cli("set", "governance.mode", '"trust"', "--scope", "project", *C, env=G)
        assert rc == 0 and o["written"] and o["retired_keys"][0]["key"] == "governance.mode", "set 退役鍵：接受寫入並提示"
        rc, o = cli("explain", "council.dispatch.chatgpt.review", *C, env=G); assert rc == 0 and o["retired"], "explain 退役鍵成功"
        rc, o = cli("unset", "governance.mode", "--scope", "project", *C, env=G); assert rc == 0 and o["removed"]
        pj.unlink()
        # 4b 空物件形式的退役鍵也消耗
        rc, o = cli("validate", *C, "--set", "governance={}", "--set", "council.dispatch={}", env=G); assert rc == 0, o
        # 退役提示測試用：已刪的子指令名
        for gone in ("lock", "dispatch-plan", "git-check", "capability-observe", "enforced"):
            assert cli(gone, env=G)[0] == 2, f"子指令 {gone} 已刪除"
        p_ = spawn("lock", env=G); assert p_.returncode == 2, "經真正的行程入口，結束碼也要是 2"
        # 5 還原與遷移
        rc, _ = cli("set", "git.commit", '"auto"', "--scope", "project", *C, env=G); assert rc == 0
        rc, _ = cli("set", "git.commit", '"never"', "--scope", "project", *C, env=G); assert rc == 0
        rc, _ = cli("restore", "--scope", "project", *C, env=G); assert rc == 0
        rc, o = cli("get", "git.commit", *C, env=G); assert o == "auto"
        pj.unlink()
        (td / "g.json").write_text(json.dumps({"git": {"push": "ask"}}), encoding="utf-8")  # v0：無戳記的舊使用者檔
        rc, o = cli("migrate", env=G); assert str(td / "g.json") in o["migrated"]
        assert json.loads((td / "g.json").read_text(encoding="utf-8")) == {"git": {"push": "ask"}, "schema_version": 1}, "遷移保留偏好"
        (td / "g.json").write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
        rc, o = cli("validate", *C, env=G); assert rc == 2 and "99" in o["error"], "比現行新的設定檔必須拒收"
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        # 5b 互動精靈：第一項（claude 席）改成 false，其餘跳過
        w = spawn("wizard", "--scope", "project", *C, env=G, stdin="false\nq\n")
        assert w.returncode == 0, w.stderr
        rc, o = cli("get", "council.seats.claude.enabled", *C, env=G); assert o is False, "精靈寫入專案層"
        pj.unlink()
        # 6 plugin 本體守門、低層壞值不被高層掩蓋、寫入前驗證
        gp = HERE / "sle_policy_defaults.json"; before = gp.read_bytes()
        rc, o = cli("set", "git.push", '"ask"', "--scope", "global", env={**G, "SLE_POLICY_GLOBAL": str(gp)}); assert rc == 2 and "plugin 本體" in o["error"] and gp.read_bytes() == before, "SLE_POLICY_GLOBAL 指到 plugin 本體也要擋"
        rc, o = cli("migrate", "--cwd", str(HERE.parent), env=G); assert rc == 2 and "plugin 本體" in o["error"]
        (td / "g.json").write_text('{"git": {"commit": "maybe"}}', encoding="utf-8")
        rc, o = cli("validate", *C, "--set", 'git.commit="auto"', env=G); assert rc == 2 and "global" in o["error"], "低層壞值不可被高層合法值掩蓋"
        rc, o = cli("set", "git.push", '"ask"', "--scope", "project", *C, env=G); assert rc == 2 and "global" in o["error"], "別層本來就壞時，改這層也要拒"
        (td / "g.json").write_text('{"council": {"models": {"claude_default": 5}}}', encoding="utf-8")
        rc, o = cli("validate", *C, "--set", 'council.models.claude_default=["sonnet","high"]', env=G); assert rc == 2 and "global" in o["error"], "低層壞的 models 不可被高層合法值掩蓋"
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        rc, o = cli("validate", *C, "--set", "council.models=123", env=G); assert rc == 2 and "traceback" not in (o if isinstance(o, str) else json.dumps(o)).lower(), "council.models 非物件要 exit 2 而不是崩潰"
        rc, o = cli("validate", *C, env={**G, "SLE_POLICY_SET": '{"council":{"models":[]}}'}); assert rc == 2
        rc, o = cli("validate", *C, "--set", "council.modelsX=1", env=G); assert rc == 2, "council.models 前綴不可豁免 council.modelsX"
        rc, o = cli("validate", *C, "--set", "schema_version=99", env=G); assert rc == 2 and "99" in o["error"], "run 層 schema_version 也要檢查"
        rc, o = cli("validate", *C, "--set", "council.unknown={}", env=G); assert rc == 2, "空物件未知鍵不可默默放行"
        rc, o = cli("validate", *C, env={**G, "SLE_POLICY_SET": "[]"}); assert rc == 2, "非物件的 SLE_POLICY_SET 要走 PolicyError"
        rc, o = cli("unset", *C, env=G); assert rc == 2
        rc, o = cli("set", "council.models.bogus", "1", "--scope", "project", *C, env=G); assert rc == 2, "council.models 未知鍵必須被拒"
        rc, o = cli("explain", "council.models.tiers.hard.claude", *C, "--set", 'council.models.tiers.hard.claude=["sonnet","max"]', env=G); assert o["from"] == "run"
        cli("set", "git.commit", '"auto"', "--scope", "project", *C, env=G)
        (td / "g.json").write_text('{"git": {"commit": "maybe"}}', encoding="utf-8")
        rc, o = cli("set", "git.commit", '"maybe"', "--scope", "project", *C, env=G); assert rc == 2
        (td / "g.json").write_text(WEB_ON, encoding="utf-8")
        sl = td / "linkproj"; (sl / ".rsx" / "run" / "policy").mkdir(parents=True); target = td / "victim.txt"; target.write_text("keep", encoding="utf-8")
        try:
            os.symlink(target, sl / ".rsx" / "run" / "policy" / "policy.json.prev"); can_link = True
        except OSError:
            can_link = False  # Windows 無權建 symlink 時跳過
        if can_link:
            (sl / ".rsx" / "policy.json").write_text('{"schema_version": 1}', encoding="utf-8")
            rc, o = cli("set", "git.push", '"ask"', "--scope", "project", "--cwd", str(sl), env=G); assert rc == 2 and "符號連結" in o["error"] and target.read_text(encoding="utf-8") == "keep"
        # 7 全域拒絕不被專案層（隨 repo 帶來）改成同意
        (td / "g.json").write_text(json.dumps({"consent": {"web_transfer": "deny"}}), encoding="utf-8")
        pj.write_text(json.dumps({"schema_version": 1, "consent": {"web_transfer": "allow"}}), encoding="utf-8")
        rc, o = cli("get", "consent.web_transfer", *C, env=G); assert o == "deny", "全域 deny 不能被專案層推翻"
        # 付費資源沒有「只認全域」那一道，全靠全域拒絕優先
        (td / "g.json").write_text(json.dumps({"consent": {"paid_resources": "deny"}}), encoding="utf-8")
        pj.write_text(json.dumps({"schema_version": 1, "consent": {"paid_resources": "allow"}}), encoding="utf-8")
        rc, o = cli("get", "consent.paid_resources", *C, env=G); assert o == "deny", "全域拒絕付費不能被專案層推翻"
        pj.unlink()
        # 8 舊 git.autopilot 鍵讀得進來、不報未知鍵
        (td / "g.json").write_text(json.dumps({"git": {"autopilot": {"commit": "inherit"}}}), encoding="utf-8")
        rc, o = cli("validate", *C, env=G); assert rc == 0, o
        # 9 席位名單單一來源
        assert set(PROVIDERS) == set(council_shared.CLI_ARMS) | set(council_shared.WEB_SEATS), "政策 provider 名單必須等於席位登記表（council_shared）"
    print("sle_policy self-check OK")
    return 0

def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if argv is None and "--self-check" in sys.argv[1:]:
        return self_check()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["show", "get", "explain", "set", "unset", "restore", "validate", "migrate", "wizard"])
    ap.add_argument("key", nargs="?")
    ap.add_argument("value", nargs="?")
    ap.add_argument("--cwd")
    ap.add_argument("--scope", default="project", choices=["global", "project"])
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=JSON")
    a = ap.parse_args(argv)
    out = lambda o: print(json.dumps(o, ensure_ascii=False, indent=1))
    try:
        if a.cmd == "wizard":
            return wizard(a.scope, a.cwd)
        if a.cmd == "set":
            if not a.key or a.value is None:
                raise PolicyError("set 需要 key 與 JSON 值")
            try:
                val = json.loads(a.value)
            except ValueError:
                val = a.value
            r = _edit(a.scope, a.cwd, lambda d: _set(d, a.key, val))
            if is_retired(a.key):
                r["retired_keys"] = retired_report({a.key: [a.scope]})  # 接受寫入但提示：已退役、無作用
            out(r); return 0
        if a.cmd == "unset":
            if not a.key:
                raise PolicyError("unset 需要 key")
            res = []
            o = _edit(a.scope, a.cwd, lambda d: res.append(_del(d, a.key)))
            o["removed"] = bool(res and res[0]); out(o); return 0
        if a.cmd == "restore":
            p = _scope_path(a.scope, a.cwd)
            prev = _prev_path(p)
            if not prev.is_file():
                raise PolicyError(f"沒有 {prev}，無從還原")
            cur = p.read_text(encoding="utf-8") if p.exists() else "{}"
            try:
                raw_prev = json.loads(prev.read_text(encoding="utf-8"))
            except ValueError as e:
                raise PolicyError(f"{prev} 損壞：{e}")
            if not isinstance(raw_prev, dict):
                raise PolicyError(f"{prev} 頂層必須是物件")
            restored = migrate_data(raw_prev, prev)
            checked = without_retired(restored)[0]
            eff: dict = {}
            others = layers(a.cwd if a.scope == "project" else None)
            for name, _, content in others:
                _merge(eff, checked if name == a.scope else content)
            errs = ([f"{a.scope} 層：{e}" for e in validate_layer(checked)]
                    + [f"{n} 層：{e}" for n, _, c in others if n not in ("defaults", a.scope) and c for e in validate_layer(c)]
                    + validate(eff))
            if errs:
                raise PolicyError("拒絕還原，上一版在目前 schema 下無效：" + "；".join(errs))
            tmp = p.with_suffix(".json.tmp")
            _guard_all(p, prev, tmp)
            tmp.write_text(json.dumps(restored, ensure_ascii=False, indent=1), encoding="utf-8"); os.replace(tmp, p)
            prev.write_text(cur, encoding="utf-8")
            out({"restored": str(p)}); return 0
        if a.cmd == "migrate":
            n = []
            if a.cwd:
                _guard_plugin_root(a.cwd)
            for name, path in (("global", global_path()), ("project", project_path(a.cwd) if a.cwd else None)):
                if path and path.is_file():
                    try:
                        raw = json.loads(path.read_text(encoding="utf-8"))
                    except ValueError as e:
                        raise PolicyError(f"{path} 不是 JSON：{e}")
                    if not isinstance(raw, dict):
                        raise PolicyError(f"{path} 頂層必須是物件")
                    new = migrate_data(raw, path)
                    if new != raw:
                        _write_layer(path, new); n.append(str(path))
            out({"migrated": n}); return 0
        r = resolve(a.cwd, a.sets)
        if a.cmd == "validate":
            out({"valid": True, "sha": r["sha"], "sources": r.get("sources"), "retired_keys": r["retired_keys"]}); return 0
        if a.cmd == "show":
            out(r); return 0
        if a.cmd == "get":
            if not a.key:
                raise PolicyError("get 需要 key")
            if r["retired_keys"]:
                print(json.dumps({"retired_keys": r["retired_keys"]}, ensure_ascii=False), file=sys.stderr)  # 提示走 stderr，stdout 仍是單一 JSON 值
            if is_retired(a.key):
                out(None); return 0  # 退役鍵沒有生效值
            out(_get(r["policy"], a.key)); return 0
        if a.cmd == "explain":
            if not a.key:
                raise PolicyError("explain 需要 key")
            if is_retired(a.key):
                out({"key": a.key, "retired": True, "note": "已退役、無作用，可刪", "retired_keys": r["retired_keys"]}); return 0
            vals = {n: _get(c, a.key) for n, _, c in layers(a.cwd, a.sets) if _has(c, a.key)}
            out({"key": a.key, "effective": _get(r["policy"], a.key), "from": r["provenance"].get(a.key, "defaults"),
                 "per_layer": vals, "retired_keys": r["retired_keys"],
                 "read_by": "git.* 只給宿主規則讀（無程式強制）；consent.web_transfer／council.seats.*.enabled 由 seats.py 與網頁席核對；council.models 由 council_arms 載入"}); return 0
    except PolicyError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 2
    except KeyError as e:
        print(json.dumps({"error": f"沒有這個鍵 {e}"}, ensure_ascii=False))
        return 2
    return 0


def _has(d: dict, key: str) -> bool:
    try:
        _get(d, key); return True
    except KeyError:
        return False


if __name__ == "__main__":
    sys.exit(main())
