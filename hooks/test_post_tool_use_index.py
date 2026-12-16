#!/usr/bin/env python
"""hooks/post_tool_use_index.py + hooks/_run_index.py 的 self-check。

覆蓋：三重 guard、MultiEdit 觸發、sle.lock 深層路徑自然終止、引擎三層解析矩陣、
scan dirs 靜態集合＋os.pathsep join、standalone payload 組裝、鎖分流（hook 讓位 /
standalone 重試+stale 竊鎖）、uuid 不符放棄刪除、spawn kwargs 平台分支（不真 spawn）、
helper 全流程（mock mcall、log 於取鎖後建立、finally 釋放）。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import post_tool_use_index as hook  # noqa: E402
import _run_index as helper_mod  # noqa: E402


def _mk_sle_project(root: Path) -> None:
    (root / ".rsx").mkdir(parents=True, exist_ok=True)
    (root / ".rsx" / "sle.lock").write_text("contract: sle-rsx-exchange-v0.1\n", encoding="utf-8")


def _self_check() -> int:
    fails: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        if not cond:
            fails.append(f"{name}: {detail}")

    # ── 1. should_index 三重 guard ──────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _mk_sle_project(root)
        knowledge_file = root / ".rsx" / "knowledge" / "REF-1.md"
        knowledge_file.parent.mkdir(parents=True, exist_ok=True)
        knowledge_file.write_text("x", encoding="utf-8")

        check("1a_wrong_tool", hook.should_index("Bash", str(knowledge_file)) is None)
        check(
            "1b_non_knowledge_path",
            hook.should_index("Write", str(root / "src" / "foo.py")) is None,
        )
        with tempfile.TemporaryDirectory() as td2:
            no_sle_root = Path(td2)
            no_sle_knowledge = no_sle_root / ".rsx" / "knowledge" / "REF-1.md"
            no_sle_knowledge.parent.mkdir(parents=True, exist_ok=True)
            no_sle_knowledge.write_text("x", encoding="utf-8")
            check(
                "1c_no_sle_lock",
                hook.should_index("Write", str(no_sle_knowledge)) is None,
            )
        check(
            "1d_write_hits",
            hook.should_index("Write", str(knowledge_file)) == root.resolve(),
        )
        check(
            "1e_multiedit_hits",
            hook.should_index("MultiEdit", str(knowledge_file)) == root.resolve(),
        )
        underscore_file = root / ".rsx" / "knowledge" / "_scratch.md"
        underscore_file.write_text("x", encoding="utf-8")
        check(
            "1f_underscore_excluded",
            hook.should_index("Write", str(underscore_file)) is None,
        )

        # 深層路徑（openspec archive spec、5+ 層），sle.lock 在專案根、無層數硬限
        deep = root / "openspec" / "changes" / "archive" / "foo" / "specs" / "bar" / "spec.md"
        deep.parent.mkdir(parents=True, exist_ok=True)
        deep.write_text("x", encoding="utf-8")
        check(
            "1g_deep_archive_spec_natural_termination",
            hook.should_index("Write", str(deep)) == root.resolve(),
        )

        # 跨專案（review codex 覆核輪 3 M-1、本 change 自身 dogfood 一直在發生的真實模式）：
        # cwd 曾被誤用來找 root，導致 file_path 明明屬於某 sle 專案、卻因 agent 目前 session
        # cwd 在另一個（無 .rsx/sle.lock 的）目錄而永遠不觸發。修正後 SHALL 從 file_path 本身
        # 找根、與進程當下 cwd 完全無關——真的 chdir 到一個不相干目錄再呼叫來佐證。
        with tempfile.TemporaryDirectory() as unrelated_cwd_dir:
            old_cwd_1h = os.getcwd()
            try:
                os.chdir(unrelated_cwd_dir)
                result_1h = hook.should_index("Write", str(knowledge_file))
            finally:
                os.chdir(old_cwd_1h)
            check(
                "1h_cross_project_root_from_file_path_not_cwd",
                result_1h == root.resolve(),
                f"got={result_1h}（process cwd 當下是不相干目錄，不應影響結果）",
            )

    # ── 2. mcall 三層解析矩陣 ────────────────────────────────────────────
    orig_env = os.environ.get("RSX_MCALL_PATH")
    orig_which = helper_mod.shutil.which
    orig_home = helper_mod.Path.home
    try:
        # 2a: env 命中
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "mcall_fake"
            fake.write_text("x", encoding="utf-8")
            os.environ["RSX_MCALL_PATH"] = str(fake)
            check("2a_env_hit", helper_mod.resolve_mcall_entry() == [str(fake)])
        os.environ.pop("RSX_MCALL_PATH", None)

        # 2a2: env 指到裸 .py 檔——review gemini 覆核輪 6 M-2：這是 Windows WinError 193
        # 崩潰的實際修復對象，先前的測試矩陣完全沒覆蓋到、屬測試盲區
        with tempfile.TemporaryDirectory() as td:
            fake_py = Path(td) / "mcall_fake.py"
            fake_py.write_text("print('x')\n", encoding="utf-8")
            os.environ["RSX_MCALL_PATH"] = str(fake_py)
            check(
                "2a2_env_hit_py_wrapped",
                helper_mod.resolve_mcall_entry() == [sys.executable, str(fake_py)],
                str(helper_mod.resolve_mcall_entry()),
            )
        os.environ.pop("RSX_MCALL_PATH", None)

        # 2b: PATH which 命中（env 未設）
        helper_mod.shutil.which = lambda name: "/fake/path/mcall.cmd" if "mcall" in name else None
        check("2b_which_hit", helper_mod.resolve_mcall_entry() == ["/fake/path/mcall.cmd"])

        # 2c: 全 miss → None
        helper_mod.shutil.which = lambda name: None
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td)
            helper_mod.Path.home = staticmethod(lambda: fake_home)
            check("2c_all_miss_none", helper_mod.resolve_mcall_entry() is None)

            # 2d: ~/.local/bin fallback 命中
            local_bin = fake_home / ".local" / "bin"
            local_bin.mkdir(parents=True, exist_ok=True)
            candidate = local_bin / ("mcall.cmd" if sys.platform == "win32" else "mcall")
            candidate.write_text("x", encoding="utf-8")
            check("2d_local_bin_hit", helper_mod.resolve_mcall_entry() == [str(candidate)])
    finally:
        if orig_env is not None:
            os.environ["RSX_MCALL_PATH"] = orig_env
        else:
            os.environ.pop("RSX_MCALL_PATH", None)
        helper_mod.shutil.which = orig_which
        helper_mod.Path.home = orig_home

    # ── 3. scan dirs 靜態集合 + standalone payload ──────────────────────
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dirs = helper_mod.rsx_ref_scan_dirs(root)
        check("3a_static_six_dirs_no_filter", len(dirs) == 6, str(dirs))
        joined = os.pathsep.join(d.as_posix() for d in dirs)
        check("3b_pathsep_join_splits_back", len(joined.split(os.pathsep)) == 6)

        payload = hook.build_helper_payload(root, ["mcall"], helper_mod.rsx_ref_scan_dirs)
        check("3c_no_literature_when_absent", payload["literature_scan_dir"] == "")
        (root / ".rsx" / "literature").mkdir(parents=True, exist_ok=True)
        payload2 = hook.build_helper_payload(root, ["mcall"], helper_mod.rsx_ref_scan_dirs)
        check(
            "3d_literature_conditional_present",
            payload2["literature_scan_dir"].endswith(".rsx/literature"),
        )

    # ── 4. spawn kwargs 平台分支（不真 spawn）───────────────────────────
    win_kwargs = hook.spawn_kwargs_for_platform("win32")
    check("4a_win_kwargs", "creationflags" in win_kwargs and "start_new_session" not in win_kwargs)
    posix_kwargs = hook.spawn_kwargs_for_platform("linux")
    check("4b_posix_kwargs", "start_new_session" in posix_kwargs and "creationflags" not in posix_kwargs)

    orig_popen = hook.subprocess.Popen
    captured: dict = {}

    def _fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs

        class _FakeProc:
            pass

        return _FakeProc()

    hook.subprocess.Popen = _fake_popen
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hook.spawn_helper(Path(td) / "_run_index.py", root, {"mode": "hook"})
            expect_kwargs = hook.spawn_kwargs_for_platform(sys.platform)
            check(
                "4c_spawn_helper_uses_platform_kwargs",
                all(captured["kwargs"].get(k) == v for k, v in expect_kwargs.items()),
                str(captured.get("kwargs")),
            )
            check("4d_spawn_helper_no_real_process", not isinstance(captured.get("kwargs"), type(None)))
    finally:
        hook.subprocess.Popen = orig_popen

    # ── 5. 鎖分流：hook 模式讓位（不論新舊）───────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        lock_path = Path(td) / "index.lock"
        lock_path.write_text("OTHER-UUID", encoding="utf-8")
        rc = helper_mod.acquire_lock(lock_path, "MY-UUID", standalone=False)
        check("5a_hook_mode_fresh_lock_yields", rc == 0)

        old_time = time.time() - 700
        os.utime(lock_path, (old_time, old_time))
        rc2 = helper_mod.acquire_lock(lock_path, "MY-UUID", standalone=False)
        check("5b_hook_mode_stale_lock_still_yields", rc2 == 0)
        check("5c_hook_mode_never_steals", lock_path.read_text(encoding="utf-8") == "OTHER-UUID")

    # ── 6. 鎖分流：standalone stale 竊鎖（os.utime 模擬、不 sleep）────────
    with tempfile.TemporaryDirectory() as td:
        lock_path = Path(td) / "index.lock"
        lock_path.write_text("OLD-UUID", encoding="utf-8")
        old_time = time.time() - 700
        os.utime(lock_path, (old_time, old_time))
        rc = helper_mod.acquire_lock(lock_path, "NEW-UUID", standalone=True)
        check("6a_standalone_steals_stale", rc == -1)
        check("6b_stale_content_replaced", lock_path.read_text(encoding="utf-8") == "NEW-UUID")

    # ── 7. 鎖分流：standalone fresh → 重試（sleep 打 no-op）仍撞 exit 3 ───
    orig_sleep = helper_mod.time.sleep
    helper_mod.time.sleep = lambda _s: None
    try:
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "index.lock"
            lock_path.write_text("OTHER-UUID", encoding="utf-8")  # fresh、全程未被釋放
            rc = helper_mod.acquire_lock(lock_path, "MY-UUID", standalone=True)
            check("7a_standalone_fresh_retry_exit3", rc == 3)

        # 7b. 鎖在輪詢期間才變 stale（持有者跑一半 crash）→ 輪詢耗盡後第二道搶回要成功。
        #     7a 只證明「兩次都判非 stale → exit 3」，第二道搶回的**成功路徑**在 7a 沒被走過；
        #     把 _reclaim_if_stale 改成直接 return False，7a 照樣綠，只有本條會紅。
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "index.lock"
            lock_path.write_text("CRASHED-UUID", encoding="utf-8")
            ages = iter([0.0, 9999.0])  # 第 1 次（進場）fresh、第 2 次（輪詢後）stale
            orig_age = helper_mod._lock_age
            helper_mod._lock_age = lambda _p: next(ages)
            try:
                rc = helper_mod.acquire_lock(lock_path, "MY-UUID", standalone=True)
            finally:
                helper_mod._lock_age = orig_age
            check("7b_standalone_steals_lock_that_aged_out", rc == -1)
            check("7c_aged_lock_content_replaced", lock_path.read_text(encoding="utf-8") == "MY-UUID")
    finally:
        helper_mod.time.sleep = orig_sleep

    # ── 8. uuid 不符放棄刪除 ────────────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        lock_path = Path(td) / "index.lock"
        lock_path.write_text("OTHER-UUID", encoding="utf-8")
        helper_mod._release_lock(lock_path, "MY-UUID")
        check("8a_mismatch_uuid_not_deleted", lock_path.exists())
        helper_mod._release_lock(lock_path, "OTHER-UUID")
        check("8b_matching_uuid_deleted", not lock_path.exists())

    # ── 9. helper 全流程（mock mcall、log 取鎖後才建立、finally 釋放）─────
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _mk_sle_project(root)
        run_dir = root / ".rsx" / "run"
        lock_path = run_dir / "index.lock"
        log_path = run_dir / "index.log"
        mock_mcall = root / "mock_mcall.py"
        mock_mcall.write_text(
            "import sys\nprint('MOCK_MCALL_RAN', sys.argv[1:])\nsys.exit(0)\n",
            encoding="utf-8",
        )
        payload = {
            "mode": "hook",
            "mcall_argv": [sys.executable, str(mock_mcall)],
            "rsx_ref_scan_dirs": os.pathsep.join(
                d.as_posix() for d in helper_mod.rsx_ref_scan_dirs(root)
            ),
            "literature_scan_dir": "",
            "cwd": str(root),
            "lock_path": str(lock_path),
            "log_path": str(log_path),
        }
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "_run_index.py"), json.dumps(payload)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        check("9a_helper_exit_0", proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}")
        check("9b_log_created", log_path.exists())
        log_content = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        check("9c_child_stdout_in_log", "MOCK_MCALL_RAN" in log_content, log_content)
        check("9d_lock_released_after_completion", not lock_path.exists())

    # ── 10. build_standalone_payload 端到端（review codex M-1：先前完全沒被呼叫過）───
    orig_which_10 = helper_mod.shutil.which
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _mk_sle_project(root)
            fake_mcall = root / "fake_mcall.cmd"
            fake_mcall.write_text("@echo off\n", encoding="utf-8")
            helper_mod.shutil.which = lambda name: str(fake_mcall) if "mcall" in name else None
            deep_cwd = root / ".rsx" / "knowledge"
            deep_cwd.mkdir(parents=True, exist_ok=True)
            # build_standalone_payload() 吃 Path.cwd()——chdir 到深層目錄再呼叫，
            # 驗證真的從 cwd 起點向上找 root（非硬編碼專案根）
            old_cwd = os.getcwd()
            try:
                os.chdir(deep_cwd)
                payload = helper_mod.build_standalone_payload()
            finally:
                os.chdir(old_cwd)
            check("10a_standalone_payload_mode", payload.get("mode") == "standalone", str(payload))
            check(
                "10b_standalone_payload_root_found_from_deep_cwd",
                Path(payload.get("cwd", "")) == root.resolve(),
                f"expect={root.resolve()} got={payload.get('cwd')}",
            )
            check("10c_standalone_payload_has_lock_log_paths", bool(payload.get("lock_path")) and bool(payload.get("log_path")))

        # 無專案根 / 無 mcall 時回空字典（review codex 覆核輪 C-1：漏 chdir，測試結果隨呼叫時
        # 的 cwd 飄動——若在 sle 專案內跑會找到真專案根，是假綠非真綠；SHALL chdir 進非 sle 目錄）
        with tempfile.TemporaryDirectory() as td2:
            helper_mod.shutil.which = lambda name: None
            old_cwd_10d = os.getcwd()
            try:
                os.chdir(td2)
                empty_payload = helper_mod.build_standalone_payload()
            finally:
                os.chdir(old_cwd_10d)
            check("10d_standalone_payload_empty_when_no_root_or_mcall", empty_payload == {}, str(empty_payload))
    finally:
        helper_mod.shutil.which = orig_which_10

    # ── 11. `_run_index.py` 無 argv（standalone CLI 入口）真的跑一次 ──────────────
    # 情境 a：cwd 無 .rsx/sle.lock（找不到專案根）→ build_standalone_payload() 回 {}、
    #        main() 印訊息 + exit 0（不崩潰、不假裝成功）
    with tempfile.TemporaryDirectory() as td:
        non_sle_root = Path(td)
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "_run_index.py")],
            cwd=str(non_sle_root),
            capture_output=True,
            text=True,
            timeout=15,
        )
        check("11a_standalone_no_root_no_crash", proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}")
        check("11b_standalone_no_root_skip_message", "standalone" in proc.stderr, proc.stderr)

    # 情境 b：真實 sle 專案 + 真 RSX_MCALL_PATH（Windows 用 .cmd，其他平台走 .py）→ standalone 全流程真的跑完、
    #        產生 index.log、鎖釋放（呼應 group 9 的 hook 模式、這裡驗 standalone 模式入口）
    orig_env_11 = os.environ.get("RSX_MCALL_PATH")
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _mk_sle_project(root)
            mock_mcall = root / "mock_mcall.py"
            mock_mcall.write_text("import sys\nprint('MOCK_STANDALONE_RAN')\nsys.exit(0)\n", encoding="utf-8")
            fake_mcall_cmd = root / "fake_mcall.cmd"
            fake_mcall_cmd.write_text(
                f'@"{sys.executable}" "{mock_mcall}" %*\r\n', encoding="utf-8"
            )
            os.environ["RSX_MCALL_PATH"] = str(fake_mcall_cmd if sys.platform == "win32" else mock_mcall)
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parent / "_run_index.py")],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=30,
            )
            log_path = root / ".rsx" / "run" / "index.log"
            check("11c_standalone_real_project_exit0", proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}")
            check("11d_standalone_real_project_log_created", log_path.exists())
            check("11e_standalone_real_project_lock_released", not (root / ".rsx" / "run" / "index.lock").exists())
            check("11f_standalone_mock_ran", log_path.exists() and "MOCK_STANDALONE_RAN" in log_path.read_text(encoding="utf-8"))
    finally:
        if orig_env_11 is not None:
            os.environ["RSX_MCALL_PATH"] = orig_env_11
        else:
            os.environ.pop("RSX_MCALL_PATH", None)

    # ── 12. post_tool_use_index.main() 全流程、mcall miss（codex M-1：入口層從沒真的跑過）─
    # 子進程是獨立進程，本進程 mock shutil.which 管不到它——SHALL 用乾淨 env（空 PATH +
    # 假 HOME）真的讓子進程的 resolve_mcall_entry() 三層全 miss，而非在父進程假 mock。
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as fake_home:
        root = Path(td)
        _mk_sle_project(root)
        kf = root / ".rsx" / "knowledge" / "REF-e2e.md"
        kf.parent.mkdir(parents=True, exist_ok=True)
        kf.write_text("x", encoding="utf-8")
        stdin_payload = json.dumps({
            "tool_name": "Write",
            "tool_input": {"file_path": str(kf)},
            "cwd": str(root),
        })
        clean_env = {
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "PATH": "",
            "USERPROFILE": fake_home,
            "HOME": fake_home,
        }
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "post_tool_use_index.py")],
            input=stdin_payload,
            capture_output=True,
            text=True,
            timeout=15,
            env=clean_env,
        )
        check("12a_hook_main_mcall_miss_exit0", proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}")
        check("12b_hook_main_mcall_miss_warning", "mcall not found" in proc.stderr, proc.stderr)
        check("12c_hook_main_no_lock_spawned", not (root / ".rsx" / "run" / "index.lock").exists())

    # ── 13. has_rag_profiles_contract ────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        check("13a_no_rag_profiles", not helper_mod.has_rag_profiles_contract(root))
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        (root / "scripts" / "rag_profiles.py").write_text("x", encoding="utf-8")
        check("13b_has_rag_profiles", helper_mod.has_rag_profiles_contract(root))

    # ── 14. _run_index.py 文獻索引：有 rag_profiles.py 契約 → 索引三個 profile，
    #        且不需要 mcall（rsx_ref 才需要、缺 mcall 該段自行略過不影響文獻索引）───
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _mk_sle_project(root)
        scripts_dir = root / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        rag_profiles_script = scripts_dir / "rag_profiles.py"
        rag_profiles_script.write_text(
            "import sys\nprint('RAG_PROFILE_INDEX', sys.argv[1:])\nsys.exit(0)\n",
            encoding="utf-8",
        )
        lit_dir = root / ".rsx" / "literature"
        lit_dir.mkdir(parents=True, exist_ok=True)
        run_dir = root / ".rsx" / "run"
        lock_path = run_dir / "index.lock"
        log_path = run_dir / "index.log"
        payload = {
            "mode": "hook",
            "mcall_argv": None,
            "rsx_ref_scan_dirs": "",
            "literature_scan_dir": lit_dir.as_posix(),
            "cwd": str(root),
            "lock_path": str(lock_path),
            "log_path": str(log_path),
        }
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "_run_index.py"), json.dumps(payload)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        check("14a_helper_exit_0_no_mcall_but_rag_present", proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}")
        log_content = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        check(
            "14b_all_three_profiles_indexed",
            all(f"RAG_PROFILE_INDEX ['index', '{p}']" in log_content for p in helper_mod._RAG_PROFILES),
            log_content,
        )
        check("14c_rsx_ref_skipped_warned", "rsx_ref 索引略過" in log_content, log_content)
        check("14d_lock_released", not lock_path.exists())

        # ship 的無參數入口也須走到 profile，且不依賴測試機是否裝有 mcall。
        from unittest.mock import patch
        with patch.object(helper_mod, "resolve_mcall_entry", return_value=None), patch.object(Path, "cwd", return_value=root):
            log_path.unlink(missing_ok=True)
            rc = helper_mod.main()
            log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
            check("14e_standalone_literature_only", rc == 0 and "mode=standalone" in log and
                  all(f"RAG_PROFILE_INDEX ['index', '{p}']" in log for p in helper_mod._RAG_PROFILES), log)
            rag_profiles_script.write_text("raise SystemExit(1)\n", encoding="utf-8")
            check("14f_only_route_failure_visible", helper_mod.main() == 1 and not lock_path.exists())
            rag_profiles_script.unlink()
            check("14g_no_route_skip", helper_mod.build_standalone_payload() == {})

    # ── 15. _run_index.py 文獻索引：無 rag_profiles.py 契約 → 略過、不回退呼叫 mcall ──
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _mk_sle_project(root)
        lit_dir = root / ".rsx" / "literature"
        lit_dir.mkdir(parents=True, exist_ok=True)
        run_dir = root / ".rsx" / "run"
        lock_path = run_dir / "index.lock"
        log_path = run_dir / "index.log"
        payload = {
            "mode": "hook",
            "mcall_argv": None,
            "rsx_ref_scan_dirs": "",
            "literature_scan_dir": lit_dir.as_posix(),
            "cwd": str(root),
            "lock_path": str(lock_path),
            "log_path": str(log_path),
        }
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "_run_index.py"), json.dumps(payload)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        check("15a_helper_exit_0_no_contract", proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}")
        log_content = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        check("15b_skip_message_logged", "本專案無 RAG profile 契約，已略過索引" in log_content, log_content)

    # ── 16. post_tool_use_index.main()：mcall miss + rag_profiles.py 契約存在
    #        → 不整段略過（不印「自動索引略過」），改印 rsx_ref 索引略過警告後仍嘗試 spawn。
    #        呼叫 hook.main() in-process（同 group 4 手法假 Popen）而非真 subprocess——
    #        真的 detached spawn 會在背景繼續跑、與 tempdir 清理競態（Windows 刪不掉）。
    orig_stdin_16 = sys.stdin
    orig_resolve_16 = helper_mod.resolve_mcall_entry
    orig_popen_16 = hook.subprocess.Popen
    captured_16: dict = {}

    def _fake_popen_16(argv, **kwargs):
        captured_16["argv"] = argv
        captured_16["kwargs"] = kwargs

        class _FakeProc16:
            pass

        return _FakeProc16()

    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _mk_sle_project(root)
            (root / "scripts").mkdir(parents=True, exist_ok=True)
            (root / "scripts" / "rag_profiles.py").write_text("x", encoding="utf-8")
            kf = root / ".rsx" / "knowledge" / "REF-e2e2.md"
            kf.parent.mkdir(parents=True, exist_ok=True)
            kf.write_text("x", encoding="utf-8")
            stdin_payload = json.dumps({
                "tool_name": "Write",
                "tool_input": {"file_path": str(kf)},
                "cwd": str(root),
            })
            sys.stdin = io.StringIO(stdin_payload)
            helper_mod.resolve_mcall_entry = lambda: None
            hook.subprocess.Popen = _fake_popen_16
            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                rc16 = hook.main()
            stderr_16 = stderr_buf.getvalue()
            check("16a_hook_main_exit0", rc16 == 0, stderr_16)
            check("16b_hook_main_no_blanket_skip", "自動索引略過" not in stderr_16, stderr_16)
            check("16c_hook_main_rsx_ref_warning", "rsx_ref 索引略過" in stderr_16, stderr_16)
            check("16d_hook_main_spawn_attempted", "argv" in captured_16, str(captured_16))
    finally:
        sys.stdin = orig_stdin_16
        helper_mod.resolve_mcall_entry = orig_resolve_16
        hook.subprocess.Popen = orig_popen_16

    if fails:
        print(f"[hook self_check] FAIL: {fails}", file=sys.stderr)
        return 1
    print("post_tool_use_index.py + _run_index.py self_check OK (16 groups passed)")
    return 0


if __name__ == "__main__":
    sys.exit(_self_check())
