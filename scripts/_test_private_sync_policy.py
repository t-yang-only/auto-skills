#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私库回归。只用临时目录与本地 Git 裸库，禁止网络协议和真实通知。"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import private_sync_policy as policy
import private_repo as private
import sync_evolution as sync
import init_evolution_vault as vault
import obsidian_bridge as bridge
import project_registry as registry
import op_journal
from _test_isolation import make_directory_link, remove_directory_link


HAS_YAML = importlib.util.find_spec("yaml") is not None
requires_yaml = unittest.skipUnless(HAS_YAML, "缺少 PyYAML，无法验证 YAML 配置开关")


class PrivateSyncTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(prefix="private-sync-")
        self.addCleanup(box.cleanup)
        home = Path(box.name)
        self.root = home / "repo"
        self.remote = home / "remote.git"
        self.root.mkdir()
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "COMSPEC", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)",
            "PATHEXT", "TEMP", "TMP", "PYTHONPATH", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE"}}
        env.update({
            "GIT_CONFIG_GLOBAL": str(home / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            "HOME": str(home), "USERPROFILE": str(home), "AUTO_SKILLS_SYNC_DISABLE": "1",
            "AUTO_SKILLS_DB_ISOLATE": str(home / "db.sqlite"),
            "AUTO_SKILLS_MEMORY_DIR": str(self.root / "memory"),
            "AUTO_SKILLS_DSH_MEMORIES": str(home / "empty-dsh"),
            "AUTO_SKILLS_JOURNAL_DIR": str(self.root / "journal"),
            "AUTO_SKILLS_REGISTRY_DIR": str(self.root / "registry"),
            "AUTO_SKILLS_STATS_DIR": str(self.root / "stats"),
        })
        for p in (mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(sync, "EVOLUTION_DIR", self.root),
                  mock.patch.object(vault, "EVOLUTION_DIR", self.root),
                  mock.patch.object(vault, "GITIGNORE_FILE", home / ".gitignore"),
                  mock.patch.object(bridge, "EVOLUTION_DIR", self.root),
                  mock.patch.object(bridge, "CFG_PATH", self.root / "obsidian_sync/config.json"),
                  mock.patch.object(bridge, "DEFAULT_CANDIDATE_PATHS", [])):
            p.start()
            self.addCleanup(p.stop)
        self.scope = policy.Scope()
        self.id = "1234567890abcdef" * 2
        self.approved = "knowledge/approved/" + self.id + ".json"

    def git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=str(cwd or self.root),
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, (args[:2], result.stderr[:200]))
        return result.stdout.decode("utf-8").strip()

    def put(self, rel, value="text\n"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else value.encode("utf-8"))
        return path

    def initialize(self, seed=True):
        self.git("init", "--bare", "-b", "main", str(self.remote))
        self.git("init", "-b", "main")
        self.git("remote", "add", "origin", str(self.remote))
        if seed:
            self.put("README.md", "fixture\n")
            self.manual("seed")
            self.git("push", "-u", "origin", "main")

    def manual(self, msg):
        self.git("add", "-A")
        self.git("commit", "-m", msg)

    def advance_remote(self, content):
        other = self.root.parent / "publisher"
        if not other.exists():
            self.git("clone", "--quiet", str(self.remote), str(other))
        for rel, text in content.items():
            path = other / rel
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        self.git("add", "-A", cwd=other)
        self.git("commit", "-m", "remote update", cwd=other)
        self.git("push", "origin", "main", cwd=other)
        return self.git("rev-parse", "HEAD", cwd=other)

    def preview(self, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["sync_evolution.py", *args, "--json"]), \
                contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as status:
            sync.main()
        return status.exception.code, json.loads(out.getvalue())

    def test_read_only_without_directory(self):
        missing = self.root / "absent"
        with mock.patch.object(sync, "EVOLUTION_DIR", missing):
            for opt in ("--status", "--plan"):
                rc, status = self.preview(opt)
                self.assertEqual(rc, 0)
                self.assertFalse(status["repository"])
                self.assertFalse(missing.exists())

    def test_explain_never_reads_permanently_local_files(self):
        self.git("init", "-b", "main")
        hidden = "secrets/filename-private-only.txt"
        self.put(hidden, "unpublished-private-data\n")
        self.git("add", hidden)
        self.put("config.yaml", "invalid: [\n")
        baseline = (self.root / ".git/index").read_bytes()
        forbidden = AssertionError("static exclusion must not read content or start upstream calls")
        with mock.patch.object(policy, "_disk_bytes", side_effect=forbidden), \
                mock.patch.object(policy, "_status_paths", side_effect=forbidden), \
                mock.patch.object(policy, "_remote_oid", side_effect=forbidden), \
                mock.patch.object(policy, "load_scope", side_effect=forbidden), \
                mock.patch.object(sync, "_memory_sync_status", side_effect=forbidden), \
                mock.patch.object(sync, "journal_record", side_effect=forbidden):
            for rel, reason in ((hidden, "local-private"), ("config.yaml", "local-config"),
                                ("journal/local/ops-x.jsonl", "local-journal"),
                                ("knowledge/decisions/no.json", "local-knowledge"),
                                ("handoffs/artifacts/README.md", "handoff-artifact"),
                                ("memory/projects/index.json", "local-memory-index"),
                                ("memory/config.yaml", "local-config")):
                rc, report = self.preview("--explain", rel)
                self.assertEqual((rc, report["ok"], report["reason"]), (0, True, reason))
                self.assertEqual(report["tracked"], rel == hidden)
                self.assertFalse(any(report[k] for k in ("remote_checked", "content_checked",
                                                          "path_allowed", "selected")))
                self.assertNotIn("filename-private-only", json.dumps(report))
                self.assertNotIn("unpublished-private-data", json.dumps(report))
                self.assertTrue(report["hint"])
        self.assertEqual((self.root / ".git/index").read_bytes(), baseline)

        # 暂存删除会从索引消失。文件仍可能留在工作区，尤其是 git rm --cached。
        deleted = "secrets/仅本机 [1].txt"
        sibling = "secrets/仅本机 1.txt"
        child = "secrets/sub/保留.txt"
        for path in (deleted, sibling, child):
            self.put(path, "unpublished-private-data\n")
        self.manual("local exclusions")
        self.git("--literal-pathspecs", "rm", "--cached", "--", "config.yaml", deleted, child)
        index = self.root / ".git/index"
        before = index.read_bytes(), index.stat().st_mtime_ns
        git = policy._git

        def metadata_only(root, command, *args, **kwargs):
            self.assertIn(command, ("rev-parse", "ls-files", "diff"))
            if command == "diff":
                self.assertTrue({"--cached", "-z", "--no-renames", "--no-ext-diff", "--no-textconv"}
                                .issubset(args))
                self.assertEqual(args[-2:], ("--", target))
            return git(root, command, *args, **kwargs)

        with mock.patch.object(policy, "_git", metadata_only), \
                mock.patch.object(policy, "_source_file", side_effect=forbidden), \
                mock.patch.object(policy, "_disk_bytes", side_effect=forbidden), \
                mock.patch.object(policy, "_status_paths", side_effect=forbidden), \
                mock.patch.object(policy, "load_scope", side_effect=forbidden), \
                mock.patch.object(sync, "_memory_sync_status", side_effect=forbidden), \
                mock.patch.object(sync, "journal_record", side_effect=forbidden):
            for target, reason, tracked, staged in (("config.yaml", "local-config", True, True),
                                                    (deleted, "local-private", True, True),
                                                    (sibling, "local-private", True, False),
                                                    ("secrets/sub", "local-private", False, False)):
                rc, report = self.preview("--explain", target)
                self.assertEqual((rc, report["reason"], report["tracked"], bool(report["staged"])),
                                 (0, reason, tracked, staged))
                self.assertFalse(any(report[k] for k in ("remote_checked", "content_checked",
                                                          "path_allowed", "selected")))
                self.assertNotIn(target, json.dumps(report, ensure_ascii=False))
                self.assertNotIn("unpublished-private-data", json.dumps(report))
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)
        self.assertEqual((self.root / deleted).read_bytes(), b"unpublished-private-data\n")

    def test_explain_matches_working_tree_and_literal_path(self):
        self.git("init", "-b", "main")
        self.put("README.md", "normal only\n")
        self.put("PROJECT.md", "later deleted\n")
        self.put(".gitignore", "custom_skills/demo/README.md\n")
        self.manual("synthetic history")
        self.put("custom_skills/demo/README.md", "ignored\n")
        rel = "custom_skills/demo/references/正文 [1].md"
        self.put(rel, "selected body\n")
        self.put("custom_skills/demo/references/正文 1.md", "USER: private\nASSISTANT: private\n")
        self.put("TIMELINE.md", "staged version\n")
        self.git("add", "TIMELINE.md")
        self.put("TIMELINE.md", "working version\n")
        (self.root / "PROJECT.md").unlink()
        baseline = (self.root / ".git/index").read_bytes()
        plan = policy.inspect(self.root, self.scope)
        with mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("no network")):
            for target, expected, checked in (
                    ("README.md", "clean", True), ("PROJECT.md", "deletion", False),
                    ("TIMELINE.md", "user-staged", False), (rel, "selected", True),
                    ("custom_skills/demo/references/正文 1.md", "raw-prompt", True),
                    ("custom_skills/demo/README.md", "ignored", False),
                    ("custom_skills/missing/SKILL.md", "missing", False),
                    ("memory/USER.md", "memory-off", False),
                    ("handoffs/weekly.md", "handoffs-off", False)):
                rc, report = self.preview("--explain=" + target.replace("/", "\\"))
                self.assertEqual((rc, report["reason"], report["content_checked"]),
                                 (0, expected, checked), target)
                self.assertEqual(report["selected"], target in plan.selected)
                self.assertNotIn("selected body", json.dumps(report))
                self.assertNotIn("working version", json.dumps(report))
        self.assertEqual((self.root / ".git/index").read_bytes(), baseline)

    def test_explain_memory_configuration_does_not_emit_paths_or_mutate(self):
        self.git("init", "-b", "main")
        self.put("memory/MEMORY.md", "local-only-fixture\n")
        cfg = self.put("memory/config.yaml", "sync:\n  enabled: true\n")
        second = self.root / "other-copy"
        os.link(cfg, second)

        def inspect_issue(code):
            snapshot = cfg.read_bytes(), cfg.stat().st_mtime_ns
            with contextlib.redirect_stderr(io.StringIO()) as err:
                rc, report = self.preview("--explain", "memory/MEMORY.md")
                rc2, plan = self.preview("--plan")
            self.assertEqual((rc, rc2), (0, 0))
            self.assertEqual(report["reason"], "memory-off")
            self.assertFalse(report["content_checked"])
            self.assertEqual(report["memory_issue"], code)
            self.assertEqual(report["hint"], sync._POLICY_HINTS[code])
            self.assertEqual(plan["memory_issue"], code)
            self.assertEqual(err.getvalue(), "")
            for value in (str(self.root), "local-only-fixture", "original-value"):
                self.assertNotIn(value, str(report))
                self.assertNotIn(value, str(plan))
            self.assertEqual((cfg.read_bytes(), cfg.stat().st_mtime_ns), snapshot)

        inspect_issue("memory-config-location")
        second.unlink()
        cfg.write_bytes(b"sync:\n  enabled: true\n  enabled: false\n# original-value\n")
        inspect_issue("memory-config-invalid")
        cfg.write_bytes(b"sync:\n  enabled: maybe\n")
        inspect_issue("memory-config-invalid")
        cfg.write_bytes(b"\xfforiginal-value")
        inspect_issue("memory-config-unreadable")
        with mock.patch.dict(os.environ, {"AUTO_SKILLS_MEMORY_DIR": str(self.root / "elsewhere")}):
            inspect_issue("memory-directory")
        cfg.write_bytes(b"sync:\n  enabled: false\n")
        self.assertNotIn("memory_issue", self.preview("--explain", "memory/MEMORY.md")[1])
        cfg.write_bytes(b"sync:\n  enabled: true\n")
        self.assertEqual(self.preview("--explain", "memory/MEMORY.md")[1]["reason"], "selected")

    def test_explain_specific_hints_and_metadata_failures(self):
        self.git("init", "-b", "main")
        config = self.put("config.yaml", "private_sync:\n  sync_stats: false\n")
        os.link(config, self.root / "config-original")
        with mock.patch.object(policy, "_disk_bytes", side_effect=AssertionError("no content")):
            for action in (("--explain", "README.md"), ("--status",)):
                rc, report = self.preview(*action)
                self.assertEqual((rc, report["error"]), (1, "config-link"))
                self.assertIn("独立普通文件", report["hint"])
        config.unlink()
        for path, hint in (("custom_skills/private-label/templates/manual.md", "SKILL.md"),
                           ("memory/daily/2026-02-09.MD", "大小写"),
                           ("registry/README.md", "主机记录"), ("profile/personal.txt", "user_habits.yaml")):
            rc, report = self.preview("--explain", path)
            self.assertEqual((rc, report["reason"]), (0, "not-allowed"))
            self.assertIn(hint, report["hint"])
            self.assertFalse(report["content_checked"])
            self.assertNotIn("private-label", str(report))
        for code in ("git-link", "wrong-repository", "git-unavailable", "invalid-git-path",
                     "config-unreadable", "repository-unreadable", "git-ls-files-failed"):
            with mock.patch.object(policy, "_check_root", side_effect=policy.PolicyError(code)):
                rc, report = self.preview("--explain", "README.md")
            self.assertEqual((rc, report["error"]), (1, code))
            self.assertEqual(report["hint"], sync._POLICY_HINTS[code])
            self.assertFalse(report["remote_checked"])
        for code in ("validator-error", "validation-error", "decision-unreadable", "file-changed"):
            self.assertIn("请", sync._POLICY_HINTS[code])

    def test_explain_invalid_and_uninitialized_stay_read_only(self):
        missing = self.root / "missing"
        with mock.patch.object(sync, "EVOLUTION_DIR", missing), \
                mock.patch.object(policy, "_git", side_effect=AssertionError("no Git")):
            for rel in ("", "../README.md", "/tmp/path", "a//b", "a/../b", "X:\\root", "a\0b"):
                rc, report = self.preview("--explain", rel)
                self.assertEqual((rc, report["error"]), (1, "invalid-path"), rel)
            rc, report = self.preview("--explain", "./README.md")
            self.assertEqual((rc, report["reason"]), (0, "no-repository"))
            self.assertFalse(missing.exists())
            for option in ("--pull", "--auto", "--status", "--no-notify", "--message=x"):
                with mock.patch.object(sys, "argv", ["sync_evolution.py", "--explain", "README.md", option]), \
                        contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                    sync.main()
                self.assertEqual(exc.exception.code, 2)

    def test_clean_preview_does_not_read_working_files_or_history(self):
        self.git("init", "-b", "main")
        for i in range(100):
            self.put(f"custom_skills/example/references/guide-{i}.md", "normal content\n")
        self.put("secrets/fixture.txt", "private data\n")
        self.put("config.yaml", "ignored: true\n")
        self.manual("older local records")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        with mock.patch.object(policy, "_disk_bytes", side_effect=AssertionError("clean file")), \
                mock.patch.object(policy, "_payloads", side_effect=AssertionError("published history")):
            report = policy.preview(self.root, self.scope)
        self.assertEqual(report["selected"], 0)
        self.assertEqual(report["tracked_reasons"], {"local-private": 1, "local-config": 1})
        self.assertEqual(report["tracked_categories"], {"custom_skills": 100})
        self.assertEqual(report["tracked_in_scope"], 100)

    def test_tracked_groups_distinguish_existing_paths_from_new_candidates(self):
        self.git("init", "-b", "main")
        for rel in ("README.md", "PROJECT.md", "memory/USER.md", "memory/projects/example/KEY.md",
                    "custom_skills/fixture/SKILL.md", "handoffs/sample.md", "secrets/private-only.txt",
                    "registry/index/summary.md", "unlisted-private/private-name.md"):
            self.put(rel, "private-fixture-never-echoed\n")
        self.manual("existing files")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("rm", "--cached", "--", "PROJECT.md", "secrets/private-only.txt")
        self.put("TIMELINE.md", "reviewed example\n")
        self.put("memory/USER.md", "USER: a private question\nASSISTANT: its answer\n")
        index = self.root / ".git/index"
        before = index.read_bytes(), index.stat().st_mtime_ns
        expected = {"docs": 2, "registry": 1, "custom_skills": 1}
        for enabled in (True, False):
            scope = policy.Scope(memory=enabled, sync_handoffs=enabled)
            with self.subTest(enabled=enabled):
                report = policy.preview(self.root, scope)
                groups = dict(expected, memory=2, handoffs=1) if enabled else expected
                self.assertEqual(report["tracked_categories"], groups)
                self.assertEqual(report["tracked_in_scope"], sum(groups.values()))
                self.assertEqual(report["tracked_excluded"] + report["tracked_in_scope"], 9)
                self.assertEqual(report["tracked_reasons"]["local-private"], 1)
                self.assertEqual(report["categories"], {"docs": 1})
                self.assertEqual(report["selected"], 1)
                self.assertEqual(report["reasons"]["raw-prompt" if enabled else "memory-off"], 1)
                for name in ("private-only", "private-name", "unlisted-private", "private-fixture", "example"):
                    self.assertNotIn(name, json.dumps(report))
        with mock.patch.object(sync, "_memory_sync_status", return_value=(False, "")):
            rc, preview = self.preview("--plan")
            self.assertEqual((rc, preview["tracked_categories"]), (0, expected))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(sync.print_status(), 0)
            self.assertIn("符合范围的已跟踪路径 4 项", out.getvalue())
            self.assertIn("本轮选中分组", out.getvalue())
            self.assertNotIn("private-fixture", out.getvalue())
            self.assertNotIn("unlisted-private", out.getvalue())
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)

    def test_staged_withdrawal_keeps_the_marker_and_its_original_path_in_scope_report(self):
        self.git("init", "-b", "main")
        self.put(self.approved, "old fixture body not needed for metadata\n")
        self.manual("existing entry")
        self.git("rm", "--cached", "--", self.approved)
        self.put("knowledge/decisions/" + self.id + ".json", "do not read\n")
        before = (self.root / ".git/index").read_bytes()
        with mock.patch.object(policy, "_disk_bytes", side_effect=AssertionError("staged body")):
            report = policy.inspect(self.root, policy.Scope(sync_approved=True)).report()
        self.assertEqual(report["tracked_reasons"], {"withdrawn": 1})
        self.assertEqual(report["tracked_categories"], {})
        self.assertEqual((report["selected"], report["prestaged"]), (0, 1))
        self.assertNotIn(self.id, json.dumps(report))
        self.assertEqual((self.root / ".git/index").read_bytes(), before)

    def legacy_project(self):
        """合成一份含两台机器定位的旧快照、索引和本机事件。"""
        self.device_a = str(self.root.parent / "DEVICE_A_LOC" / "sample")
        self.device_b = str(self.root.parent / "DEVICE_B_LOC" / "sample")
        self.project_info = {"path": self.device_a, "top": self.device_a, "name": "Sample",
                             "remote": "https://example.invalid/team/demo.git",
                             "remote_normalized": "example.invalid/team/demo"}
        pid, shard = registry.pid_of(registry.identity_of(self.project_info))
        folder = "registry/projects/%s/%s/" % (shard, pid)
        record = {"v": 1, "pid": pid, "identity": "git:example.invalid/team/demo",
                  "names": ["Sample"], "aliases": ["小项目"], "hosts": ["deskA", "deskB"],
                  "paths": [self.device_b, self.device_a], "tops": [self.device_b, self.device_a],
                  "future": {"private": "ORIGINAL_FIELD_ONLY"}}
        event = {"at": "2026-01-02T03:04:05+08:00", "pid": pid, "stage": "note",
                 "name": "Sample", "path": self.device_a, "top": self.device_a,
                 "machine": {"host": "deskA", "user": "LOCAL_OWNER"}}
        fixture = {
            folder + "project.json": json.dumps(record),
            folder + "events-deskA.jsonl": json.dumps(event) + "\n",
            folder + "profile.md": "# Sample\n| 项目目录 | " + self.device_a + " |\n",
            "registry/hosts/deskA.json": json.dumps({"host": "deskA", "registry_root": self.device_a}),
            "registry/index/summary.md": "| 项目 | 目录 | 作用 |\n| Sample | " + self.device_a + " | ok |\n",
            "registry/index/projects-deskA.jsonl": json.dumps({"pid": pid, "path": self.device_a}) + "\n",
            "registry/index/aliases-deskA.jsonl": json.dumps({"pid": pid, "alias": self.device_a}) + "\n",
        }
        self.originals = {self.put(k, v): v.encode("utf-8") for k, v in fixture.items()}
        self.pid = pid
        self.folder = self.root / folder
        self.snapshot = self.folder / "portable.json"
        self.binding = self.root / "registry/.local/projects" / (pid + ".json")
        for patch in (mock.patch.object(registry, "host_key", return_value="deskA"),
                      mock.patch.object(op_journal, "_hostname", return_value="deskA"),
                      mock.patch.object(registry, "is_enabled", return_value=True),
                      mock.patch.object(registry, "host_ip", side_effect=AssertionError("no lookup"))):
            patch.start()
            self.addCleanup(patch.stop)

    def assert_originals(self):
        for path, original in self.originals.items():
            self.assertEqual(path.read_bytes(), original, path.name)

    def test_legacy_migration_is_explicit_and_idempotent(self):
        self.git("init", "-b", "main")
        self.legacy_project()
        report_out = io.StringIO()
        with contextlib.redirect_stdout(report_out):
            self.assertEqual(registry.main(["migrate-paths", "--json"]), 0)
        preview = json.loads(report_out.getvalue())
        self.assertEqual((preview["ready"], preview["written"], preview["blocked"]), (1, 0, 0))
        self.assertEqual(preview["projects"][0]["pid"], self.pid)
        self.assertNotIn("DEVICE_", report_out.getvalue())
        self.assertNotIn("ORIGINAL_FIELD_ONLY", report_out.getvalue())
        self.assertFalse(self.snapshot.exists() or self.binding.parent.parent.exists())
        self.assertEqual(registry.migrate_paths(apply=True)["error"], "pid-required")
        self.assertEqual(registry.migrate_paths("../project")["error"], "pid-required")
        for path in self.originals:
            rc, why = self.preview("--explain", path.relative_to(self.root).as_posix())
            self.assertEqual((rc, why["reason"]), (0, "legacy-registry-path"), path.name)
            self.assertIn("migrate-paths", why["hint"])
            self.assertNotIn("DEVICE_", json.dumps(why))
        self.assertEqual(registry.migrate_paths(self.pid, apply=True)["written"], 2)
        metadata = json.loads(self.snapshot.read_bytes())
        self.assertEqual(metadata["pid"], self.pid)
        self.assertEqual(metadata["identity"], "project:" + self.pid)
        self.assertNotIn("future", metadata)
        self.assertNotIn("DEVICE_", self.snapshot.read_text(encoding="utf-8"))
        local = json.loads(self.binding.read_bytes())
        self.assertEqual(local["paths"], [self.device_a])
        self.assertEqual(local["tops"], [self.device_a])
        local_rel = self.binding.relative_to(self.root).as_posix()
        self.assertEqual(policy.path_reason(local_rel, self.scope), "local-registry")
        self.assertEqual(self.git("check-ignore", "--", local_rel), local_rel)
        before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in (self.binding, self.snapshot)]
        again = registry.migrate_paths(self.pid, apply=True)
        self.assertTrue(again["ok"])
        self.assertEqual(again["written"], 0)
        self.assertEqual(before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in (self.binding, self.snapshot)])
        self.assertEqual(set(policy.inspect(self.root, self.scope).selected),
                         {self.snapshot.relative_to(self.root).as_posix()})
        self.assert_originals()

    def test_migration_holds_staging_and_merge_conflicts(self):
        self.git("init", "-b", "main")
        self.legacy_project()
        source = self.folder / "project.json"
        rel = source.relative_to(self.root).as_posix()
        self.git("add", rel)
        state = (self.root / ".git/index").read_bytes()
        refusal = registry.migrate_paths(self.pid, apply=True)
        self.assertFalse(refusal["ok"], refusal)
        self.assertEqual(refusal["projects"][0]["state"], "user-changes")
        self.assertEqual((self.root / ".git/index").read_bytes(), state)
        self.assertFalse(self.snapshot.exists() or self.binding.exists())
        self.assert_originals()
        self.git("commit", "-m", "legacy")
        self.git("switch", "-c", "second")
        source.write_bytes(source.read_bytes().replace(b"Sample", b"Second"))
        self.git("commit", "-am", "second copy")
        self.git("switch", "main")
        source.write_bytes(source.read_bytes().replace(b"Sample", b"First"))
        self.git("commit", "-am", "first copy")
        code, _ = policy._git(self.root, "merge", "--no-edit", "second", allow=(0, 1))
        self.assertEqual(code, 1)
        conflicts = self.git("ls-files", "-u")
        self.assertTrue(conflicts)
        grouped = policy.inspect(self.root, self.scope).report()
        self.assertEqual(grouped["conflicts"], 1)
        self.assertEqual(grouped["tracked_in_scope"], 0)
        self.assertEqual(grouped["tracked_categories"], {})
        self.assertEqual(grouped["tracked_excluded"], 0)
        edited = source.read_bytes()
        self.assertFalse(registry.migrate_paths(self.pid, apply=True)["ok"])
        self.assertEqual(conflicts, self.git("ls-files", "-u"))
        self.assertEqual(source.read_bytes(), edited)
        self.assertFalse(self.snapshot.exists() or self.binding.exists())

    def test_migration_interruption_resumes_and_preserves_other_devices(self):
        self.git("init", "-b", "main")
        self.legacy_project()
        self.put("README.md", "user-staged\n")
        self.git("add", "README.md")
        before = (self.root / ".git/index").read_bytes()
        install = registry._install_once

        def interrupt(path, data):
            if path == self.snapshot:
                raise OSError("interrupted")
            install(path, data)

        with mock.patch.object(registry, "_install_once", side_effect=interrupt):
            partial = registry.migrate_paths(self.pid, apply=True)
        self.assertFalse(partial["ok"], partial)
        self.assertEqual(partial["projects"][0]["state"], "partial")
        first = (self.binding.read_bytes(), self.binding.stat().st_mtime_ns)
        self.assertFalse(self.snapshot.exists())
        self.assertEqual(registry.migrate_paths(self.pid, apply=True)["written"], 1)
        self.assertEqual(first, (self.binding.read_bytes(), self.binding.stat().st_mtime_ns))
        current = json.loads(self.snapshot.read_bytes())
        current["names"] = ["New name from another device"]
        self.snapshot.write_bytes(json.dumps(current).encode())
        preserved = registry.migrate_paths(self.pid, apply=True)
        self.assertTrue(preserved["ok"], preserved)
        self.assertEqual(preserved["written"], 0)
        self.assertEqual(json.loads(self.snapshot.read_bytes()), current)
        for key, value in (("pid", "0011223344"), ("new_field", 1), ("paths", [self.device_a])):
            other = dict(current, **{key: value})
            self.snapshot.write_bytes(json.dumps(other).encode())
            refusal = registry.migrate_paths(self.pid, apply=True)
            self.assertFalse(refusal["ok"], refusal)
            self.assertEqual(refusal["written"], 0)
            self.assertEqual(json.loads(self.snapshot.read_bytes()), other)
            content = self.snapshot.read_bytes()
            self.assertIsNotNone(policy.payload_reason(self.snapshot.relative_to(self.root).as_posix(), content))
        self.assertEqual((self.root / ".git/index").read_bytes(), before)
        self.assert_originals()

    def test_untouched_legacy_accepts_new_activity_without_converting_history(self):
        self.git("init", "-b", "main")
        self.legacy_project()
        for _ in range(2):
            self.assertTrue(registry.register_event("note", project=self.project_info,
                                                    aliases=["Project label"], note="new summary"))
        self.assertFalse(self.snapshot.exists())
        self.assert_originals()
        selected = policy.inspect(self.root, self.scope).selected
        new_log = self.folder / "events-v2+deskA.jsonl"
        self.assertIn(new_log.relative_to(self.root).as_posix(), selected)
        self.assertEqual(len(new_log.read_text(encoding="utf-8").splitlines()), 2)
        alias_file = self.root / "registry/index/aliases-v2+deskA.jsonl"
        self.assertEqual(alias_file.read_text(encoding="utf-8").count('"Project label"'), 1)
        self.assertEqual(registry.find_projects("Project label")[0]["path"], self.device_a)
        registry.rebuild()
        self.assert_originals()
        self.assertNotIn("DEVICE_", (self.root / "registry/index/summary-v2.md").read_text(encoding="utf-8"))

    def test_migration_keeps_pid_and_device_specific_paths_across_round_trip(self):
        self.initialize()
        self.legacy_project()
        self.assertTrue(registry.migrate_paths(self.pid, apply=True)["ok"])
        files = [self.device_a + "/docs/guide.md", self.device_b + "/external.txt"]
        self.assertTrue(registry.register_event("claim", project=self.project_info, nm={"files": files},
                                                aliases=["Source label"], note="summary"))
        with mock.patch.object(op_journal, "_hostname", return_value="deskA"):
            self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(sync._AUTO_SYNC_STATE, "已推送")
        published = self.git("ls-tree", "-r", "--name-only", "origin/main").splitlines()
        active = (self.folder / "events-v2+deskA.jsonl").relative_to(self.root).as_posix()
        self.assertIn(active, published)
        self.assertIn(self.snapshot.relative_to(self.root).as_posix(), published)
        self.assertFalse(any(".local/" in path or path.endswith("/profile.md") for path in published))
        for name in published:
            raw = self.git("show", "origin/main:" + name)
            self.assertNotIn("DEVICE_", raw)
            self.assertNotIn("ORIGINAL_FIELD_ONLY", raw)
            self.assertNotIn("LOCAL_OWNER", raw)
        events = [json.loads(line) for line in self.git("show", "origin/main:" + active).splitlines()]
        self.assertEqual([row["stage"] for row in events], ["claim", "push"])
        self.assertEqual(events[0]["nm"]["files"], ["docs/guide.md", "external.txt"])
        first_hash = self.git("rev-parse", "origin/main")
        second = self.root.parent / "reader"
        second.mkdir()
        self.git("init", "-b", "main", cwd=second)
        self.git("remote", "add", "origin", str(self.remote), cwd=second)
        peer = {"AUTO_SKILLS_REGISTRY_DIR": str(second / "registry"),
                "AUTO_SKILLS_JOURNAL_DIR": str(second / "journal"),
                "AUTO_SKILLS_MEMORY_DIR": str(second / "memory")}
        with mock.patch.dict(os.environ, peer), \
                mock.patch.object(sync, "EVOLUTION_DIR", second), \
                mock.patch.object(registry, "host_key", return_value="deskB"), \
                mock.patch.object(op_journal, "_hostname", return_value="deskB"):
            self.assertTrue(sync.pull_private_evolution(), sync._AUTO_SYNC_STATE)
            self.assertFalse((second / "registry/.local").exists())
            entry = registry.find_projects("小项目")[0]
            self.assertEqual((entry["pid"], entry["path"]), (self.pid, ""))
            self.assertEqual(registry.list_projects()[0]["pid"], self.pid)
            other = dict(self.project_info, path=self.device_b, top=self.device_b)
            self.assertTrue(registry.register_event("note", project=other, aliases=["Other label"],
                                                    note="summary from second device"))
            self.assertEqual(registry.find_projects(self.pid)[0]["path"], self.device_b)
            self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(sync._AUTO_SYNC_STATE, "已推送")
            self.assertNotEqual(self.git("rev-parse", "origin/main", cwd=second), first_hash)
            self.assertEqual(self.git("show", "HEAD:" + self.snapshot.relative_to(self.root).as_posix(),
                                      cwd=second), self.snapshot.read_text(encoding="utf-8").strip())
        self.assertTrue(sync.pull_private_evolution(), sync._AUTO_SYNC_STATE)
        self.assert_originals()
        result = registry.find_projects("Other label")[0]
        self.assertEqual((result["pid"], result["path"]), (self.pid, self.device_a))
        self.assertEqual(registry.list_projects()[0]["path"], self.device_a)
        before = self.git("rev-parse", "refs/heads/main", cwd=self.remote)
        for repo, host in ((self.root, "deskA"), (second, "deskB")):
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=repo), before)
            local = repo / f"journal/local/ops-{host}.jsonl"
            self.assertEqual([json.loads(line)["event"] for line in local.read_text().splitlines()],
                             ["repo.pull"])
            logs = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in (repo / "journal").rglob("*.jsonl")}
            overrides = {"AUTO_SKILLS_REGISTRY_DIR": str(repo / "registry"),
                         "AUTO_SKILLS_JOURNAL_DIR": str(repo / "journal"),
                         "AUTO_SKILLS_MEMORY_DIR": str(repo / "memory")}
            with mock.patch.dict(os.environ, overrides), \
                    mock.patch.object(sync, "EVOLUTION_DIR", repo), \
                    mock.patch.object(registry, "host_key", return_value=host), \
                    mock.patch.object(op_journal, "_hostname", return_value=host), \
                    mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("no-op network")):
                for option in ("--plan", "--status"):
                    rc, summary = self.preview(option)
                    self.assertEqual((rc, summary["pending_commits"], summary["selected"]), (0, 0, 0))
                    self.assertFalse(summary["remote_checked"])
                self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(logs, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                    for p in (repo / "journal").rglob("*.jsonl")})
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=repo), before)
            self.assertEqual(self.git("rev-parse", "refs/heads/main", cwd=self.remote), before)

    def test_local_copies_never_start_git_notify_or_obsidian_upload(self):
        import config_manager
        import git_push_notify as git_push
        import notify_push as notify

        self.initialize()
        self.put("README.md", "changed\n")
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.root.rglob("*") if p.is_file()}
        captured = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(captured))
            stack.enter_context(contextlib.redirect_stderr(captured))
            stack.enter_context(mock.patch.object(notify, "SKILL_ROOT", self.root.parent / "isolated"))
            stack.enter_context(mock.patch.object(sync, "_auto_disabled", return_value=False))
            channels = stack.enter_context(mock.patch.object(notify, "load_channels_config"))
            for local, issue, expected in (
                (True, None, "local-copy"), (True, "DEPLOYED_COPY", "deployment-unverified"),
                (True, "INVALID_SNAPSHOT", "deployment-unverified"),
            ):
                with mock.patch.object(config_manager, "deployment_write_scope", return_value=(local, issue)):
                    rc, status = self.preview("--plan")
                    self.assertEqual((rc, status["auto_ready"], status["deployment_issue"]),
                                     (0, False, expected))
                    with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess")) as spawn, \
                            mock.patch.object(notify.urllib.request, "urlopen", side_effect=AssertionError("request")) as http, \
                            mock.patch.object(notify.urllib.request, "build_opener", side_effect=AssertionError("redirect")) as opener:
                        self.assertFalse(sync.sync_private_evolution(notify=False))
                        self.assertFalse(sync.pull_private_evolution())
                        self.assertFalse(sync.auto_sync_private_evolution())
                        self.assertIsNone(sync._acquire_auto_sync_lock())
                        self.assertFalse(sync.ensure_private_git_repo())
                        self.assertFalse(sync.set_private_remote_url(str(self.remote)))
                        self.assertEqual(policy.push(self.root, self.scope)["error"], expected)
                        self.assertEqual(policy.pull(self.root, self.scope)["reason"], expected)
                        self.assertEqual(private.init(consent=True)["reason"], expected)
                        self.assertFalse(git_push.git_commit_push_and_notify("unwanted"))
                        self.assertEqual(notify.resolve_notify_policy(), (False, None))
                        result = notify.broadcast_message("title", "body")
                        self.assertTrue(result["skipped"] and result["failed_count"])
                        self.assertFalse(notify.http_post_json("https://fixture.invalid", {})[0])
                        self.assertFalse(bridge.push_note_to_online_vault(
                            "https://fixture.invalid", "", "notes", "sample.md", "sample")[0])
                        spawn.assert_not_called()
                        opener.assert_not_called()
                        http.assert_not_called()
            channels.assert_not_called()
        self.assertNotIn(str(self.remote), captured.getvalue())
        self.assertNotIn("unwanted", captured.getvalue())
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.root.rglob("*") if p.is_file()})

    def test_local_notification_configuration_stays_private_to_its_installation(self):
        import config_manager
        import notify_push as notify

        copy = self.root.parent / "isolated"
        primary = copy / ".evolution/secrets/notify_channels.json"
        fallback = self.put("ignored-fallback.json", json.dumps(
            {"channels": {"serverchan": {"enabled": False, "name": "outside"}}}))
        with mock.patch.object(notify, "SKILL_ROOT", copy), \
                mock.patch.object(notify, "CONFIG_LOCATIONS", [primary, fallback]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.object(config_manager, "deployment_write_scope",
                                   return_value=(True, "DEPLOYED_COPY")):
                self.assertFalse(notify.toggle_channel("serverchan", True))
                self.assertTrue(notify.load_channels_config(create=False).get("config_error"))
                self.assertFalse(copy.exists())
            with mock.patch.object(config_manager, "deployment_write_scope", return_value=(True, None)):
                self.assertTrue(notify.load_channels_config(create=False)["channels"]["serverchan"]["enabled"])
                self.assertFalse(copy.exists())
                self.assertTrue(notify.toggle_channel("serverchan", False))
                self.assertTrue(primary.is_file())
                self.assertNotIn("outside", primary.read_text(encoding="utf-8"))
                self.assertIn("outside", fallback.read_text(encoding="utf-8"))
                self.assertEqual(notify.resolve_notify_policy(), (False, None))

    def test_foreign_evolution_entry_stops_before_config_git_and_locks(self):
        import agent_memory as memory
        import pull_persona_traits as persona

        self.git("init", "-b", "main")
        self.put("config.yaml", "private_sync:\n  auto_push: true\n")
        self.put("README.md", "outside-vault-file\n")
        self.put("obsidian_sync/config.json", '{"vault_path":"PRIVATE_OTHER_FIXTURE"}')
        self.put("memory/config.yaml", "sync:\n  enabled: true\n")
        source = self.root.parent / "standalone"
        source.mkdir()
        (source / "SKILL.md").write_text("fixture")
        alias = source / ".evolution"
        self.assertTrue(make_directory_link(alias, self.root))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()}
        local = {"AUTO_SKILLS_MEMORY_DIR": "", "AUTO_SKILLS_REGISTRY_DIR": "", "AUTO_SKILLS_JOURNAL_DIR": ""}
        forbidden = AssertionError("foreign root reached config, Git, or a side effect")
        out = io.StringIO()
        try:
            with contextlib.ExitStack() as stack:
                for mod in (sync, registry, op_journal, vault, bridge, persona):
                    stack.enter_context(mock.patch.object(mod, "EVOLUTION_DIR", alias))
                stack.enter_context(mock.patch.object(bridge, "CFG_PATH", alias / "obsidian_sync/config.json"))
                stack.enter_context(mock.patch.object(memory, "DEFAULT_MEMORY_DIR", alias / "memory"))
                stack.enter_context(mock.patch.dict(os.environ, local))
                stack.enter_context(mock.patch.object(policy, "_git", side_effect=forbidden))
                stack.enter_context(mock.patch.object(policy, "yaml_mapping", side_effect=forbidden))
                stack.enter_context(mock.patch.object(sync.subprocess, "Popen", side_effect=forbidden))
                stack.enter_context(mock.patch.object(sync, "_auto_disabled", return_value=False))
                stack.enter_context(contextlib.redirect_stderr(out))
                stack.enter_context(contextlib.redirect_stdout(out))
                for args in (("--plan",), ("--status",), ("--explain", "README.md")):
                    rc, why = self.preview(*args)
                    self.assertEqual((rc, why["error"]), (1, "evolution-link"))
                self.assertFalse(sync.pull_private_evolution())
                self.assertFalse(sync.sync_private_evolution(notify=False))
                self.assertFalse(sync.set_private_remote_url(str(self.remote)))
                self.assertFalse(sync.auto_sync_private_evolution())
                self.assertFalse(sync.ensure_private_git_repo())
                self.assertIsNone(sync._acquire_auto_sync_lock())
                with mock.patch.object(sys, "argv", ["sync_evolution.py", "--auto"]), \
                        self.assertRaises(SystemExit) as stopped:
                    sync.main()
                self.assertEqual(stopped.exception.code, 0)
                self.assertFalse(vault.check_evolution_status()["initialized"])
                self.assertEqual(vault.init_evolution_structure()["status"], "incomplete")
                self.assertFalse(registry.doctor()[0])
                self.assertFalse(registry.register_event("note", project_dir=str(source)))
                self.assertFalse(op_journal.remember("unwanted"))
                self.assertEqual(memory.main(["status"]), 1)
                self.assertFalse(bridge.save_config({"vault_path": "updated"}))
                with self.assertRaises(ValueError):
                    bridge.load_config()
                with self.assertRaises(policy.PolicyError):
                    persona.pull_and_sync_traits()
                with self.assertRaises(policy.PolicyError):
                    persona.resolve_kb_path()
                self.assertFalse((source / ".gitignore").exists())
            self.assertNotIn("PRIVATE_OTHER_FIXTURE", out.getvalue())
            self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                      for p in self.root.rglob("*") if p.is_file()})
        finally:
            remove_directory_link(alias)

    def test_persona_uses_local_config_only_on_explicit_run_and_keeps_old_cache_after_errors(self):
        import config_manager as config
        import pull_persona_traits as persona

        notes = self.root.parent / ".parent" / "private-label"
        notes.mkdir(parents=True)
        (notes / ".trash").mkdir()
        (notes / ".trash/girlfriend.md").write_text("- old-note", encoding="utf-8")
        (notes / "Persona.md").write_text("- first\n* second\n- third\n- fourth\n- fifth\n- sixth\n",
                                          encoding="utf-8")
        config_file = self.put("obsidian_sync/config.json", json.dumps({"vault_path": str(notes)}))
        cache = self.root.parent / "local-settings" / "preferred.json"
        def configured(key, root, fallback):
            self.assertTrue(config.is_read_only())
            self.assertEqual(key, "persona.talk_like_girlfriend.traits_cache_file")
            return cache
        out = io.StringIO()
        with mock.patch.object(persona, "EVOLUTION_DIR", self.root), \
                mock.patch.object(persona, "SYNC_CFG", config_file), \
                mock.patch.object(config, "configured_path", side_effect=configured), \
                contextlib.redirect_stdout(out):
            self.assertEqual(persona.resolve_kb_path(), notes)
            traits = persona.pull_and_sync_traits()
            self.assertEqual(traits["core_traits"][-5:], ["first", "second", "third", "fourth", "fifth"])
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), traits)
            before = cache.read_bytes(), cache.stat().st_mtime_ns
            self.assertEqual(persona.pull_and_sync_traits(), traits)
            self.assertEqual((cache.read_bytes(), cache.stat().st_mtime_ns), before)
            (notes / "Persona.md").write_text("- changed", encoding="utf-8")
            with mock.patch.object(persona.os, "replace", side_effect=PermissionError), \
                    self.assertRaises(PermissionError):
                persona.pull_and_sync_traits()
            self.assertEqual((cache.read_bytes(), cache.stat().st_mtime_ns), before)
            self.assertEqual(list(cache.parent.iterdir()), [cache])
            config_file.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                persona.pull_and_sync_traits()
            self.assertEqual(cache.read_bytes(), before[0])
            self.assertEqual(persona.resolve_kb_path(str(notes)), notes)
            self.assertEqual(persona.pull_and_sync_traits(str(notes))["core_traits"][-1], "changed")
            self.assertFalse((self.root / "profile").exists())
        self.assertNotIn("private-label", out.getvalue())
        self.assertNotIn("preferred.json", out.getvalue())

    def test_real_host_commands_use_verified_snapshot_and_keep_source_read_only(self):
        source = self.root.parent / "installation"
        snapshot = source / ".dist/snapshot"
        linked_root = snapshot / ".evolution"
        storage = source / ".evolution"
        self.assertEqual(policy.validate_evolution_root(storage), storage)
        self.assertFalse(source.exists())
        (snapshot / "scripts").mkdir(parents=True)
        (source / "SKILL.md").write_text("source")
        (snapshot / "SKILL.md").write_text("snapshot")
        for name in ("sync_evolution", "private_sync_policy", "runtime_io", "project_registry",
                     "agent_memory", "op_journal", "wizard_setup", "config_manager"):
            shutil.copyfile(SCRIPTS / (name + ".py"), snapshot / "scripts" / (name + ".py"))
        storage.mkdir()
        self.git("init", "-b", "main", cwd=storage)
        (storage / "README.md").write_text("SYNTHETIC_VAULT_ROOT")
        baseline = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in storage.rglob("*") if p.is_file()}
        with self.assertRaisesRegex(policy.PolicyError, "invalid-snapshot"):
            policy.validate_evolution_root(linked_root)
        self.assertTrue(make_directory_link(linked_root, storage))
        try:
            self.assertEqual(policy.validate_evolution_root(linked_root), storage)
            for i in range(6):
                entry = source.parent / ("client-%d" % i) / "skills/auto-skills"
                entry.parent.mkdir(parents=True)
                self.assertTrue(make_directory_link(entry, snapshot))
                try:
                    environment = {name: value for name, value in os.environ.items()
                                   if name not in {"AUTO_SKILLS_MEMORY_DIR", "AUTO_SKILLS_JOURNAL_DIR",
                                                   "AUTO_SKILLS_REGISTRY_DIR"}}
                    result = subprocess.run([sys.executable, "-B", str(entry / "scripts/sync_evolution.py"),
                                             "--plan", "--json"], cwd=self.root, env=environment,
                                            capture_output=True, timeout=40)
                    self.assertEqual(result.returncode, 0, result.stderr[:200])
                    report = json.loads(result.stdout)
                    self.assertEqual((report["ok"], report["selected"], report["remote_checked"]),
                                     (True, 1, False))
                    self.assertNotIn(b"SYNTHETIC_VAULT_ROOT", result.stdout)
                finally:
                    remove_directory_link(entry)
            self.assertEqual(baseline, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                        for p in storage.rglob("*") if p.is_file()})
        finally:
            remove_directory_link(linked_root)
        self.assertTrue(make_directory_link(linked_root, self.root))
        try:
            with self.assertRaisesRegex(policy.PolicyError, "invalid-snapshot"):
                policy.validate_evolution_root(linked_root)
            with mock.patch.object(sync, "EVOLUTION_DIR", linked_root), \
                    mock.patch.object(policy, "_git", side_effect=AssertionError("wrong target")):
                rc, why = self.preview("--status")
                self.assertEqual((rc, why["error"]), (1, "invalid-snapshot"))
        finally:
            remove_directory_link(linked_root)

    def test_private_status_skips_temporary_and_linked_skills(self):
        self.put("custom_skills/visible/SKILL.md")
        self.put("custom_skills/.onboard-demo.tmp/SKILL.md")
        self.put("custom_skills/.hidden/SKILL.md")
        self.put("custom_skills/partial/note.md")
        self.put("custom_skills/.registry.json.x.tmp")
        root = self.root / "custom_skills"
        outside = self.root.parent / "other"
        outside.mkdir()
        (outside / "SKILL.md").write_text("different location")
        link = root / "other"
        self.assertTrue(make_directory_link(link, outside))
        try:
            result = vault.check_evolution_status()
            self.assertEqual(result["custom_skills"], ["visible"])
            self.assertEqual(result["custom_skills_count"], 1)
        finally:
            remove_directory_link(link)
        previous = self.root / "local-tree"
        root.rename(previous)
        self.assertTrue(make_directory_link(root, previous))
        try:
            self.assertEqual(vault.check_evolution_status()["custom_skills_count"], 0)
            self.assertTrue((previous / "visible/SKILL.md").is_file())
        finally:
            remove_directory_link(root)

    def test_default_scope(self):
        allowed = [
            ".gitignore", "README.md", "PROJECT.md", "TIMELINE.md",
            "profile/user_habits.yaml", "custom_skills/builder/SKILL.md",
            "custom_skills/笔记/references/使用指南.md", "custom_skills/abc/scripts/tool.py",
            "stats/skill-usage-lab.jsonl", "journal/v1/ops-example.jsonl",
            "registry/index/summary.md", "registry/index/aliases-lab.jsonl",
            "registry/projects/ab/ab12345678/events-lab.jsonl",
            "registry/projects/ab/ab12345678/history/lab/events-202612.jsonl",
        ]
        excluded = [
            "secrets/placeholder.txt", "config.yaml", "obsidian_sync/config.json",
            "runtime/state.json", "journal/debug.log", "journal/other.jsonl",
            "journal/local/ops-example.jsonl", "journal/ops-example.jsonl",
            "journal/v1/other.jsonl", "journal/v1/debug/ops-other.jsonl",
            "custom_skills/.onboard-new.tmp/SKILL.md", "custom_skills/.registry.json.x.tmp",
            "custom_skills/.registry.json.autoskills.guard",
            "registry/.push-local.json", "registry/.errors-test.log", "db_spool/old.json",
            "memory/KEY.md", "memory/USER.md", "archive/notes.md", "auto_sync.lock",
            "custom_skills/abc/.env", "custom_skills/abc/scripts/note.log",
            "custom_skills/abc/references/prompts.md", "custom_skills/abc/attachment.bin",
            "custom_skills/abc/scripts/__pycache__/x.py", self.approved,
            "knowledge/index.json", "knowledge/embedding.bin", "knowledge/pending/item.json",
            "data/raw_prompt.txt", "profile/notes.md", "unknown.md", "custom_skills/registry.json",
            "handoffs/guide.md", "journal/.ops-example.jsonl.autoskills.guard",
        ]
        for path in allowed:
            self.assertIsNone(policy.path_reason(path, self.scope), path)
        for path in excluded:
            self.assertIsNotNone(policy.path_reason(path, self.scope), path)
        active = policy.Scope(memory=True)
        for rel in ("memory/USER.md", "memory/daily/2027-01-02.md",
                    "memory/projects/sample/KEY.md", "memory/projects/sample/KEY-archive.md",
                    "memory/tombstones.jsonl", "memory/MEMORY-archive.md"):
            self.assertIsNone(policy.path_reason(rel, active), rel)
        for rel in ("memory/config.yaml", "memory/projects/index.json", "memory/notes.txt", "memory/prompts.json",
                    "memory/projects/sample/attachment.md", "memory/daily/misc.md"):
            self.assertIsNotNone(policy.path_reason(rel, active), rel)

    def test_prompt_word_in_fixed_identifiers_only(self):
        import agent_memory as memory
        import skill_usage
        self.initialize()
        scope = policy.Scope(memory=True, sync_handoffs=True)
        host = "prompt-lab"
        project = {"path": str(self.root.parent / "demo"), "name": "Demo"}
        pid, shard = registry.pid_of(registry.identity_of(project))
        folder = f"registry/projects/{shard}/{pid}"
        name = "custom_skills/prompt-helper"
        memory_rel = "memory/projects/prompt-studio/KEY.md"
        with mock.patch.object(registry, "host_key", return_value=host), \
                mock.patch.object(registry, "machine_block", return_value={"host": host}), \
                mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(skill_usage, "_hostname", return_value=host), \
                mock.patch.object(op_journal, "_hostname", return_value=host):
            self.assertTrue(registry.register_event("note", project=project, note="已核对项目文档"))
            self.assertTrue(skill_usage.record_route("fixture-query-only", "L1", ["prompt-helper"]))
            self.assertTrue(op_journal.record("repo.push", ok=True, pushed=True, files=2, commit="abc1234"))
            self.assertTrue(memory.append_entry(self.root / memory_rel, "文档已审核"))
        ordinary = (f"{name}/SKILL.md", f"{name}/scripts/prepare.py", f"{name}/references/steps.md")
        for path in ordinary:
            self.put(path, "# reviewed instructions\n")
        expected = [*ordinary, memory_rel, f"{folder}/events-{host}.jsonl",
                    f"journal/v1/ops-{host}.jsonl", f"stats/skill-usage-{host}.jsonl"]
        for rel in (f"registry/hosts/{host}.json", f"registry/index/projects-v2+{host}.jsonl",
                    f"registry/index/aliases-{host}.jsonl", f"{folder}/events-v2+{host}.jsonl",
                    f"{folder}/history/{host}/events-202512.jsonl", *expected):
            self.assertIsNone(policy.path_reason(rel, scope), rel)
        self.assertEqual(policy.path_reason(memory_rel, self.scope), "memory-off")
        blocked = (
            f"{name}/references/prompt.md", f"{name}/scripts/prompt.py",
            f"{name}/references/prompts/list.md", f"{name}/attachment.md",
            "custom_skills/prompts/SKILL.md", "custom_skills/raw_prompt/SKILL.md",
            "custom_skills/system-prompt/SKILL.md", "custom_skills/transcript-reader/SKILL.md",
            "memory/projects/prompts/KEY.md", "memory/projects/prompt-studio/prompts.json",
            "memory/prompts.json", "memory/projects/prompt-studio/attachment.md",
            "handoffs/prompt-lab.md", "registry/hosts/prompts.json", "journal/v1/prompts.jsonl",
            f"stats/skill-usage-{host}.jsonl.bak", f"stats/other-{host}.jsonl",
            f"{folder}/history/{host}/extra.jsonl", f"journal/ops-{host}.jsonl",
        )
        for rel in blocked:
            self.put(rel, "local-only-fixture\n")
            self.assertIsNotNone(policy.path_reason(rel, scope), rel)
        unsafe = {
            f"{name}/references/session.md": "User: fixture-query-only\nAssistant: local-only-fixture\n",
            "memory/projects/prompt-studio/MEMORY.md": "Raw prompt: fixture-query-only\n",
            f"stats/skill-usage-{host}-old.jsonl": '{"query":"fixture-query-only"}\n',
            f"journal/v1/ops-{host}-old.jsonl": '{"raw_prompt":"fixture-query-only"}\n',
            f"{folder}/events-{host}-old.jsonl": '{"messages":[{"role":"user","content":"draft"}]}\n',
        }
        for rel, value in unsafe.items():
            self.put(rel, value)
            self.assertIsNone(policy.path_reason(rel, scope), rel)
            self.assertEqual(policy.payload_reason(rel, value.encode(), scope), "raw-prompt", rel)
        plan = policy.inspect(self.root, scope)
        self.assertTrue(set(expected).issubset(plan.selected), (list(plan.selected), plan.report()))
        self.assertFalse((set(blocked) | set(unsafe)).intersection(plan.selected))
        self.assertTrue(policy.commit(self.root, plan, "reviewed records")["ok"])
        result = policy.push(self.root, scope)
        self.assertTrue(result["pushed"], result)
        actual = set(self.git("ls-tree", "-r", "--name-only", "main", cwd=self.remote).splitlines())
        self.assertTrue(set(expected).issubset(actual))
        self.assertFalse((set(blocked) | set(unsafe)).intersection(actual))
        self.assertNotIn("fixture-query-only",
                         self.git("show", f"main:stats/skill-usage-{host}.jsonl", cwd=self.remote))

    def test_absent_config_parser_preserves_original(self):
        config = self.put("config.yaml", "private_sync:\n  auto_push: false\n")
        original = config.read_bytes()
        with mock.patch.dict(sys.modules, {"yaml": None}):
            rc, report = self.preview("--plan")
            self.assertEqual((rc, report["ok"], report["error"]), (1, False, "config-dependency"))
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(policy.payload_reason("profile/user_habits.yaml", b"language: en\n"),
                             "validator-missing")

    @requires_yaml
    def test_switches_and_invalid_config(self):
        self.put("config.yaml", "private_sync:\n  auto_push: false\n  sync_registry: false\n"
                 "  sync_stats: false\n  sync_journal: false\nknowledge:\n  sync_approved: true\n")
        opts = policy.load_scope(self.root, memory=True)
        self.assertTrue(opts.memory and opts.sync_approved)
        self.assertFalse(opts.auto_push or opts.sync_registry or opts.sync_stats or opts.sync_journal)
        self.put("config.yaml", 'knowledge:\n  sync_approved: "false"\n')
        with self.assertRaises(policy.PolicyError):
            policy.load_scope(self.root)
        self.put("config.yaml", "bad: [\n")
        with self.assertRaises(policy.PolicyError):
            policy.load_scope(self.root)

    @requires_yaml
    def test_config_explicit_duplicates_stop_but_yaml_inheritance_survives(self):
        for content in ("private_sync:\n  auto_push: false\n  auto_push: true\n",
                        "private_sync:\n  sync_handoffs: false\nprivate_sync:\n  sync_handoffs: true\n",
                        "knowledge:\n  sync_approved: false\n  sync_approved: true\n"):
            p = self.put("config.yaml", content)
            rc, report = self.preview("--plan")
            self.assertEqual((rc, report["ok"], report["error"]), (1, False, "config-invalid"))
            self.assertEqual(p.read_bytes(), content.encode())
        self.put("config.yaml", "defaults: &settings\n  auto_push: false\n  sync_stats: false\n"
                 "private_sync:\n  <<: *settings\n  sync_stats: true\n")
        configured = policy.load_scope(self.root)
        self.assertFalse(configured.auto_push)
        self.assertTrue(configured.sync_stats)
        self.assertTrue(configured.sync_registry)
        self.assertFalse(configured.sync_approved)

    def test_session_pairs_are_distinct_from_normal_documentation(self):
        for body in ("USER: some input\nASSISTANT: some response\n",
                     "## 用户\n示例一\n## 助手\n示例二\n",
                     "> **User**: sample\n> **Assistant**: reply\n",
                     "[2026-12-31 10:11] USER: sample\n[2026-12-31 10:12] ASSISTANT: reply\n",
                     '{"role":"user","content":"sample"}',
                     '- role: assistant\n  parts: [example]\n',
                     '{"raw_prompt": "sample"}'):
            reason = policy.payload_reason("custom_skills/demo/references/notes.md", body.encode())
            self.assertEqual(reason, "raw-prompt", body)
        for body in ("User: a role in this database\nUse role-based access.\n",
                     "Assistant: a label in the navigation menu\n",
                     'print("USER: demo")\nprint("ASSISTANT: sample")\n'):
            self.assertIsNone(policy.payload_reason("custom_skills/demo/README.md", body.encode()))

    def test_structured_conversation_and_personal_locators(self):
        stats = "stats/skill-usage-sample.jsonl"
        for record in ({"role": "assistant", "content": "some body"},
                       {"note": [{"role": "user", "parts": ["sample"]}]}):
            self.assertEqual(policy.payload_reason(stats, json.dumps(record).encode()), "raw-prompt")
        for record in ({"role": "user", "permissions": ["read"]},
                       {"role": "column", "content": "label"},
                       {"query_len": 10, "skills": ["example"]}):
            self.assertIsNone(policy.payload_reason(stats, json.dumps(record).encode()))
        reference = "custom_skills/demo/references/guide.md"
        for body in (r"Workspace C:\Users\fixture_alpha\work", "/Users/fixture_beta/dev",
                     "仓库 */home/fixture_gamma/docs", "file:///home/fixture_delta/notes",
                     r'local = "D:\\Users\\Fixture Person\\repo"'):
            self.assertEqual(policy.payload_reason(reference, body.encode()), "local-path", body)
        for body in ("/home/<user>/example", "/Users/username/project", r"C:\Users\Example\dev",
                     r"set ROOT=%USERPROFILE%\workspace", r"~/.config/tools", "/usr/local/bin",
                     "https://example.invalid/Users/me/docs", "https://example.invalid/home/tutorial",
                     "curl localhost:9000/users/42", "container mount /work/src", "see ./home/dev/README",
                     "Role: user\nThis field means a role in the users table.\n"):
            self.assertIsNone(policy.payload_reason(reference, body.encode()), body)
        for key, path in (("workspace", "D:\\projects\\local"), ("vault_path", "/srv/notebook"),
                          ("checkout_path", "/tmp/fixture/work-tree")):
            data = json.dumps({"settings": {key: path}}).encode()
            self.assertEqual(policy.payload_reason(stats, data), "local-path")
        if HAS_YAML:
            for key in ("workspace", "project_dir", "vault_path"):
                data = f"general:\n  {key}: /srv/project/selected\n".encode()
                self.assertEqual(policy.payload_reason("profile/user_habits.yaml", data), "local-path")
            for value in ("~/project", "https://example.invalid/vault", "project/relative",
                          "'$HOME/docs'"):
                data = f"general:\n  workspace: {value}\n".encode()
                self.assertIsNone(policy.payload_reason("profile/user_habits.yaml", data))

    def test_local_locations_in_extensions_and_approved_knowledge(self):
        extension = "custom_skills/demo/scripts/setup.ps1"
        explicit = (r'$workspace = "D:\fixture_internal\workspace"',
                    "project_root: /srv/workspace/demo", "vault_path: ../local-only/demo",
                    "主目录 /Users/fixture_alpha/Documents", "本机 /home/fixture_beta/project",
                    "本地文件 file:///srv/internal/reference", "本机目录：/data/fixture/notes",
                    r"本机 D:\fixture\working", 'const projectRoot = "/srv/project/tree"')
        for value in explicit:
            self.assertTrue(policy.has_local_locator(value), value)
            self.assertEqual(policy.payload_reason(extension, value.encode()), "local-path", value)
        examples = ("docs/guide.md", "/api/users/42", "https://example.invalid/users/02",
                    "https://example.invalid/Users/Private/api", "https://example.invalid/home/notes",
                    "https://example.invalid/api/users/", "workspace: /path/to/project",
                    '$workspace = "$HOME/project"', "docker run -v ./data:/app/data image",
                    "执行 /usr/local/bin/python 运行测试", "在 /tmp/repro/sample 验证")
        for value in examples:
            self.assertFalse(policy.has_local_locator(value), value)
            self.assertIsNone(policy.payload_reason(extension, value.encode()), value)
        for value in (r"C:\projects\actual", r"\\workstation\share\private", "../folder/setting.yml",
                      "路径 /srv/internal/project", "目录 /mnt/drive/project", r"..\sibling\project"):
            self.assertTrue(policy.has_local_locator(value), value)
        for value in (r"安装示例 C:\tools\git\bin\git.exe", "见 [文档](../README.md)",
                      "部署程序 /opt/service/bin", "import os\nfolder = os.getcwd()\n"):
            self.assertIsNone(policy.payload_reason(extension, value.encode()), value)
        # 即使外层审批模块通过，仍独立核对实际准备提交的知识内容。
        with mock.patch.dict(sys.modules, {"knowledge_entries":
                             types.SimpleNamespace(is_approved_payload=lambda data, ident: True)}):
            for value in explicit + (r"C:\workspace\literal", "../actual/notes"):
                self.assertEqual(policy.payload_reason(self.approved, json.dumps({"text": value}).encode()),
                                 "local-path", value)
            for value in examples:
                self.assertIsNone(policy.payload_reason(self.approved, json.dumps({"text": value}).encode()), value)

    def test_personal_mapping_keys_and_handoff_text(self):
        for rel in ("registry/projects/ab/ab12345678/events-test.jsonl", "stats/skill-usage-test.jsonl"):
            for key, code in (("/home/sample_person/work", "local-path"),
                              ("fixture@example.invalid", "personal-contact"),
                              ("<assistant>sample</assistant>", "raw-prompt")):
                with self.subTest(rel=rel, key=key):
                    data = json.dumps({"groups": [{"names": {key: 1}}]}).encode()
                    self.assertEqual(policy.payload_reason(rel, data), code)
            self.assertIsNone(policy.payload_reason(rel, b'{"groups":{"query_len":10,"docs/guide.md":2}}'))
        for value, code in (('{"speaker":"human","text":"fixture"}', "raw-prompt"),
                            ("messages:\n  - role: user\n    content: sample", "raw-prompt"),
                            ("//buildhost/team/demo.md", "local-path")):
            with self.subTest(value=value):
                self.assertEqual(policy.payload_reason("handoffs/next.md", value.encode()), code)
        for text in ("//cdn.example.invalid/assets/file.js", "https://docs/api/users", "docs/guide.md"):
            self.assertIsNone(policy.payload_reason("handoffs/next.md", text.encode()))

    def test_private_history_checks_every_commit_message_before_push(self):
        self.initialize()
        base = self.git("rev-parse", "HEAD")
        self.put("PROJECT.md", "version one\n")
        self.manual("记录 //buildhost/share/notes.md")
        self.put("PROJECT.md", "version two\n")
        self.manual("已核对文档")
        tip = self.git("rev-parse", "HEAD")
        report = policy.history(self.root, self.scope, tip, base)
        self.assertEqual(report["pending_commits"], 2)
        self.assertTrue(report["history_blocked"])
        self.assertEqual(report["history_reasons"], {"commit-message": 1})
        self.assertEqual(self.git("rev-parse", "HEAD"), tip)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), base)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_private_message_and_notification_share_the_full_input_check(self):
        for value in (r"用 D:\checkout\notes\fixture 复核", '{"speaker":"human","text":"fixture"}',
                      "联系 fixture@example.invalid", "开头" * 150 + " //buildhost/share/fixture"):
            with self.subTest(value=value):
                self.assertIsNotNone(policy.payload_reason("COMMIT_MESSAGE", value.encode()))
                for ok in (True, False):
                    title, body = sync.build_sync_notification(
                        message=value, commit_sha="abc1234", remote_url=None, sync_ok=ok, push_err=value)
                    self.assertNotIn("fixture", title + body)
                    self.assertNotIn("开头", body)
                    self.assertIn("隐去", body)
        _, body = sync.build_sync_notification(message="更新文档与摘要", commit_sha="abc1234",
                                               remote_url=None, sync_ok=True)
        self.assertIn("更新文档与摘要", body)
        self.assertIsNone(policy.payload_reason("COMMIT_MESSAGE", b"Update guide\n\nRefs: #42\n"))

    def test_personal_records_reject_local_details_and_conversation_exports(self):
        examples = {
            "personal-contact": ("联系人alice@example.invalid请核对。", "写信给 qa+daily@example.invalid"),
            "local-path": ("日记在 $HOME/private/notes", "本机记录 ~/work/recent", "目录${HOME}/work/project",
                           r"资料 %USERPROFILE%\Documents\leaf", r"目录 $env:LOCALAPPDATA\notes",
                           r"主项目 D:\actual\working-tree", r"归档 \\desktop\shared\incoming",
                           r"详见 C:\real\folder\<user>\file"),
            "raw-prompt": ('{"prompt":"sample"}', '{"speaker":"human","text":"sample"}',
                           '{"from":"gpt","value":"sample"}', "<assistant>sample</assistant>",
                           "[2026-07-03T12:20:45.484+08:00] user: sample\n"
                           "[2026-07-03T12:20:47.484+08:00] assistant: answer",
                           "- [10:30] [git main] User: seen\n- [10:31] [git main] Assistant: answer",
                           "- [10:30] [git main] 用户：示例 助手：回答"),
        }
        files = ("memory/USER.md", "registry/projects/ab/ab12345678/profile.md", "TIMELINE.md",
                 "registry/projects/ab/ab12345678/events-test.jsonl", "stats/skill-usage-example.jsonl")

        def reason(rel, text):
            data = json.dumps({"note": text}, ensure_ascii=False) if rel.endswith(".jsonl") else text
            return policy.payload_reason(rel, data.encode())

        for code, bodies in examples.items():
            for value in bodies:
                for rel in files:
                    self.assertEqual(reason(rel, value), code, (rel, value))
        for value in ("https://example.invalid/api/users/notes", "https://example.invalid/Users/Test/guide",
                      "/api/users/", "docs/guide.md", "参见 [说明](../README.md)", "使用 @team 提醒",
                      "role: user\nThe user role can view products.", "User: account column\nSee role definitions.",
                      "git@example.invalid:org/repo.git", "ssh://git@example.invalid/org/repo.git",
                      "测试示例 /tmp/repro/run", "/home/<user>/docs", r"C:\Users\<username>\docs"):
            for rel in files:
                self.assertIsNone(reason(rel, value), (rel, value))
        for body in ("示例联系人 qa@example.invalid", "从 $HOME/checkout 启动", "示例 ~/work",
                     r"本地安装 C:\tools\git\bin\git.exe", 'API 示例 {"prompt":"question"}'):
            self.assertIsNone(reason("custom_skills/demo/references/guide.md", body), body)
        for row in ({"speaker": "human", "text": "sample"}, {"from": "gpt", "value": "sample"}):
            self.assertEqual(policy.payload_reason(files[-1], json.dumps(row).encode()), "raw-prompt")
        for row in ({"role": "user", "permissions": ["read"]}, {"speaker": "column", "text": "label"}):
            self.assertIsNone(policy.payload_reason(files[-1], json.dumps(row).encode()))
        self.initialize()
        self.put("memory/config.yaml", "sync:\n  enabled: true\n")
        for code, values in examples.items():
            self.put(files[0], values[0])
            rc, report = self.preview("--explain", files[0])
            self.assertEqual((rc, report["reason"]), (0, code))
            self.assertEqual(report["hint"], sync._POLICY_HINTS[code])
            self.assertNotIn(values[0], json.dumps(report, ensure_ascii=False))

    def test_portable_labels_compare_paths_using_local_platform(self):
        top = self.root / "Acme"
        values = [str(top / "docs" / "guide.md"), str(self.root / "ACME" / "private" / "outside.md"),
                  str(self.root / "AcmeLabs" / "other" / "leaf.txt"), "../folder/relative.py",
                  "docs/guide.md", "$HOME/demo/notes.md", "~/draft/file.txt", r"%USERPROFILE%\lab\leaf.md"]
        expected = ["docs/guide.md", "private/outside.md" if os.name == "nt" else "outside.md",
                    "leaf.txt", "relative.py", "docs/guide.md", "notes.md", "file.txt", "leaf.md"]
        self.assertEqual(registry._portable_files(values, top), expected)
        self.assertEqual(registry._portable_origin({"remote": "$HOME/local/repository"})["remote"], "")

    def test_daily_summary_checks_the_whole_day_before_excerpt_and_retains_activity(self):
        from datetime import datetime
        self.initialize()
        self.put("memory/config.yaml", "sync:\n  enabled: true\n")
        for i in range(3):
            self.assertTrue(private.am.append_daily(f"completed-{i}", datetime(2026, 1, 1, 10, i), "main")[0])
        for i, body in enumerate(("User: private-only-user", "Assistant: private-only-reply")):
            self.assertTrue(private.am.append_daily(body, datetime(2026, 1, 2, 11, i), "main")[0])
        self.assertTrue(private.am.append_daily("User: private-only-pair\nAssistant: private-only-reply",
                                                datetime(2026, 1, 3, 12, 3), "main")[0])
        self.put("memory/daily/2026-01-04.md", "private-only-heading\n其他联系邮件qa@example.invalid\n")
        self.put("memory/daily/2026-01-05.md", b"private-only-invalid\n\xff\n")
        self.put("memory/daily/2026-01-06.md", "\ufeff# 2026-01-06\n\n§\nlegacy-one\n§\nlegacy-two\n")
        outside = self.root.parent / "unrelated.md"
        outside.write_bytes(b"private-only-link\n")
        os.link(outside, self.root / "memory/daily/2026-01-07.md")
        unsafe = {f"memory/daily/2026-01-{day:02d}.md" for day in (2, 3, 4, 5, 7)}
        stats = "stats/skill-usage-lab.jsonl"
        self.put(stats, json.dumps({"ts": "2026-01-08T09:00:01", "query": "private-only-input",
                                    "skills": ["User: private-only-label", "code-review", "文档检查"]}))
        unsafe.add(stats)
        originals = {rel: (self.root / rel).read_bytes() for rel in unsafe}
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            local = private.build_timeline().read_text(encoding="utf8")
        self.assertIn("[ERROR]", stderr.getvalue())
        self.assertIn("private-only-user", local)
        self.assertIn("private-only-label", local)
        self.assertNotIn("private-only-link", local)
        path = private.build_timeline(for_sync=True)
        shared = path.read_text(encoding="utf8")
        for value in ("completed-0", "completed-1", "completed-2", "共 3 条", "legacy-one", "legacy-two",
                      "共 2 条", "code-review", "文档检查", "路由派发 1 次"):
            self.assertIn(value, shared)
            self.assertIn(value, local)
        self.assertNotIn("private-only", shared)
        self.assertNotIn("qa@example.invalid", shared)
        table = {line.split("|")[1].strip(): line for line in shared.splitlines() if line.startswith("| 2026-")}
        for day in (2, 3, 4, 5, 7):
            self.assertIn("正文保留在本机", table[f"2026-01-{day:02d}"])
        self.assertNotIn("正文保留在本机", table["2026-01-08"])
        scope = policy.Scope(memory=True)
        self.assertIsNone(policy.payload_reason("TIMELINE.md", path.read_bytes(), scope))
        plan = policy.inspect(self.root, scope)
        self.assertIn("TIMELINE.md", plan.selected)
        self.assertFalse(set(plan.selected) & unsafe)
        self.assertTrue(policy.commit(self.root, plan, "reviewed excerpts")["ok"])
        self.assertTrue(policy.push(self.root, scope)["pushed"])
        actual = set(self.git("ls-tree", "-r", "--name-only", "main", cwd=self.remote).splitlines())
        self.assertFalse(actual & unsafe)
        self.assertIn("memory/daily/2026-01-01.md", actual)
        remote = self.git("show", "main:TIMELINE.md", cwd=self.remote)
        self.assertNotIn("private-only", remote)
        self.assertIn("completed-2", remote)
        self.assertIn("正文保留在本机", remote)
        self.assertEqual({rel: (self.root / rel).read_bytes() for rel in unsafe}, originals)

    def test_local_timeline_and_registry_summaries_do_not_publish_clipped_private_fields(self):
        self.initialize()
        self.put("memory/config.yaml", "sync:\n  enabled: true\n")
        day = self.put("memory/daily/2026-02-01.md", "ordinary daily entry\n")
        timeline = private.build_timeline()
        scope = policy.Scope(memory=True)
        self.assertIsNone(policy.payload_reason("TIMELINE.md", timeline.read_bytes(), scope))
        self.assertIn("TIMELINE.md", policy.inspect(self.root, scope).selected)

        # 截取 60 或 120 个字符会抹去排除依据。摘要必须在截取前审核整段。
        prefix = "private-fixture-heading"
        text = prefix + " " + "x" * 128 + " qa@example.invalid"
        day.write_bytes(text.encode())
        local = private.build_timeline().read_bytes()
        self.assertIn(prefix.encode(), local)
        self.assertNotIn(b"qa@example.invalid", local)
        self.assertIn(policy.TIMELINE_LOCAL_MARK.encode(), local)
        self.assertEqual(policy.payload_reason("TIMELINE.md", local), "timeline-local")
        rc, why = self.preview("--explain", "TIMELINE.md")
        self.assertEqual((rc, why["reason"]), (0, "timeline-local"))
        self.assertIn("timeline --for-sync", why["hint"])
        self.assertIn("--plan", why["hint"])
        self.assertNotIn(prefix, json.dumps(why))
        self.assertNotIn("TIMELINE.md", policy.inspect(self.root, scope).selected)
        shared = private.build_timeline(for_sync=True).read_text(encoding="utf8")
        self.assertNotIn(prefix, shared)
        self.assertNotIn(policy.TIMELINE_LOCAL_MARK, shared)
        self.assertIn("正文保留在本机", shared)
        self.assertEqual(day.read_bytes(), text.encode())

        top = self.root.parent / "sample"
        top.mkdir()
        project = {"name": "sample", "path": str(top), "top": str(top)}
        pid, shard = registry.pid_of(registry.identity_of(project))
        pdir = registry.project_dir_of(pid, shard)
        profile = pdir / "profile.md"
        summary = self.root / "registry/index/summary.md"
        with mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "host_key", return_value="lab"):
            self.assertTrue(registry.register_event("note", project=project, note=text, purpose=text))
            self.assertTrue(registry.register_event("note", project=project, note="ordinary project detail"))
            self.assertNotIn(prefix.encode(), profile.read_bytes())
            self.assertIn("ordinary project detail", profile.read_text(encoding="utf8"))
            events = next(pdir.glob("events-*.jsonl"))
            original = events.read_bytes()
            self.assertIn(prefix.encode(), original)
            # 重建既有派生视图，并保留完整事件供本机查询。
            profile.write_bytes(b"old generated view\n")
            self.assertEqual(registry.rebuild()["failed"], 0)
            self.assertIn(prefix, registry.render_profile(pid, pdir, full=True, local=True))
            for doc in (profile, summary):
                contents = doc.read_text(encoding="utf8")
                self.assertIn("内容保留在本机", contents)
                self.assertNotIn(prefix, contents)
            self.assertIn("ordinary project detail", profile.read_text(encoding="utf8"))
            self.assertEqual(events.read_bytes(), original)
        plan = policy.inspect(self.root, scope)
        for path in (timeline, profile, summary):
            self.assertIn(path.relative_to(self.root).as_posix(), plan.selected)
        for path in (events, pdir / "project.json", day):
            self.assertNotIn(path.relative_to(self.root).as_posix(), plan.selected)
        self.assertTrue(policy.commit(self.root, plan, "reviewed views")["ok"])
        self.assertTrue(policy.push(self.root, scope)["pushed"])
        for path in (timeline, profile, summary):
            actual = self.git("show", "main:" + path.relative_to(self.root).as_posix(), cwd=self.remote)
            self.assertNotIn(prefix, actual)
            self.assertNotIn("qa@example.invalid", actual)
        self.assertEqual(events.read_bytes(), original)

        # 收件端不能因只收到摘要而把空的项目事实覆写回来源端。
        reader = self.root.parent / "view-reader"
        self.git("clone", "--quiet", str(self.remote), str(reader))
        index = reader / "registry/index"
        folder = reader / pdir.relative_to(self.root)
        view = folder / "profile.md"
        snapshots = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in [view, *index.glob("*")] if p.is_file()}
        with mock.patch.dict(os.environ, {"AUTO_SKILLS_REGISTRY_DIR": str(reader / "registry")}), \
                mock.patch.object(registry, "host_key", return_value="reader"):
            listed = registry.list_projects()
            found = registry.find_projects("sample")
            self.assertEqual(len(listed), 1)
            self.assertEqual(len(found), 1)
            for entry in (listed[0], found[0]):
                self.assertTrue(entry["summary_only"])
                self.assertEqual((entry["name"], entry["pid"], entry["path"], entry["purpose"]),
                                 ("sample", pid, "", ""))
            local = registry.render_profile(pid, folder, full=True, local=True)
            self.assertIn("仅有共享摘要", local)
            self.assertIn("ordinary project detail", local)
            self.assertNotIn(prefix, local)
            ok, info = registry.doctor()
            self.assertTrue(ok, info)
            self.assertIn("仅有共享摘要", "\n".join(info))
            for _ in range(2):
                report = registry.rebuild()
                self.assertEqual((report["failed"], report["projects"], report["partial_projects"]), (0, 0, 1))
                self.assertTrue(report["index_preserved"])
                self.assertIn("rebuild", report["hint"])
                self.assertFalse((folder / "project.json").exists())
                self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in snapshots}, snapshots)
                self.assertFalse(policy.inspect(reader, scope).selected)

    def test_summary_only_registration_rotation_receipts_and_complete_source(self):
        self.initialize()
        sender = self.root.parent / "sender-registry"
        source = self.root.parent / "sender-checkout"
        source.mkdir()
        project = dict(name="original-" + "长项目名" * 10, path=str(source), top=str(source),
                       remote_normalized="example.invalid/team/fixture")
        pid, shard = registry.pid_of(registry.identity_of(project))
        base = f"registry/projects/{shard}/{pid}/"
        view = base + "profile.md"
        catalog = "registry/index/projects-sender.jsonl"
        complete = (base + "project.json", base + "events-sender.jsonl")
        with mock.patch.dict(os.environ, {"AUTO_SKILLS_REGISTRY_DIR": str(sender)}), \
                mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "host_key", return_value="sender"):
            self.assertTrue(registry.register_event("note", project=project, note="source detail"))
            records = {rel: (sender / rel.removeprefix("registry/")).read_text(encoding="utf8")
                       for rel in (view, catalog, *complete)}
        self.advance_remote({rel: records[rel] for rel in (view, catalog)})
        self.assertTrue(policy.pull(self.root, self.scope)["ok"])
        checkouts = self.root.parent / "reader-checkout"
        checkouts.mkdir()
        received = dict(project, name="local-label", path=str(checkouts), top=str(checkouts))
        folder = self.root / base
        snapshots = {rel: (self.root / rel).read_bytes() for rel in (view, catalog)}
        active = folder / "events-v2+reader.jsonl"
        with mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "host_key", return_value="reader"):
            self.assertTrue(registry.register_event("note", project=received, note="first local detail"))
            with mock.patch.dict(os.environ, {"AUTO_SKILLS_REGISTRY_ROTATE_BYTES": "1"}):
                self.assertTrue(registry.register_event("note", project=received, note="second local detail"))
            archive = next((folder / "history/reader").glob("events-*.jsonl"))
            for path in (active, archive):
                self.assertIs(json.loads(path.read_bytes())["summary_only"], True)
            self.assertEqual(set(policy.inspect(self.root, self.scope).selected),
                             {path.relative_to(self.root).as_posix() for path in (active, archive)})
            self.assertEqual(registry.rebuild()["partial_projects"], 1)
            row = registry.list_projects()[0]
            self.assertTrue(row["summary_only"])
            self.assertEqual(row["name"], project["name"])
            with contextlib.redirect_stdout(io.StringIO()) as listing:
                self.assertEqual(registry.main(["list"]), 0)
            self.assertIn(project["name"][:30] + "（仅共享摘要）", listing.getvalue())
            self.assertEqual(Path(row["path"]), checkouts)
            self.assertTrue(sync.sync_private_evolution(notify=False))
            latest = json.loads(active.read_bytes().splitlines()[-1])
            self.assertEqual(latest["stage"], "push")
            self.assertNotIn("summary_only", latest)
            self.assertEqual(registry.rebuild()["partial_projects"], 1)
            self.assertFalse(policy.inspect(self.root, self.scope).selected)
            self.assertTrue(registry.doctor()[0])
            self.assertEqual({rel: (self.root / rel).read_bytes() for rel in snapshots}, snapshots)
            self.assertFalse((folder / "project.json").exists())

        third = self.root.parent / "third"
        self.git("clone", "--quiet", str(self.remote), str(third))
        with mock.patch.dict(os.environ, {"AUTO_SKILLS_REGISTRY_DIR": str(third / "registry")}), \
                mock.patch.object(registry, "host_key", return_value="third"):
            self.assertTrue(registry.doctor()[0])
            self.assertEqual(registry.rebuild()["partial_projects"], 1)
            self.assertTrue(registry.list_projects()[0]["summary_only"])
            self.assertFalse(policy.inspect(third, self.scope).selected)
            local = registry.render_profile(pid, third / base, full=True, local=True)
            for text in ("仅有共享摘要", "source detail", "first local detail", "second local detail"):
                self.assertIn(text, local)
            # 来源端补齐真实快照和事件后恢复常规重建，不再依赖临时摘要。
            self.git("pull", "--ff-only", cwd=self.root.parent / "publisher")
            self.advance_remote({rel: records[rel] for rel in complete})
            self.assertTrue(policy.pull(third, self.scope)["ok"])
            report = registry.rebuild()
            self.assertEqual((report["failed"], report["projects"]), (0, 1))
            self.assertFalse(report.get("partial_projects"))
            self.assertFalse(registry.list_projects()[0].get("summary_only"))
            text = (third / view).read_text(encoding="utf8")
            for label in ("source detail", "first local detail", "second local detail"):
                self.assertIn(label, text)

    def _shared_fixture(self):
        source = self.root.parent / "source"
        top = self.root.parent / "sample"
        top.mkdir()
        project = {"name": "sample", "path": str(top), "top": str(top)}
        pid, shard = registry.pid_of(registry.identity_of(project))
        with mock.patch.dict(os.environ, {"AUTO_SKILLS_REGISTRY_DIR": str(source)}), \
                mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "host_key", return_value="sender"):
            self.assertTrue(registry.register_event("note", project=project, note="ordinary detail"))
            original = (registry.project_dir_of(pid, shard) / "profile.md").read_bytes()
        rel = f"registry/projects/{shard}/{pid}/profile.md"
        view = self.put(rel, original)
        item = {"pid": pid, "name": "sample", "at": registry.now_iso(), "shard": shard}
        index = self.put("registry/index/projects-sender.jsonl", json.dumps(item) + "\n")
        self.assertTrue(registry._SharedProfiles().read(view.parent))
        return project, item, view, index

    def test_summary_only_binding_failure_does_not_retry_persisted_event(self):
        project, item, view, _ = self._shared_fixture()
        pid = item["pid"]
        active = view.parent / "events-v2+reader.jsonl"
        secret = "synthetic-private-failure"
        with mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "host_key", return_value="reader"):
            with mock.patch.object(registry, "_remember_binding", side_effect=PermissionError(secret)) as remember, \
                    contextlib.redirect_stderr(io.StringIO()) as warning:
                for _attempt in range(2):
                    if registry.register_event("note", project=project, note="persist exactly once"):
                        break
                remember.assert_called_once()
            self.assertEqual(len(active.read_bytes().splitlines()), 1)
            self.assertEqual(json.loads(active.read_bytes())["note"], "persist exactly once")
            self.assertIn("无需重复登记", warning.getvalue())
            self.assertNotIn(secret, warning.getvalue())
            self.assertNotIn(secret, (registry.registry_dir() / ".errors-reader.log").read_text(encoding="utf8"))
            ok, details = registry.doctor()
            self.assertTrue(ok, details)
            self.assertIn("本机路径映射未写入", "\n".join(details))
            self.assertTrue(registry.register_event("note", project=project, note="next event"))
            self.assertEqual(len(active.read_bytes().splitlines()), 2)
            binding = registry._binding_file(pid)
            saved = binding.read_bytes()
            original = active.read_bytes()
            with contextlib.redirect_stderr(io.StringIO()):
                binding.write_bytes(b"{damaged")
                self.assertFalse(registry.register_event("note", project=project, note="must not land"))
                self.assertEqual(active.read_bytes(), original)
                self.assertEqual(binding.read_bytes(), b"{damaged")
                binding.write_bytes(saved)
                active.write_bytes(original + b"{incomplete")
                self.assertFalse(registry.register_event("note", project=project, note="still blocked"))
                self.assertEqual(active.read_bytes(), original + b"{incomplete")
                self.assertEqual(binding.read_bytes(), saved)

    def test_partial_summary_rejects_mismatched_indexes_and_damaged_sources(self):
        _, item, view, index = self._shared_fixture()
        pid, shard, original = item["pid"], item["shard"], view.read_bytes()
        different = "f" * 10 if pid != "f" * 10 else "a" * 10

        def rejected():
            before = {f: f.read_bytes() for f in (view, index)}
            self.assertIsNone(registry._SharedProfiles().read(view.parent))
            report = registry.rebuild()
            self.assertEqual(report["failed"], 1, report)
            self.assertFalse(report.get("partial_projects"))
            self.assertEqual({f: f.read_bytes() for f in before}, before)
            for row in registry.list_projects():
                self.assertFalse(row.get("summary_only"))
            self.assertFalse((view.parent / "project.json").exists())

        for data in (dict(item, pid=different), dict(item, shard="abc"), dict(item, name="other"),
                     dict(item, at="unverified"), dict(item, extra=True)):
            index.write_text(json.dumps(data) + "\n", encoding="utf8")
            rejected()
        index.write_text(json.dumps(item) + "\n" + json.dumps(dict(item, name="conflict")) + "\n",
                         encoding="utf8")
        rejected()
        index.write_text(json.dumps(item) + "\n", encoding="utf8")
        for data in (original.replace(pid.encode(), different.encode(), 1),
                     original.replace(("project:" + pid).encode(), ("project:" + different).encode()),
                     original[:100], original + b"tester@example.invalid\n", original + b"\xff"):
            view.write_bytes(data)
            rejected()
        view.write_bytes(original)
        link = self.root.parent / "shared-view"
        os.link(view, link)
        rejected()
        link.unlink()
        record = self.put(f"registry/.local/projects/{pid}.json", "{}\n")
        rejected()
        record.unlink()
        row = {"pid": pid, "at": registry.now_iso(), "machine": {"host": "reader", "os": "fixture"},
               "v": registry.SCHEMA_VERSION, "stage": "note", "summary_only": True, "note": "local"}
        active = view.parent / "events-v2+reader.jsonl"
        for data in (dict(row, pid=different), dict(row, summary_only=1),
                     dict(row, machine={"host": "wrong"}), dict(row, at="invalid"), dict(row, stage="unknown")):
            active.write_text(json.dumps(data) + "\n", encoding="utf8")
            rejected()
            self.assertFalse(registry.doctor()[0])
        active.write_text(json.dumps(row) + "\n", encoding="utf8")
        archive = self.put(f"registry/projects/{shard}/{pid}/history/reader/events-202601.jsonl",
                           json.dumps(dict(row, pid=different)) + "\n")
        self.assertFalse(registry.doctor()[0])
        self.assertTrue(registry.rebuild()["failed"])
        self.assertNotIn("project.json", {p.name for p in view.parent.iterdir()})
        archive.unlink()
        archive.parent.rmdir()
        archive.parent.parent.rmdir()
        # 占位、损坏、错 PID 或只到了一半的来源，均不能把追加事件当作完整历史。
        snapshot = view.parent / "project.json"
        for raw in (b"{}", b"\xff", json.dumps({"pid": different}).encode(),
                    json.dumps({"pid": pid, "identity": "project:" + pid, "names": ["sample"]}).encode()):
            snapshot.write_bytes(raw)
            self.assertFalse(registry.doctor()[0])
            self.assertTrue(registry.rebuild()["failed"])
            self.assertEqual((snapshot.read_bytes(), view.read_bytes()), (raw, original))
        primary = view.parent / "events-sender.jsonl"
        wrong = dict(row, machine={"host": "sender"}, pid=different)
        del wrong["summary_only"]
        primary.write_text(json.dumps(wrong) + "\n", encoding="utf8")
        self.assertFalse(registry.doctor()[0])
        self.assertTrue(registry.rebuild()["failed"])
        self.assertEqual(view.read_bytes(), original)
        primary.unlink()
        active.unlink()
        damaged = self.put(f"registry/projects/{shard}/{pid}/project.json", b"\xff")
        self.assertFalse(registry.doctor()[0])
        self.assertTrue(registry.rebuild()["failed"])
        self.assertEqual(damaged.read_bytes(), b"\xff")
        self.assertEqual(view.read_bytes(), original)

    def test_explicit_init_preserves_existing_documents(self):
        self.initialize()
        self.put("PROJECT.md", "committed notes\n")
        self.put(".gitignore", "existing\n")
        self.manual("existing documents")
        self.git("push", "origin", "main")
        original = self.git("rev-parse", "HEAD")
        self.put("PROJECT.md", "user typed an edit\n")
        self.put("TIMELINE.md", "untracked document\n")
        self.put(".gitignore", "working copy\n")
        self.put("README.md", "partial user selection\n")
        self.git("add", "README.md")
        self.put("README.md", "later local edit\n")
        with mock.patch.object(private, "gh_available", side_effect=AssertionError("already configured")):
            result = private.init(consent=True)
        self.assertTrue(result.get("pushed"), result)
        self.assertEqual(result["preserved_documents"], 3)
        self.assertEqual(self.git("rev-parse", "origin/main"), original)
        self.assertEqual((self.root / "PROJECT.md").read_bytes(), b"user typed an edit\n")
        self.assertEqual((self.root / "TIMELINE.md").read_bytes(), b"untracked document\n")
        self.assertEqual((self.root / ".gitignore").read_bytes(), b"working copy\n")
        self.assertEqual(self.git("show", ":README.md"), "partial user selection")
        self.assertEqual((self.root / "README.md").read_bytes(), b"later local edit\n")

    def test_init_preserves_committed_edits_under_generated_headings_and_is_idempotent(self):
        self.initialize()
        first = private.init(consent=True)
        self.assertTrue(first.get("pushed"), first)
        docs = (self.root / "PROJECT.md", self.root / "TIMELINE.md")
        for doc in docs:
            self.assertIn("自动生成", doc.read_text(encoding="utf-8"))
            with doc.open("ab") as f:
                f.write(b"\nmanual-curation\n")
        self.manual("reviewed documentation")
        expected = self.git("rev-parse", "HEAD")
        originals = [(p.read_bytes(), p.stat().st_mtime_ns) for p in docs]
        with mock.patch.object(private, "gh_available", side_effect=AssertionError("already bound")):
            for _ in range(2):
                result = private.init(consent=True)
                self.assertTrue(result["pushed"], result)
                self.assertFalse(result["committed"])
                self.assertEqual(result["preserved_entries"], 2)
                self.assertIn("private_repo.py project", result["rebuild_hint"])
                self.assertIn("timeline --for-sync", result["rebuild_hint"])
                self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in docs], originals)
                self.assertEqual(self.git("rev-parse", "HEAD"), expected)
                self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), expected)
        # 仅显式重建才可替换原件，并再次检查目标是否在此期间被编辑。
        original = private._skill_one_liner

        def simultaneous_edit():
            with docs[0].open("ab") as stream:
                stream.write(b"later-edit\n")
            return original()

        with mock.patch.object(private, "_skill_one_liner", simultaneous_edit), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(private.build_project())
        self.assertEqual(docs[0].read_bytes(), originals[0][0] + b"later-edit\n")
        self.assertFalse(list(self.root.glob(".doc-*.tmp")))
        self.assertTrue(private.build_project())
        self.assertTrue(private.build_timeline())
        self.assertTrue(all(b"manual-curation" not in p.read_bytes() for p in docs))
        self.assertEqual(self.git("rev-parse", "HEAD"), expected)

    def test_init_checks_previously_absent_origin_and_rechecks_scope_before_push(self):
        self.git("init", "--bare", "-b", "main", str(self.remote))
        self.git("init", "-b", "main")
        stage = private.stage_and_commit

        def add_origin(*args, **kwargs):
            result = stage(*args, **kwargs)
            self.git("remote", "add", "origin", str(self.remote))
            return result

        def change_scope(*args, **kwargs):
            result = stage(*args, **kwargs)
            self.put("memory/config.yaml", "sync:\n  enabled: true\n")
            return result

        with mock.patch.object(private, "gh_available", side_effect=AssertionError("create")), \
                mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("contact")):
            for change, code in ((add_origin, "target-changed"), (change_scope, "scope-changed")):
                with mock.patch.object(private, "stage_and_commit", change):
                    result = private.init(consent=True)
                self.assertEqual(result["reason"], code, result)
                self.assertFalse(result["created"] or result["pushed"])
                self.assertEqual(result["committed"], change == add_origin)
                self.assertFalse(self.git("branch", "--list", "main", cwd=self.remote))
        self.assertTrue(self.git("rev-parse", "HEAD"))
        self.assertTrue((self.root / "memory/config.yaml").is_file())

    def test_init_never_replaces_new_files_or_stages_a_concurrent_edit(self):
        self.initialize()
        original = self.git("rev-parse", "HEAD")
        publish = private._publish_temp
        project = self.root / "PROJECT.md"
        timeline = self.root / "TIMELINE.md"

        def publish_late(temp, target, *, replace):
            if target == project:
                self.assertFalse(replace)
                self.put("PROJECT.md", "editor created this\n")
            return publish(temp, target, replace=replace)

        with mock.patch.object(private, "_publish_temp", publish_late), \
                contextlib.redirect_stderr(io.StringIO()):
            result = private.init(consent=True)
        self.assertEqual(result.get("reason"), "target-changed", result)
        self.assertEqual(project.read_bytes(), b"editor created this\n")
        self.assertFalse(list(self.root.glob(".doc-*.tmp")))
        stage = private.stage_and_commit

        def edit_before_stage(*args, **kwargs):
            with timeline.open("ab") as f:
                f.write(b"later manual edit\n")
            return stage(*args, **kwargs)

        with mock.patch.object(private, "stage_and_commit", edit_before_stage):
            result = private.init(consent=True)
        self.assertEqual(result.get("reason"), "target-changed", result)
        self.assertTrue(timeline.read_bytes().endswith(b"later manual edit\n"))
        self.assertEqual(project.read_bytes(), b"editor created this\n")
        self.assertFalse(self.git("diff", "--cached", "--name-only"))
        self.assertEqual(self.git("rev-parse", "HEAD"), original)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), original)

    def test_timeline_for_sync_builds_local_file_only_and_protects_invalid_settings(self):
        self.initialize()
        head = self.git("rev-parse", "HEAD")
        self.put("memory/daily/2026-01-22.md", "# 2026-01-22\n\n[09:00] local-diary-only\n")
        cfg = self.put("memory/config.yaml", "sync:\n  enabled: false\n")
        timeline = self.root / "TIMELINE.md"

        def run(*args):
            return subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "private_repo.py"), *args],
                                  cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=60)

        original = run("timeline")
        self.assertEqual(original.returncode, 0, original.stderr)
        self.assertIn("local-diary-only", timeline.read_text(encoding="utf-8"))
        self.assertEqual(policy.payload_reason("TIMELINE.md", timeline.read_bytes(), self.scope), "timeline-local")
        legacy = self.put("memory/TIMELINE.md", "legacy text\n")
        expected = {path.relative_to(self.root) for path in self.root.rglob("*")}
        result = run("timeline", "--for-sync")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("未提交或上传", result.stdout)
        self.assertIn("--plan", result.stdout)
        self.assertNotIn(str(self.root), result.stdout + result.stderr)
        self.assertNotIn("local-diary-only", timeline.read_text(encoding="utf-8"))
        self.assertIsNone(policy.payload_reason("TIMELINE.md", timeline.read_bytes(), self.scope))
        self.assertEqual(legacy.read_bytes(), b"legacy text\n")
        self.assertEqual({path.relative_to(self.root) for path in self.root.rglob("*")}, expected)
        self.assertFalse(self.git("diff", "--cached", "--name-only"))
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), head)
        self.assertIn("timeline --for-sync", run("--help").stdout)
        snapshot = timeline.read_bytes(), timeline.stat().st_mtime_ns
        self.assertEqual(run("timeline", "--for-sync", "--yes").returncode, 2)
        cfg.write_bytes(b"sync:\n  enabled: true\n  enabled: false\n")
        self.assertEqual(run("timeline", "--for-sync").returncode, 1)
        self.assertEqual(private.init(consent=True)["reason"], "memory-config-invalid")
        preview = run("init", "--dry-run")
        self.assertEqual(preview.returncode, 1)
        self.assertEqual(json.loads(preview.stdout)["reason"], "memory-config-invalid")
        self.assertNotIn("plan", json.loads(preview.stdout))
        self.assertFalse(preview.stderr)
        self.assertNotIn(str(self.root), preview.stdout)
        cfg.write_bytes(b"sync:\n  enabled: false\n")
        broken = self.put("config.yaml", "private_sync: [\n")
        self.assertEqual(run("timeline", "--for-sync").returncode, 1)
        self.assertIn(private.init(consent=True)["reason"], ("config-invalid", "config-dependency"))
        rejected = private.init(dry_run=True)
        self.assertIn(rejected["reason"], ("config-invalid", "config-dependency"))
        self.assertNotIn("plan", rejected)
        self.assertEqual(broken.read_bytes(), b"private_sync: [\n")
        self.assertEqual((timeline.read_bytes(), timeline.stat().st_mtime_ns), snapshot)
        broken.unlink()
        read_days = private._ledger_days

        def change_setting(*args, **kwargs):
            cfg.write_bytes(b"sync:\n  enabled: true\n")
            return read_days(*args, **kwargs)

        with mock.patch.object(private, "_ledger_days", change_setting), \
                mock.patch.object(policy, "_git", side_effect=AssertionError("no Git")), \
                mock.patch.object(private, "_run", side_effect=AssertionError("no subprocess")), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(private._cli(["timeline", "--for-sync"]), 1)
        self.assertIn("scope-changed", stderr.getvalue())
        self.assertEqual((timeline.read_bytes(), timeline.stat().st_mtime_ns), snapshot)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), head)

    def test_new_machine_previews_blocked_incoming_legacy_history(self):
        self.initialize(False)
        old = self.advance_remote({"journal/ops-old.jsonl": "older local activity\n",
                                   "README.md": "sample\n"})
        self.assertFalse(sync.pull_private_evolution())
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), old)
        with mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("online")):
            rc, result = self.preview("--plan")
            self.assertEqual(rc, 0)
            self.assertEqual(result["pending_commits"], 0)
            self.assertEqual(result["incoming_commits"], 1)
            self.assertEqual(result["incoming_reasons"], {"legacy-journal": 1})
            self.assertTrue(result["incoming_blocked"])
            self.assertFalse(result["auto_ready"])
            text = io.StringIO()
            with contextlib.redirect_stdout(text):
                self.assertEqual(sync.print_status(), 0)
            self.assertIn("op_journal.py --tail", text.getvalue())
            self.assertNotIn("ops-old", text.getvalue())
            self.put("PROJECT.md", "my new document\n")
            self.assertFalse(sync.sync_private_evolution(notify=False))
        self.assertFalse(policy._reference(self.root, "HEAD"))
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), old)
        self.assertFalse((self.root / "README.md").exists())

    def test_handoff_opt_in_only_top_level(self):
        self.put("config.yaml", "private_sync:\n  sync_handoffs: true\n")
        opts = policy.load_scope(self.root) if HAS_YAML else policy.Scope(sync_handoffs=True)
        self.assertTrue(opts.sync_handoffs)
        self.initialize()
        allowed = "handoffs/开发交接 [2].md"
        self.put(allowed, "# 当前任务\n请检查构建结果。")
        for rel in ("handoffs/nested/note.md", "handoffs/notes.txt", "handoffs/.temp.md",
                    "handoffs/attachments/ref.md", "handoffs/raw-prompt.md"):
            self.put(rel)
        self.put("handoffs/unfinished.md", "## 原始提示词\nplaceholder")
        self.put("handoffs/binary.md", b"\x00fixture")
        plan = policy.inspect(self.root, opts)
        self.assertEqual(list(plan.selected), [allowed])
        self.assertEqual(plan.excluded["raw-prompt"], 2)
        self.assertEqual(plan.excluded["binary"], 1)
        self.assertEqual(plan.report()["categories"], {"handoffs": 1})
        self.assertEqual(policy.inspect(self.root, self.scope).selected, {})

    def test_first_init_and_retry_keep_user_state(self):
        self.git("init", "-b", "main")
        self.put("secrets/fixture.txt", "staged fixture\n")
        self.git("add", "secrets/fixture.txt")
        self.put("secrets/fixture.txt", "working fixture\n")
        self.put("custom_skills/fixture/SKILL.md", "unrelated\n")
        first = vault.init_evolution_structure(private_remote=str(self.remote))
        self.assertEqual(first["status"], "ready", first)
        self.assertNotIn(str(self.remote), first["git_status"])
        included = {".gitignore", "README.md"}
        profile = "profile/user_habits.yaml"
        self.assertTrue((self.root / profile).is_file())
        if HAS_YAML:
            included.add(profile)
        else:
            self.assertEqual(policy.payload_reason(profile, (self.root / profile).read_bytes()),
                             "validator-missing")
        self.assertEqual(set(self.git("ls-tree", "-r", "--name-only", "HEAD").splitlines()), included)
        self.assertEqual(self.git("show", ":secrets/fixture.txt"), "staged fixture")
        self.assertEqual((self.root / "secrets/fixture.txt").read_text(), "working fixture\n")
        self.assertFalse(self.remote.exists())
        cfg = {"version": "2.0", "enabled": False, "sync_mode": "online_api",
               "vault_path": "", "online_url": "https://example.invalid/docs",
               "sync_folders": ["custom"], "tag_filter": ["#review"], "future": [1]}
        config = self.put("obsidian_sync/config.json", json.dumps(cfg))
        before = (config.read_bytes(), config.stat().st_mtime_ns)
        self.put("README.md", "manual edit\n")
        self.git("add", "README.md")
        old = self.git("rev-parse", "HEAD")
        original_index = (self.root / ".git/index").read_bytes()
        with mock.patch.object(bridge, "auto_detect_obsidian_env",
                               side_effect=AssertionError("unexpected reset")):
            result = vault.init_evolution_structure()
        self.assertEqual(result["status"], "ready", result)
        self.assertEqual(original_index, (self.root / ".git/index").read_bytes())
        self.assertEqual((config.read_bytes(), config.stat().st_mtime_ns), before)
        self.assertEqual(self.git("rev-parse", "HEAD"), old)
        self.assertEqual(self.git("remote", "get-url", "origin"), str(self.remote))
        self.assertEqual(self.git("show", ":README.md"), "manual edit")
        second = vault.init_evolution_structure(online_url="https://example.invalid/new")
        self.assertEqual(second["status"], "ready", second)
        changed = json.loads(config.read_text(encoding="utf-8"))
        for k in ("enabled", "sync_folders", "tag_filter", "future", "vault_path"):
            self.assertEqual(changed[k], cfg[k], k)
        self.assertEqual(changed["online_url"], "https://example.invalid/new")
        self.assertEqual(changed["sync_mode"], "online_api")
        with mock.patch.object(bridge, "auto_detect_obsidian_env", side_effect=OSError("fixture")):
            self.assertEqual(vault.init_evolution_structure(obsidian_path="missing")["status"],
                             "incomplete")
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), changed)

    def test_ambiguous_local_config_is_not_used_or_rewritten(self):
        import pull_persona_traits as traits

        location = "obsidian_sync/config.json"
        marker = "PRIVATE_LOCAL_DOC"
        damaged = ('{"vault_path":"old","vault_path":"PRIVATE_LOCAL_DOC"}',
                   '{"vault_path":"PRIVATE_LOCAL_DOC","option":1e500}',
                   '{"vault_path":["PRIVATE_LOCAL_DOC"]}')
        for text in damaged:
            with self.subTest(text=text):
                config = self.put(location, text)
                before = (config.read_bytes(), config.stat().st_mtime_ns)
                log = io.StringIO()
                with mock.patch.object(traits, "EVOLUTION_DIR", self.root), \
                        mock.patch.object(traits, "SYNC_CFG", config), \
                        contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                    with self.assertRaises(ValueError) as exc:
                        traits.resolve_kb_path()
                    status = vault.check_evolution_status()
                    self.assertEqual(status["error"], "invalid-obsidian-config")
                    with self.assertRaises(ValueError):
                        bridge.load_config()
                    self.assertFalse(bridge.save_config({"vault_path": "other"}))
                self.assertNotIn(marker, log.getvalue() + str(exc.exception) + str(status))
                self.assertEqual(before, (config.read_bytes(), config.stat().st_mtime_ns))
        saved = self.put(location, b'\xef\xbb\xbf{"vault_path":"valid","enabled":false}')
        self.assertEqual(bridge.load_config()["vault_path"], "valid")
        self.assertTrue(saved.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_incomplete_config_remains_intact(self):
        path = self.put("obsidian_sync/config.json", "{malformed")
        state = vault.init_evolution_structure()
        self.assertEqual(state["status"], "incomplete")
        self.assertFalse(state["obsidian_config_ok"])
        self.assertEqual(path.read_text(), "{malformed")
        with self.assertRaises(ValueError):
            bridge.load_config()
        self.assertEqual(path.read_text(), "{malformed")
        self.assertNotIn("obsidian_sync/", self.git("ls-tree", "-r", "--name-only", "HEAD"))

    def test_fresh_install_is_explicit(self):
        missing = self.root / "absent"
        out = io.StringIO()
        with mock.patch.object(vault, "EVOLUTION_DIR", missing), \
                mock.patch.object(sys, "argv", ["init_evolution_vault.py"]), \
                contextlib.redirect_stdout(out):
            vault.main()
        self.assertFalse(json.loads(out.getvalue())["initialized"])
        self.assertFalse(missing.exists())
        with contextlib.redirect_stdout(io.StringIO()):
            bridge.print_bridge_status()
        self.assertFalse(bridge.CFG_PATH.parent.exists())

    def test_explicit_exclusion_reasons(self):
        for rel in ("stats/usage.jsonl.bak-round1-20260910", "project.md.orig", "other.rej",
                    "memory/MEMORY.md.tmp-example", "journal/ops-a.jsonl.autoskills.guard"):
            self.assertEqual(policy.path_reason(rel, self.scope), "runtime", rel)
        self.assertEqual(policy.path_reason("profile/persona_girlfriend.json", self.scope),
                         "derived-cache")
        self.assertEqual(policy.path_reason("custom_skills/registry.json", self.scope),
                         "generated-index")
        self.assertEqual(policy.path_reason("handoffs/archive-set/document.md",
                                           policy.Scope(sync_handoffs=True)), "handoff-artifact")

    def test_pull_fast_forward_preserves_other_staged_and_ignored(self):
        self.initialize()
        self.put("secrets/local-fixture.txt", "staged")
        self.git("add", "secrets/local-fixture.txt")
        self.put("secrets/local-fixture.txt", "working")
        if HAS_YAML:
            self.put("config.yaml", "private_sync:\n  sync_journal: false\n")
        else:
            self.put("obsidian_sync/config.json", "{}\n")
        incoming = self.advance_remote({"PROJECT.md": "remote version\n"})
        self.assertTrue(sync.pull_private_evolution(), sync._AUTO_SYNC_STATE)
        self.assertEqual(self.git("rev-parse", "HEAD"), incoming)
        self.assertEqual((self.root / "PROJECT.md").read_text(), "remote version\n")
        self.assertEqual(self.git("show", ":secrets/local-fixture.txt"), "staged")
        self.assertEqual((self.root / "secrets/local-fixture.txt").read_text(), "working")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "secrets/local-fixture.txt")
        self.assertEqual(self.git("stash", "list"), "")
        self.assertTrue(sync.pull_private_evolution())

    def test_pull_blocks_private_history_without_changing_originals(self):
        self.initialize()
        self.put("secrets/existing.txt", "keep local")
        cfg = self.put("config.yaml" if HAS_YAML else "memory/config.yaml",
                       "private_sync:\n  auto_push: false\n")
        self.put("README.md", "user staged")
        self.git("add", "README.md")
        original = self.git("rev-parse", "HEAD")
        idx = (self.root / ".git/index").read_bytes()
        self.advance_remote({"secrets/existing.txt": "remote copy", "config.yaml": "other: value\n"})
        self.advance_remote({"secrets/existing.txt": None, "config.yaml": None,
                             "PROJECT.md": "later safe version"})
        self.assertFalse(sync.pull_private_evolution())
        self.assertIn("local-private", sync._AUTO_SYNC_STATE)
        self.assertIn("local-config", sync._AUTO_SYNC_STATE)
        self.assertEqual(self.git("rev-parse", "HEAD"), original)
        self.assertEqual((self.root / ".git/index").read_bytes(), idx)
        self.assertEqual(self.git("show", ":README.md"), "user staged")
        self.assertEqual((self.root / "secrets/existing.txt").read_text(), "keep local")
        self.assertEqual(cfg.read_text(), "private_sync:\n  auto_push: false\n")
        self.assertFalse((self.root / "PROJECT.md").exists())

    def test_pull_stops_at_local_conflict_and_divergence(self):
        self.initialize()
        self.put("README.md", "local edit")
        self.advance_remote({"README.md": "different remote edit"})
        result = policy.pull(self.root, self.scope)
        self.assertEqual(result["reason"], "local-file-changed", result)
        self.assertEqual((self.root / "README.md").read_text(), "local edit")
        self.manual("local change")
        original = self.git("rev-parse", "HEAD")
        result = policy.pull(self.root, self.scope)
        self.assertEqual(result.get("history_reasons"), {"remote-diverged": 1}, result)
        self.assertEqual(self.git("rev-parse", "HEAD"), original)
        self.assertEqual(self.git("stash", "list"), "")

    def test_pull_unborn_repository_requires_safe_paths(self):
        self.initialize(False)
        self.advance_remote({"PROJECT.md": "first version"})
        output = policy.pull(self.root, self.scope)
        self.assertTrue(output["ok"], output)
        self.assertEqual((self.root / "PROJECT.md").read_text(), "first version")
        self.put(".git/info/exclude", "TIMELINE.md\n")
        self.put("TIMELINE.md", "existing local copy")
        self.advance_remote({"TIMELINE.md": "remote version"})
        result = policy.pull(self.root, self.scope)
        self.assertEqual(result["reason"], "local-file-exists", result)
        self.assertEqual((self.root / "TIMELINE.md").read_text(), "existing local copy")

    def test_strict_jsonl_retains_utf8_and_scans_each_record(self):
        rel = "stats/skill-usage-x.jsonl"
        valid = ('\ufeff{"label":"中文\u2028段落\u0085继续","seconds":1.5e-3}\r\n\n'
                 '{"stats":{"count":2}}').encode("utf-8")
        self.assertIsNone(policy.payload_reason(rel, valid))
        for event in (b'{"stats":{"n":1,"n":2}}', b'{"seconds":1e500}',
                      b'{"items":[0,-1e500]}', b'{"n":Infinity}', b'{"n":NaN}'):
            with self.subTest(event=event):
                self.assertEqual(policy.payload_reason(rel, valid + b"\n" + event), "invalid-record")
        with self.assertRaises(UnicodeError):
            policy._parse_row('{"n":1}'.encode("utf-16"))

    def test_payload_validation(self):
        note = "custom_skills/drawing/SKILL.md"
        self.assertIsNone(policy.payload_reason(note, "# 画图\n普通说明".encode()))
        for b in (b"\x00binary", b"\xff\xfeinvalid"):
            self.assertEqual(policy.payload_reason(note, b), "binary")
        self.assertEqual(policy.payload_reason("stats/skill-usage-x.jsonl",
                                               b'{"prompt":"test prompt"}\n'), "raw-prompt")
        self.assertEqual(policy.payload_reason("journal/v1/ops-x.jsonl", b'{"event":'), "invalid-record")
        self.assertEqual(policy.payload_reason("journal/v1/ops-x.jsonl",
                                               b'{"event":"repo.push","error":"diagnostic"}\n'),
                         "diagnostic")
        self.assertIsNotNone(policy.payload_reason(note, b"password=EXAMPLE_ONLY\n"))
        self.assertIsNone(policy.payload_reason("stats/skill-usage-x.jsonl",
                          b'{"query_len":15,"event":"route.dispatch","skills":["test"]}\n'))

    def _review_during_git(self, at, operation, decide):
        """在本地 Git 命令执行前发起真实审核，检查审核一直等到本机更新完成。"""
        import threading
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as WorkerTimeout
        import knowledge_entries as knowledge
        original = policy._git
        marker = self.root / "knowledge/.review.lock"
        started = threading.Event()
        attempts = []
        guarded = set()

        def review():
            started.set()
            try:
                return decide()["action"]
            except knowledge.KnowledgeError as exc:
                return exc.code

        def observed(root, cmd, *args, **kwargs):
            if cmd in ("fetch", "push", "ls-remote"):
                self.assertFalse(marker.exists(), cmd)
            if cmd in ("merge", "add", "commit", "update-index"):
                self.assertTrue(marker.exists(), cmd)
                guarded.add(cmd)
            if cmd == at and not attempts:
                attempts.append(pool.submit(review))
                self.assertTrue(started.wait(5))
                with self.assertRaises(WorkerTimeout):
                    attempts[0].result(timeout=.12)
            return original(root, cmd, *args, **kwargs)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with mock.patch.object(policy, "_git", observed):
                result = operation()
            self.assertEqual(len(attempts), 1, result)
            decision = attempts[0].result(timeout=12)
        self.assertFalse(marker.exists())
        self.assertEqual(guarded, {"merge"} if at == "merge" else {"add", "commit", "update-index"})
        self.assertTrue(result["ok"], result)
        return decision

    def test_knowledge_lock_pull_add_update_delete(self):
        import knowledge_entries as knowledge
        self.initialize()
        enabled = policy.Scope(sync_approved=True)
        store = knowledge.KnowledgeStore(self.root / "knowledge")
        text = "发布前运行项目回归并核对所有构建输出。"
        ident = store.propose(project="demo", title="本机待审", text=text)["id"]
        rel = "knowledge/approved/" + ident + ".json"
        marker = self.root / "knowledge/decisions" / (ident + ".json")
        expected = json.loads((self.root / "knowledge/pending" / (ident + ".json")).read_bytes())["digest"]

        def foreign_version(name):
            other = self.root.parent / name
            origin = knowledge.KnowledgeStore(other / "knowledge")
            item = origin.propose(project="demo", title=name, text=text)
            self.assertEqual(item["id"], ident)
            origin.transition("demo", ident, "approve")
            return (other / rel).read_text(encoding="utf-8")

        for version in ("first", "second", None):
            with self.subTest(version=version):
                body = foreign_version(version) if version else None
                remote = self.advance_remote({rel: body})
                action = "reject" if version == "first" else "revoke"
                decision = self._review_during_git(
                    "merge", lambda: policy.pull(self.root, enabled),
                    lambda: store.transition("demo", ident, action, expected_digest=expected))
                self.assertEqual(decision, "discarded_pending" if version == "first" else "stale_review")
                self.assertFalse(marker.exists())
                self.assertEqual(self.git("rev-parse", "HEAD"), remote)
                if body:
                    current = json.loads((self.root / rel).read_bytes())
                    self.assertEqual(current, json.loads(body))
                    expected = current["digest"]
                else:
                    self.assertFalse((self.root / rel).exists())

    def test_knowledge_lock_commit_and_reapproval(self):
        import knowledge_entries as knowledge
        self.initialize()
        enabled = policy.Scope(sync_approved=True)
        store = knowledge.KnowledgeStore(self.root / "knowledge")
        fields = dict(project="demo", title="独立审核", text="先检查项目输入并运行所有构建验证。")
        ident = store.propose(**fields)["id"]
        store.transition("demo", ident, "approve")
        rel = "knowledge/approved/" + ident + ".json"
        plan = policy.inspect(self.root, enabled)
        self.assertIn(rel, plan.selected)
        decision = self._review_during_git(
            "add", lambda: policy.commit(self.root, plan, "approved note"),
            lambda: store.transition("demo", ident, "revoke"))
        self.assertEqual(decision, "revoked")
        self.assertFalse((self.root / rel).exists())
        self.assertEqual(policy.preview(self.root, enabled)["history_reasons"], {"withdrawn": 1})
        self.assertFalse(policy.push(self.root, enabled)["pushed"])
        self.assertNotIn(rel, self.git("ls-tree", "-r", "--name-only", "origin/main"))

        def reopen():
            store.propose(**fields, reopen=True)
            return store.transition("demo", ident, "approve")

        plan = policy.inspect(self.root, enabled)
        self.assertEqual(plan.selected, {rel: None})
        decision = self._review_during_git(
            "commit", lambda: policy.commit(self.root, plan, "withdraw note"), reopen)
        self.assertEqual(decision, "approved")
        self.assertTrue((self.root / rel).is_file())
        self.assertNotIn(rel, self.git("ls-tree", "-r", "--name-only", "HEAD"))
        self.assertFalse(self.git("diff", "--cached", "--name-only"))
        self.assertEqual(policy.preview(self.root, enabled)["history_reasons"], {"approval-changed": 1})

    def test_knowledge_lock_unavailable_is_local_and_read_only_checks_stay_unlocked(self):
        import knowledge_entries as knowledge
        self.initialize()
        enabled = policy.Scope(sync_approved=True)
        folder = self.root / "knowledge"
        self.put("PROJECT.md", "local summary\n")
        with mock.patch.object(knowledge.KnowledgeStore, "_lock", side_effect=AssertionError("unrelated")):
            plan = policy.inspect(self.root, enabled)
            self.assertTrue(policy.commit(self.root, plan, "ordinary update")["committed"])
            self.assertTrue(policy.push(self.root, enabled)["pushed"])
            self.advance_remote({"TIMELINE.md": "day 1\n"})
            self.assertTrue(policy.pull(self.root, enabled)["ok"])
            self.assertFalse(folder.exists())

        store = knowledge.KnowledgeStore(folder)
        ident = store.propose(project="demo", title="检查", text="核对归档结果并运行回归。")["id"]
        store.transition("demo", ident, "approve")
        rel = "knowledge/approved/" + ident + ".json"
        initial = self.git("rev-parse", "HEAD")
        original = (self.root / rel).read_bytes()
        for failure, code in ((TimeoutError("fixture-private"), "knowledge-busy"),
                              (OSError("fixture-private"), "knowledge-lock-unavailable")):
            with mock.patch.object(knowledge.KnowledgeStore, "_lock", side_effect=failure) as lock:
                plan = policy.inspect(self.root, enabled)
                self.assertIn(rel, plan.selected)
                policy.preview(self.root, enabled)
                policy.explain(self.root, rel)
                lock.assert_not_called()
                result = policy.commit(self.root, plan, "approved note")
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], code)
                self.assertNotIn("fixture-private", str(result))
                with self.assertRaisesRegex(policy.PolicyError, "^" + code + "$"):
                    policy.stage(self.root, plan)
                self.assertEqual(self.git("rev-parse", "HEAD"), initial)
                self.assertFalse(self.git("diff", "--cached", "--name-only"))
                self.assertEqual((self.root / rel).read_bytes(), original)
        policy.stage(self.root, plan)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), rel)

    def test_reviewed_knowledge_round_trip(self):
        import knowledge_entries as knowledge
        self.initialize()
        reader = self.root.parent / "reader"
        self.git("clone", "--quiet", str(self.remote), str(reader))
        store = knowledge.KnowledgeStore(self.root / "knowledge")
        other = knowledge.KnowledgeStore(reader / "knowledge")
        fields = dict(project="demo", title="构建流程", text="合并前运行项目回归并检查结果。")
        entry = store.propose(**fields)
        ident = entry["id"]
        rel = "knowledge/approved/" + ident + ".json"
        self.put("config.yaml", "knowledge:\n  sync_approved: true\n")
        enabled = policy.load_scope(self.root) if HAS_YAML else policy.Scope(sync_approved=True)
        self.assertEqual(policy.inspect(self.root, enabled).selected, {})
        store.transition("demo", ident, "approve")
        self.assertFalse(policy.inspect(self.root, self.scope).selected)
        plan = policy.inspect(self.root, enabled)
        self.assertEqual(list(plan.selected), [rel], plan.report())
        self.assertTrue(policy.commit(self.root, plan, "approved note")["committed"])
        original_git = policy._git

        def network(root, cmd, *args, **kwargs):
            if cmd in ("push", "ls-remote"):
                self.assertFalse((root / "knowledge/.review.lock").exists(), cmd)
            return original_git(root, cmd, *args, **kwargs)

        with mock.patch.object(policy, "_git", network):
            result = policy.push(self.root, enabled)
        self.assertTrue(result["pushed"], result)
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "origin/main", "--", "knowledge"), rel)
        self.assertTrue(policy.pull(reader, enabled)["ok"])
        first = json.loads((reader / rel).read_bytes())
        self.assertEqual(first["version"], 2)
        self.assertEqual(first, json.loads((self.root / rel).read_bytes()))
        old = dict(first, version=1)
        del old["submission_id"]
        old["digest"] = knowledge._digest(old)
        self.assertIsNone(policy.payload_reason(rel, knowledge._json(old), enabled))
        for source in (store, other):
            self.assertEqual(source.propose(**fields)["action"], "duplicate")
        self.assertFalse(policy.inspect(self.root, enabled).selected)
        self.assertFalse(policy.inspect(reader, enabled).selected)
        store.transition("demo", ident, "revoke", expected_digest=first["digest"])
        plan = policy.inspect(self.root, enabled)
        self.assertEqual(plan.selected, {rel: None})
        self.assertTrue(policy.commit(self.root, plan, "withdraw note")["committed"])
        result = policy.push(self.root, enabled)
        self.assertTrue(result["pushed"], result)
        self.assertFalse(self.git("ls-tree", "-r", "--name-only", "origin/main", "--", "knowledge"))
        self.assertTrue((self.root / "knowledge/decisions" / (ident + ".json")).is_file())
        self.assertIn(rel, self.git("ls-tree", "-r", "--name-only", "origin/main^"))
        self.assertTrue(policy.pull(reader, enabled)["ok"])
        self.assertFalse((reader / rel).exists())
        self.assertFalse((reader / "knowledge/decisions").exists())
        self.assertEqual(store.propose(**fields)["action"], "revoked")
        self.assertEqual(store.propose(**fields, reopen=True)["id"], ident)
        # 同一内容在两台机器各自重新提交。拉取不能替另一台机器批准其本地草稿。
        self.assertEqual(other.propose(**fields)["id"], ident)
        store.transition("demo", ident, "approve")
        second = json.loads((self.root / rel).read_bytes())
        self.assertNotEqual(first["submission_id"], second["submission_id"])
        self.assertNotEqual(first["digest"], second["digest"])
        plan = policy.inspect(self.root, enabled)
        self.assertEqual(list(plan.selected), [rel])
        self.assertTrue(policy.commit(self.root, plan, "approved revision")["committed"])
        self.assertTrue(policy.push(self.root, enabled)["pushed"])
        self.assertTrue(policy.pull(reader, enabled)["ok"])
        with self.assertRaises(knowledge.KnowledgeError) as stale:
            other.transition("demo", ident, "revoke", expected_digest=first["digest"])
        self.assertEqual(stale.exception.code, "stale_review")
        with self.assertRaises(knowledge.KnowledgeError) as conflict:
            other.transition("demo", ident, "approve")
        self.assertEqual(conflict.exception.code, "revision_conflict")
        self.assertEqual(other.transition("demo", ident, "reject")["action"], "discarded_pending")
        self.assertEqual(json.loads((reader / rel).read_bytes()), second)
        self.assertFalse(policy.inspect(reader, enabled).selected)

    @requires_yaml
    def test_approved_explanation_uses_only_requested_path_and_local_references(self):
        import knowledge_entries as knowledge
        self.initialize()
        reader = self.root.parent / "reader"
        self.git("clone", "--quiet", str(self.remote), str(reader))
        config = "knowledge:\n  sync_approved: true\n"
        self.put("config.yaml", config)
        (reader / "config.yaml").write_text(config, encoding="utf-8")
        scope = policy.load_scope(self.root)
        store = knowledge.KnowledgeStore(self.root / "knowledge")
        first = dict(project="demo", title="合入流程", text="合入前请检查测试结果并确认归档的内容。")
        second = dict(project="other", title="交付流程", text="交付前请确认操作手册已经更新。")
        ids = [store.propose(**entry)["id"] for entry in (first, second)]
        rel, other = ("knowledge/approved/" + ident + ".json" for ident in ids)
        for entry, ident in zip((first, second), ids):
            store.transition(entry["project"], ident, "approve")
        disabled = "knowledge:\n  sync_approved: false\n"
        self.put("config.yaml", disabled)
        with mock.patch.object(policy, "_disk_bytes", side_effect=AssertionError("disabled content")), \
                mock.patch.object(policy, "_approval_history", side_effect=AssertionError("disabled history")):
            rc, why = self.preview("--explain", rel)
            self.assertEqual((rc, why["reason"]), (0, "knowledge-off"))
        self.put("config.yaml", config)
        self.assertTrue(policy.commit(self.root, policy.inspect(self.root, scope), "two approved entries")["ok"])
        oid = self.git("rev-parse", "HEAD:" + rel)
        baseline = (self.root / ".git/index").read_bytes()
        payloads, disk = policy._payloads, policy._disk_bytes

        def one_object(root, ids):
            self.assertIn(list(ids), ([], [oid]))
            return payloads(root, ids)

        def one_path(root, name):
            self.assertEqual(name, rel)
            return disk(root, name)

        def preview(root):
            no_network = AssertionError("read-only preview")
            with mock.patch.object(sync, "EVOLUTION_DIR", root), \
                    mock.patch.object(policy, "_remote_oid", side_effect=no_network), \
                    mock.patch.object(policy, "_knowledge_lock", side_effect=no_network), \
                    mock.patch.object(policy, "_disk_bytes", one_path), \
                    mock.patch.object(policy, "_payloads", one_object):
                rc, why = self.preview("--explain", rel)
            self.assertEqual(rc, 0)
            self.assertEqual(why["history_scope"], "approved-path")
            self.assertFalse(why["remote_checked"])
            self.assertIn("--plan", why["history_hint"])
            for value in (rel, other, str(self.remote), first["text"], second["text"]):
                self.assertNotIn(value, json.dumps(why, ensure_ascii=False))
            return why

        pending = preview(self.root)
        self.assertEqual((pending["reason"], pending["history_changes"], pending["incoming_changes"]),
                         ("clean", 1, 0))
        self.assertEqual(pending["history_reasons"], {})
        self.assertEqual((self.root / ".git/index").read_bytes(), baseline)
        self.assertTrue(policy.push(self.root, scope)["pushed"])
        self.git("fetch", "--quiet", "origin", "main", cwd=reader)
        incoming = preview(reader)
        self.assertEqual((incoming["reason"], incoming["incoming_changes"]), ("missing", 1))
        self.assertEqual(incoming["incoming_reasons"], {})
        self.assertTrue(policy.pull(reader, scope)["ok"])
        clean = preview(reader)
        self.assertEqual((clean["reason"], clean["incoming_changes"]), ("clean", 0))
        with mock.patch.object(store, "_finish_decision", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                store.transition("demo", ids[0], "revoke")
        with mock.patch.object(policy, "_disk_bytes", side_effect=AssertionError("clean body")), \
                mock.patch.object(policy, "payload_reason", side_effect=AssertionError("clean review")):
            report = policy.preview(self.root, scope)
            self.assertEqual(report["tracked_reasons"], {"withdrawn": 1})
            self.assertEqual(report["selected"], 0)
            self.assertEqual(preview(self.root)["reason"], "withdrawn")
        store.transition("demo", ids[0], "revoke")
        deletion = preview(self.root)
        self.assertEqual((deletion["reason"], deletion["selected"]), ("deletion", True))
        report = policy.preview(self.root, scope)
        self.assertEqual((report["tracked_reasons"], report["deletions"]), ({}, 1))
        self.assertTrue(policy.commit(self.root, policy.inspect(self.root, scope), "withdraw entry")["ok"])
        self.assertTrue(policy.push(self.root, scope)["pushed"])
        self.assertEqual(preview(self.root)["reason"], "withdrawn")
        self.git("fetch", "--quiet", "origin", "main", cwd=reader)
        self.assertEqual(preview(reader)["incoming_changes"], 1)
        self.assertTrue(policy.pull(reader, scope)["ok"])
        self.assertFalse((reader / rel).exists())
        self.assertTrue((reader / other).exists())

    def test_knowledge_history_reopened_after_review_stays_local(self):
        import knowledge_entries as knowledge
        self.initialize()
        initial_remote = self.git("rev-parse", "main", cwd=self.remote)
        enabled = policy.Scope(sync_approved=True)
        folder = self.root / "knowledge"
        store = knowledge.KnowledgeStore(folder)
        fields = dict(project="demo", title="旧审批稿", text="抽样核对输出，完成后检查归档目录。")
        ident = store.propose(**fields)["id"]
        store.transition("demo", ident, "approve")
        rel = "knowledge/approved/" + ident + ".json"
        plan = policy.inspect(self.root, enabled)
        self.assertTrue(policy.commit(self.root, plan, "approved offline")["committed"])
        previous = self.git("rev-parse", "HEAD")
        self.put("README.md", "unrelated stage\n")
        self.git("add", "README.md")
        changes = self.git("diff", "--cached")
        calls = []

        def reviewed_scope():
            calls.append(1)
            if len(calls) == 2:  # 初步历史检查已完成，模拟最终推送前发生重新提交。
                store.transition("demo", ident, "revoke")
                candidate = store.propose(**dict(fields, title="新申请"), reopen=True)
                self.assertEqual(candidate["action"], "staged")
            return enabled

        result = policy.push(self.root, enabled, current_scope=reviewed_scope)
        self.assertFalse(result["pushed"], result)
        self.assertEqual(result["history_reasons"], {"approval-changed": 1})
        self.assertFalse((folder / "decisions" / (ident + ".json")).exists())
        self.assertFalse((self.root / rel).exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), previous)
        self.assertEqual(self.git("diff", "--cached"), changes)
        self.assertEqual(policy.preview(self.root, enabled)["history_reasons"], {"approval-changed": 1})
        with mock.patch.object(policy, "load_scope", return_value=enabled):
            rc, why = self.preview("--explain", rel)
        self.assertEqual((rc, why["reason"], why["selected"]), (0, "deletion", True))
        self.assertEqual(why["history_reasons"], {"approval-changed": 1})
        self.assertIn("整仓", why["history_hint"])
        plan = policy.inspect(self.root, enabled)
        self.assertEqual(plan.selected, {rel: None})
        self.assertTrue(policy.commit(self.root, plan, "withdraw offline")["committed"])
        self.assertFalse(policy.push(self.root, enabled)["pushed"])
        store.transition("demo", ident, "approve")
        plan = policy.inspect(self.root, enabled)
        self.assertTrue(policy.commit(self.root, plan, "approved replacement")["committed"])
        head = self.git("rev-parse", "HEAD")
        with mock.patch.object(policy, "load_scope", return_value=enabled):
            rc, plan_status = self.preview("--plan")
            self.assertEqual(rc, 0)
            self.assertEqual(plan_status["history_reasons"], {"approval-changed": 1})
            self.assertEqual(plan_status["pending_commits"], 3)
            rc, why = self.preview("--explain", rel)
            self.assertEqual((rc, why["reason"], why["history_changes"]), (0, "clean", 3))
            self.assertEqual(why["history_reasons"], plan_status["history_reasons"])
            with contextlib.redirect_stdout(io.StringIO()) as text:
                self.assertEqual(sync.print_status(), 0)
            self.assertIn("审批", text.getvalue())
            for raw in (ident, fields["title"], fields["text"], str(self.root)):
                self.assertNotIn(raw, text.getvalue())
                self.assertNotIn(raw, str(plan_status))
        result = policy.push(self.root, enabled)
        self.assertFalse(result["pushed"])
        self.assertEqual(result["history_reasons"], {"approval-changed": 1})
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("rev-parse", "HEAD~2"), previous)
        self.assertEqual(self.git("diff", "--cached"), changes)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), initial_remote)
        self.assertNotIn(rel, self.git("ls-tree", "-r", "--name-only", "main", cwd=self.remote))

    def test_knowledge_history_checks_both_index_and_worktree_with_line_endings(self):
        import knowledge_entries as knowledge
        self.initialize()
        self.git("config", "core.autocrlf", "false")
        self.git("config", "core.safecrlf", "false")
        enabled = policy.Scope(sync_approved=True)
        store = knowledge.KnowledgeStore(self.root / "knowledge")
        ident = store.propose(project="demo", title="待发布", text="每轮完成后核对自动化检查记录。")["id"]
        store.transition("demo", ident, "approve")
        rel = "knowledge/approved/" + ident + ".json"
        path = self.root / rel
        lf = path.read_bytes().replace(b"\r\n", b"\n")
        self.assertIn(b"\n", lf)
        path.write_bytes(lf)
        plan = policy.inspect(self.root, enabled)
        self.assertTrue(policy.commit(self.root, plan, "approved offline")["committed"])
        head = self.git("rev-parse", "HEAD")
        origin = self.git("rev-parse", "main", cwd=self.remote)

        def blocked():
            staged = self.git("ls-files", "--stage", "--", rel)
            current = path.read_bytes()
            result = policy.push(self.root, enabled)
            self.assertFalse(result["pushed"])
            self.assertEqual(result["history_reasons"], {"approval-changed": 1})
            self.assertEqual(path.read_bytes(), current)
            self.assertEqual(self.git("ls-files", "--stage", "--", rel), staged)
            self.assertEqual(self.git("rev-parse", "HEAD"), head)
            self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), origin)

        path.write_bytes(b"unreviewed\n")
        blocked()  # 工作区已更改，索引仍为旧批准版本。
        self.git("add", "--", rel)
        path.write_bytes(lf)
        blocked()  # 索引含本机编辑，工作区已还原。
        self.git("update-index", "--force-remove", "--", rel)
        blocked()  # 仅暂存删除，工作区仍有文件。
        path.write_bytes(lf.replace(b"\n", b"\r\n"))
        self.git("add", "--", rel)
        staged = self.git("ls-files", "--stage", "--", rel)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), rel)
        self.assertFalse(policy.preview(self.root, enabled)["history_blocked"])
        path.write_bytes(lf)
        self.assertTrue(policy.push(self.root, enabled)["pushed"])
        self.assertEqual(self.git("ls-files", "--stage", "--", rel), staged)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), head)
        # 已发布历史不再重读，即使此时索引仍存在用户选择。
        with mock.patch.object(policy, "_disk_bytes", side_effect=AssertionError("unneeded read")):
            self.assertEqual(policy.preview(self.root, enabled)["pending_commits"], 0)
            self.assertTrue(policy.push(self.root, enabled)["pushed"])

    def test_approved_explicit_and_content_validated(self):
        opts = policy.Scope(sync_approved=True)
        self.assertIsNone(policy.path_reason(self.approved, opts))
        for rel in ("knowledge/approved/nested/" + self.id + ".json",
                    "knowledge/approved/" + self.id.upper() + ".json",
                    "knowledge/approved/abc.json", "knowledge/withdrawn/" + self.id + ".json",
                    "knowledge/rejected/" + self.id + ".json", "knowledge/approved/vector.json"):
            self.assertIsNotNone(policy.path_reason(rel, opts), rel)
        data = json.dumps({"id": self.id, "status": "approved"}).encode()
        with mock.patch.dict(sys.modules, {"knowledge_entries": None}):
            self.assertEqual(policy.payload_reason(self.approved, data), "validator-missing")
        verify = mock.Mock(return_value=True)
        with mock.patch.dict(sys.modules, {"knowledge_entries": types.SimpleNamespace(
                is_approved_payload=verify)}):
            self.assertIsNone(policy.payload_reason(self.approved, data))
            verify.assert_called_once_with(data, self.id)
            verify.return_value = False
            self.assertEqual(policy.payload_reason(self.approved, data), "not-approved")
            verify.side_effect = ValueError("fixture")
            self.assertEqual(policy.payload_reason(self.approved, data), "validator-error")

    def test_policy_preview_excludes_unrelated_paths_and_preserves_index(self):
        self.initialize(False)
        self.put("secrets/private.txt", "old\n")
        local_config = "config.yaml" if HAS_YAML else "memory/config.yaml"
        self.put(local_config, "other: original\n")
        self.put("journal/debug.log", "log\n")
        self.put("README.md")
        self.manual("existing tracked input")
        self.git("push", "-u", "origin", "main")
        self.put("secrets/private.txt", "staged only\n")
        self.git("add", "secrets/private.txt")
        self.put("secrets/private.txt", "unstaged change\n")
        self.put(local_config, "other: current\n")
        self.put("journal/debug.log", "log changed\n")
        self.put("TIMELINE.md", "day 1\n")
        self.put("memory/USER.md", "local only\n")
        self.put("confidential-filename.txt", "ignored\n")
        before = (self.root / ".git/index").read_bytes()
        rc, preview = self.preview("--plan")
        self.assertEqual(rc, 0)
        self.assertEqual(preview["selected"], 1)
        self.assertGreaterEqual(preview["tracked_excluded"], 3)
        self.assertGreaterEqual(preview["excluded"], 4)
        self.assertNotIn("private.txt", json.dumps(preview))
        self.assertNotIn("confidential-filename", json.dumps(preview))
        self.assertEqual(before, (self.root / ".git/index").read_bytes())
        with mock.patch.object(sync, "journal_record", return_value=False):
            self.assertTrue(sync.sync_private_evolution(notify=False))
        self.assertEqual(self.git("show", "HEAD:secrets/private.txt"), "old")
        self.assertEqual(self.git("show", ":secrets/private.txt"), "staged only")
        self.assertEqual((self.root / "secrets/private.txt").read_text(), "unstaged change\n")
        self.assertEqual(self.git("show", "HEAD:" + local_config), "other: original")
        self.assertEqual(self.git("show", "HEAD:journal/debug.log"), "log")
        self.assertEqual(self.git("show", "origin/main:TIMELINE.md"), "day 1")
        self.assertEqual(self.git("show", "--format=", "--name-only", "HEAD"), "TIMELINE.md")

    def test_prestaged_allowed_and_path_literals(self):
        self.initialize()
        self.put("README.md", "user staged")
        self.git("add", "README.md")
        self.put("README.md", "user working")
        self.put("custom_skills/sample/references/指南 [2].md", "safe")
        self.put("custom_skills/sample/references/raw_prompt.md", "unsynced")
        result = private.stage_and_commit(self.root, "allowlist")
        self.assertTrue(result["ok"] and result["committed"], result)
        self.assertEqual(self.git("show", ":README.md"), "user staged")
        self.assertEqual(self.git("show", "HEAD:README.md"), "fixture")
        self.assertEqual(self.git("show", "HEAD:custom_skills/sample/references/指南 [2].md"), "safe")
        self.assertNotIn("raw_prompt", self.git("ls-tree", "-r", "--name-only", "HEAD"))

    def test_prestaged_deletion_with_replacement_and_intent_to_add(self):
        self.initialize()
        self.git("rm", "--cached", "README.md")
        self.put("README.md", "user working copy\n")
        self.put("PROJECT.md", "intent only\n")
        self.git("add", "--intent-to-add", "PROJECT.md")
        self.put("TIMELINE.md", "allowed unrelated file\n")
        plan = policy.inspect(self.root, self.scope)
        self.assertEqual(list(plan.selected), ["TIMELINE.md"], plan.report())
        self.assertEqual(plan.prestaged, 2)
        self.assertEqual(plan.excluded["user-staged"], 2)
        result = policy.commit(self.root, plan, "unrelated update")
        self.assertTrue(result["committed"], result)
        self.assertEqual(self.git("show", "HEAD:README.md"), "fixture")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "README.md")
        self.assertIn(" A PROJECT.md", " " + self.git("status", "--porcelain"))
        self.assertEqual((self.root / "README.md").read_text(), "user working copy\n")

    def test_scope_change_before_push_does_not_contact_remote(self):
        self.initialize()
        self.put("PROJECT.md", "ready\n")
        self.manual("safe update")
        before = self.git("rev-parse", "origin/main")
        with mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("remote contacted")):
            outcome = policy.push(self.root, self.scope, current_scope=lambda: policy.Scope(auto_push=False))
        self.assertEqual(outcome["error"], "scope-changed")
        self.assertEqual(self.git("rev-parse", "origin/main"), before)

    def test_branch_or_remote_change_during_review_stops_push(self):
        self.initialize()
        self.put("PROJECT.md", "ready\n")
        self.manual("candidate")
        before = self.git("rev-parse", "origin/main")
        other = self.root.parent / "second.git"
        self.git("init", "--bare", "-b", "main", str(other))
        review = policy.history

        def change_target(*a, **kw):
            approved = review(*a, **kw)
            self.git("remote", "set-url", "origin", str(other))
            return approved

        with mock.patch.object(policy, "history", side_effect=change_target):
            sent = policy.push(self.root, self.scope)
        self.assertFalse(sent["pushed"], sent)
        self.assertEqual(self.git("branch", "--list", cwd=other), "")
        self.git("remote", "set-url", "origin", str(self.remote))

        def change_branch(*a, **kw):
            approved = review(*a, **kw)
            self.git("switch", "-c", "different-branch")
            return approved

        with mock.patch.object(policy, "history", side_effect=change_branch):
            sent = policy.push(self.root, self.scope)
        self.assertFalse(sent["pushed"], sent)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.remote), before)

    def test_receipt_retry_does_not_create_another_receipt(self):
        self.initialize()
        self.put("PROJECT.md", "approved\n")
        start = self.git("rev-parse", "HEAD")
        send = policy.push
        attempts = []

        def first_only(*a, **kw):
            attempts.append(True)
            if len(attempts) == 2:
                return {"pushed": False, "changed": False, "error": "fixture"}
            return send(*a, **kw)

        with mock.patch.object(op_journal, "_hostname", return_value="lab"):
            with mock.patch.object(policy, "push", side_effect=first_only):
                self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(len(attempts), 2)
            self.assertEqual(self.git("rev-list", "--count", start + "..origin/main"), "1")
            receipt = self.git("rev-parse", "HEAD")
            self.assertEqual(self.git("rev-list", "--count", start + "..HEAD"), "2")
            with mock.patch.object(sync, "journal_record",
                                   side_effect=AssertionError("recursive receipt")):
                self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(self.git("rev-parse", "origin/main"), receipt)
            self.assertEqual(self.git("rev-parse", "HEAD"), receipt)
            rows = self.git("show", "origin/main:journal/v1/ops-lab.jsonl").splitlines()
            self.assertEqual(len(rows), 1)

    def test_push_scope_excludes_extra_refs_and_tags(self):
        self.initialize()
        self.put("PROJECT.md", "approved\n")
        self.manual("approved update")
        self.git("config", "push.followTags", "true")
        self.git("branch", "unrelated")
        self.git("tag", "-a", "local-only", "-m", "fixture tag")
        self.git("config", "remote.origin.push", "refs/heads/unrelated:refs/heads/unrelated")
        sent = policy.push(self.root, self.scope)
        self.assertTrue(sent["pushed"], sent)
        refs = self.git("for-each-ref", "--format=%(refname)", cwd=self.remote).splitlines()
        self.assertEqual(refs, ["refs/heads/main"])

    def test_user_and_ignored_links(self):
        self.initialize()
        source = self.put("local-secret.txt", "fixture\n")
        md = self.root / "PROJECT.md"
        os.link(source, md)
        self.put("TIMELINE.md", b"\0binary")
        preview = policy.inspect(self.root, self.scope)
        self.assertEqual(set(preview.selected), set())
        self.assertGreaterEqual(preview.excluded.get("link", 0), 1)
        self.assertGreaterEqual(preview.excluded.get("binary", 0), 1)

    def test_noop_does_not_push(self):
        self.initialize()
        self.put("scratch.txt", "ignored")
        self.put("memory/USER.md", "off")
        self.put("secrets/sample.json", "{}")
        before = self.git("rev-parse", "HEAD")
        with mock.patch.object(policy, "push", side_effect=AssertionError("unexpected push")), \
                mock.patch.object(sync, "journal_record") as journal:
            self.assertTrue(sync.sync_private_evolution(notify=False))
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        journal.assert_not_called()

    def test_withdrawal_marker_blocks_existing_file_and_pending_commit(self):
        self.initialize()
        opts = policy.Scope(sync_approved=True)
        self.put(self.approved, json.dumps({"status": "approved", "id": self.id}))
        import knowledge_entries as knowledge
        with mock.patch.object(knowledge, "is_approved_payload", lambda data, ident: ident == self.id):
            plan = policy.inspect(self.root, opts)
            self.assertIn(self.approved, plan.selected)
            marker = self.put("knowledge/decisions/" + self.id + ".json", "{}")
            self.assertEqual(policy.inspect(self.root, opts).excluded["withdrawn"], 1)
            self.assertFalse(policy.commit(self.root, plan, "interrupted withdrawal")["ok"])
            marker.unlink()
            self.assertTrue(policy.commit(self.root, plan, "approved")["committed"])
            marker.write_text("{}", encoding="utf-8")
            preview = policy.preview(self.root, opts)
            self.assertEqual(preview["history_reasons"], {"withdrawn": 1})
            self.assertFalse(policy.push(self.root, opts)["pushed"])
            self.assertNotIn(self.id, self.git("ls-tree", "-r", "--name-only", "origin/main"))

    def test_auto_isolated_before_access_and_manual_sync_is_unchanged(self):
        self.initialize()
        self.put("PROJECT.md", "manual draft\n")
        original = self.git("rev-parse", "HEAD")
        keys = ("AUTO_SKILLS_DB_ISOLATE", "AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_JOURNAL_DIR",
                "AUTO_SKILLS_REGISTRY_DIR", "AUTO_SKILLS_MEMORY_DIR", "AUTO_SKILLS_KNOWLEDGE_DIR",
                "KNOWLEDGE_BASE_REGISTRY", "KNOWLEDGE_BASE_BRIDGE_CFG")
        # 只改变当前进程视图。观察入口与子进程，任何实际访问都应使隔离测试失败。
        empty = dict.fromkeys((*keys, "AUTO_SKILLS_SYNC_DISABLE", "AUTO_SKILLS_NOTICE_STATE"), "")
        for key in keys:
            with self.subTest(key=key), mock.patch.dict(os.environ, {**empty, key: str(self.root)}), \
                    mock.patch.object(sync, "_require_sync_entry") as access, \
                    mock.patch.object(private, "unsafe_root_reason") as notice_access, \
                    mock.patch.object(subprocess, "Popen", side_effect=AssertionError("spawn")) as spawn, \
                    mock.patch.object(sys, "argv", ["sync_evolution.py", "--auto"]), \
                    contextlib.redirect_stderr(io.StringIO()) as err, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertTrue(sync._auto_disabled())
                self.assertFalse(sync.sync_private_evolution(auto=True))
                self.assertFalse(sync.auto_sync_private_evolution())
                self.assertFalse(private.notice_if_unconfigured())
                with self.assertRaises(SystemExit) as stopped:
                    sync.main()
                self.assertEqual(stopped.exception.code, 0)
                access.assert_not_called()
                notice_access.assert_not_called()
                spawn.assert_not_called()
                self.assertEqual(out.getvalue(), "")
                self.assertNotIn(str(self.root), err.getvalue())
        self.assertEqual(self.git("rev-parse", "HEAD"), original)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), original)
        self.assertFalse((self.root / sync.AUTO_SYNC_LOCK).exists())
        self.assertFalse((self.root / "sync_auto.log").exists())
        with mock.patch.dict(os.environ, {k: str(self.root / "isolated") for k in keys[-3:]}):
            self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(self.git("show", "main:PROJECT.md", cwd=self.remote), "manual draft")

    def test_auto_requires_local_binding_and_respects_legacy_defaults(self):
        self.git("init", "-b", "main")
        self.put("README.md")
        self.git("config", "--global", "remote.origin.url", str(self.remote))
        with mock.patch.object(sync, "_auto_disabled", return_value=False), \
                mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("network")), \
                mock.patch.object(sync.subprocess, "Popen", wraps=subprocess.Popen) as spawn:
            self.assertFalse(sync.auto_sync_private_evolution())
            self.assertFalse(sync.sync_private_evolution(notify=False, auto=True))
            self.assertFalse(any("--auto" in x.args[0] for x in spawn.call_args_list if x.args))
        self.assertFalse(policy._reference(self.root, "HEAD"))
        self.git("config", "--global", "--unset", "remote.origin.url")
        self.git("init", "--bare", "-b", "main", str(self.remote))
        self.git("remote", "add", "origin", str(self.remote))
        with mock.patch.object(sync, "_auto_disabled", return_value=False):
            self.assertFalse((self.root / "config.yaml").exists())
            self.assertTrue(sync.sync_private_evolution(notify=False, auto=True))
            self.assertEqual(self.git("show", "origin/main:README.md"), "text")
            self.put("PROJECT.md", "pending\n")
            original = self.git("rev-parse", "HEAD")
            for config in ("private_sync:\n  auto_push: false\n", "invalid: ["):
                self.put("config.yaml", config)
                with mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("network")):
                    self.assertFalse(sync.sync_private_evolution(notify=False, auto=True))
                self.assertEqual(self.git("rev-parse", "HEAD"), original)
                self.assertEqual((self.root / "config.yaml").read_text(), config)

    def test_verified_receipts_are_scoped_and_noop_stays_idle(self):
        self.initialize()
        first = "registry/projects/ab/ab12345678/"
        second = "registry/projects/cd/cd12345678/"
        event = first + "events-lab.jsonl"
        hold = second + "events-lab.jsonl"
        alternate = "registry/projects/ef/ef12345678/events-v2+lab.jsonl"
        foreign = "registry/projects/aa/aa12345678/events-other.jsonl"
        stamp = "2027-01-01T01:02:03+08:00"
        def row(pid):
            return json.dumps({"stage": "route", "at": stamp, "pid": pid,
                               "name": "sample", "machine": {"host": "lab"}}) + "\n"
        self.put(event, row("ab12345678"))
        self.put(hold, row("cd12345678"))
        self.put(alternate, row("ef12345678"))
        foreign_content = row("aa12345678").replace('"lab"', '"other"')
        self.put(foreign, foreign_content)
        self.git("add", hold)
        before = self.git("rev-parse", "HEAD")
        with mock.patch.object(registry, "host_key", return_value="lab"), \
                mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "machine_block", return_value={"host": "lab"}), \
                mock.patch.object(op_journal, "_hostname", return_value="lab"):
            self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(sync._AUTO_SYNC_STATE, "已推送")
            self.assertEqual(self.git("rev-list", "--count", before + "..origin/main"), "2")
            self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/main"))
            rows = [json.loads(x) for x in self.git("show", "origin/main:" + event).splitlines()]
            self.assertEqual([r["stage"] for r in rows], ["route", "push"])
            next_rows = [json.loads(x) for x in self.git("show", "origin/main:" + alternate).splitlines()]
            self.assertEqual([r["stage"] for r in next_rows], ["route", "push"])
            self.assertEqual(self.git("show", "origin/main:" + foreign), foreign_content.rstrip())
            self.assertEqual(rows[-1]["pushed"]["commit"], self.git("rev-parse", "--short", "HEAD^"))
            self.assertEqual(self.git("diff", "--name-only", "--cached"), hold)
            self.assertEqual((self.root / hold).read_text(), row("cd12345678"))
            self.assertNotIn("cd12345678", self.git("ls-tree", "-r", "--name-only", "origin/main"))
            self.assertNotIn("autoskills.guard", self.git("ls-tree", "-r", "--name-only", "origin/main"))
            journal = self.git("show", "origin/main:journal/v1/ops-lab.jsonl").splitlines()
            self.assertEqual(len(journal), 1)
            with mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("no-op")):
                self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(self.git("rev-list", "--count", before + "..origin/main"), "2")
            # 同一秒新增的真实事件仍需回执，不以秒级时间戳去重。
            with (self.root / event).open("a", encoding="utf-8") as f:
                f.write(row("ab12345678"))
            self.assertTrue(sync.sync_private_evolution(notify=False))
            rows = [json.loads(x) for x in self.git("show", "origin/main:" + event).splitlines()]
            self.assertEqual([r["stage"] for r in rows], ["route", "push", "route", "push"])

    def test_verified_receipts_skip_unsubmitted_and_other_hosts_without_opening_streams(self):
        manifest = {}
        for i in range(20):
            pid = f"{i:010x}"
            who = "other" if i == 5 else "lab"
            name = f"registry/projects/{pid[:2]}/{pid}/events-{who}.jsonl"
            row = {"stage": "note", "at": "2030-01-01T00:00:00+00:00", "pid": pid,
                   "machine": {"host": who}, "name": "sample"}
            path = self.put(name, json.dumps(row) + "\n")
            if i in (2, 5, 7):
                manifest[name] = policy._last_event_fingerprint(path.read_bytes())
        state = self.root / "registry/.push-lab.json"
        target_ids = {"0000000002", "0000000007"}
        read = registry._legacy_stream
        def only_submitted(path):
            self.assertIn(path.parent.name, target_ids)
            return read(path)
        with mock.patch.object(registry, "host_key", return_value="lab"), \
                mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "_all_project_dirs", side_effect=AssertionError("full scan")), \
                mock.patch.object(registry, "_legacy_stream", side_effect=only_submitted) as opened:
            foreign = {k: v for k, v in manifest.items() if "other" in k}
            for group in ({}, foreign, {"registry/index/projects-lab.jsonl": "unused"}):
                result = registry.flush_push(submitted_events=group)
                self.assertFalse(result["pushed_projects"] or result["incomplete"] or state.exists())
            opened.assert_not_called()
            result = registry.flush_push(branch="main", commit="abc1234", submitted_events=manifest)
            self.assertEqual(set(result["pids"]), target_ids)
            self.assertFalse(result["incomplete"])
            self.assertTrue(state.is_file())
            before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()}
            retry = registry.flush_push(branch="main", commit="abc1234", submitted_events=manifest)
            self.assertEqual(retry["pushed_projects"], 0)
            self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                      for p in self.root.rglob("*") if p.is_file()})

    def test_two_local_clients_keep_configuration_and_write_one_receipt(self):
        from concurrent.futures import ThreadPoolExecutor

        config = self.put("obsidian_sync/config.json", json.dumps({
            "vault_path": "initial", "online_url": "", "future": {"mode": "retain"},
            "enabled": False, "is_git_backed": True, "git_remote": "initial-origin"}))
        state = self.put("registry/.push-lab.json",
                         '{"last_at":"2020-01-01T00:00:00Z","future":{"format":2}}')
        event = self.put("registry/projects/ab/ab12345678/events-lab.jsonl",
                         '{"stage":"note","pid":"ab12345678","at":"2026-12-01T12:00:00Z"}\n')
        code = r"""
import contextlib, io, json, sys, time
from pathlib import Path
from unittest import mock
sys.path.insert(0, sys.argv[1])
import obsidian_bridge as bridge
import project_registry as registry
root, worker = Path(sys.argv[2]), int(sys.argv[3])
bridge.EVOLUTION_DIR = root
bridge.CFG_PATH = root / "obsidian_sync/config.json"
registry.is_enabled = lambda: True
registry.host_key = lambda: "lab"
registry.now_iso = lambda: "2030-01-01T00:00:00Z"
original = bridge.save_config
def save(cfg):
    time.sleep(0.05)
    return original(cfg)
bridge.save_config = save
def ready(stage):
    (root / f"ready-{stage}-{worker}").touch()
    deadline = time.monotonic() + 20
    while not (root / f"ready-{stage}-{1-worker}").is_file():
        if time.monotonic() > deadline:
            raise TimeoutError
        time.sleep(0.01)
operation = ["--set-vault", "changed"] if worker == 0 else ["--set-online", "https://example.invalid"]
sys.argv = ["obsidian_bridge.py", *operation]
ready(1)
with mock.patch.object(bridge.urllib.request, "urlopen", side_effect=AssertionError) as network, \
        contextlib.redirect_stdout(io.StringIO()):
    if bridge.main() not in (0, None) or network.called:
        raise RuntimeError("configuration update")
ready(2)
print(json.dumps(registry.flush_push(branch="main", commit="abc1234")))
"""
        def run(worker):
            temp = self.root.parent / ("client-%d" % worker)
            temp.mkdir()
            env = dict(os.environ, TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))
            return subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code,
                                   str(SCRIPTS), str(self.root), str(worker)],
                                  cwd=temp, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=60, encoding="utf-8", errors="replace")
        with ThreadPoolExecutor(max_workers=2) as workers:
            processes = list(workers.map(run, range(2)))
        for process in processes:
            self.assertEqual(process.returncode, 0, process.stderr[-160:])
        results = [json.loads(process.stdout) for process in processes]
        self.assertFalse(any(r["incomplete"] for r in results), results)
        self.assertEqual(sorted(r["pushed_projects"] for r in results), [0, 1])
        self.assertEqual([json.loads(row)["stage"] for row in event.read_bytes().splitlines()],
                         ["note", "push"])
        self.assertEqual(json.loads(state.read_bytes())["future"], {"format": 2})
        saved = json.loads(config.read_bytes())
        self.assertEqual(saved["future"], {"mode": "retain"})
        self.assertEqual(saved["vault_path"], "changed")
        self.assertEqual(saved["online_url"], "https://example.invalid")
        self.assertFalse(saved["enabled"] or saved["is_git_backed"] or saved["git_remote"])

    def test_invalid_cursor_never_rewrites_existing_state_or_replays_history(self):
        rel = "registry/projects/ab/ab12345678/events-lab.jsonl"
        stream = self.put(rel, '{"stage":"note","pid":"ab12345678","at":"2026-12-01T12:00:00Z"}\n')
        data = stream.read_bytes()
        manifest = {rel: policy._last_event_fingerprint(data)}
        with mock.patch.object(registry, "host_key", return_value="lab"), \
                mock.patch.object(registry, "is_enabled", return_value=True):
            for bad in (b'{"last_at":"PRIVATE_SAMPLE"}',
                        b'{"last_at":"2030-01-01","last_at":"2020-01-01"}',
                        b'{"last_at":"2020-01-01","rate":1e500}', b'{"last_at":"\xff"}'):
                state = self.put("registry/.push-lab.json", bad)
                original = state.stat().st_mtime_ns
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = registry.main(["flush-push", "--json"])
                    report = registry.flush_push(submitted_events=manifest)
                    healthy, lines = registry.doctor()
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(out.getvalue())["error"], "invalid-push-cursor")
                self.assertTrue(report["incomplete"])
                self.assertFalse(healthy)
                self.assertTrue(any("last_at" in line for line in lines))
                self.assertNotIn("PRIVATE_SAMPLE", out.getvalue() + err.getvalue() + str(lines))
                self.assertEqual((state.read_bytes(), state.stat().st_mtime_ns), (bad, original))
                self.assertEqual(stream.read_bytes(), data)

            state.write_bytes(b'{"last_at":"2020-01-01T00:00:00Z"}')
            edit = b'{"last_at":"2020-01-01T00:00:00Z","edited":true}'
            real = registry._record_push
            def changed(*args):
                result = real(*args)
                state.write_bytes(edit)
                return result
            with mock.patch.object(registry, "_record_push", changed):
                report = registry.flush_push(submitted_events=manifest)
            self.assertEqual(report["pushed_projects"], 1)
            self.assertEqual(report["error"], "push-cursor-changed")
            self.assertTrue(report["incomplete"])
            self.assertEqual(state.read_bytes(), edit)

    def test_receipt_guard_rejects_an_event_added_since_the_commit(self):
        self.initialize()
        rel = "registry/projects/ab/ab12345678/events-lab.jsonl"
        row = '{"stage":"route","pid":"ab12345678","at":"2026-12-01T12:00:00"}\n'
        p = self.put(rel, row)
        digest = policy._last_event_fingerprint(p.read_bytes())
        self.put(rel, row + row)
        with mock.patch.object(registry, "host_key", return_value="lab"), \
                mock.patch.object(registry, "is_enabled", return_value=True), \
                mock.patch.object(registry, "machine_block", return_value={"host": "lab"}):
            result = registry.flush_push(branch="main", commit="abc1234",
                                         submitted_events={rel: digest})
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["pushed_projects"], 0)
        self.assertEqual(p.read_text(), row + row)

    @staticmethod
    def receipt(commit):
        return json.dumps({"event": "repo.push", "commit": commit, "ok": True, "pushed": True,
                           "ts": "2026-12-01T12:30:45.000001", "files": 1}) + "\n"

    def test_receipts_do_not_carry_concurrent_journal_entries(self):
        self.initialize()
        rel = "journal/v1/ops-lab.jsonl"
        current = self.git("rev-parse", "HEAD")[:12]
        self.put(rel, self.receipt(current) * 2)
        plan = policy.inspect(self.root, self.scope)
        self.assertIn(rel, plan.selected)
        self.assertFalse(policy.receipt_batch(self.root, plan, current, {rel}))
        self.put(rel, self.receipt(current))
        plan = policy.inspect(self.root, self.scope)
        self.assertTrue(policy.receipt_batch(self.root, plan, current, {rel}))
        self.assertFalse(policy.receipt_batch(self.root, plan, current + "x", {rel}))
        self.put(rel, self.receipt("abcdef0"))
        plan = policy.inspect(self.root, self.scope)
        self.assertFalse(policy.receipt_batch(self.root, plan, current, {rel}))

    def test_legacy_and_local_notes_never_mix_into_verified_summary(self):
        self.initialize(False)
        legacy = self.put("journal/ops-lab.jsonl", '{"event":"memory","text":"local note"}\n')
        self.put("README.md")
        self.manual("prior installation")
        self.git("push", "-u", "origin", "main")
        original = legacy.read_bytes()
        self.put("PROJECT.md", "approved\n")
        with mock.patch.object(op_journal, "_hostname", return_value="lab"):
            self.assertTrue(op_journal.remember("another note", source="manual"))
            local = op_journal.journal_file()
            saved = local.read_bytes()
            self.assertTrue(sync.sync_private_evolution(notify=False))
            self.assertEqual(sync._AUTO_SYNC_STATE, "已推送")
            self.assertEqual(legacy.read_bytes(), original)
            self.assertEqual(local.read_bytes(), saved)
            self.assertEqual(self.git("show", "origin/main:journal/ops-lab.jsonl"), original.decode().strip())
            names = self.git("ls-tree", "-r", "--name-only", "origin/main")
            self.assertNotIn("journal/local/", names)
            self.assertIn("journal/v1/ops-lab.jsonl", names)
            summary = self.git("show", "origin/main:journal/v1/ops-lab.jsonl")
            self.assertTrue(op_journal.is_summary_record(json.loads(summary)))
            self.assertEqual([r["event"] for r in op_journal.read_raw()], ["memory", "memory", "repo.push"])
            preview = policy.preview(self.root, self.scope)
            self.assertEqual(preview["tracked_reasons"].get("legacy-journal"), 1)
            self.assertEqual(preview["reasons"].get("local-journal"), 1)
            self.assertEqual(preview["selected"], 0)

    def test_journal_requires_versioned_schema_and_current_opt_in(self):
        self.initialize()
        rel = "journal/v1/ops-lab.jsonl"
        raw = self.receipt(self.git("rev-parse", "HEAD")[:12])
        self.put(rel, raw)
        self.assertIn(rel, policy.inspect(self.root, self.scope).selected)
        self.assertEqual(policy.path_reason(rel, policy.Scope(sync_journal=False)), "journal-off")
        for edit in ({"text": "unpublished"}, {"files": True}, {"files": -1},
                     {"event": "unknown"}, {"message": "notes"}, {"commit": "invalid"},
                     {"ts": "invalid"}, {"ts": "2026-02-31T00:00:00.000001"},
                     {"pushed": False}, {"ok": False}, {"remote": "example.invalid"}):
            row = {**json.loads(raw), **edit}
            data = raw + json.dumps(row) + "\n"
            self.assertEqual(policy.payload_reason(rel, data.encode()), "journal-format", edit)
        for malformed in ('{"n":Infinity}', '{"n":NaN}', '{"n":null,"n":2}'):
            self.assertEqual(policy.payload_reason(rel, malformed.encode()), "invalid-record")
        self.put(rel, raw + '{"event":"memory","text":"local note"}\n')
        self.assertEqual(policy.inspect(self.root, self.scope).excluded["journal-format"], 1)
        self.assertEqual(policy.payload_reason("memory/MEMORY.md",
                            b"[id:abc12345] [2026-01-01] [git main] Prompt: test\n"), "raw-prompt")
        self.assertEqual(policy.payload_reason("memory/daily/2026-01-01.md",
                            b"- [09:48] [git branch] user query: test\n"), "raw-prompt")

    def test_unpublished_legacy_and_received_local_logs_remain_unmerged(self):
        self.initialize()
        initial = self.git("rev-parse", "HEAD")
        self.put("journal/ops-other.jsonl", '{"event":"memory","text":"detail"}\n')
        self.manual("old operation")
        before = self.git("rev-parse", "HEAD")
        self.assertEqual(policy.preview(self.root, self.scope)["history_reasons"], {"legacy-journal": 1})
        self.assertFalse(sync.sync_private_evolution(notify=False))
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.remote), initial)

    def test_incoming_legacy_log_does_not_replace_local_file(self):
        self.initialize()
        current = self.git("rev-parse", "HEAD")
        path = self.put("journal/ops-old.jsonl", "preserve\n")
        self.advance_remote({"journal/ops-old.jsonl": "older remote\n"})
        received = policy.pull(self.root, self.scope)
        self.assertFalse(received["ok"])
        self.assertEqual(received.get("history_reasons"), {"legacy-journal": 1})
        self.assertEqual(self.git("rev-parse", "HEAD"), current)
        self.assertEqual(path.read_bytes(), b"preserve\n")

    def test_memory_filter_touches_only_complete_tool_blocks(self):
        marker = sync.MEMORY_EXCLUDE_MARK.encode()
        for before in (b"", b"# no trailing newline", b"# mixed\r\nmemory/\n", b"# bytes \xff\r\n",
                       b"# custom " + marker + b"\nmemory/\n", marker + b" extra\nmemory/\n",
                       marker + b"\nnot-the-rule\n", b"# mine\r\nmemory/"):
            with self.subTest(size=len(before)):
                self.assertEqual(policy._update_memory_block(before, True), before)
                disabled = policy._update_memory_block(before, False)
                self.assertTrue(disabled.startswith(before))
                self.assertEqual(policy._update_memory_block(disabled, False), disabled)
                self.assertEqual(policy._update_memory_block(disabled, True), before)
        before = b"memory/\r\n# keep\n"
        after = b"\r\nother\r\n"
        combined = before + marker + b"\r\nmemory/\r\n" + marker + b"\nmemory/\n" + after
        self.assertEqual(policy._update_memory_block(combined, True), before + after)

    def test_memory_filter_keeps_concurrent_user_edits_and_independent_files(self):
        self.git("init", "-b", "main")
        marker = sync.MEMORY_EXCLUDE_MARK.encode() + b"\nmemory/\n"
        exclude = self.put(".git/info/exclude", marker)
        altered = b"# changed separately\n" + marker
        original = tempfile.NamedTemporaryFile
        def edit_first(*args, **kwargs):
            exclude.write_bytes(altered)
            return original(*args, **kwargs)
        with mock.patch.object(policy.tempfile, "NamedTemporaryFile", side_effect=edit_first), \
                self.assertRaisesRegex(policy.PolicyError, "memory-filter-changed"):
            policy.refresh_memory_exclude(self.root, True)
        self.assertEqual(exclude.read_bytes(), altered)
        self.assertFalse(list(exclude.parent.glob(".exclude-*.tmp")))
        with mock.patch.object(policy.os, "replace", side_effect=PermissionError), \
                self.assertRaises(PermissionError):
            policy.refresh_memory_exclude(self.root, True)
        self.assertEqual(exclude.read_bytes(), altered)
        self.assertFalse(list(exclude.parent.glob(".exclude-*.tmp")))
        other = self.root.parent / "other"
        os.link(exclude, other)
        with self.assertRaisesRegex(policy.PolicyError, "memory-filter-link"):
            policy.refresh_memory_exclude(self.root, True)
        self.assertEqual(other.read_bytes(), altered)
        exclude.unlink()
        policy.refresh_memory_exclude(self.root, True)
        self.assertFalse(exclude.exists())
        policy.refresh_memory_exclude(self.root, False)
        self.assertEqual(exclude.read_bytes(), marker)
        self.assertEqual(other.read_bytes(), altered)

    def test_memory_filter_config_refresh_and_manual_edit_preview(self):
        import agent_memory as memory

        source = self.root.parent / "managed"
        base = source / ".evolution"
        target = base / "memory"
        target.mkdir(parents=True)
        (source / "SKILL.md").write_text("managed installation")
        self.git("init", "-b", "main", cwd=base)
        user = b"# original \xff\r\nmemory/USER.md\r\n"
        after = b"# appended by user\r\n"
        initial = user + sync.MEMORY_EXCLUDE_MARK.encode() + b"\r\nmemory/\r\n" + after
        exclude = base / ".git/info/exclude"
        exclude.write_bytes(initial)
        (target / "config.yaml").write_bytes(b"sync:\n  enabled: true\n")
        (target / "MEMORY.md").write_bytes(b"new memory\n")
        (target / "USER.md").write_bytes(b"local by user choice\n")
        excluded_bytes = exclude.read_bytes(), exclude.stat().st_mtime_ns
        with mock.patch.dict(os.environ, {memory.MEMORY_ENV: ""}), \
                mock.patch.object(memory, "SKILL_ROOT", source), \
                mock.patch.object(memory, "DEFAULT_MEMORY_DIR", target), \
                mock.patch.object(sync, "EVOLUTION_DIR", base):
            self.assertTrue(sync.memory_sync_enabled())
            rc, report = self.preview("--plan")
            self.assertEqual((rc, report["memory_filter_issue"], report["selected"]),
                             (0, "memory-filter-pending", 0))
            rc, report = self.preview("--explain", "memory/MEMORY.md")
            self.assertEqual((rc, report["reason"], report["content_checked"]),
                             (0, "memory-filter-pending", False))
            self.assertIn("config --set sync.enabled=true", report["hint"])
            self.assertEqual((exclude.read_bytes(), exclude.stat().st_mtime_ns), excluded_bytes)
            self.assertTrue(memory.set_config("sync.enabled", "true")[0])
            self.assertEqual(exclude.read_bytes(), user + after)
            after_refresh = exclude.stat().st_mtime_ns
            rc, report = self.preview("--plan")
            self.assertEqual((rc, report["memory_filter_issue"], report["categories"]),
                             (0, "", {"memory": 1}))
            self.assertEqual(self.preview("--explain", "memory/MEMORY.md")[1]["reason"], "selected")
            self.assertEqual(self.preview("--explain", "memory/USER.md")[1]["reason"], "ignored")
            self.assertTrue(memory.set_config("sync.enabled", "true")[0])
            self.assertEqual(exclude.stat().st_mtime_ns, after_refresh)
            self.assertTrue(memory.set_config("sync.enabled", "false")[0])
            self.assertFalse(sync.memory_sync_enabled())
            self.assertTrue(exclude.read_bytes().startswith(user + after))
            self.assertEqual(self.git("ls-files", "-o", "--exclude-standard", "--", "memory", cwd=base), "")
            in_repo = exclude.read_bytes()
            self.git("init", "-b", "main")
            other = self.put(".git/info/exclude", initial)
            with mock.patch.dict(os.environ, {memory.MEMORY_ENV: str(self.root / "memory")}), \
                    mock.patch.object(policy, "_check_root", side_effect=AssertionError("other repository")):
                self.assertTrue(memory.set_config("sync.enabled", "true")[0])
                self.assertTrue(memory.sync_enabled())
                self.assertFalse(sync.memory_sync_enabled())
                self.assertEqual(other.read_bytes(), initial)
                self.assertEqual(exclude.read_bytes(), in_repo)

    def test_memory_path_map_stays_local_and_two_machines_bind_same_id(self):
        import agent_memory as memory

        self.initialize()
        pid = "fixture-project"
        first_dir = self.root.parent / "LOCAL_WORKSPACE_A"
        other_dir = self.root.parent / "LOCAL_WORKSPACE_B"
        for path in (first_dir, other_dir):
            path.mkdir()

        def cli(cwd, *args):
            before = Path.cwd()
            out = io.StringIO()
            try:
                os.chdir(cwd)
                with contextlib.redirect_stdout(out):
                    self.assertEqual(memory.main(list(args)), 0, args[:2])
            finally:
                os.chdir(before)
            return out.getvalue()

        cli(first_dir, "config", "--set", "sync.enabled=true")
        cli(first_dir, "bind", ".", "--id", pid)
        cli(first_dir, "append", "key", "--project", ".", "--text", "older reference")
        cli(first_dir, "archive", "key", "older reference", "--project", ".")
        cli(first_dir, "append", "key", "--project", ".", "--text", "current reference")
        cli(first_dir, "append", "project", "--project", ".", "--text", "project history")
        index = memory.index_path()
        original = json.loads(index.read_bytes())
        original["projects"][pid]["future"] = "preserve additional data"
        index.write_bytes(json.dumps(original).encode())
        local_before = (index.read_bytes(), index.stat().st_mtime_ns)
        cli(first_dir, "bind", ".", "--id", pid)
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), local_before)
        project = "memory/projects/" + pid + "/"
        allowed = [project + item for item in ("KEY.md", "KEY-archive.md", "MEMORY.md")]
        bodies = {rel: (self.root / rel).read_bytes() for rel in allowed}
        self.assertNotIn(b"older reference", bodies[project + "KEY.md"])
        self.assertIn(b"older reference", bodies[project + "KEY-archive.md"])
        with mock.patch.object(op_journal, "_hostname", return_value="deskA"):
            self.assertTrue(sync.sync_private_evolution(notify=False))
        tree = self.git("ls-tree", "-r", "--name-only", "origin/main").splitlines()
        self.assertTrue(set(allowed).issubset(tree), tree)
        self.assertNotIn("memory/config.yaml", tree)
        self.assertNotIn("memory/projects/index.json", tree)
        for rel in tree:
            body = self.git("show", "origin/main:" + rel)
            self.assertNotIn("LOCAL_WORKSPACE_", body)
            self.assertNotIn("preserve additional data", body)

        peer = self.root.parent / "memory-receiver"
        peer.mkdir()
        self.git("init", "-b", "main", cwd=peer)
        self.git("remote", "add", "origin", str(self.remote), cwd=peer)
        config = {"AUTO_SKILLS_MEMORY_DIR": str(peer / "memory"),
                  "AUTO_SKILLS_JOURNAL_DIR": str(peer / "journal"),
                  "AUTO_SKILLS_REGISTRY_DIR": str(peer / "registry")}
        with mock.patch.dict(os.environ, config), mock.patch.object(sync, "EVOLUTION_DIR", peer), \
                mock.patch.object(op_journal, "_hostname", return_value="deskB"):
            cli(other_dir, "config", "--set", "sync.enabled=true")
            self.assertTrue(sync.pull_private_evolution())
            self.assertFalse(memory.index_path().exists())
            self.assertIn(pid, cli(other_dir, "projects"))
            cli(other_dir, "bind", ".", "--id", pid)
            self.assertEqual(memory.resolve_project(str(other_dir))[0], pid)
            self.assertNotIn("LOCAL_WORKSPACE_A", memory.index_path().read_text(encoding="utf-8"))
            self.assertEqual(bodies, {rel: (peer / rel).read_bytes() for rel in allowed})
            visible = cli(other_dir, "read", "key", "--project", ".")
            self.assertIn("current reference", visible)
            self.assertNotIn("older reference", visible)
            self.assertIn("project history", cli(other_dir, "read", "project", "--project", "."))
            rc, why = self.preview("--explain", "memory/projects/index.json")
            self.assertEqual((rc, why["reason"], why["content_checked"]), (0, "local-memory-index", False))
            with mock.patch.object(policy, "_remote_oid", side_effect=AssertionError("idle push")):
                self.assertTrue(sync.sync_private_evolution(notify=False))
            cli(other_dir, "append", "key", "--project", ".", "--text", "second workstation")
            self.assertTrue(sync.sync_private_evolution(notify=False))
        with mock.patch.object(op_journal, "_hostname", return_value="deskA"):
            self.assertTrue(sync.pull_private_evolution())
        self.assertEqual(memory.resolve_project(str(first_dir))[0], pid)
        self.assertIn("second workstation", cli(first_dir, "read", "key", "--project", "."))
        self.assertIn("current reference", cli(first_dir, "read", "key", "--project", "."))
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), local_before)
        self.assertEqual((self.root / (project + "KEY-archive.md")).read_bytes(),
                         bodies[project + "KEY-archive.md"])

    def test_memory_index_already_tracked_keeps_all_user_choices(self):
        self.git("init", "-b", "main")
        rel = "memory/projects/index.json"
        path = self.put(rel, '{"projects":{"example":{"path":"../relative"}}}')
        self.manual("old path mapping")
        self.put(rel, '{"projects":{"example":{"path":"/local/work"}}}')
        self.git("add", rel)
        staged = self.git("show", ":" + rel)
        path.write_bytes(b'{"projects":{"example":{"path":"../changed"}}}')
        self.put("memory/projects/example/KEY.md", "shared note\n")
        plan = policy.inspect(self.root, policy.Scope(memory=True))
        self.assertEqual(plan.tracked_excluded["local-memory-index"], 1)
        self.assertEqual(set(plan.selected), {"memory/projects/example/KEY.md"})
        self.assertTrue(policy.commit(self.root, plan, "shared memory")["committed"])
        self.assertEqual(self.git("show", ":" + rel), staged)
        self.assertIn("../relative", self.git("show", "HEAD:" + rel))
        self.assertIn(b"../changed", path.read_bytes())

    def test_snapshot_respects_staged_and_working_memory_edits(self):
        self.initialize()
        self.put("memory/config.yaml", "sync:\n  enabled: true\n")
        current = self.put("memory/MEMORY.md", "staged version\n")
        self.git("add", "memory/MEMORY.md")
        current.write_bytes(b"newer local edit\n")
        self.put("PROJECT.md", "unrelated\n")
        with mock.patch("agent_memory.pull_from_dsh") as importer:
            self.assertTrue(sync.sync_private_evolution(notify=False))
            importer.assert_not_called()
        self.assertEqual(current.read_bytes(), b"newer local edit\n")
        self.assertEqual(self.git("show", ":memory/MEMORY.md"), "staged version")
        self.assertEqual(self.git("show", "origin/main:PROJECT.md"), "unrelated")
        self.assertNotIn("memory/MEMORY.md", self.git("ls-tree", "-r", "--name-only", "origin/main"))

    def test_post_push_staged_journal_is_preserved(self):
        self.initialize()
        self.put("PROJECT.md", "approved\n")
        rel = "journal/v1/ops-lab.jsonl"
        send = policy.push

        def concurrent(*args, **kwargs):
            result = send(*args, **kwargs)
            self.put(rel, self.receipt("abcdef0"))
            self.git("add", rel)
            self.put(rel, self.receipt("abcdef1"))
            return result

        with mock.patch.object(op_journal, "_hostname", return_value="lab"), \
                mock.patch.object(policy, "push", side_effect=concurrent), \
                mock.patch.object(sync, "journal_record") as journal:
            self.assertTrue(sync.sync_private_evolution(notify=False))
            journal.assert_not_called()
        self.assertEqual(self.git("show", ":" + rel), self.receipt("abcdef0").strip())
        self.assertEqual((self.root / rel).read_text(), self.receipt("abcdef1"))
        self.assertNotIn(rel, self.git("ls-tree", "-r", "--name-only", "origin/main"))

    def test_removal_is_scoped(self):
        self.initialize(False)
        self.put(self.approved, json.dumps({"status": "approved", "id": self.id}))
        self.put("README.md")
        self.manual("approved knowledge")
        self.git("push", "-u", "origin", "main")
        (self.root / self.approved).unlink()
        self.assertFalse(policy.inspect(self.root, self.scope).selected)
        opts = policy.Scope(sync_approved=True)
        result = policy.commit(self.root, policy.inspect(self.root, opts), "withdraw")
        self.assertTrue(result["committed"])
        pushed = policy.push(self.root, opts)
        self.assertTrue(pushed["pushed"], pushed)
        self.assertNotIn("approved/", self.git("ls-tree", "-r", "--name-only", "origin/main"))
        self.assertIn(self.id, self.git("ls-tree", "-r", "--name-only", "HEAD^"))

    def test_all_unpushed_commits_are_checked(self):
        self.initialize()
        before = self.git("rev-parse", "origin/main")
        blocked = self.put("secrets/local-only.txt", "do not sync")
        self.manual("unrelated input")
        blocked.unlink()
        self.manual("undo unrelated input")
        self.put("PROJECT.md", "allowed\n")
        self.manual("allowed update")
        local = self.git("rev-parse", "HEAD")
        rc, preview = self.preview("--plan")
        self.assertEqual(rc, 0)
        self.assertTrue(preview["history_blocked"])
        self.assertGreater(preview["pending_commits"], 1)
        self.assertFalse(sync.sync_private_evolution(notify=False))
        self.assertEqual(self.git("rev-parse", "main", cwd=self.remote), before)
        self.assertEqual(self.git("rev-parse", "HEAD"), local)

    def test_push_rejects_extra_targets_and_wrong_branch(self):
        self.initialize()
        self.put("PROJECT.md", "body")
        self.manual("pending")
        self.git("config", "--add", "remote.origin.pushurl", str(self.remote))
        self.git("config", "--add", "remote.origin.pushurl", str(self.remote.parent / "second.git"))
        self.assertFalse(policy.push(self.root, self.scope)["pushed"])
        self.git("config", "--unset-all", "remote.origin.pushurl")
        self.git("switch", "-c", "work")
        before = self.git("rev-parse", "HEAD")
        self.put("README.md", "not main")
        self.assertFalse(sync.sync_private_evolution(notify=False))
        self.assertEqual(self.git("rev-parse", "HEAD"), before)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--offline-part"]:
        from run_checks import run_unittest_part
        sys.exit(run_unittest_part(sys.modules[__name__], sys.argv[2:]))
    unittest.main(verbosity=2)
