#!/usr/bin/env python3
"""Offline vector-adapter contract, using a deterministic fixture instead of a remote model."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import vector_store as vs
    from .knowledge_entries import KnowledgeError, KnowledgeStore
else:
    import vector_store as vs
    from knowledge_entries import KnowledgeError, KnowledgeStore


class FixtureEmbedder:
    model_id = "fixture-local-v1"
    dimension = 3

    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        return [[1, 0, 0] if any(x in t for x in ("部署", "上线")) else [0, 1, 0] for t in texts]


class SharedIndex:
    """A second adapter. No filesystem, SDK or external service."""

    def __init__(self):
        self.rows = {}
        self.commits = 0

    def manifest(self, scope):
        return {key: point.digest for key, point in self.rows.get(scope, {}).items()}

    def apply(self, scope, upserts, removed, *, expected):
        if self.manifest(scope) != expected:
            raise ValueError("stale")
        changed = dict(self.rows.get(scope, {}))
        for key in removed:
            del changed[key]
        for point in upserts:
            changed[point.id] = point
        self.rows[scope] = changed
        self.commits += 1

    def query(self, scope, vector, limit):
        hits = [vs.Match(row.id, row.digest, math.fsum(v*w for v, w in zip(row.vector, vector)))
                for row in self.rows.get(scope, {}).values()]
        return sorted(hits, key=lambda match: -match.score)[:limit]


class TestVectorStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "knowledge"
        self.kb = KnowledgeStore(self.root)
        self.index = vs.SQLiteVectorStore(self.kb)
        self.provider = FixtureEmbedder()
        self.opts = {"store": self.index, "embedder": self.provider, "enabled": True}

    def add(self, text="部署前运行回归测试并核实服务状态。", project="demo", *, approve=True):
        ident = self.kb.propose(project=project, title="检查清单", text=text)["id"]
        if approve:
            self.kb.transition(project, ident, "approve")
        return ident

    def sync(self, project="demo", **options):
        return vs.sync_index(self.kb, project, **dict(self.opts, **options))

    def find(self, query="如何上线", project="demo", **options):
        return vs.retrieve(self.kb, project, query, **dict(self.opts, **options))

    def test_disabled_and_preview_are_side_effect_free(self):
        self.assertFalse(self.root.exists())
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 0)
        self.assertEqual(vs.sync_index(self.kb, "demo", store=self.index,
                                       embedder=self.provider)["state"], "disabled")
        self.assertFalse(self.root.exists())
        ident = self.add()
        self.assertEqual(self.sync(dry_run=True)["upserts"], 1)
        self.assertEqual(self.find("部署", enabled=False)["hits"][0]["id"], ident)
        self.assertEqual(self.provider.calls, [])
        self.assertFalse(self.index.path.exists())

    def test_shared_adapter_does_not_delete_other_clients_entries_on_a_partial_sync(self):
        store = SharedIndex()
        key = self.add()
        self.sync(store=store)
        self.assertEqual(self.find(store=store)["hits"][0]["id"], key)
        self.assertNotIn("部署", str(store.rows))
        second = KnowledgeStore(self.root.parent / "second-client")
        marker = second.propose(project="demo", title="排查", text="复查当前批次的测试输出。")["id"]
        second.transition("demo", marker, "approve")
        opts = dict(enabled=True, embedder=self.provider, store=store)
        previous = list(self.provider.calls)
        with self.assertRaises(vs.VectorError):
            vs.sync_index(second, "demo", **opts)
        self.assertEqual(store.commits, 1)
        plan = vs.sync_index(second, "demo", **opts, dry_run=True)
        self.assertEqual((plan["unverified_removals"], plan["upserts"]), (1, 1))
        self.assertRegex(plan["review_digest"], r"^[a-f0-9]{64}$")
        self.assertEqual(self.provider.calls, previous)
        # The digest binds this particular delta, including the proposed replacement.
        result = vs.sync_index(second, "demo", **opts, reviewed_digest=plan["review_digest"])
        self.assertEqual((result["removed"], result["upserts"]), (1, 1))
        self.assertEqual(store.commits, 2)
        self.assertEqual(vs.retrieve(second, "demo", "排查", **opts)["hits"][0]["id"], marker)
        self.assertEqual(self.find("测试", store=store)["mode"], "lexical")

    def test_shared_adapter_rechecks_changes_after_preview_and_local_withdrawals(self):
        store = SharedIndex()
        key = self.add()
        self.sync(store=store)
        empty = KnowledgeStore(self.root.parent / "empty-client")
        opts = dict(enabled=True, store=store, embedder=self.provider)
        first = vs.sync_index(empty, "demo", dry_run=True, **opts)
        self.assertFalse(empty.root.exists())
        self.add("第二项本机尚未收到的远端决定。")
        self.sync(store=store)
        with self.assertRaises(vs.VectorError):
            vs.sync_index(empty, "demo", reviewed_digest=first["review_digest"], **opts)
        self.assertEqual(store.commits, 2)
        self.kb.transition("demo", key, "revoke")
        plan = self.sync(store=store, dry_run=True)
        self.assertEqual(plan["unverified_removals"], 0)
        self.assertEqual(self.sync(store=store)["removed"], 1)
        self.assertEqual(store.commits, 3)

    def test_shared_adapter_does_not_replace_a_newer_approval_in_another_client(self):
        self.add()
        store = SharedIndex()
        self.sync(store=store)
        second = KnowledgeStore(self.root.parent / "other-client")
        item = second.propose(project="demo", title="更新标题", text="部署前运行回归测试并核实服务状态。")
        second.transition("demo", item["id"], "approve")
        opts = dict(enabled=True, store=store, embedder=self.provider)
        with self.assertRaises(vs.VectorError):
            vs.sync_index(second, "demo", **opts)
        plan = vs.sync_index(second, "demo", **opts, dry_run=True)
        self.assertEqual(plan["replacements"], 1)
        self.assertEqual(store.commits, 1)
        second.transition("demo", item["id"], "revoke")
        # A local withdrawal of a different revision is not proof of this remote deletion.
        with self.assertRaises(vs.VectorError):
            vs.sync_index(second, "demo", **opts, reviewed_digest=plan["review_digest"])
        self.assertEqual(vs.sync_index(second, "demo", **opts, dry_run=True)["unverified_removals"], 1)
        self.assertEqual(store.commits, 1)

    def test_adapter_must_confirm_commit_before_reporting_success(self):
        self.add()
        store = SharedIndex()
        with patch.object(store, "apply", return_value=None):
            with self.assertRaises(vs.VectorError):
                self.sync(store=store)
        self.assertEqual(self.sync(store=store)["state"], "updated")
        self.assertEqual(self.sync(store=store)["state"], "current")

    def test_sqlite_index_belongs_to_the_current_knowledge_root(self):
        self.add()
        self.sync()
        second = KnowledgeStore(self.root.parent / "new-project")
        with self.assertRaises(vs.VectorError):
            vs.sync_index(second, "demo", **self.opts)
        self.assertEqual(self.index.count("demo"), 1)
        self.assertFalse(second.root.exists())

    def test_incremental_and_partitioned(self):
        first = self.add()
        self.add("待审核的候选内容不会传给服务。", approve=False)
        self.add("仅对另一个项目生效的记录。", project="other")
        self.add("过期缓存需要按项目依次清除。")
        result = self.sync(batch_size=1)
        self.assertEqual((result["upserts"], result["removed"]), (2, 0))
        self.assertEqual(len(self.provider.calls), 2)
        self.assertNotIn("候选内容", str(self.provider.calls))
        self.assertNotIn("另一个项目", str(self.provider.calls))
        self.assertEqual(self.sync()["upserts"], 0)
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 2)
        self.assertEqual(vs.status(self.kb, "other")["indexed_count"], 0)
        result = self.find(limit=1)
        self.assertEqual(result["mode"], "vector")
        self.assertEqual([e["id"] for e in result["hits"]], [first])
        self.assertNotIn("部署前".encode(), self.index.path.read_bytes())
        self.assertEqual(self.find(project="other")["hits"], [])
        self.sync(project="other")
        self.assertEqual(vs.status(self.kb, "other")["indexed_count"], 1)
        self.provider.model_id = "fixture-local-v2"
        self.assertEqual(self.find("部署")["mode"], "lexical")
        self.assertEqual(self.sync()["upserts"], 2)
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 4)

    def test_withdrawal_and_stale_external_results(self):
        ident = self.add()
        self.sync()
        old = self.kb.list("demo", "approved")[0]
        self.kb.transition("demo", ident, "revoke")
        self.assertEqual(self.find("部署")["hits"], [])
        self.assertEqual(self.sync()["removed"], 1)
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 0)
        other = self.add("在缓存中保存可重复查询的数据。")
        self.sync()
        dirty = [vs.Match(ident, old["digest"], 1.0),
                 vs.Match(other, "0" * 64, 0.99)]
        with patch.object(self.index, "query", return_value=dirty):
            self.assertEqual(self.find("部署")["hits"], [])
        self.assertEqual(self.find("缓存")["hits"][0]["id"], other)

    def test_order_is_required_for_both_rows_and_coordinates(self):
        self.add()
        variants = ([{0.25, 0.5, 0.75}], [frozenset((1, 2, 3))],
                    {(0.3, 0.2, 0.7)}, {(1, 2, 3): "metadata"})
        for result in variants:
            store = SharedIndex()
            with self.subTest(kind=type(result).__name__), patch.object(self.provider, "embed", return_value=result):
                with self.assertRaises(vs.VectorError):
                    self.sync(store=store)
            self.assertEqual(store.commits, 0)

    def test_extreme_finite_coordinates_return_unit_vectors_on_both_adapters(self):
        from fractions import Fraction
        for value in (5e-324, 1.75e308, Fraction(1, 3)):
            with self.subTest(kind=type(value).__name__, value=str(value)):
                answer = vs._unit([value, value, 0], 3)
                self.assertAlmostEqual(math.hypot(*answer), 1.0, places=13)
                self.assertAlmostEqual(answer[0], math.sqrt(0.5), places=13)
                self.assertTrue(all(type(n) is float for n in answer))
        key = self.add()
        store = SharedIndex()
        with patch.object(self.provider, "embed", return_value=[[5e-324, 5e-324, 0]]):
            for backend in (store, self.index):
                self.assertEqual(self.sync(store=backend)["upserts"], 1)
                answer = self.find(store=backend)
                self.assertEqual(answer["mode"], "vector")
                self.assertEqual(answer["hits"][0]["id"], key)
                self.assertAlmostEqual(answer["hits"][0]["score"], 1.0, places=6)

    def test_batch_boundaries_do_not_change_local_persisted_vectors(self):
        import struct
        for i in range(9):
            self.add(f"这是首尾向量不同的测试文本第 {i} 条。")

        def numerical(texts):
            return [[3.75, float(sum(t.encode("utf-8")) % 19), -2.25] for t in texts]

        with patch.object(self.provider, "embed", side_effect=numerical):
            self.assertEqual(self.sync(batch_size=2)["upserts"], 9)
        expected = {}
        for row in self.kb.list("demo", "approved"):
            vector = vs._unit(numerical([row["title"] + "\n" + row["text"]])[0], 3)
            expected[row["id"]] = struct.pack("<3f", *vs._unit(vector, 3))
        conn = sqlite3.connect(self.index.path)
        try:
            self.assertEqual(dict(conn.execute("SELECT id,embedding FROM vectors")), expected)
        finally:
            conn.close()

    def test_local_batches_pack_once_before_review_lock_and_commit_together(self):
        import contextlib
        import struct

        for n in range(5):
            self.add("在最后一次写入之前核对项目导出记录第 %d 条。" % n)
        original_lock, original_pack = self.kb._lock, vs._SQLiteVector.__init__
        events = []

        def pack(instance, values, dimension):
            original_pack(instance, values, dimension)
            blob = struct.pack("<3f", *vs._unit(values, 3))
            self.assertEqual(instance.data, blob)
            self.assertEqual(tuple(instance), struct.unpack("<3f", blob))
            self.assertEqual(instance[-1], instance[:][-1])
            events.append("pack")

        @contextlib.contextmanager
        def review_lock():
            events.append("lock")
            with original_lock():
                yield
            events.append("unlock")

        def batch(texts):
            events.append("batch")
            return [[2, -3, 4] for _ in texts]

        with patch.object(self.kb, "_lock", review_lock), patch.object(vs._SQLiteVector, "__init__", pack), \
                patch.object(self.provider, "embed", batch):
            self.assertEqual(self.sync(batch_size=2)["upserts"], 5)
        self.assertEqual(events, ["batch", "pack", "pack"] * 2 + ["batch", "pack", "lock", "unlock"])
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 5)
        shared = SharedIndex()
        self.sync(store=shared, batch_size=2)
        self.assertTrue(all(isinstance(item.vector, tuple)
                            for group in shared.rows.values() for item in group.values()))

    def test_late_bad_batch_leaves_no_partial_local_index(self):
        for n in range(3):
            self.add("检验私有库多批次同步回滚顺序第 %d 条。" % n)
        with patch.object(self.provider, "embed", side_effect=[[[1, 2, 3], [3, 2, 1]], [[0, 0, 0]]]):
            with self.assertRaises(vs.VectorError):
                self.sync(batch_size=2)
        self.assertFalse(self.index.path.parent.exists())
        self.assertEqual(self.sync(batch_size=1)["upserts"], 3)

    def test_cosine_precision_and_tie_order_across_runtimes(self):
        scope = vs.Namespace("demo", "precision-v1", 1536)
        vector = vs._unit([2, 3, -5, -13] * 384, scope.dimension)
        opposite = tuple(-v for v in vector)
        perpendicular = vs._unit([3, -2, 13, -5] * 384, scope.dimension)
        ids = sorted(["4" * 32, "2" * 32, "0" * 32, "1" * 32])
        points = [vs.Point(ident, "a" * 64, value)
                  for ident, value in zip(ids, [opposite, perpendicular, vector, vector], strict=True)]
        self.index.apply(scope, list(reversed(points)), [], expected={})
        rows = self.index.query(scope, vector, 4)
        self.assertEqual([m.id for m in rows], [ids[2], ids[3], ids[1], ids[0]])
        for row, score in zip(rows, [1.0, 1.0, 0.0, -1.0], strict=True):
            self.assertAlmostEqual(row.score, score, places=6)
        self.assertEqual(self.index.query(scope, vector, 1), rows[:1])

    def test_embedding_validation_preserves_previous_snapshot(self):
        self.add()
        self.sync()
        self.add("第二条记录用于测试无效向量。")
        for invalid in ([], [[0, 0, 0]], [[1]], [[True, 0, 0]],
                        [[math.nan, 1, 0]], [[math.inf, 0, 0]], [[1, "0", 1]]):
            with self.subTest(invalid=repr(invalid)), patch.object(self.provider, "embed", return_value=invalid):
                with self.assertRaises(vs.VectorError):
                    self.sync()
            self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 1)
        self.assertEqual(self.sync()["upserts"], 1)

    def test_failed_provider_falls_back_without_retaining_error(self):
        ident = self.add()
        self.sync()
        with patch.object(self.provider, "embed", side_effect=OSError("provider-private-message")):
            result = self.find("部署")
        self.assertEqual(result["mode"], "lexical")
        self.assertNotIn("provider-private-message", str(result))
        self.assertEqual(result["hits"][0]["id"], ident)
        original = list(self.provider.calls)
        result = self.find("password=sample-test-value")
        self.assertEqual(self.provider.calls, original)
        self.assertEqual(result["mode"], "lexical")

    def test_retraction_during_embedding_does_not_publish(self):
        ident = self.add()
        def withdraw(texts):
            self.kb.transition("demo", ident, "revoke")
            return [[1, 0, 0]]
        with patch.object(self.provider, "embed", side_effect=withdraw):
            with self.assertRaises(vs.VectorError):
                self.sync()
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 0)

    def test_no_cross_project_or_duplicate_hits(self):
        one = self.add()
        foreign = self.add(project="other")
        self.sync()
        digest = self.kb.list("demo", "approved")[0]["digest"]
        mixed = [vs.Match(foreign, digest, 1.0), vs.Match(one, digest, 0.7),
                 vs.Match(one, digest, 0.8)]
        with patch.object(self.index, "query", return_value=mixed):
            self.assertEqual([h["id"] for h in self.find()["hits"]], [one])
        with self.assertRaises(KnowledgeError):
            self.find(project="../unrelated")

    def test_integral_dimension_is_normalized_before_binding_to_sqlite(self):
        class Width(int):
            pass

        self.provider.dimension = Width(3)
        self.assertIs(type(vs.Namespace("demo", "x", Width(3)).dimension), int)
        self.add()
        self.sync()
        self.provider.dimension = 3
        self.assertEqual(self.sync()["upserts"], 0)
        self.assertEqual(self.find()["mode"], "vector")
        with sqlite3.connect(self.index.path) as db:
            stored = db.execute("SELECT typeof(dimension), dimension FROM vectors").fetchone()
        db.close()
        self.assertEqual(stored, ("integer", 3))

    def test_real_scores_are_validated_before_sorting_and_serializable(self):
        first = self.add()
        second = self.add("定期检查备份是否完整，并记录恢复用时。")
        self.sync()
        known = self.kb.approved_manifest("demo")
        rows = [vs.Match(first, known[first], score)
                for score in (True, "1.0", 1.1, -1.1, float("inf"), float("nan"))]
        rows.extend([vs.Match(second, known[second], Fraction(3, 4)),
                     vs.Match(first, known[first], Fraction(1, 2)),
                     vs.Match(first, known[first], Fraction(1, 4)),
                     vs.Match([], None, 1)])
        with patch.object(self.index, "query", return_value=rows):
            result = self.find()
        self.assertEqual(result["mode"], "vector")
        self.assertEqual([(h["id"], h["score"]) for h in result["hits"]],
                         [(second, 0.75), (first, 0.5)])
        self.assertTrue(all(type(h["score"]) is float for h in result["hits"]))
        json.dumps(result, allow_nan=False)

    def test_result_properties_cannot_surface_provider_errors(self):
        class BadRow:
            @property
            def score(self):
                raise KnowledgeError("private provider output")

        self.add()
        self.sync()
        with patch.object(self.index, "query", return_value=[BadRow()]):
            result = self.find()
        self.assertEqual(result["mode"], "lexical")
        self.assertNotIn("private provider", json.dumps(result))

    def test_failed_first_commit_can_be_retried(self):
        self.add()
        connect = sqlite3.connect

        class Interrupted(sqlite3.Connection):
            def commit(self):
                raise sqlite3.OperationalError("simulated first commit failure")

        def interrupted(*args, **kwargs):
            return connect(*args, **kwargs, factory=Interrupted)

        with patch.object(vs.sqlite3, "connect", side_effect=interrupted):
            with self.assertRaises(vs.VectorError):
                self.sync()
        self.assertEqual(self.find()["mode"], "lexical")
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 0)
        self.assertEqual(self.sync()["upserts"], 1)
        self.assertEqual(self.find()["mode"], "vector")

    def test_existing_empty_path_is_not_adopted(self):
        self.add()
        self.index.path.parent.mkdir(parents=True)
        self.index.path.write_bytes(b"")
        before = self.index.path.stat()
        with self.assertRaises(vs.VectorError):
            self.sync()
        self.assertEqual(self.index.path.read_bytes(), b"")
        self.assertTrue(os.path.samestat(before, self.index.path.stat()))

    def test_interruption_before_page_spill_keeps_the_last_committed_index_readable(self):
        self.add()
        self.sync()
        worker = r"""
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_spill=OFF")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE vectors SET embedding=zeroblob(length(embedding))")
os._exit(76)
"""
        p = subprocess.run([sys.executable, "-B", "-c", worker, str(self.index.path)],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(p.returncode, 76)
        journal = Path(str(self.index.path) + "-journal")
        self.assertEqual(journal.read_bytes()[:8], bytes(8))
        self.add("小批次写入在提交前退出时，仍应能读取上一版索引。")
        original = self.index.path.read_bytes(), journal.read_bytes()
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 1)
        self.assertEqual(self.sync(dry_run=True)["upserts"], 1)
        self.assertEqual((self.index.path.read_bytes(), journal.read_bytes()), original)
        self.assertEqual(self.sync()["upserts"], 1)
        self.assertFalse(journal.exists())
        self.assertEqual(self.find()["mode"], "vector")
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 2)

    def test_hot_journal_waits_for_explicit_index_write(self):
        # A real exit after spilling dirty pages leaves SQLite a rollback journal.
        # The temporary index is not used for live knowledge outside this test.
        self.add()
        self.sync()
        worker = r"""
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute('PRAGMA cache_size=4')
db.execute('PRAGMA cache_spill=ON')
db.execute('BEGIN IMMEDIATE')
db.execute("DELETE FROM vectors")
db.execute("CREATE TABLE spill(payload BLOB)")
db.executemany("INSERT INTO spill VALUES(zeroblob(8192))", [()]*96)
os._exit(71)
"""
        p = subprocess.run([sys.executable, "-B", "-c", worker, str(self.index.path)],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(p.returncode, 71)
        journal = self.index.path.with_name(self.index.path.name + "-journal")
        original = (self.index.path.read_bytes(), journal.read_bytes())
        with self.assertRaises(vs.VectorError):
            self.sync(dry_run=True)
        self.assertEqual(self.find()["mode"], "lexical")
        with self.assertRaises(KnowledgeError):
            vs.status(self.kb, "demo")
        self.assertEqual(original, (self.index.path.read_bytes(), journal.read_bytes()))
        self.assertEqual(self.sync()["unchanged"], 1)
        self.assertFalse(journal.exists())
        self.assertEqual(self.find()["mode"], "vector")
        with sqlite3.connect(str(self.index.path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='spill'").fetchone())
        db.close()

    def test_linked_journal_is_never_used_as_index_state(self):
        self.add()
        self.sync()
        outside = self.root.parent / "archive.txt"
        outside.write_bytes(b"keep this private fixture")
        journal = self.index.path.with_name(self.index.path.name + "-journal")
        os.link(outside, journal)
        self.add("额外条目用于触发索引更新检查。")
        with self.assertRaises(vs.VectorError):
            self.sync()
        self.assertTrue(journal.exists())
        self.assertEqual(outside.read_bytes(), b"keep this private fixture")

    def test_closed_wal_index_preview_never_creates_sqlite_sidecars_or_locks(self):
        self.add()
        self.sync()
        db = sqlite3.connect(self.index.path)
        try:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        finally:
            db.close()
        folder = self.index.path.parent
        # The guard may be absent when a local copy has just been restored.
        for guard in folder.glob("*.autoskills.guard"):
            guard.unlink()
        def snapshot():
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir()}
        before = snapshot()
        self.assertEqual(len(before), 1)
        self.assertEqual(vs.status(self.kb, "demo")["indexed_count"], 1)
        self.assertEqual(snapshot(), before)
        self.assertEqual(self.sync(dry_run=True)["unchanged"], 1)
        self.assertEqual(self.find()["mode"], "vector")
        self.assertEqual(snapshot(), before)

    def test_read_waits_for_a_cooperating_writer_and_observes_the_committed_snapshot(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
        from threading import Event
        self.add()
        self.sync()
        starting = Event()

        def read():
            starting.set()
            return vs.status(self.kb, "demo")["indexed_count"]

        with ThreadPoolExecutor(max_workers=1) as pool:
            with vs.file_lock(self.index.path):
                db = sqlite3.connect(self.index.path)
                try:
                    db.execute("DELETE FROM vectors")
                    waiting = pool.submit(read)
                    self.assertTrue(starting.wait(timeout=5))
                    with self.assertRaises(FutureTimeout):
                        waiting.result(timeout=0.1)
                    db.commit()
                finally:
                    db.close()
            self.assertEqual(waiting.result(timeout=10), 0)
        self.assertEqual(len(self.kb.list("demo", "approved")), 1)

    def test_orphaned_log_prevents_model_calls_and_empty_index_creation(self):
        self.add()
        path = self.index.path
        path.parent.mkdir(parents=True)
        for suffix in ("-wal", "-shm", "-journal"):
            log = Path(str(path) + suffix)
            log.write_bytes(b"unrelated fixture")
            with self.subTest(suffix=suffix):
                for preview in (True, False):
                    with self.assertRaises(vs.VectorError):
                        self.sync(dry_run=preview)
                self.assertEqual(self.provider.calls, [])
                self.assertEqual(log.read_bytes(), b"unrelated fixture")
                self.assertFalse(path.exists())
                self.assertEqual(list(path.parent.iterdir()), [log])
            log.unlink()

    def test_format_identifiers_alone_do_not_authorize_a_different_table_layout(self):
        self.add()
        self.sync()
        db = sqlite3.connect(self.index.path)
        try:
            db.execute("ALTER TABLE vectors RENAME TO original")
            db.execute("CREATE TABLE vectors AS SELECT * FROM original")
            db.execute("DROP TABLE original")
            db.commit()
        finally:
            db.close()
        self.add("索引的主键约束是事务复核所需的条件。")
        before = self.index.path.read_bytes()
        self.provider.calls.clear()
        with self.assertRaises(KnowledgeError):
            vs.status(self.kb, "demo")
        with self.assertRaises(vs.VectorError):
            self.sync()
        self.assertEqual(self.find("部署")["mode"], "lexical")
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(self.index.path.read_bytes(), before)

    def test_a_changed_read_snapshot_cannot_report_a_current_manifest(self):
        self.add()
        self.sync()
        original = self.index._records
        def adjust_stamp(conn, scope):
            actual = original(conn, scope)
            info = self.index.path.stat()
            os.utime(self.index.path, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000))
            return actual
        with patch.object(self.index, "_records", adjust_stamp):
            with self.assertRaises(vs.VectorError):
                self.sync(dry_run=True)
            self.assertEqual(self.find("部署")["mode"], "lexical")

    def test_unrelated_wal_file_is_never_opened_as_an_index(self):
        self.add()
        self.index.path.parent.mkdir(parents=True, exist_ok=True)
        other = sqlite3.connect(self.index.path)
        try:
            self.assertEqual(other.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            other.execute("CREATE TABLE unrelated(x INTEGER)")
            other.commit()
        finally:
            other.close()
        def files():
            return {p.name: p.read_bytes() for p in self.index.path.parent.iterdir() if p.is_file()}
        before = files()
        with self.assertRaises(vs.VectorError):
            self.sync(dry_run=True)
        self.assertEqual(files(), before)
        self.assertEqual(self.provider.calls, [])

    def test_schema_and_invalid_parameters(self):
        self.add()
        for dimension in (0, True, -1, 1000000, 3.0, "3", Fraction(3, 1)):
            with self.subTest(dimension=dimension):
                self.provider.dimension = dimension
                with self.assertRaises(vs.VectorError):
                    self.sync()
        self.provider.dimension = 3
        self.index.path.parent.mkdir(parents=True, exist_ok=True)
        other = sqlite3.connect(self.index.path)
        try:
            other.execute("CREATE TABLE unrelated(x INTEGER)")
            other.commit()
        finally:
            other.close()
        before = self.index.path.read_bytes()
        with self.assertRaises(vs.VectorError):
            self.sync()
        self.assertEqual(self.index.path.read_bytes(), before)

    def test_cli_status_does_not_make_files(self):
        cli = Path(__file__).with_name("knowledge_base.py")
        p = subprocess.run([sys.executable, "-B", str(cli), "vector-status", "--project", "demo", "--json"],
                           env=dict(os.environ, AUTO_SKILLS_KNOWLEDGE_DIR=str(self.root),
                                    AUTO_SKILLS_SYNC_DISABLE="1"), capture_output=True, text=True, encoding="utf8")
        self.assertEqual(p.returncode, 0, p.stderr)
        status = json.loads(p.stdout)
        self.assertEqual(status["api_version"], 1)
        self.assertEqual(status["indexed_count"], 0)
        self.assertFalse(self.root.exists())

    def test_status_distinguishes_revisions_and_counts_models_without_text(self):
        first = self.add()
        second = self.add("发生故障时保留本次变更的恢复副本。")
        self.sync()
        self.provider.model_id = "fixture-v2"
        self.sync()
        self.kb.transition("demo", first, "revoke")
        self.add("变更后检查当前部署版本和状态。")
        before = self.index.path.read_bytes()
        log = list(self.provider.calls)
        report = vs.status(self.kb, "demo")
        self.assertEqual(report["approved_count"], 2)
        self.assertEqual(report["indexed_count"], 4)
        self.assertEqual(report["stale_count"], 2)
        self.assertEqual(len(report["partitions"]), 2)
        for scope in report["partitions"]:
            self.assertEqual((scope["current_count"], scope["stale_count"], scope["missing_count"]),
                             (1, 1, 1))
            self.assertFalse(scope["ready"])
        for value in ["部署前", first, second, str(self.root)]:
            self.assertNotIn(value, str(report))
        self.assertEqual(self.provider.calls, log)
        self.assertEqual(before, self.index.path.read_bytes())

    def test_preview_and_apply_prune_only_stale_local_rows_across_model_versions(self):
        self.add("另一个项目中需要长期保留的内容。", project="other")
        self.sync("other")
        keep = self.add()
        drop = self.add("这是一条即将撤回的结论。")
        self.sync()
        self.provider.model_id = "fixture-v2"
        self.sync()
        self.kb.transition("demo", drop, "revoke")
        before = self.index.path.read_bytes()
        log = list(self.provider.calls)
        result = vs.prune(self.kb, "demo")
        self.assertEqual((result["state"], result["removed"], result["stale_count"]), ("preview", 0, 2))
        self.assertEqual(before, self.index.path.read_bytes())
        result = vs.prune(self.kb, "demo", apply=True)
        self.assertEqual(result["removed"], 2)
        self.assertEqual(self.provider.calls, log)
        self.assertEqual(vs.prune(self.kb, "demo", apply=True)["removed"], 0)
        self.assertEqual(vs.status(self.kb, "other")["indexed_count"], 1)
        report = vs.status(self.kb, "demo")
        self.assertEqual(report["indexed_count"], 2)
        self.assertTrue(all(part["ready"] for part in report["partitions"]))
        self.assertEqual(self.find()["hits"][0]["id"], keep)

    def test_cli_preview_is_default_and_empty_prune_creates_no_library(self):
        cli = Path(__file__).with_name("knowledge_base.py")
        def run(*args):
            cmd = [sys.executable, "-B", str(cli), "vector-prune", "--project", "demo", "--json", *args]
            p = subprocess.run(cmd, env=dict(os.environ, AUTO_SKILLS_KNOWLEDGE_DIR=str(self.root),
                               AUTO_SKILLS_SYNC_DISABLE="1"), capture_output=True, text=True, encoding="utf8")
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertEqual(run()["state"], "preview")
        self.assertEqual(run("--apply")["removed"], 0)
        self.assertFalse(self.root.exists())
        ident = self.add()
        self.sync()
        self.kb.transition("demo", ident, "revoke")
        self.assertEqual(run()["stale_count"], 1)
        self.assertEqual(self.index.count("demo"), 1)
        self.assertEqual(run("--apply")["removed"], 1)
        self.assertEqual(self.index.count("demo"), 0)

    def test_transcript_queries_remain_local(self):
        self.add()
        self.sync()
        previous = list(self.provider.calls)
        for query in ("用户：记录项目部署流程", "user: show my raw query", "assistant: summary",
                      '{"role":"user","content":"raw question"}', "raw_prompt: scene from a private chat",
                      "Human: first question\nGPT: following answer",
                      "## Prompt\nverbatim private request", "用户输入原文\n复印的原始用户请求正文。",
                      "[id:ef1234] 用户：请说明情况。 助手：以下是经过。"):
            result = self.find(query)
            self.assertEqual((result["mode"], result["reason"]), ("lexical", "local_only"))
        self.assertEqual(self.provider.calls, previous)

    def test_local_identifiers_skip_the_store_and_model(self):
        self.add()
        self.sync()
        before = list(self.provider.calls)
        for query in ("本机目录：/data/example/notes", "project_root: /srv/acme/docs",
                      "vault_path: ../notes/private", "检查 /mnt/work/reports/01",
                      "请核对\u2028这里的项目详情"):
            with self.subTest(location=query), patch.object(
                    self.index, "manifest", wraps=self.index.manifest) as manifest:
                result = self.find(query)
                self.assertEqual((result["mode"], result["reason"]), ("lexical", "local_only"))
                manifest.assert_not_called()
                self.assertEqual(before, self.provider.calls)
        self.assertEqual(self.find("参考 https://example.invalid/users/02")["mode"], "vector")

    def test_model_change_before_next_batch_stops_disclosure(self):
        self.add("第一批部署顺序与验证说明。")
        self.add("第二批部署顺序与验证说明。")
        observed = []

        def change_model(texts):
            observed.extend(texts)
            self.provider.model_id = "other-model-v2"
            return [[1.0, 0.0, 0.0] for _ in texts]

        with patch.object(self.provider, "embed", side_effect=change_model):
            with self.assertRaises(vs.VectorError):
                self.sync(batch_size=1)
        self.assertEqual(len(observed), 1)
        self.assertFalse(self.index.path.exists())

    def test_retrieve_model_change_aborts_before_disclosure(self):
        self.add()
        self.sync()
        before = list(self.provider.calls)
        original = self.index.manifest

        def changed(scope):
            self.provider.model_id = "other-model-v2"
            return original(scope)

        with patch.object(self.index, "manifest", side_effect=changed):
            result = self.find()
        self.assertEqual(result["mode"], "lexical")
        self.assertEqual(before, self.provider.calls)

    def test_excess_matches_are_bounded(self):
        key = self.add()
        self.sync()
        revision = self.kb.list("demo", "approved")[0]["digest"]
        read = []

        def many(*args):
            for _ in range(250):
                read.append(True)
                yield vs.Match(key, revision, 0.8)

        with patch.object(self.index, "query", side_effect=many):
            result = self.find(limit=3)
        self.assertEqual(result["mode"], "lexical")
        self.assertLessEqual(len(read), 4)

    def test_invalid_local_norm_is_not_a_match(self):
        self.add()
        self.sync()
        import sqlite3
        with sqlite3.connect(str(self.index.path)) as db:
            db.execute("UPDATE vectors SET embedding=zeroblob(12)")
        db.close()
        self.assertEqual(self.find()["mode"], "lexical")

    def test_invalid_vector_is_reported_and_only_that_row_is_rebuilt(self):
        bad = self.add()
        self.add("新版本应保留旧目录清单作为参考。")
        self.sync()
        for invalid in (bytes(12), b"short", "text"):
            with self.subTest(blob=type(invalid).__name__):
                db = sqlite3.connect(self.index.path)
                try:
                    db.execute("UPDATE vectors SET embedding=? WHERE id=?", (invalid, bad))
                    db.commit()
                finally:
                    db.close()
                before = self.index.path.read_bytes()
                self.provider.calls.clear()
                status = vs.status(self.kb, "demo")
                group = status["partitions"][0]
                self.assertFalse(group["ready"])
                self.assertEqual((status["invalid_count"], status["indexed_count"]), (1, 2))
                self.assertEqual((group["current_count"], group["missing_count"],
                                  group["invalid_count"], group["stale_count"]), (1, 0, 1, 0))
                preview = self.sync(dry_run=True)
                self.assertEqual((preview["upserts"], preview["repairs"]), (1, 1))
                self.assertEqual(before, self.index.path.read_bytes())
                self.assertFalse(self.provider.calls)
                self.assertEqual(vs.prune(self.kb, "demo", apply=True)["removed"], 0)
                self.assertEqual(self.sync()["repairs"], 1)
                self.assertEqual(len(self.provider.calls), 1)
                self.assertEqual(len(self.provider.calls[0]), 1)
                self.assertIn("部署", self.provider.calls[0][0])
                self.assertEqual(vs.status(self.kb, "demo")["invalid_count"], 0)
                self.assertEqual(self.find()["mode"], "vector")

    def test_oversized_model_outputs_stop_at_one_extra_row_or_coordinate(self):
        self.add()

        class Excess:
            def __init__(self, value, claimed):
                self.value, self.claimed, self.consumed = value, claimed, 0

            def __len__(self):
                return self.claimed

            def __iter__(self):
                for i in range(200):
                    self.consumed += 1
                    yield self.value

        rows = Excess((1, 0, 0), 1)
        values = Excess(1, 3)
        for invalid in (rows, [values], [b"xyz"]):
            with patch.object(self.provider, "embed", return_value=invalid), self.assertRaises(vs.VectorError):
                self.sync()
        self.assertLessEqual(rows.consumed, 2)
        self.assertLessEqual(values.consumed, 4)
        self.assertFalse(self.index.path.exists())

    def test_storage_adapter_failure_is_redacted_before_reporting(self):
        self.add()
        marker = "fixture adapter echoed personal data"
        for method in ("manifest", "apply"):
            with self.subTest(method=method), patch.object(self.index, method,
                     side_effect=vs.VectorError(marker)):
                with self.assertRaises(vs.VectorError) as err:
                    self.sync()
                self.assertNotIn(marker, str(err.exception))
        self.assertFalse(self.index.path.exists())

    def test_invalid_adapter_manifest_stops_before_embedding(self):
        self.add()
        for state in ({"foreign": "0"*64}, {"0"*32: "malformed"}, [], None):
            with self.subTest(state=state), patch.object(self.index, "manifest", return_value=state):
                with self.assertRaises(vs.VectorError):
                    self.sync()
        self.assertFalse(self.provider.calls)
        self.assertFalse(self.index.path.exists())

    def test_duplicate_upserts_and_same_id_removal_are_never_applied(self):
        key = self.add()
        scope = vs.Namespace("demo", self.provider.model_id, self.provider.dimension)
        point = vs.Point(key, "f"*64, (1.0, 0.0, 0.0))
        for new, removed in (([point, point], []), ([point], [key]), ([], ["invalid"])):
            with self.subTest(new=len(new), removed=removed), self.assertRaises(vs.VectorError):
                self.index.apply(scope, new, removed, expected={})
        self.assertFalse(self.index.path.exists())

    def test_stale_index_snapshot_cannot_overwrite_newer_batch(self):
        scope = vs.Namespace("demo", self.provider.model_id, self.provider.dimension)
        old = self.index.manifest(scope)
        key = self.add()
        self.sync()
        before = self.index.manifest(scope)
        with self.assertRaises(vs.VectorError):
            self.index.apply(scope, [], [key], expected=old)
        self.assertEqual(self.index.manifest(scope), before)

    def test_revoke_pending_batch_stops_before_disclosure(self):
        one = self.add("按批次核对第一条项目范围。")
        two = self.add("按批次核对第二条项目范围。")
        latest = max(one, two)
        sent = []

        def withdraw(texts):
            sent.extend(texts)
            self.kb.transition("demo", latest, "revoke")
            return [[1, 0, 0]]

        with patch.object(self.provider, "embed", side_effect=withdraw):
            with self.assertRaises(vs.VectorError):
                self.sync(batch_size=1)
        self.assertEqual(len(sent), 1)
        self.assertFalse(self.index.path.exists())

    def test_revalidate_after_adapter_and_discard_boolean_scores(self):
        ident = self.add()
        self.sync()
        revision = self.kb.list("demo", "approved")[0]["digest"]
        with patch.object(self.index, "query", return_value=[vs.Match(ident, revision, True)]):
            self.assertEqual(self.find()["mode"], "lexical")

        def withdraw(*args):
            self.kb.transition("demo", ident, "revoke")
            return [vs.Match(ident, revision, 0.9)]

        with patch.object(self.index, "query", side_effect=withdraw):
            self.assertEqual(self.find()["hits"], [])

    def test_plugin_error_does_not_include_private_provider_payload(self):
        self.add()
        for exc in (vs.VectorError("private provider detail"), RuntimeError("private provider detail")):
            with patch.object(self.provider, "embed", side_effect=exc):
                with self.assertRaises(vs.VectorError) as failure:
                    self.sync()
            self.assertNotIn("private provider detail", str(failure.exception))
        self.assertFalse(self.index.path.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
