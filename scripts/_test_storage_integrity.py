#!/usr/bin/env python3
"""Offline regression of connection scoping, replay, append and read-only probes."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from unittest.mock import Mock, patch

if __package__:
    from . import db_sync as db
else:
    import db_sync as db

HERE = Path(__file__).resolve().parent
_NOTIFY = db._notify


def enqueue(value):
    return db.spool_add("router_audit", "record_router_audit_db",
                        (value, {"pipeline": []}), {}, ConnectionError("offline"))


class TestStorage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.first = self.root / "one" / "isolated.db"
        self.second = self.root / "two" / "isolated.db"
        env = patch.dict(os.environ, AUTO_SKILLS_DB_ISOLATE=str(self.first),
                         AUTO_SKILLS_SYNC_DISABLE="1")
        env.start()
        self.addCleanup(env.stop)
        db.close_db_pool()
        self.addCleanup(db.close_db_pool)
        notification = patch.object(db, "_notify")
        notification.start()
        self.addCleanup(notification.stop)

    def _directory_link(self, link, target):
        link.parent.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True)
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                           check=True, capture_output=True)
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(target, target_is_directory=True)
            self.addCleanup(link.unlink)

    def test_op_results_are_local_to_the_calling_thread(self):
        barrier = threading.Barrier(3)
        def report(index):
            db._set_op_result("status", db.OP_DONE, str(index))
            barrier.wait(timeout=15)
            return db.op_result("status")["detail"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(report, range(3))), ["0", "1", "2"])

    def test_an_unrelated_queue_cannot_supply_a_replay_or_receive_appends(self):
        foreign = self.root / "other.jsonl"
        sample = {"stream": "router_audit", "fn": "record_router_audit_db",
                  "args": ["unrelated", {}], "attempts": 0}
        data = (json.dumps(sample) + "\n").encode()
        foreign.write_bytes(data)
        path = db._spool_file()
        path.parent.mkdir(parents=True)
        os.link(foreign, path)
        with patch.object(db, "record_router_audit_db", return_value=True) as write, \
                redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            self.assertFalse(enqueue("current"))
            self.assertFalse(db.print_db_doctor())
            self.assertEqual(db.spool_replay(), (0, 1))
            write.assert_not_called()
            self.assertTrue(os.path.samefile(foreign, path))
            self.assertEqual(foreign.read_bytes(), data)

    def test_unrelated_dead_queue_keeps_the_original_record_pending(self):
        self.assertTrue(db.spool_add("router_audit", "unknown", (), {}, RuntimeError()))
        pending = db._spool_file().read_bytes()
        foreign = self.root / "other.jsonl"
        foreign.write_bytes(b"fixture\n")
        path = db._dead_file()
        os.link(foreign, path)
        with redirect_stderr(StringIO()):
            self.assertEqual(db.spool_replay(), (0, 1))
        self.assertEqual(db._spool_file().read_bytes(), pending)
        self.assertEqual(foreign.read_bytes(), b"fixture\n")

    def test_linked_spool_does_not_divert_writes_or_break_direct_inserts(self):
        other = self.root / "elsewhere"
        self._directory_link(db._spool_file().parent, other)
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            self.assertFalse(enqueue("current"))
            self.assertFalse(db.print_db_doctor())
            self.assertTrue(db.record_router_audit_db("ordinary", {}))
            self.assertEqual(db.spool_replay(), (0, 1))
        self.assertEqual(list(other.iterdir()), [])

    def test_linked_state_does_not_receive_health_or_log_writes(self):
        other = self.root / "elsewhere"
        self._directory_link(self.first.parent / "state", other)
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            db._health_record_failure(OSError())
            db._log_db_error("probe", OSError())
            self.assertFalse(enqueue("current"))
            self.assertFalse(db.print_db_doctor())
        self.assertEqual(list(other.iterdir()), [])

    def test_linked_health_cannot_supply_or_replace_status(self):
        other = self.root / "outside.json"
        other.write_bytes(b'{"breaker_open_until":99999999999}')
        path = db._health_file()
        path.parent.mkdir(parents=True)
        os.link(other, path)
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            self.assertEqual(db._load_health(), {})
            self.assertFalse(db.print_db_doctor())
            db._health_record_success()
        self.assertTrue(os.path.samefile(path, other))

    def test_linked_sqlite_file_or_sidecar_cannot_be_initialized(self):
        self.first.parent.mkdir()
        for suffix in ("", "-journal", "-wal", "-shm"):
            other = self.root / ("other" + suffix)
            other.write_bytes(b"")
            path = Path(str(self.first) + suffix)
            os.link(other, path)
            try:
                with self.subTest(suffix=suffix), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    with self.assertRaises(OSError):
                        db.init_database_tables(verbose=False)
                    self.assertFalse(db.print_db_doctor())
                    self.assertEqual(other.read_bytes(), b"")
                    self.assertTrue(os.path.samefile(path, other))
            finally:
                path.unlink(missing_ok=True)
                self.first.unlink(missing_ok=True)

    def test_default_sqlite_uses_only_the_verified_shared_vault(self):
        source = self.root / "source"
        vault = source / ".evolution"
        snapshot = source / ".dist" / "snapshot"
        (source / "scripts").mkdir(parents=True)
        (source / "SKILL.md").write_text("fixture", encoding="utf8")
        self._directory_link(snapshot / ".evolution", vault)
        with patch.object(db, "SKILL_ROOT", snapshot):
            self.assertEqual(db._sqlite_path({}), vault / "auto_skills.db")
            self.assertEqual(db._sqlite_path({"sqlite_path": ".evolution/local.db"}), vault / "local.db")
            self.assertEqual(db._evolution_dir(), vault)
        copy = self.root / "copy"
        self._directory_link(copy / ".evolution", self.root / "other")
        with patch.object(db, "SKILL_ROOT", copy), self.assertRaises(OSError):
            db._sqlite_path({})
        self.assertEqual(list(vault.iterdir()), [])

    def _automatic_route(self, marker):
        plan = {"query": marker, "task_tier": "FAST_PATH", "primary_focus": "code-review",
                "tier_reason": "reason " + marker, "advisory_notes": [marker],
                "pipeline": [{"order": 0, "skill": "code-review", "stage": "review",
                              "path": "/example/" + marker, "role": marker, "why": marker}]}
        audit = db.record_router_audit_db(marker, plan, automatic=True)
        self.assertEqual(plan["query"], marker)
        self.assertEqual(plan["pipeline"][0]["why"], marker)
        trace = db.record_tool_trace_db("auto-skills", "auto_router", action="route_dispatch",
                user_query=marker, stage="pre-flight", input_params={"mode": "auto", "more": marker},
                output_summary=marker, project_root="/example/" + marker)
        return audit, trace

    def test_automatic_route_omits_text_and_local_paths_during_outage_and_replay(self):
        marker = "fixture-unreviewed-query"
        for flag in (False, "true", 1):
            cfg = {**db.db_config(), "capture_route_context": flag}
            with patch.object(db, "db_config", return_value=cfg), redirect_stderr(StringIO()), \
                    patch.object(db, "get_db_connection", side_effect=ConnectionError("offline")):
                self.assertEqual(self._automatic_route(marker), (False, False))
        self.assertEqual(db.spool_count(), 6)
        self.assertNotIn(marker, db._spool_file().read_text(encoding="utf8"))
        self.assertEqual(db.spool_replay(), (6, 0))
        with closing(sqlite3.connect(self.first)) as check:
            queries = check.execute("SELECT * FROM router_audit_logs").fetchall()
            traces = check.execute("SELECT * FROM tool_execution_traces").fetchall()
            self.assertEqual((len(queries), len(traces)), (3, 3))
            self.assertIn("code-review", str(queries))
            self.assertNotIn(marker, str(queries) + str(traces))

    def test_old_automatic_events_use_current_privacy_settings(self):
        marker = "historical-context"
        plan = {"query": marker, "pipeline": [{"skill": "code-review", "path": marker}]}
        self.assertTrue(db.spool_add("router_audit", "record_router_audit_db",
                                     (marker, plan, "CODE"), {}, OSError()))
        self.assertTrue(db.spool_add("tool_trace", "record_tool_trace_db", (), {
            "skill_name": "auto-skills", "tool_name": "auto_router", "action": "route_dispatch",
            "user_query": marker, "project_root": marker, "output_summary": marker}, OSError()))
        self.assertEqual(db.spool_replay(), (2, 0))
        with closing(sqlite3.connect(self.first)) as check:
            for table in ("router_audit_logs", "tool_execution_traces"):
                rows = check.execute(f"SELECT * FROM {table}").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertNotIn(marker, str(rows))

    def test_route_context_requires_explicit_boolean_and_is_rechecked_on_retry(self):
        marker = "enabled-for-the-first-call"
        cfg = {**db.db_config(), "capture_route_context": True}
        with patch.object(db, "db_config", return_value=cfg), redirect_stderr(StringIO()):
            self.assertEqual(self._automatic_route(marker), (True, True))
            with patch.object(db, "get_db_connection", side_effect=ConnectionError("offline")):
                self.assertEqual(self._automatic_route("no-longer-enabled"), (False, False))
        self.assertEqual(db.spool_replay(), (2, 0))
        with closing(sqlite3.connect(self.first)) as check:
            for table in ("router_audit_logs", "tool_execution_traces"):
                rows = check.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                self.assertEqual(len(rows), 2)
                self.assertIn(marker, str(rows[0]))
                self.assertNotIn("no-longer-enabled", str(rows[1]))

    def _catalog_fixture(self):
        public = self.root / "tools"
        private = self.root / ".evolution" / "custom_skills"
        for folder, scope in ((public, "public"), (private, "private")):
            tool = folder / scope
            tool.mkdir(parents=True)
            (tool / "SKILL.md").write_text("---\nversion: unreleased-version\n---\n", encoding="utf-8")
            info = dict(path="/unrelated/local-placeholder", description=scope + " note",
                        category="general", has_skill_md=True)
            (folder / "registry.json").write_text(json.dumps({"tools": {scope: info}}), encoding="utf-8")
        return public, private

    def test_database_skill_import_defaults_to_public_even_with_invalid_private_catalog(self):
        _, private = self._catalog_fixture()
        (private / "registry.json").write_bytes(b"invalid JSON")
        for flag in (None, "true", 1, False):
            cfg = {**db.db_config(), "include_custom_skills": flag}
            with patch.object(db, "db_config", return_value=cfg), patch.object(db, "SKILL_ROOT", self.root):
                self.assertEqual(db.sync_skills_registry_to_db(), 1)
        with closing(sqlite3.connect(self.first)) as check:
            rows = check.execute("SELECT skill_name,path FROM skill_registry").fetchall()
            self.assertEqual(rows, [("public", "tools/public")])

    def test_private_skill_import_uses_minimal_reviewed_metadata(self):
        self._catalog_fixture()
        cfg = {**db.db_config(), "include_custom_skills": True}
        with patch.object(db, "db_config", return_value=cfg), patch.object(db, "SKILL_ROOT", self.root):
            self.assertEqual(db.sync_skills_registry_to_db(), 2)
        with closing(sqlite3.connect(self.first)) as check:
            rows = check.execute("SELECT skill_name,description,path,version FROM skill_registry "
                                 "WHERE scope='custom'").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][:3], ("private", "", ".evolution/custom_skills/private"))
            self.assertTrue(rows[0][3].startswith("content-"))
            self.assertNotIn("unreleased-version", str(rows))

    def test_skill_import_cannot_broaden_queued_scope(self):
        self._catalog_fixture()
        cfg = {**db.db_config(), "include_custom_skills": True}
        with patch.object(db, "SKILL_ROOT", self.root), redirect_stderr(StringIO()):
            with patch.object(db, "get_db_connection", side_effect=ConnectionError()):
                self.assertEqual(db.sync_skills_registry_to_db(), 0)
            self.assertTrue(db.spool_add("skill_registry", "sync_skills_registry_to_db", (), {}, OSError()))
            with patch.object(db, "db_config", return_value=cfg):
                self.assertEqual(db.spool_replay(), (2, 0))
                with patch.object(db, "get_db_connection", side_effect=ConnectionError()):
                    self.assertEqual(db.sync_skills_registry_to_db(), 0)
            self.assertEqual(db.spool_replay(), (1, 0))
        with closing(sqlite3.connect(self.first)) as check:
            self.assertEqual(check.execute("SELECT scope FROM skill_registry").fetchall(), [("public",)])

    def test_skill_import_checks_sources_before_connecting_and_never_queues_invalid_data(self):
        public, private = self._catalog_fixture()
        reg = public / "registry.json"
        copy = reg.read_bytes()
        cfg = {**db.db_config(), "include_custom_skills": True}
        with patch.object(db, "db_config", return_value=cfg), patch.object(db, "SKILL_ROOT", self.root), \
                patch.object(db, "get_db_connection") as connect, redirect_stderr(StringIO()):
            for sample in (b'{"tools":{"../outside":{}}}', b'{"tools":{"ok":{},"ok":{}}}',
                           b'{"tools":{"ok":{"category":"not a category"}}}', b'{"tools":[]}', b'{}',
                           b'{"tools":{"ok":{"weight":1e999}}}', b'{"tools":{"ok":{"weight":NaN}}}'):
                reg.write_bytes(sample)
                self.assertEqual(db.sync_skills_registry_to_db(), 0)
                self.assertEqual(db.op_result("sync_skills")["state"], db.OP_FAILED)
            reg.write_bytes(copy)
            os.link(private / "private" / "SKILL.md", self.root / "other.md")
            self.assertEqual(db.sync_skills_registry_to_db(), 0)
            self.assertEqual(db.op_result("sync_skills")["state"], db.OP_FAILED)
            connect.assert_not_called()
        self.assertFalse(self.first.parent.exists())

    def test_skill_import_preview_does_not_create_database_or_state(self):
        self._catalog_fixture()
        with patch.object(db, "SKILL_ROOT", self.root), patch.object(db, "_get_db_connection_raw") as connect, \
                patch.object(sys, "argv", ["db_sync.py", "--sync-skills", "--dry-run"]), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()), self.assertRaises(SystemExit) as stop:
            db.main()
        self.assertEqual(stop.exception.code, 0)
        connect.assert_not_called()
        self.assertIn("public=1", out.getvalue())
        self.assertIn("custom=0", out.getvalue())
        self.assertNotIn("private note", out.getvalue())
        self.assertFalse(self.first.parent.exists())

    def _prepare_task(self):
        stamp = "2026-09-30 19:30:00"
        task = dict(task_id="regression-1", task_name="test", holder_id="agent-1",
                    client="fixture", claimed_at=stamp, expires_at=stamp, expires_at_ts=1)
        self.assertTrue(db.record_task_claim_db(task))
        db.close_db_pool()
        return task

    def test_unencodable_progress_is_not_a_failed_write_or_a_lost_event(self):
        with TextIOWrapper(BytesIO(), encoding="ascii") as output, TextIOWrapper(
                BytesIO(), encoding="ascii") as errors, redirect_stdout(output), redirect_stderr(errors):
            self.assertTrue(db.init_database_tables())
            task = dict(task_id="one", task_name="测试", holder_id="fixture", client="test",
                        claimed_at="2026-02-03 10:11:12", expires_at="2026-02-03 14:00:00")
            with patch.object(db, "get_db_connection", side_effect=ConnectionError("offline")):
                self.assertFalse(db.record_task_claim_db(task))
            self.assertEqual(db.spool_count(), 1)
            self.assertEqual(db.spool_replay(), (1, 0))
            self.assertEqual(db.spool_count(), 0)
            self.assertEqual((output.encoding, errors.encoding), ("ascii", "ascii"))

    def test_delayed_completion_preserves_the_current_owner_and_records_original_work(self):
        task = self._prepare_task()
        old = dict(task, done_time="2026-10-01 13:30:00")
        with patch.object(db, "get_db_connection", side_effect=ConnectionError("offline")), \
                redirect_stderr(StringIO()):
            self.assertFalse(db.record_task_done_db(old))
        newer = dict(task, holder_id="agent-2", claimed_at="2026-10-02 00:00:00",
                     expires_at="2026-10-02 01:00:00", expires_at_ts=2)
        with patch.object(db, "_maybe_replay"):
            self.assertTrue(db.record_task_claim_db(newer))
        self.assertEqual(db.spool_replay(), (1, 0))
        with closing(sqlite3.connect(self.first)) as check:
            self.assertEqual(check.execute("SELECT holder_id,status FROM nm_tasks").fetchall(),
                             [("agent-2", "IN_PROGRESS")])
            self.assertEqual(check.execute("SELECT agent_id,status FROM nm_work_logs").fetchall(),
                             [("agent-1", "COMPLETED")])

    def test_explicit_completion_never_marks_the_same_id_in_another_project_done(self):
        task = self._prepare_task()
        self.assertTrue(db.record_task_done_db(task, project_root="another-project"))
        with closing(sqlite3.connect(self.first)) as check:
            self.assertEqual(check.execute("SELECT status FROM nm_tasks").fetchall(), [("IN_PROGRESS",)])
            self.assertEqual(check.execute("SELECT project_root FROM nm_work_logs").fetchall(),
                             [("another-project",)])

    def _task_state(self, task_id="regression-1"):
        with closing(sqlite3.connect(self.first)) as check:
            return check.execute("SELECT holder_id,project_root,status,expires_at_ts FROM nm_tasks "
                                 "WHERE task_id=?", (task_id,)).fetchone()

    def test_direct_claim_never_overwrites_the_same_id_in_another_project(self):
        task = self._prepare_task()
        competing = dict(task, holder_id="agent-2", claimed_at="2026-10-02 00:00:00")
        with redirect_stderr(StringIO()) as err:
            self.assertFalse(db.record_task_claim_db(competing, "private-other-project"))
        self.assertNotIn("private-other-project", err.getvalue())
        self.assertIn("项目", err.getvalue())
        self.assertEqual(self._task_state(), ("agent-1", "", "IN_PROGRESS", 1))
        self.assertEqual(db.spool_count(), 0)

    def test_long_path_prefix_is_never_used_to_identify_a_different_project(self):
        task = dict(self._prepare_task(), task_id="long-root")
        common = "/long" * 60
        with redirect_stderr(StringIO()):
            self.assertTrue(db.record_task_claim_db(task, common + "/first"))
            self.assertTrue(db.record_task_done_db(task, common + "/second"))
            self.assertEqual(self._task_state("long-root")[2], "IN_PROGRESS")
            self.assertTrue(db.record_task_done_db(task, common + "/first"))
            self.assertEqual(self._task_state("long-root")[2], "COMPLETED")

    def test_renew_and_release_are_conditional_on_the_active_claim(self):
        task = self._prepare_task()
        renewal = dict(task, expires_at_ts=12, expires_at="2026-10-01 12:00:00")
        self.assertTrue(db.record_task_claim_db(renewal, action="renew"))
        self.assertTrue(db.record_task_claim_db(task, action="renew"))
        self.assertEqual(self._task_state(), ("agent-1", "", "IN_PROGRESS", 12))
        other = dict(renewal, holder_id="another", expires_at_ts=22)
        self.assertTrue(db.record_task_claim_db(other, action="release"))
        self.assertEqual(self._task_state(), ("agent-1", "", "IN_PROGRESS", 12))
        self.assertTrue(db.record_task_claim_db(renewal, action="release"))
        self.assertTrue(db.record_task_claim_db(dict(renewal, expires_at_ts=40), action="renew"))
        self.assertTrue(db.record_task_claim_db(renewal))
        self.assertEqual(self._task_state(), ("agent-1", "", "RELEASED", 12))
        self.assertTrue(db.record_task_claim_db(other))
        self.assertEqual(self._task_state(), ("another", "", "IN_PROGRESS", 22))
        self.assertTrue(db.record_task_claim_db(renewal, action="release"))
        self.assertEqual(self._task_state(), ("another", "", "IN_PROGRESS", 22))
        self.assertEqual(db.spool_count(), 0)

    def test_offline_release_does_not_lose_its_action_or_reopen_after_replay(self):
        task = self._prepare_task()
        with patch.object(db, "get_db_connection", side_effect=ConnectionError("offline")), \
                redirect_stderr(StringIO()):
            self.assertFalse(db.record_task_claim_db(task, action="release"))
            self.assertFalse(db.record_task_claim_db(task))
            self.assertFalse(db.record_task_claim_db(dict(task, expires_at_ts=4), action="renew"))
        self.assertEqual(db.spool_count(), 3)
        with redirect_stderr(StringIO()):
            self.assertEqual(db.spool_replay(), (3, 0))
        self.assertEqual(self._task_state(), ("agent-1", "", "RELEASED", 1))
        self.assertEqual(db.spool_count(), 0)

    def test_stale_same_agent_completion_preserves_the_later_claim_and_logs_the_original_start(self):
        task = self._prepare_task()
        newer = dict(task, claimed_at="2026-10-02 00:00:00", expires_at="2026-10-02 03:00:00",
                     expires_at_ts=5)
        self.assertTrue(db.record_task_claim_db(newer))
        done = dict(task, done_time="2026-09-30 19:35:00", start_time=task["claimed_at"])
        self.assertTrue(db.record_task_done_db(done))
        self.assertTrue(db.record_task_claim_db(task))
        self.assertEqual(self._task_state(), ("agent-1", "", "IN_PROGRESS", 5))
        with closing(sqlite3.connect(self.first)) as check:
            self.assertEqual(check.execute("SELECT start_time FROM nm_work_logs").fetchone()[0],
                             task["claimed_at"])

    def test_three_same_second_handoffs_converge_in_every_delivery_order(self):
        from itertools import permutations
        sample = self._prepare_task()
        # Different clients have independent counters. Alphabetical order cannot rank them.
        holders = ["NM-Y-007", "NM-Z-002", "NM-A-001"]
        for queued in (False, True):
            for n, order in enumerate(permutations(range(3))):
                task_id = f"order-{queued}-{n}"
                with self.subTest(queued=queued, order=order), redirect_stderr(StringIO()):
                    for j in order:
                        entry = dict(sample, task_id=task_id, holder_id=holders[j],
                                     previous_holder_ids=holders[:j], expires_at_ts=8-j)
                        if queued:
                            self.assertTrue(db.spool_add("task_claim", "record_task_claim_db",
                                                         (entry, ""), {}, OSError()))
                        else:
                            self.assertTrue(db.record_task_claim_db(entry))
                    if queued:
                        self.assertEqual(db.spool_replay(), (3, 0))
                    self.assertEqual(self._task_state(task_id), (holders[-1], "", "IN_PROGRESS", 6))

    def test_same_second_long_client_ids_preserve_the_rotation_proof(self):
        sample = dict(self._prepare_task(), task_id="long-client")
        a, b = ["NM-" + ("client-" * 12) + str(n) for n in range(2)]
        with redirect_stderr(StringIO()) as errors:
            self.assertTrue(db.record_task_claim_db(dict(sample, holder_id=a, previous_holder_ids=[])))
            self.assertTrue(db.record_task_claim_db(dict(sample, holder_id=b, previous_holder_ids=[a])))
            self.assertTrue(db.record_task_done_db(dict(sample, holder_id=a)))
            self.assertEqual(self._task_state("long-client")[2], "IN_PROGRESS")
            self.assertTrue(db.record_task_done_db(dict(sample, holder_id=b)))
            self.assertEqual(self._task_state("long-client")[2], "COMPLETED")
        self.assertNotIn("client-", errors.getvalue())

    def test_renew_or_release_preceding_its_initial_claim_uses_the_verified_handoff(self):
        sample = self._prepare_task()
        for action in ("renew", "release"):
            for same_second in (True, False):
                tid = f"early-{action}-{same_second}"
                old = dict(sample, task_id=tid, previous_holder_ids=[])
                new = dict(old, holder_id="agent-2", expires_at_ts=3, previous_holder_ids=["agent-1"])
                if not same_second:
                    new.update(claimed_at="2026-09-30 19:30:01", previous_holder_ids=[])
                self.assertTrue(db.record_task_claim_db(old))
                with patch.object(db, "_maybe_replay"), redirect_stderr(StringIO()):
                    self.assertTrue(db.spool_add("task_claim", "record_task_claim_db",
                                                 (new, ""), {}, ConnectionError("offline")))
                    self.assertTrue(db.record_task_claim_db(dict(new, expires_at_ts=10), action=action))
                    self.assertEqual(db.spool_replay(), (1, 0))
                    self.assertTrue(db.record_task_claim_db(dict(old, expires_at_ts=50), action="renew"))
                state = "RELEASED" if action == "release" else "IN_PROGRESS"
                self.assertEqual(self._task_state(tid), ("agent-2", "", state, 10))

    def test_completion_can_arrive_before_the_first_direct_claim(self):
        sample = self._prepare_task()
        task = dict(sample, task_id="direct-last", previous_holder_ids=[])
        self.assertTrue(db.record_task_done_db(dict(task, done_time="2026-09-30 19:39:00")))
        self.assertTrue(db.record_task_claim_db(task))
        self.assertEqual(self._task_state("direct-last")[2], "COMPLETED")

    def test_lease_and_implementation_fields_are_never_spooled(self):
        task = dict(self._prepare_task(), lease_id="local-only-string", previous_holder_ids=["NM-Y-007"],
                    _lock_file="private-path", unrelated="private-value")
        with patch.object(db, "get_db_connection", side_effect=ConnectionError("offline")), \
                redirect_stderr(StringIO()):
            self.assertFalse(db.record_task_claim_db(task))
            self.assertFalse(db.record_task_done_db(task))
        raw = db._spool_file().read_text(encoding="utf-8")
        for marker in ("local-only-string", "_lock_file", "private-path", "private-value", "lease_id"):
            self.assertNotIn(marker, raw)
        self.assertEqual(json.loads(raw.splitlines()[0])["args"][0]["previous_holder_ids"], ["NM-Y-007"])

    def test_delayed_claim_cannot_reopen_completed_work_or_overwrite_a_new_lease(self):
        task = self._prepare_task()
        self.assertTrue(db.record_task_done_db(task))
        db.close_db_pool()
        def late(info):
            self.assertTrue(db.spool_add("task_claim", "record_task_claim_db",
                                         (info, ""), {}, OSError("offline")))
            with redirect_stderr(StringIO()) as err:
                self.assertEqual(db.spool_replay(), (1, 0))
            self.assertIn("已保留现有状态", err.getvalue())
        with closing(sqlite3.connect(self.first)) as check:
            late(task)
            self.assertEqual(check.execute("SELECT status FROM nm_tasks").fetchone(), ("COMPLETED",))
            replacement = dict(task, holder_id="agent-2", claimed_at="2026-10-03 00:00:00",
                               expires_at="2026-10-03 01:00:00", expires_at_ts=4)
            self.assertTrue(db.record_task_claim_db(replacement))
            late(task)
            late(dict(replacement, expires_at_ts=2))
            self.assertEqual(check.execute("SELECT holder_id,status,expires_at_ts FROM nm_tasks").fetchall(),
                             [("agent-2", "IN_PROGRESS", 4)])
            self.assertEqual(check.execute("SELECT COUNT(*) FROM db_replay_receipts").fetchone(), (0,))

    def test_queued_claim_after_an_earlier_done_event_does_not_revive_the_task(self):
        task = dict(task_id="race", task_name="test", holder_id="old", client="fixture",
                    claimed_at="2026-09-30 19:30:00", expires_at="2026-09-30 19:45:00", expires_at_ts=1)
        self.assertTrue(db.record_task_done_db(dict(task, done_time="2026-09-30 19:40:00")))
        self.assertTrue(db.spool_add("task_claim", "record_task_claim_db", (task, ""), {}, OSError()))
        self.assertEqual(db.spool_replay(), (1, 0))
        with closing(sqlite3.connect(self.first)) as check:
            self.assertEqual(check.execute("SELECT status FROM nm_tasks").fetchone(), ("COMPLETED",))

    def test_completed_task_and_journal_commit_together(self):
        task = self._prepare_task()
        with closing(sqlite3.connect(self.first, isolation_level=None)) as check:
            check.execute("""CREATE TRIGGER offline BEFORE INSERT ON nm_work_logs
                             BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
            with redirect_stderr(StringIO()):
                self.assertFalse(db.record_task_done_db(task))
            self.assertEqual(check.execute("SELECT status FROM nm_tasks").fetchall(), [("IN_PROGRESS",)])
            self.assertEqual(db.spool_count(), 1)
            self.assertIsNone(db._POOL["conn"])
            check.execute("DROP TRIGGER offline")
            self.assertEqual(db.spool_replay(), (1, 0))
            self.assertEqual(check.execute("SELECT status FROM nm_tasks").fetchall(), [("COMPLETED",)])
            self.assertEqual(check.execute("SELECT task_id FROM nm_work_logs").fetchall(), [("regression-1",)])

    def test_failed_reference_import_is_atomic_and_reads_data_only(self):
        self._prepare_task()
        refs = self.root / "references.py"
        effect = self.root / "unrelated.out"
        refs.write_text("from pathlib import Path\n"
                        'references_100 = ["[1] First", "[2] Second"]\n'
                        f"Path({str(effect)!r}).touch()\n", encoding="utf-8")
        with closing(sqlite3.connect(self.first, isolation_level=None)) as check:
            check.execute("""CREATE TRIGGER offline BEFORE INSERT ON academic_references
                             WHEN NEW.ref_index = 2 BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
            with redirect_stdout(StringIO()):
                self.assertEqual(db.import_academic_references_file(str(refs)), 0)
            self.assertFalse(effect.exists())
            self.assertEqual(check.execute("SELECT COUNT(*) FROM academic_references").fetchone(), (0,))
            self.assertEqual(db.spool_count(), 1)
            check.execute("DROP TRIGGER offline")
            stdout = StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(db.spool_replay(), (1, 0))
            self.assertEqual(stdout.getvalue(), "")
            self.assertFalse(effect.exists())
            self.assertEqual(check.execute("SELECT COUNT(*) FROM academic_references").fetchone(), (2,))

    def test_literal_only_import_rejects_dynamic_references_without_replaying(self):
        refs = self.root / "references.py"
        refs.write_text('references = ["citation " + str(i) for i in range(2)]\n', encoding="utf-8")
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(db.import_academic_references_file(str(refs)), 0)
        self.assertEqual(db.op_result("import_refs")["state"], db.OP_FAILED)
        self.assertEqual(db.spool_count(), 0)
        self.assertFalse(self.first.exists())

    def test_bulk_skill_import_rolls_back_after_middle_write_error(self):
        self._prepare_task()
        registry = self.root / "tools" / "registry.json"
        registry.parent.mkdir()
        registry.write_text('{"tools":{"first":{},"second":{}}}', encoding="utf-8")
        with closing(sqlite3.connect(self.first, isolation_level=None)) as check, \
                patch.object(db, "SKILL_ROOT", self.root), redirect_stderr(StringIO()):
            check.execute("""CREATE TRIGGER offline BEFORE INSERT ON skill_registry
                             WHEN NEW.skill_name = 'second' BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
            self.assertEqual(db.sync_skills_registry_to_db(), 0)
            self.assertEqual(db.op_result("sync_skills")["state"], db.OP_FAILED)
            self.assertEqual(check.execute("SELECT count(*) FROM skill_registry").fetchone(), (0,))
            check.execute("DROP TRIGGER offline")
            self.assertEqual(db.spool_replay(), (1, 0))
            self.assertEqual(check.execute("SELECT count(*) FROM skill_registry").fetchone(), (2,))

    def test_writes_close_failed_connections_and_discard_pooled_handles(self):
        for operation in (lambda: db.record_router_audit_db("one", {}),
                          lambda: db.record_task_claim_db({}),
                          lambda: db.record_task_done_db({}),
                          lambda: db.record_tool_trace_db("tool", "test"),
                          lambda: db.cleanup_expired_traces(force=True)):
            raw = Mock()
            raw.cursor.side_effect = ConnectionError("fixture")
            with self.subTest(operation=operation), patch.object(db, "get_db_connection",
                      return_value=db._PooledConnection(raw)), patch.object(db.config_manager,
                      "get_value", return_value=False), redirect_stderr(StringIO()):
                self.assertFalse(operation())
                raw.close.assert_called_once()
                self.assertIsNone(db._POOL["conn"])

    def test_reject_nonpositive_cleanup_without_a_query(self):
        for value in (-30, 0, False, None, "0", "abc", 1.5):
            with self.subTest(value=value), patch.object(db, "get_db_connection") as connect:
                self.assertEqual(db.cleanup_expired_traces(value, force=True), 0)
                self.assertEqual(db.op_result("cleanup")["state"], db.OP_FAILED)
                connect.assert_not_called()

    def test_quoted_false_and_invalid_flags_do_not_enable_a_stream(self):
        for value in ("false", "off", "no", "0", "anything", 2, None, [], {}):
            fake = {"enabled": True, "streams": {"router_audit": value},
                    "failover": {"spool_enabled": value}}
            with self.subTest(value=value), patch.object(db, "db_config", return_value=fake):
                self.assertFalse(db.is_stream_enabled("router_audit"))
                self.assertTrue(db.is_stream_enabled("task_done"))
                self.assertFalse(enqueue("no"))
        self.assertEqual(db.spool_count(), 0)

    def test_isolation_switch_never_reuses_old_connection(self):
        self.assertTrue(db.record_router_audit_db("one", {}))
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(self.second)
        self.assertTrue(db.record_router_audit_db("two", {}))
        db.close_db_pool()
        for file, name in ((self.first, "one"), (self.second, "two")):
            self.assertTrue(file.exists())
            with closing(sqlite3.connect(file.as_uri()+"?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("SELECT query_text FROM router_audit_logs").fetchall(), [(name,)])

    def test_returning_same_connection_twice_does_not_poison_pool(self):
        conn = db.get_db_connection()
        conn.close()
        reused = db.get_db_connection()
        conn.close()
        other = db.get_db_connection()
        try:
            self.assertIsNot(getattr(reused, "_raw", reused), getattr(other, "_raw", other))
        finally:
            reused.close()
            other.close()
        with closing(db.get_db_connection()) as conn:
            with conn.cursor() as c:
                c.execute("SELECT 1")
                self.assertEqual(c.fetchone(), (1,))

    def test_worker_does_not_get_parent_sqlite_handle(self):
        with closing(db.get_db_connection()):
            pass
        with ThreadPoolExecutor(1) as executor:
            self.assertTrue(executor.submit(db.record_router_audit_db, "worker", {}).result(timeout=20))
        self.assertEqual(db.spool_count(), 0)

    def test_read_only_wal_probe_does_not_create_auxiliary_files_or_read_stale_rows(self):
        self._prepare_task()
        with closing(sqlite3.connect(self.first, isolation_level=None)) as con:
            self.assertEqual(con.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        def files():
            return {f.name: f.read_bytes() for f in self.first.parent.iterdir() if f.is_file()}
        clean = files()
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertTrue(db.print_db_doctor())
            self.assertTrue(db.print_db_status())
        self.assertEqual(clean, files())
        writer = """
import sqlite3, sys
con = sqlite3.connect(sys.argv[1], isolation_level=None)
con.execute("CREATE TABLE recent(y)")
print("ready", flush=True)
input()
con.close()
"""
        with subprocess.Popen([sys.executable, "-B", "-c", writer, str(self.first)],
                              text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                self.assertEqual(proc.stdout.readline().strip(), "ready")
                active = files()
                with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                    self.assertFalse(db.print_db_doctor())
                    self.assertFalse(db.print_db_status())
                self.assertIn("WAL", out.getvalue() + err.getvalue())
                self.assertEqual(files(), active)
            finally:
                proc.communicate("\n", timeout=15)
        with redirect_stdout(StringIO()):
            self.assertTrue(db.print_db_status())

    def test_read_only_probe_refuses_a_database_changed_while_reading(self):
        self._prepare_task()
        probe = db._get_db_connection_raw(read_only=True)
        try:
            self.assertEqual(probe.execute("SELECT count(*) FROM nm_tasks").fetchone(), (1,))
            earlier = self.first.stat().st_mtime_ns
            os.utime(self.first, ns=(earlier, earlier + 5_000_000_000))
            with self.assertRaises(OSError):
                probe.close()
        finally:
            try:
                probe.close()
            except OSError:
                pass

    def test_doctor_reads_the_schema_before_claiming_sqlite_is_healthy(self):
        self.first.parent.mkdir()
        self.first.write_bytes(b"not a sqlite file")
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertFalse(db.print_db_doctor())
        self.assertEqual(self.first.read_bytes(), b"not a sqlite file")

    def test_mysql_probes_do_not_create_database(self):
        class FakeOperationalError(Exception):
            pass
        driver = Mock()
        driver.err.OperationalError = FakeOperationalError
        driver.connect.side_effect = FakeOperationalError(1049, "test database not present")
        fake = {"type": "mysql", "host": "no-network.invalid", "user": "fixture", "enabled": True}
        with patch.object(db, "db_config", return_value=fake), patch.object(db, "pymysql", driver), \
                patch.object(db, "_resolve_password", return_value=""), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertFalse(db.print_db_status())
            self.assertFalse(db.print_db_doctor())
        self.assertEqual(driver.connect.call_count, 2)
        self.assertTrue(all("database" in call.kwargs for call in driver.connect.call_args_list))
        self.assertFalse(self.first.parent.exists())

    def test_database_does_not_follow_unconfirmed_copy_or_broken_override(self):
        cfg = {"enabled": True, "type": "sqlite", "sqlite_path": str(self.first)}
        for scope, error in (((True, "DEPLOYED_COPY"), None), ((True, "UNSAFE_COPY_STORAGE"), None),
                             ((True, "INVALID_SNAPSHOT"), None), ((False, None), "INVALID_OVERRIDE"),
                             ((False, None), "UNTRUSTED_ROOT"), ((False, None), "MISSING_PYYAML")):
            with self.subTest(scope=scope, error=error), patch.dict(os.environ, AUTO_SKILLS_DB_ISOLATE=""), \
                    patch.object(db.config_manager, "deployment_write_scope", return_value=scope), \
                    patch.object(db.config_manager, "read_value_status", return_value=(cfg, error)), \
                    patch.object(db.config_manager, "get_value", return_value=cfg), \
                    patch.object(db, "_get_db_connection_raw") as connect, redirect_stderr(StringIO()), \
                    redirect_stdout(StringIO()):
                self.assertFalse(db.is_db_enabled())
                self.assertFalse(db.record_router_audit_db("not-allowed", {}))
                with patch.object(sys, "argv", ["db_sync.py", "--init-db"]), self.assertRaises(SystemExit) as stop:
                    db.main()
                self.assertNotEqual(stop.exception.code, 0)
                connect.assert_not_called()
        self.assertFalse(self.first.parent.exists())

    def test_breaker_notification_checks_global_scope_and_channel_before_dispatch(self):
        import urllib.request
        cfg = {"enabled": True, "type": "sqlite", "failover": {"notify_on_breaker": True}}
        notices = {"enabled": True, "serverchan_sendkey": "fixture"}
        for scope, allowed, channels, isolate, expected in (
                ((False, None), False, None, "", 0),
                ((False, None), True, ["wecom"], "", 0),
                ((True, None), True, None, "", 0),
                ((True, "INVALID_SNAPSHOT"), True, None, "", 0),
                ((False, None), True, None, str(self.first), 0),
                ((False, None), True, ["serverchan"], "", 1)):
            with self.subTest(scope=scope, allowed=allowed, channels=channels, isolate=bool(isolate)), \
                    patch.dict(os.environ, AUTO_SKILLS_DB_ISOLATE=isolate), \
                    patch.object(db, "db_config", return_value=cfg), \
                    patch.object(db.config_manager, "deployment_write_scope", return_value=scope), \
                    patch.object(db.config_manager, "get_value", return_value=notices), \
                    patch.object(db.config_manager, "read_value_status", return_value=(notices, None)), \
                    patch("notify_push.resolve_notify_policy", return_value=(allowed, channels)), \
                    patch.object(urllib.request, "build_opener") as build, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                response = build.return_value.open.return_value
                response.status = 200
                response.read.return_value = b'{"code":0}'
                _NOTIFY("unit", "offline fixture")
                self.assertEqual(build.return_value.open.call_count, expected)

    def test_disabled_database_initialization_does_not_connect(self):
        with patch.object(db, "db_config", return_value={"enabled": False}), \
                patch.object(db, "_get_db_connection_raw") as connect, \
                patch.object(sys, "argv", ["db_sync.py", "--init-db"]), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()), \
                self.assertRaises(SystemExit) as stop:
            db.main()
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("[SKIP]", out.getvalue())
        connect.assert_not_called()

    def test_probe_and_write_commands_are_mutually_exclusive(self):
        for flags in (("--status", "--init-db"), ("--status", "--flush-spool"),
                      ("--strict", "--cleanup-traces", "1"), ("--doctor", "--sync-skills"),
                      ("--import-refs", "file.py", "--flush-spool")):
            with self.subTest(options=flags), patch.object(sys, "argv", ["db_sync.py", *flags]), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as error:
                    db.main()
                self.assertEqual(error.exception.code, 2)
                self.assertFalse(self.first.parent.exists())

    def test_probe_configuration_is_read_only_even_when_no_base_file_exists(self):
        states = []
        original = db.db_config

        def read():
            states.append(db.config_manager.is_read_only())
            return original()

        with patch.object(db, "db_config", side_effect=read), redirect_stdout(StringIO()):
            self.assertTrue(db.print_db_status())
            self.assertTrue(db.print_db_doctor())
        self.assertTrue(states and all(states))
        self.assertFalse(self.first.parent.exists())

    def test_init_error_does_not_echo_the_driver(self):
        marker = "fixture driver diagnostics"
        with patch.object(db, "init_database_tables", side_effect=OSError(marker)), \
                patch.object(sys, "argv", ["db_sync.py", "--init-db"]), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err, \
                self.assertRaises(SystemExit) as stop:
            db.main()
        self.assertEqual(stop.exception.code, 1)
        self.assertNotIn(marker, out.getvalue()+err.getvalue())
        self.assertIn("OSError", err.getvalue())

    def test_disabled_spooling_never_auto_consumes_existing_private_records(self):
        self.assertTrue(enqueue("private event"))
        before = db._spool_file().read_bytes()
        with patch.object(db, "_failover_cfg", return_value={"spool_enabled": "false"}):
            with closing(db.get_db_connection()):
                pass
        self.assertEqual(db._spool_file().read_bytes(), before)
        self.assertEqual(db.spool_replay(), (1, 0))

    def test_invalid_numeric_options_do_not_escape_the_failover_path(self):
        invalid = {"breaker_threshold": "no number", "breaker_cooldown_seconds": [],
                   "spool_max_records": None, "replay_interval_seconds": "not a duration",
                   "max_attempts": "NaN", "replay_batch": {}, "spool_max_age_days": "NaN"}
        with patch.object(db, "_failover_cfg", return_value=invalid):
            with patch.object(db, "_get_db_connection_raw", side_effect=ConnectionError("offline")):
                self.assertFalse(db.record_router_audit_db("one", {}))
            self.assertEqual(db.spool_count(), 1)
            self.assertEqual(db.health_state()["consecutive_failures"], 1)
            self.assertTrue(db.record_router_audit_db("two", {}))
            self.assertEqual(db.spool_count(), 0)
        with closing(sqlite3.connect(self.first)) as check:
            self.assertEqual(check.execute("SELECT count(*) FROM router_audit_logs").fetchone(), (2,))

    def test_sqlite_replaced_under_the_same_name_uses_new_file_schema(self):
        self.assertTrue(db.record_router_audit_db("first", {}))
        db.close_db_pool()
        old = self.root / "first-copy.db"
        self.first.rename(old)
        with closing(sqlite3.connect(self.first)) as check:
            check.execute("CREATE TABLE unrelated_info(x TEXT)")
        self.assertTrue(db.record_router_audit_db("second", {}))
        db.close_db_pool()
        for path, query in ((self.first, "second"), (old, "first")):
            with closing(sqlite3.connect(path)) as check:
                self.assertEqual(check.execute("SELECT query_text FROM router_audit_logs").fetchall(), [(query,)])

    def test_explicit_disabled_values(self):
        for raw in (None, False, "false", "off", "0", "not-configured", 0, [], 2):
            with self.subTest(value=raw), patch.object(db, "db_config", return_value={"enabled": raw}):
                self.assertFalse(db.is_db_enabled())

    def test_append_separates_records_even_after_interrupted_newline(self):
        self.assertTrue(enqueue("first"))
        path = db._spool_file()
        path.write_bytes(path.read_bytes().rstrip(b"\r\n"))
        self.assertTrue(enqueue("second"))
        self.assertEqual([r["args"][0] for r in db._read_spool(strict=True)], ["first", "second"])
        partial = b"\xffpartial"
        path.write_bytes(partial)
        self.assertTrue(enqueue("third"))
        self.assertTrue(path.read_bytes().startswith(partial+b"\n"))
        self.assertEqual(db.spool_count(), 2)
        with redirect_stderr(StringIO()):
            self.assertEqual(db.spool_replay(), (0, 1))
        self.assertTrue(path.read_bytes().startswith(partial+b"\n"))

    def test_database_commit_survives_queue_rewrite_failure_without_duplicate_writes(self):
        task = self._prepare_task()
        for _ in range(2):
            self.assertTrue(enqueue("two distinct events with same content"))
        self.assertTrue(db.spool_add("task_done", "record_task_done_db", (task,), {}, RuntimeError()))
        self.assertTrue(db.spool_add("tool_trace", "record_tool_trace_db", ("skill", "tool"), {}, RuntimeError()))
        original = db._spool_file().read_bytes()
        with patch.object(db, "_write_spool", side_effect=OSError("fixture")), redirect_stderr(StringIO()):
            self.assertEqual(db.spool_replay(), (0, 1))
        self.assertEqual(db._spool_file().read_bytes(), original)
        db.close_db_pool()
        with closing(sqlite3.connect(self.first)) as check:
            counts = {"nm_work_logs": 1, "router_audit_logs": 2, "tool_execution_traces": 1}
            for table, expected in counts.items():
                self.assertEqual(check.execute("SELECT COUNT(*) FROM " + table).fetchone(), (expected,))
            self.assertEqual(db.spool_replay(), (4, 0))
            self.assertEqual(db.spool_count(), 0)
            for table, expected in counts.items():
                self.assertEqual(check.execute("SELECT COUNT(*) FROM " + table).fetchone(), (expected,))
            self.assertEqual(check.execute("SELECT COUNT(*) FROM db_replay_receipts").fetchone(), (0,))

    def test_dead_letter_rewrite_failure_does_not_duplicate_dead_letter(self):
        self.assertTrue(db.spool_add("router_audit", "obsolete", (), {}, RuntimeError()))
        with patch.object(db, "_write_spool", side_effect=OSError("fixture")), redirect_stderr(StringIO()):
            self.assertEqual(db.spool_replay(), (0, 1))
        self.assertEqual(db.spool_count(), 1)
        self.assertEqual(db._count_lines(db._dead_file()), 1)
        self.assertEqual(db.spool_replay(), (0, 1))
        self.assertEqual(db.spool_count(), 0)
        self.assertEqual(db._count_lines(db._dead_file()), 1)

    def test_duplicate_keys_in_queue_never_consume_a_valid_neighbour(self):
        self.assertTrue(enqueue("first"))
        path = db._spool_file()
        line = b'{"stream":"router_audit","fn":"a","fn":"record_router_audit_db","args":["old",{}]}\n'
        before = path.read_bytes()+line
        path.write_bytes(before)
        with redirect_stderr(StringIO()):
            self.assertEqual(db.spool_replay(), (0, 1))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.first.exists())

    def test_reference_replay_is_bound_to_original_bytes(self):
        refs = self.root / "data.json"
        refs.write_text('["[1] Original"]', encoding="utf-8")
        with patch.object(db, "get_db_connection", side_effect=OSError("offline")):
            self.assertEqual(db.import_academic_references_file(str(refs)), 0)
        refs.write_text('["[1] Replacement"]', encoding="utf-8")
        self.assertEqual(db.spool_replay(), (0, 1))
        self.assertEqual(db.spool_count(), 1)
        self.assertFalse(self.first.exists())
        refs.write_text('["[1] Original"]', encoding="utf-8")
        self.assertEqual(db.spool_replay(), (1, 0))
        with closing(sqlite3.connect(self.first)) as check:
            self.assertEqual(check.execute("SELECT raw_citation FROM academic_references").fetchone(),
                             ("[1] Original",))

    def test_bad_health_data_is_diagnostic_only(self):
        health = db._health_file()
        health.parent.mkdir(parents=True)
        for value in [{"alias": "no"}, 900, ["list"], "ConnectionError: private fixture value"]:
            health.write_text(json.dumps({"last_error": value, "consecutive_failures": None,
                                         "last_error_at": "2026-01-01T00:00:00"}), encoding="utf-8")
            before = health.read_bytes()
            with self.subTest(value=value), redirect_stdout(StringIO()) as out:
                self.assertTrue(db.print_db_doctor())
                self.assertNotIn("private fixture value", out.getvalue())
                self.assertEqual(health.read_bytes(), before)

    def test_diagnostic_errors_never_copy_driver_payload(self):
        self._prepare_task()
        marker = "private fixture value"
        with patch.object(db, "_get_db_connection_raw", side_effect=ConnectionError(2003, marker)), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertFalse(db.record_task_done_db({"task_id": "one"}))
            self.assertFalse(db.print_db_doctor())
            self.assertFalse(db.print_db_status())
        for body in (out.getvalue(), err.getvalue(), str(db.health_state()),
                     str(db.op_result("status")), db._spool_file().read_text(encoding="utf8"),
                     (db._state_dir() / "db_sync_errors.log").read_text(encoding="utf8")):
            self.assertNotIn(marker, body)
        self.assertIn("2003", db.health_state()["last_error"])

    def test_replay_does_not_lose_a_concurrent_append(self):
        self.assertTrue(enqueue("first"))
        def consume(*args):
            self.assertTrue(enqueue("second"))
            return True
        with patch.object(db, "record_router_audit_db", side_effect=consume):
            self.assertEqual(db.spool_replay(), (1, 0))
        self.assertEqual([item["args"][0] for item in db._read_spool()], ["second"])

    def test_retry_keeps_one_record(self):
        self.assertTrue(enqueue("first"))
        with patch.object(db, "get_db_connection", side_effect=ConnectionError("offline")):
            self.assertEqual(db.spool_replay(), (0, 1))
        after = db._read_spool()
        self.assertEqual(len(after), 1)
        self.assertEqual(after[0]["attempts"], 1)

    def test_malformed_queue_is_left_intact(self):
        self.assertTrue(enqueue("still waiting"))
        path = db._spool_file()
        orig = path.read_bytes()
        for suffix in (b"truncated\n", b"[]\n", b"null\n", b"\xff\n", b'{"attempts":-1}\n'):
            with self.subTest(suffix=suffix):
                path.write_bytes(orig + suffix)
                with patch.object(db, "record_router_audit_db", return_value=True) as write, \
                        redirect_stderr(StringIO()) as buf:
                    good, failed = db.spool_replay()
                    self.assertEqual(good, 0)
                    self.assertGreater(failed, 0)
                    self.assertTrue(buf.getvalue())
                    write.assert_not_called()
                self.assertEqual(path.read_bytes(), orig + suffix)

    def test_pending_rewrite_failure_not_reported_as_success(self):
        self.assertTrue(enqueue("waiting"))
        path = db._spool_file()
        old = path.read_bytes()
        with patch.object(db, "record_router_audit_db", return_value=True), \
                patch.object(os, "replace", side_effect=OSError("fixture failure")), \
                redirect_stderr(StringIO()):
            self.assertNotEqual(db.spool_replay(), (1, 0))
        self.assertEqual(path.read_bytes(), old)

    def test_unregistered_handlers_never_run(self):
        self.assertTrue(db.spool_add("router_audit", "print_db_status", (), {}, RuntimeError("offline")))
        with patch.object(db, "print_db_status", return_value=True) as spy:
            self.assertEqual(db.spool_replay(), (0, 1))
            spy.assert_not_called()
        self.assertEqual(db.spool_count(), 0)
        self.assertIn("unknown_fn", db._dead_file().read_text(encoding="utf-8"))

    def _workers(self, source, count=3):
        workers = [
            subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-c", source, str(i)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(HERE),
                             text=True, encoding="utf-8", env=dict(os.environ)) for i in range(count)]
        responses = []
        for p in workers:
            out, err = p.communicate(timeout=90)
            self.assertEqual(p.returncode, 0, err[-600:])
            responses.append(json.loads(out))
        return responses

    def test_concurrent_append_and_replay(self):
        counts = self._workers("""
import sys, json
import db_sync as ds
success = 0
for j in range(40):
    key = 'event-%s-%s' % (sys.argv[1], j)
    success += ds.spool_add('router_audit','record_router_audit_db',(key,{}),{},RuntimeError('fixture'))
print(json.dumps(success))
""")
        self.assertEqual(sum(counts), 120)
        self.assertEqual(len({i["args"][0] for i in db._read_spool()}), 120)
        totals = self._workers("""
import json, db_sync as ds
print(json.dumps(ds.spool_replay(200)))
ds.close_db_pool()
""")
        self.assertEqual(sum(x[0] for x in totals), 120)
        self.assertEqual(db.spool_count(), 0)
        with closing(sqlite3.connect(self.first.as_uri()+"?mode=ro", uri=True)) as conn:
            self.assertEqual(conn.execute("SELECT count(*),count(DISTINCT query_text) FROM router_audit_logs")
                             .fetchone(), (120, 120))

    def test_health_reader_waits_for_the_current_write(self):
        from concurrent.futures import TimeoutError as ReaderTimeout

        path = db._health_file()
        self.assertEqual(db._load_health(), {})
        self.assertFalse(path.parent.exists())
        db._save_health({"consecutive_failures": 7})
        entered = threading.Event()

        def read():
            entered.set()
            return db._load_health()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with db.file_lock(path):
                future = pool.submit(read)
                self.assertTrue(entered.wait(5))
                with self.assertRaises(ReaderTimeout):
                    future.result(timeout=0.08)
                db._health_record_failure(RuntimeError("fixture"))
            self.assertEqual(future.result(timeout=5)["consecutive_failures"], 8)

    def test_health_update_never_resets_on_read_error_or_notifies_before_commit(self):
        path = db._health_file()
        db._save_health({"consecutive_failures": 8, "last_replay_at": 123})
        before = path.read_bytes()
        for func in ("_read_state", "_atomic_text"):
            with self.subTest(func=func), patch.object(db, func, side_effect=PermissionError("private payload")), \
                    redirect_stderr(StringIO()) as err:
                db._health_record_failure(RuntimeError("fixture"))
                self.assertIn("熔断", err.getvalue())
                self.assertNotIn("private payload", err.getvalue())
                self.assertEqual(path.read_bytes(), before)
                db._notify.assert_not_called()

    def test_health_short_external_read_does_not_cost_a_failure(self):
        path = db._health_file()
        db._save_health({"consecutive_failures": 2})
        attempted = threading.Event()
        real_replace = os.replace

        def replace(src, dest):
            if Path(dest) == path:
                attempted.set()
            return real_replace(src, dest)

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(os, "replace", side_effect=replace):
            with path.open("rb") as held:
                future = pool.submit(db._health_record_failure, RuntimeError("fixture"))
                self.assertTrue(attempted.wait(5))
                self.assertEqual(json.loads(held.read())["consecutive_failures"], 2)
                threading.Event().wait(0.04)
            future.result(timeout=4)
        self.assertEqual(db._load_health()["consecutive_failures"], 3)
        self.assertEqual(db._notify.call_count, 1)
        self.assertFalse(list(path.parent.glob("*.tmp")))

    def test_health_never_overwrites_a_change_made_during_retry(self):
        path = db._health_file()
        db._save_health({"consecutive_failures": 2})
        replacement = b'{"consecutive_failures":91}'
        real_replace = os.replace

        def busy_once(src, dest):
            if Path(dest) == path and busy.call_count == 1:
                path.write_bytes(replacement)
                error = PermissionError("fixture")
                error.winerror = 32
                raise error
            return real_replace(src, dest)

        with patch.object(os, "replace", side_effect=busy_once) as busy, redirect_stderr(StringIO()) as err:
            db._health_record_failure(RuntimeError("fixture"))
        self.assertEqual(path.read_bytes(), replacement)
        self.assertIn("熔断", err.getvalue())
        db._notify.assert_not_called()
        self.assertFalse(list(path.parent.glob("*.tmp")))

    def test_health_persistent_denial_leaves_original_and_no_notice(self):
        path = db._health_file()
        db._save_health({"consecutive_failures": 2})
        before = path.read_bytes()
        error = PermissionError("private payload")
        error.winerror = 5
        with patch.object(os, "replace", side_effect=error), redirect_stderr(StringIO()) as err:
            db._health_record_failure(RuntimeError("fixture"))
        self.assertIn("熔断", err.getvalue())
        self.assertNotIn("private payload", err.getvalue())
        self.assertEqual(path.read_bytes(), before)
        db._notify.assert_not_called()
        self.assertFalse(list(path.parent.glob("*.tmp")))

    def test_doctor_reports_unreadable_counter_without_a_fresh_start(self):
        path = db._health_file()
        path.parent.mkdir(parents=True)
        for raw in (b'{"private marker":1,"private marker":2}', b'["private marker"]', b'{'):
            path.write_bytes(raw)
            with self.subTest(size=len(raw)), redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                self.assertFalse(db.print_db_doctor())
                self.assertEqual(db.health_state()["health_issue"], "unavailable")
                db._health_record_failure(RuntimeError("fixture"))
                self.assertEqual(path.read_bytes(), raw)
                self.assertNotIn("private marker", out.getvalue() + err.getvalue())
                self.assertIn("db_health.json", err.getvalue())

    def test_doctor_shows_only_recognized_status_fields(self):
        path = db._health_file()
        fields = {"last_ok_at": "private marker", "last_error_at": "private marker",
                  "last_error": "ValueError: private marker", "last_replay_at_human": "private marker",
                  "last_replay_result": "private marker", "old_context": "private marker"}
        db._save_health(fields)
        before = path.read_bytes()
        with redirect_stdout(StringIO()) as out:
            self.assertTrue(db.print_db_doctor())
        self.assertNotIn("private marker", out.getvalue())
        self.assertNotIn("private marker", str(db.health_state()))
        self.assertEqual(path.read_bytes(), before)
        valid = {"last_replay_at_human": "2026-10-01T02:08:35",
                 "last_replay_result": "补传成功 2 条，失败 3 条，仍待补 1 条"}
        db._save_health(valid)
        state = db.health_state()
        for key, value in valid.items():
            self.assertEqual(state[key], value)

    def test_health_counter_is_atomic(self):
        got = self._workers("""
import json, db_sync as ds
ds._notify = lambda *args: None
for j in range(20):
    ds._health_record_failure(RuntimeError('fixture'))
print(json.dumps(True))
""")
        self.assertTrue(all(got))
        state = db.health_state()
        self.assertEqual(state["consecutive_failures"], 60)
        self.assertTrue(state["breaker_open"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
