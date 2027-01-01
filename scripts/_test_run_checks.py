#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验收入口自身的独立回归。用微型假仓验证真实 CLI，不递归运行本仓测试。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import run_checks as checks
from _test_isolation import git_fixture_diagnostic, make_directory_link, remove_directory_link


class OfflineChecks(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.work = Path(sandbox.name)
        self.root = self.work / "测试 仓库"
        self.logs = self.work / "本地 日志"
        self.tmp = self.work / "tmp"
        self.tmp.mkdir()
        for d in ("scripts", "tools", "config", ".evolution/secrets", ".git"):
            (self.root / d).mkdir(parents=True)
        shutil.copyfile(Path(checks.__file__), self.root / "scripts/run_checks.py")
        for rel in ("config/config.yaml", "config/db.password", ".env",
                    ".evolution/secrets/token.txt", ".git/config"):
            (self.root / rel).write_text("active-private-marker\n", encoding="utf-8")
        (self.root / "config/config.example.yaml").write_text("public_example: true\n", encoding="utf-8")
        self.add_suite("isolation", "raise AssertionError('helper must not run')")

    def add_suite(self, name, source):
        file = self.root / "scripts" / f"_test_{name}.py"
        file.write_text(source, encoding="utf-8")
        return file

    def invoke(self, *args, code=0):
        env = dict(os.environ, TEMP=str(self.tmp), TMP=str(self.tmp), TMPDIR=str(self.tmp),
                   AUTO_SKILLS_DB_ISOLATE="outside", AUTO_SKILLS_SYNC_DISABLE="1",
                   AUTO_SKILLS_PRIVATE_TEST="private-value", GIT_DIR=str(self.root / ".git"),
                   HTTP_PROXY="would-leak", OFFLINE_TEST_MARKER="caller")
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "scripts/run_checks.py",
                               "--json", *map(str, args)], cwd=self.root, env=env,
                              capture_output=True, timeout=60, encoding="utf-8")
        self.assertEqual(proc.returncode, code, (proc.stdout[:300], proc.stderr[:300]))
        self.assertNotIn("private-value", proc.stdout + proc.stderr)
        self.assertNotIn(str(self.root), proc.stdout + proc.stderr)
        self.assertEqual(list(self.tmp.iterdir()), [])
        return json.loads(proc.stdout)

    def test_list_select_and_reject_invalid_arguments(self):
        self.add_suite("z", "raise AssertionError")
        self.add_suite("skill_usage", "print('ok')")
        before = set(self.root.rglob("*"))
        self.assertEqual(self.invoke("--list")["suites"], ["skill_usage", "z"])
        self.assertEqual(self.invoke("--quick", "--list")["suites"], ["skill_usage"])
        self.assertEqual(self.invoke("--suite", "z", "--list")["suites"], ["z"])
        self.assertEqual(set(self.root.rglob("*")), before)
        for args in (("--suite", "isolation"), ("--suite", "../z"), ("--jobs", 0),
                     ("--jobs", 4), ("--quick", "--suite", "z")):
            with self.subTest(argv=args):
                self.assertEqual(self.invoke(*args, code=1)["exit_code"], 1)
        self.assertEqual(self.invoke("--quick")["passed"], 1)

    def test_parallel_full_run_starts_long_suites_early_without_reordering_output(self):
        import io
        import threading
        from contextlib import redirect_stdout

        for name in ("alpha", "auto_sync_lock", "private_sync_policy", "router_routes", "runtime_helpers",
                     "db_disabled", "run_checks", "zulu", "doc_tree_guards", "project_registry", "cli_smoke"):
            self.add_suite(name, "raise AssertionError('unexpected execution')")
        discovered = checks.discover(self.root)
        first = ["private_sync_policy", "auto_sync_lock", "router_routes", "doc_tree_guards",
                 "project_registry", "cli_smoke", "runtime_helpers"]
        parallel = first + [name for name in discovered if name not in first]
        quick = [name for name in checks.QUICK if name in discovered]
        selected = ["zulu", "alpha", "auto_sync_lock"]
        for jobs, options, submitted, displayed in (
            (3, [], parallel, discovered),
            (2, [], parallel, discovered),
            (1, [], discovered, discovered),
            (3, ["--quick"], quick, quick),
            (2, [arg for item in selected for arg in ("--suite", item)], selected, selected),
        ):
            order = []
            barrier = threading.Barrier(jobs, timeout=15)
            worker_ids = set()
            lock = threading.Lock()

            class TracedPool(checks.ThreadPoolExecutor):
                def submit(self, fn, name, *args):
                    order.append(name)
                    return super().submit(fn, name, *args)

            def worker(name, files, log_dir):
                with lock:
                    worker_ids.add(threading.get_ident())
                if name in submitted[:jobs]:
                    barrier.wait()
                return {"suite": name, "exit_code": 0}

            with self.subTest(jobs=jobs, mode=options), patch.object(checks, "ROOT", self.root), \
                    patch.object(checks, "ThreadPoolExecutor", TracedPool), patch.object(checks, "run_one", worker), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(checks.main(["--jobs", str(jobs), "--json", *options]), 0)
            self.assertEqual(order, submitted)
            self.assertEqual(len(worker_ids), jobs)
            self.assertEqual([r["suite"] for r in json.loads(out.getvalue())["results"]], displayed)

    def _part_fixture(self, behavior="pass"):
        self.add_suite("private_sync_policy", f"""
import os, sys, unittest
from pathlib import Path

class Mini(unittest.TestCase):
    def verify(self, n):
        self.assertEqual(os.environ['GIT_ALLOW_PROTOCOL'], 'file')
        self.assertTrue(os.environ['AUTO_SKILLS_SYNC_DISABLE'])
        if len(sys.argv) > 1:
            self.assertEqual(sys.argv[1], '--offline-part')
            self.assertEqual(n % int(sys.argv[3]), int(sys.argv[2]))
        marker = Path.home() / str(n)
        marker.touch(exist_ok=False)
        {behavior}

for n in range(7):
    setattr(Mini, 'test_' + str(n), lambda self, n=n: self.verify(n))
if __name__ == '__main__':
    if sys.argv[1:2] == ['--offline-part']:
        from run_checks import run_unittest_part
        sys.exit(run_unittest_part(sys.modules[__name__], sys.argv[2:]))
    unittest.main(verbosity=2)
""")

    def test_parallel_unittest_parts_preserve_suite_order_and_all_cases(self):
        self._part_fixture()
        self.add_suite("before", "pass")
        for jobs in (1, 2, 3):
            with self.subTest(jobs=jobs):
                result = self.invoke("--jobs", jobs, "--suite", "before", "--suite", "private_sync_policy")
                self.assertEqual((result["total"], result["passed"]), (2, 2))
                self.assertEqual([r["suite"] for r in result["results"]], ["before", "private_sync_policy"])
                item = result["results"][1]
                if jobs > 1:
                    self.assertEqual((item["parts"], item["cases"]), (jobs, 7))
                else:
                    self.assertNotIn("parts", item)
                self.assertNotIn("digest", str(item))

    def test_parallel_part_error_beats_skips_and_all_problem_logs_remain(self):
        self._part_fixture("if n in (1, 4): self.skipTest('missing fixture')")
        row = self.invoke("--jobs", 3, code=3)["results"][0]
        self.assertEqual((row["parts"], row["exit_code"], row["reason"]), (3, 3, "partial"))
        self._part_fixture("if n == 1: self.skipTest('missing fixture')\n"
                           "        if n == 2: self.fail('private-value')")
        result = self.invoke("--jobs", 3, "--log-dir", self.logs, code=1)
        row = result["results"][0]
        self.assertEqual((result["total"], result["failed"], row["reason"]), (1, 1, "suite_failed"))
        self.assertEqual(len(row["logs"]), 2)
        self.assertIn("private-value", (self.logs / row["log"]).read_text(encoding="utf8"))
        self.assertEqual(set(row["logs"]), {p.name for p in self.logs.iterdir()})

    def test_partitioned_suite_cannot_pass_with_missing_or_different_members(self):
        self._part_fixture("pass")
        script = self.root / "scripts/_test_private_sync_policy.py"
        original = script.read_text(encoding="utf8")
        for replacement in ("range(7 if sys.argv[2] == '1' else 8)", "range(0)"):
            with self.subTest(members=replacement):
                script.write_text(original.replace("range(7)", replacement), encoding="utf8")
                report = self.invoke("--jobs", 2, code=1)
                self.assertEqual((report["total"], report["failed"]), (1, 1))
        self.add_suite("private_sync_policy", "from run_checks import run_unittest_part\nprint('ok')")
        report = self.invoke("--jobs", 2, code=1)
        self.assertEqual(report["results"][0]["reason"], "part_incomplete")

    def test_single_file_cli_uses_utf8_for_json_and_honors_explicit_text_encoding(self):
        self.add_suite("example", "print('ok')")
        for codec in ("ascii:strict", "gbk:strict", "utf-16", ""):
            env = dict(os.environ, PYTHONIOENCODING=codec, PYTHONUTF8="0")

            def run(*args):
                return subprocess.run([sys.executable, "-B", "scripts/run_checks.py", *args],
                                      cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                                      capture_output=True, timeout=30)

            machine = run("--list", "--json")
            self.assertEqual(machine.returncode, 0)
            self.assertEqual(json.loads(machine.stdout.decode("utf-8")), {"suites": ["example"]})
            textual = run("--jobs", "4")
            self.assertEqual(textual.returncode, 1)
            text = textual.stderr.decode(codec.partition(":")[0] or "utf-8")
            self.assertIn("invalid_arguments", text)
            if not codec.startswith("ascii"):
                self.assertIn("查看用法", text)

    def test_real_children_get_separate_homes_no_user_state_and_no_network(self):
        source = r"""
from pathlib import Path
import os, subprocess, sys
root = Path.cwd()
profile = Path.home()
assert root.parent == profile.parent
assert profile == Path(os.environ['USERPROFILE'])
assert profile == Path(os.environ['HOME'])
assert Path(os.environ['AUTO_SKILLS_DB_ISOLATE']).parent == Path(os.environ['TEMP'])
assert os.environ['GIT_ALLOW_PROTOCOL'] == 'file'
assert os.environ['AUTO_SKILLS_SYNC_DISABLE'] == '1'
assert 'GIT_DIR' not in os.environ and 'AUTO_SKILLS_PRIVATE_TEST' not in os.environ
assert 'OFFLINE_TEST_MARKER' not in os.environ and 'would-leak' != os.environ.get('HTTP_PROXY')
assert not (root / '.git').exists()
assert not (root / '.env').exists()
assert not (root / 'config/db.password').exists()
assert not (root / '.evolution/secrets/token.txt').exists()
assert (root / 'config/config.yaml').read_text(encoding='utf-8') == 'public_example: true\n'
assert 'enabled: false' in (root / '.evolution/config.yaml').read_text(encoding='utf-8')
(root / 'probe').touch(exist_ok=False)
(profile / 'probe').touch(exist_ok=False)
# 触发 Python 的审计事件来确认拦截生效，全程不连接实际地址。
for event in ('socket.connect', 'socket.sendto', 'socket.getaddrinfo', 'http.client.connect'):
    try:
        sys.audit(event)
    except PermissionError:
        continue
    raise AssertionError('missing offline guard')
subprocess.run([sys.executable, '-c', 'import sitecustomize; assert sitecustomize.offline_checks_ready'],
               check=True, timeout=10)
print('private-value')
"""
        for name in ("alpha", "beta", "gamma"):
            self.add_suite(name, source)
        wanted = {"alpha", "beta", "gamma"}
        report = self.invoke("--jobs", 3, "--log-dir", self.logs)
        self.assertEqual(report["passed"], 3)
        self.assertEqual({r["suite"] for r in report["results"]}, wanted)
        self.assertFalse((self.root / "probe").exists())
        self.assertFalse(self.logs.exists())
        self.assertEqual((self.root / "config/config.yaml").read_text(encoding="utf-8"),
                         "active-private-marker\n")

    def test_explicit_suite_can_import_helpers_from_other_tests(self):
        self.add_suite("runtime_helpers", "def shared_fixture():\n    return 'fixture'\n")
        self.add_suite("member_contract",
                       "from _test_runtime_helpers import shared_fixture\n"
                       "assert shared_fixture() == 'fixture'\nprint('ok')")
        report = self.invoke("--suite", "member_contract")
        self.assertEqual((report["total"], report["passed"]), (1, 1))

    def test_failed_beats_skipped_and_logs_are_explicit(self):
        self.add_suite("success", "print('ok')")
        self.add_suite("skipped", "raise SystemExit(3)")
        self.add_suite("partial", "print('OK (skipped=1)')")
        self.add_suite("failure", "print('private-value')\nraise SystemExit(7)")
        mixed = self.invoke("--suite", "skipped", "--suite", "partial", "--suite", "success",
                            "--suite", "success", code=3)
        self.assertEqual((mixed["total"], mixed["passed"], mixed["skipped"]), (3, 1, 2))
        self.assertFalse(self.logs.exists())
        failed = self.invoke("--jobs", 2, "--log-dir", self.logs, code=1)
        self.assertEqual((failed["failed"], failed["skipped"], failed["passed"]), (1, 2, 1))
        entry = next(r for r in failed["results"] if r["suite"] == "failure")
        self.assertEqual(entry["child_code"], 7)
        self.assertEqual(len(list(self.logs.iterdir())), 3)
        self.assertIn(b"private-value", (self.logs / entry["log"]).read_bytes())

    def test_environment_hints_do_not_hide_failures_or_echo_child_output(self):
        self.add_suite("denied", "print('sh.exe NtCreateDirectoryObject(private-value) 0xC0000022')\n"
                                 "print('[SKIP] symlink WinError 1314')\nraise SystemExit(7)")
        self.add_suite("insufficient", "print('[SKIP] cannot create a symlink: private-value')")
        self.add_suite("unrelated", "print('private-value 0xC0000022')\nraise SystemExit(2)")
        self.add_suite("pass", "print('WinError 1314 handled completely')")
        report = self.invoke("--jobs", "3", code=1)
        rows = {item["suite"]: item for item in report["results"]}
        self.assertEqual((report["failed"], report["skipped"], report["passed"]), (2, 1, 1))
        self.assertEqual(rows["denied"]["child_code"], 7)
        self.assertEqual(rows["denied"]["reason"], "suite_failed")
        self.assertEqual(rows["denied"]["hints"], ["git_runtime_denied", "symlink_unavailable"])
        self.assertEqual(rows["insufficient"]["hints"], ["symlink_unavailable"])
        self.assertNotIn("hints", rows["unrelated"])
        self.assertNotIn("hints", rows["pass"])
        self.assertFalse(self.logs.exists())
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "scripts/run_checks.py"],
                              cwd=self.root, capture_output=True, timeout=60, encoding="utf-8")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("private-value", proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.count("[git_runtime_denied]"), 1)
        self.assertEqual(proc.stdout.count("[symlink_unavailable]"), 1)

    def test_fixture_and_unittest_diagnostics_keep_private_paths_out(self):
        denied = "sh.exe NtCreateDirectoryObject(never-echo) failed with 0xC0000022"
        result = subprocess.CompletedProcess([], 128, stderr=denied)
        marker = git_fixture_diagnostic(result)
        self.assertNotIn("never-echo", marker)
        self.assertEqual(checks._hints(marker.encode()), ["git_runtime_denied"])
        result.stderr = "never-echo"
        self.assertEqual(git_fixture_diagnostic(result), "Git fixture exit=128")
        result.returncode = 0
        self.assertEqual(git_fixture_diagnostic(result), "")
        for phrase in ("当前文件系统不支持文件符号链接", "当前环境不允许创建符号链接"):
            line = "test_abc (Fixture) ... skipped '" + phrase + "'"
            self.assertEqual(checks._hints(line.encode()), ["symlink_unavailable"])
            self.assertFalse(checks._hints(("test_abc (Fixture) ... ok " + phrase).encode()))
        self.assertFalse(checks._hints("test_symlink (Fixture) ... skipped 'unrelated'".encode()))
        self.assertFalse(checks._hints("test_abc (Fixture) ... skipped '不支持硬链接'".encode()))

    def test_snapshot_guidance_requires_the_matching_diagnostic(self):
        self.assertEqual(checks._hints("PermissionError  切回源码目录".encode()), ["snapshot_busy"])
        for line in ("PermissionError", "切回源码目录", "[OK] PermissionError 切回源码目录",
                     "PermissionError\n无关提示，请切回源码目录"):
            self.assertEqual(checks._hints(line.encode()), [])

    def test_no_suite_is_never_reported_as_success(self):
        report = self.invoke(code=3)
        self.assertEqual(report["total"], 0)
        self.assertEqual(report["passed"], 0)

    def test_isolation_entry_runs_without_args_only_in_full_or_selected_checks(self):
        self.add_suite("isolation", """
import os, sys
from pathlib import Path
if __name__ == "__main__":
    assert sys.argv[1:] == []
    assert sys.argv[0].endswith("_test_isolation.py")
    assert Path(os.environ["AUTO_SKILLS_DB_ISOLATE"]).parent == Path(os.environ["TEMP"])
    print("selftest executed")
    raise SystemExit(7)
""")
        self.add_suite("skill_usage", "print('ok')")
        self.assertEqual(self.invoke("--list")["suites"], ["isolation_selftest", "skill_usage"])
        self.assertEqual(self.invoke("--quick", "--list")["suites"], ["skill_usage"])
        self.assertEqual(self.invoke("--quick")["passed"], 1)
        full = self.invoke("--jobs", 2, code=1)
        self.assertEqual((full["total"], full["passed"], full["failed"]), (2, 1, 1))
        result = self.invoke("--suite", "isolation_selftest", code=1)["results"][0]
        self.assertEqual(result["child_code"], 7)
        self.add_suite("isolation_selftest", "print('unexpected')")
        self.assertEqual(self.invoke("--list", code=1)["reason"], "duplicate_suite")

    def test_normal_failure_has_priority_over_skipped_assertions(self):
        for child in (0, 1, 3):
            self.add_suite("mixed", f"print('[SKIP] optional')\nprint('[FAIL] other')\nraise SystemExit({child})")
            result = self.invoke("--suite", "mixed", code=1)["results"][0]
            self.assertEqual((result["reason"], result["child_code"]), ("suite_failed", child))

    def test_discovery_selftest_is_separate_from_quick_checks(self):
        self.add_suite("discovery_fallback", """
import sys
def run_selftest():
    assert sys.argv[1:] == ["--selftest"]
    print("offline selftest")
    return 7
if "--selftest" in sys.argv:
    raise SystemExit(run_selftest())
assert len(sys.argv) == 1
print("ok")
""")
        self.add_suite("skill_usage", "print('ok')")
        names = self.invoke("--list")["suites"]
        self.assertEqual(names, ["discovery_fallback", "discovery_fallback_selftest", "skill_usage"])
        self.assertEqual(self.invoke("--quick")["total"], 1)
        summary = self.invoke("--jobs", 2, code=1)
        self.assertEqual((summary["total"], summary["failed"]), (3, 1))
        self.assertEqual(self.invoke("--suite", "discovery_fallback")["passed"], 1)
        result = self.invoke("--suite", "discovery_fallback_selftest", code=1)["results"][0]
        self.assertEqual(result["child_code"], 7)

    @unittest.skipUnless(shutil.which("git"), "缺少 Git")
    def test_deploy_guards_start_with_no_installed_client_or_private_repository(self):
        self.add_suite("deploy_guards", """
from pathlib import Path
assert not (Path.cwd() / ".evolution/.git").exists()
assert not (Path.home() / ".codex").exists()
assert not (Path.home() / ".zcode").exists()
print("ok")
""")
        self.assertEqual(self.invoke("--suite", "deploy_guards")["passed"], 1)

    def test_only_verified_offline_failover_is_executed(self):
        self.add_suite("failover", "# --offline\nraise AssertionError('old live only test')")
        skipped = self.invoke(code=3)["results"][0]
        self.assertIsNone(skipped["child_code"])
        self.assertEqual(skipped["reason"], "offline_mode_unavailable")
        self.add_suite("failover", """
import argparse, sys
def run_offline():
    assert sys.argv[1:] == ["--offline"]
    print("ok")
p = argparse.ArgumentParser()
p.add_argument("--offline", action="store_true")
if p.parse_args().offline:
    run_offline()
else:
    raise AssertionError("missing offline flag")
""")
        self.assertEqual(self.invoke()["passed"], 1)

    def test_hard_links_and_reparse_points_are_rejected(self):
        target = self.add_suite("probe", "print('ok')")
        link = self.root / "tools/shared.py"
        try:
            os.link(target, link)
        except OSError:
            self.skipTest("当前文件系统不支持硬链接")
        self.assertEqual(self.invoke(code=1)["reason"], "unsafe_file")
        link.unlink()
        fake = type("WindowsJunction", (), {"st_mode": 0o040755, "st_file_attributes": 0x410})()
        with patch.object(Path, "lstat", return_value=fake), self.assertRaises(checks.CheckError):
            checks._plain(target, directory=True)

    def test_install_alias_accepts_only_the_selected_root(self):
        self.add_suite("entry", "print('ok')")
        alias = self.work / "安装 入口"
        if not make_directory_link(alias, self.root):
            self.skipTest("当前环境不能创建目录链接")
        self.addCleanup(remove_directory_link, alias)
        env = dict(os.environ, TEMP=str(self.tmp), TMP=str(self.tmp), TMPDIR=str(self.tmp))
        argv = [sys.executable, "-B", "-X", "utf8", str(alias / "scripts/run_checks.py"), "--json"]
        for options in (["--list"], ["--suite", "entry"]):
            child = subprocess.run([*argv, *options], cwd=self.work, env=env, capture_output=True, timeout=60)
            self.assertEqual(child.returncode, 0, child.stdout[:200])
            result = json.loads(child.stdout)
            if "--list" in options:
                self.assertEqual(result["suites"], ["entry"])
            else:
                self.assertEqual(result["passed"], 1)
        # 别名仅适用于启动脚本的安装根，不能借机放行任意外部目录。
        with self.assertRaisesRegex(checks.CheckError, "unsafe_link"):
            checks.snapshot(alias)
        external = self.work / "外部"
        external.mkdir()
        nested = self.root / "tools" / "nested"
        self.assertTrue(make_directory_link(nested, external))
        self.addCleanup(remove_directory_link, nested)
        child = subprocess.run([*argv, "--suite", "entry"], cwd=self.work, env=env,
                               capture_output=True, timeout=60)
        self.assertEqual(child.returncode, 1)
        self.assertEqual(json.loads(child.stdout)["reason"], "unsafe_link")
        self.assertFalse(list(external.iterdir()))

    def test_source_links_do_not_reach_config_examples_or_script_helpers(self):
        self.add_suite("entry", "print('ok')")
        for directory in ("config", "scripts"):
            with self.subTest(directory=directory):
                original = self.root / directory
                elsewhere = self.work / (directory + "-external")
                original.rename(elsewhere)
                try:
                    if not make_directory_link(original, elsewhere):
                        self.skipTest("当前环境不能创建目录链接")
                    self.assertEqual(self.invoke(code=1)["reason"], "unsafe_link")
                finally:
                    if os.path.lexists(original):
                        remove_directory_link(original)
                    elsewhere.rename(original)

    def test_symlinked_source_and_log_directories_are_never_followed(self):
        self.add_suite("failure", "raise SystemExit(1)")
        external = self.work / "external"
        external.mkdir()
        link = self.root / "tools/link"
        try:
            link.symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest("当前环境不允许创建符号链接")
        self.assertEqual(self.invoke(code=1)["reason"], "unsafe_link")
        link.unlink()
        self.logs.symlink_to(external, target_is_directory=True)
        failed = self.invoke("--log-dir", self.logs, code=1)
        self.assertEqual(failed["results"][0]["reason"], "log_unavailable")
        self.assertEqual(list(external.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
