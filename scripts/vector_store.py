"""Optional vector search for *reviewed* knowledge.

An application supplies both adapters explicitly. There is no model download,
plugin discovery, network access or indexing on a normal keyword search. The
SQLite implementation is a small exact cosine index for local use and tests.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
import re
import sqlite3
import struct
import tempfile
import sys
from collections.abc import Set
from numbers import Integral, Real
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

if __package__:
    from . import knowledge_entries as ke
    from .runtime_io import file_lock
else:
    import knowledge_entries as ke
    from runtime_io import file_lock


API_VERSION = 1
_MAX_DIM = 8192
_DB_APPLICATION_ID = 0x41534B56  # ASKV
Vector = Tuple[float, ...]


class VectorError(ValueError):
    pass


@dataclass(frozen=True)
class Namespace:
    project: str
    model_id: str
    dimension: int

    def __post_init__(self):
        ke.validate_project(self.project)
        if (not isinstance(self.model_id, str)
                or not re.fullmatch(r"[\w][\w.-]{0,95}", self.model_id)):
            raise VectorError("需要不含路径或凭据的模型版本标识")
        if isinstance(self.dimension, bool) or not isinstance(self.dimension, Integral):
            raise VectorError("向量维数必须是整数")
        # Some numerical libraries expose buffer-backed integers. Bind a
        # native integer so SQLite never stores a dimension as a BLOB.
        width = int(self.dimension)
        if not 1 <= width <= _MAX_DIM:
            raise VectorError("向量维数超出范围")
        object.__setattr__(self, "dimension", width)

    def params(self):
        return self.project, self.model_id, self.dimension


@dataclass(frozen=True)
class Point:
    id: str
    digest: str
    vector: Sequence[float]


@dataclass(frozen=True)
class Match:
    id: str
    digest: str
    score: float


class Embedder(Protocol):
    """A caller-supplied versioned model. Results must follow input order."""
    model_id: str
    dimension: int

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        ...


class VectorStore(Protocol):
    """All operations are scoped by project, model version and dimension."""

    def manifest(self, scope: Namespace) -> Mapping[str, str]:
        """Return document ID to approved revision digest."""
        ...

    def apply(self, scope: Namespace, upserts: Sequence[Point], removed: Sequence[str],
              *, expected: Mapping[str, str]) -> None:
        """Apply the delta atomically or reject if the manifest has changed.

        A successful call makes every changed digest immediately visible to manifest().
        """
        ...

    def query(self, scope: Namespace, vector: Vector, limit: int) -> Sequence[Match]:
        """Return cosine matches. Neither plaintext nor a file path is needed."""
        ...


def _unit(values, dimension: int) -> Vector:
    try:
        if isinstance(values, (str, bytes, bytearray, Mapping, Set)):
            raise VectorError("需要有序数字序列")
        values = tuple(islice(values, dimension + 1))
        if len(values) != dimension:
            raise VectorError("向量维数无效")
        if any(type(v) not in (int, float) for v in values):
            if any(isinstance(v, bool) or not isinstance(v, Real) for v in values):
                raise VectorError("向量类型无效")
            values = tuple(float(v) for v in values)
        length = math.hypot(*values)
        if not length:
            raise VectorError("不能使用零向量")
        if not math.isfinite(length) or length < sys.float_info.min:
            # Finite coordinates may have a norm outside the normal float range.
            # Scale first in that case. NaN and infinity must still be rejected.
            if not all(math.isfinite(v) for v in values):
                raise VectorError("不能使用非有限向量")
            scale = max(abs(v) for v in values)
            values = tuple(v / scale for v in values)
            length = math.hypot(*values)
        return tuple(v / length for v in values)
    except (OverflowError, TypeError) as exc:
        raise VectorError("无法转换向量") from exc


def _dot(left: Vector, right: Vector) -> float:
    if hasattr(math, "sumprod"):
        return math.sumprod(left, right)
    return math.fsum(a * b for a, b in zip(left, right, strict=True))


def _embed(provider: Embedder, scope: Namespace, texts: List[str]) -> List[Vector]:
    try:
        response = provider.embed(tuple(texts))
        if isinstance(response, (str, bytes, bytearray, Mapping, Set)):
            raise VectorError("模型需要按顺序返回向量")
        batch = list(islice(response, len(texts) + 1))
        if len(batch) != len(texts):
            raise VectorError("模型返回数量与请求不一致")
        return [_unit(values, scope.dimension) for values in batch]
    except Exception:
        # Adapter exceptions may echo private input or connection details.
        raise VectorError("嵌入结果不可用，请检查模型、批大小和维度") from None


def _current(kb: ke.KnowledgeStore, project: str) -> Dict[str, str]:
    return kb.approved_manifest(project)


def _scope(project: str, embedder: Embedder) -> Namespace:
    try:
        model, dimension = embedder.model_id, embedder.dimension
    except Exception:
        raise VectorError("无法读取模型版本或维度") from None
    return Namespace(project, model, dimension)


def _validated_manifest(data) -> Dict[str, str]:
    if not isinstance(data, Mapping):
        raise VectorError("向量库应返回条目标识到版本摘要的映射")
    result = dict(data)
    for ident, digest in result.items():
        if (not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{32}", ident)
                or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
            raise VectorError("向量库条目标识或版本摘要无效")
    return result


def _read_manifest(store: VectorStore, scope: Namespace, *, updating: bool = False) -> Dict[str, str]:
    try:
        try:
            rows = store.manifest(scope)
        except sqlite3.OperationalError:
            if not updating or type(store) is not SQLiteVectorStore:
                raise
            # Only an explicit, enabled local sync may ask SQLite to finish recovery.
            rows = store._recover_manifest(scope)
        return _validated_manifest(rows)
    except Exception:
        raise VectorError("无法读取有效的向量索引清单") from None


def _local_index(kb: ke.KnowledgeStore, store: VectorStore) -> bool:
    if type(store) is not SQLiteVectorStore:
        return False
    if store.path != kb.root / "index" / "vectors.sqlite3":
        raise VectorError("本地索引与当前知识目录不匹配")
    return True


def _change_digest(scope: Namespace, previous: Mapping[str, str], current: Mapping[str, str]) -> str:
    # Confirm the exact revisions on *both* sides. A partial client must not
    # clear a shared namespace just because it has not downloaded the entries.
    data = json.dumps([API_VERSION, scope.params(), previous, current],
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def sync_index(kb: ke.KnowledgeStore, project: str, *, store: VectorStore, embedder: Embedder,
               enabled: bool = False, dry_run: bool = False, batch_size: int = 32,
               reviewed_digest: Optional[str] = None) -> dict:
    """Index deltas only. Review unexpected replacements and removals on a shared backend first."""
    ke.validate_project(project)
    if enabled is not True:
        return {"state": "disabled", "upserts": 0, "removed": 0}
    if type(batch_size) is not int or not 1 <= batch_size <= 256:
        raise VectorError("批大小应为 1 到 256 的整数")
    local = _local_index(kb, store)
    scope = _scope(project, embedder)
    new = _current(kb, project)
    previous = _read_manifest(store, scope, updating=not dry_run)
    repairs = set()
    if local and previous:
        try:
            repairs = {key for key in store._invalid_ids(scope)
                       if key in new and new[key] == previous.get(key)}
        except Exception:
            raise VectorError("无法复核本地向量数据，原索引已保留") from None
    pending = sorted(ident for ident, digest in new.items() if previous.get(ident) != digest or ident in repairs)
    removed = sorted(set(previous) - set(new))
    summary = {"state": "preview" if dry_run else "current", "upserts": len(pending),
               "removed": len(removed), "unchanged": len(new) - len(pending)}
    if local:
        summary["repairs"] = len(repairs)
    else:
        unverified = sum(not kb.was_revoked(project, key, previous[key]) for key in removed)
        replacements = sum(key in previous for key in pending)
        summary.update(unverified_removals=unverified, replacements=replacements)
        if unverified or replacements or reviewed_digest is not None:
            digest = _change_digest(scope, previous, new)
            summary["review_digest"] = digest
            if not dry_run and reviewed_digest != digest:
                raise VectorError("共享索引存在待确认的删除、替换或版本变化。请先用 dry_run=True 核对两端清单")
    if dry_run or not (pending or removed):
        return summary
    points = []
    for offset in range(0, len(pending), batch_size):
        ids = pending[offset:offset + batch_size]
        # A previous batch can take minutes. Do not disclose items withdrawn
        # since the initial manifest was collected to the next provider call.
        texts = []
        for ident in ids:
            active = kb.list(project, "approved", ident=ident)
            if not active or active[0]["digest"] != new[ident]:
                raise VectorError("审核状态已改变，本批未提交")
            texts.append(active[0]["title"] + "\n" + active[0]["text"])
        if _scope(project, embedder) != scope:
            raise VectorError("后续批次的模型标识或维度有变，已停止生成")
        vectors = _embed(embedder, scope, texts)
        for key, vector in zip(ids, vectors, strict=True):
            # SQLite will persist float32 values. Normalize and pack them once
            # per batch, before acquiring the review lock. Other adapters keep
            # the original full-precision tuples.
            values = _SQLiteVector(vector, scope.dimension) if local else vector
            points.append(Point(key, new[key], values))
        del vectors
    if _scope(project, embedder) != scope:
        raise VectorError("生成向量期间模型发生变化，请重试")
    # Local writers take the review lock before the SQLite lock, just like
    # prune(). Never hold that lock while waiting for a caller-supplied service.
    with kb._lock() if local else nullcontext():
        if _current(kb, project) != new:
            raise VectorError("审核状态在生成向量时发生变化，请重试")
        if not local and removed and reviewed_digest is None:
            if not all(kb.was_revoked(project, key, previous[key]) for key in removed):
                raise VectorError("撤回记录已改变，请重新核对共享索引")
        try:
            store.apply(scope, points, removed, expected=previous)
            confirmed = _read_manifest(store, scope)
        except Exception:
            raise VectorError("索引提交未获确认，请检查状态后重试") from None
        if confirmed != new:
            raise VectorError("索引回读与本次提交不一致，请检查状态后重新计算增量")
    if not local and (_scope(project, embedder) != scope or _current(kb, project) != new):
        raise VectorError("提交期间模型或审核状态有变，请重新核对索引")
    summary["state"] = "updated"
    return summary


def _rank_matches(matches: Sequence[Match], known: Mapping[str, str]) -> List[Tuple[str, float]]:
    """Validate adapter values before comparing or returning them."""
    scores = {}
    for row in matches:
        score = row.score
        if isinstance(score, bool) or not isinstance(score, Real):
            continue
        try:
            score = float(score)
        except (OverflowError, ValueError, TypeError):
            continue
        if not math.isfinite(score) or not -1.000001 <= score <= 1.000001:
            continue
        key, digest = row.id, row.digest
        if not isinstance(key, str) or not isinstance(digest, str) or known.get(key) != digest:
            continue
        if key not in scores or score > scores[key]:
            scores[key] = score
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def retrieve(kb: ke.KnowledgeStore, project: str, query: str, *, limit: int = 10,
             store: Optional[VectorStore] = None, embedder: Optional[Embedder] = None,
             enabled: bool = False) -> dict:
    """Validate hits against current approvals. A failed or stale index falls back to text."""
    ke.validate_project(project)
    if (not isinstance(query, str) or not query.strip() or len(query) > 2048
            or type(limit) is not int or not 1 <= limit <= 100):
        raise VectorError("请输入有效的查询和 1 到 100 的条数")

    def lexical(reason):
        return {"mode": "lexical", "reason": reason, "hits": kb.search(project, query, limit)}

    if enabled is not True or store is None or embedder is None:
        return lexical("disabled")
    try:
        if ke.requires_local_query(query):
            return lexical("local_only")
        _local_index(kb, store)
        scope = _scope(project, embedder)
        known = _read_manifest(store, scope)
        if not known or _current(kb, project) != known:
            return lexical("index_not_current")
        if _scope(project, embedder) != scope:
            return lexical("model_changed")
        vector = _embed(embedder, scope, [query])[0]
        if _scope(project, embedder) != scope:
            return lexical("model_changed")
        try:
            # Enforce the requested bound even if a backend streams too many rows.
            matches = list(islice(store.query(scope, vector, limit), limit + 1))
            if len(matches) > limit:
                return lexical("invalid_response")
            ranked = _rank_matches(matches, known)
            if _scope(project, embedder) != scope:
                return lexical("model_changed")
        except Exception:
            return lexical("unavailable")
        # Never trust the adapter to enforce tenant boundaries or content freshness.
        hits = []
        for key, score in ranked:
            # Re-read only candidate IDs after scoring, so concurrent revocations win.
            active = kb.list(project, "approved", ident=key)
            if active and known[key] == active[0]["digest"]:
                hits.append(dict(active[0], score=score))
        if hits:
            return {"mode": "vector", "reason": "current", "hits": hits}
    except ke.KnowledgeError:
        raise
    except Exception:
        return lexical("unavailable")
    return lexical("no_valid_match")


@dataclass(frozen=True, init=False)
class _SQLiteVector(Sequence[float]):
    """Immutable normalized coordinates backed by their final little-endian BLOB."""

    data: bytes

    def __init__(self, values, dimension):
        packed = struct.pack(f"<{dimension}f", *_unit(values, dimension))
        object.__setattr__(self, "data", packed)

    def __len__(self):
        return len(self.data) // 4

    def __iter__(self):
        return iter(struct.unpack(f"<{len(self)}f", self.data))

    def __getitem__(self, index):
        return struct.unpack(f"<{len(self)}f", self.data)[index]


class SQLiteVectorStore:
    """Reference adapter. The private index stores IDs, digests and numbers only."""

    _where = "project=? AND model=? AND dimension=?"
    _schema = """CREATE TABLE vectors (
        project TEXT NOT NULL, model TEXT NOT NULL, dimension INTEGER NOT NULL,
        id TEXT NOT NULL, digest TEXT NOT NULL, embedding BLOB NOT NULL,
        PRIMARY KEY(project, model, dimension, id)) WITHOUT ROWID"""
    # Reject invalid lengths before transferring large blobs into Python.
    _blob = ("CASE WHEN typeof(embedding)='blob' AND length(embedding)=4*dimension "
             f"AND dimension BETWEEN 1 AND {_MAX_DIM} THEN embedding END")

    @staticmethod
    def _decode(blob, dimension: int) -> Optional[Vector]:
        if not isinstance(blob, bytes) or len(blob) != 4 * dimension:
            return None
        values = struct.unpack(f"<{dimension}f", blob)
        if not math.isclose(math.hypot(*values), 1.0, rel_tol=1e-5):
            return None
        return values

    def _invalid_ids(self, scope: Namespace) -> set[str]:
        with self._open() as conn:
            rows = conn.execute(f"SELECT id,{self._blob} FROM vectors WHERE " + self._where,
                                scope.params())
            return {key for key, data in rows if self._decode(data, scope.dimension) is None}

    def __init__(self, kb: ke.KnowledgeStore):
        self.path = kb.root / "index" / "vectors.sqlite3"

    def _exists(self):
        if not (ke._check(self.path.parent.parent, directory=True)
                and ke._check(self.path.parent, directory=True)):
            return False
        if ke._check(self.path, directory=False, max_bytes=None):
            return True
        # An incomplete restore must not trigger a new embedding request.
        if any(os.path.lexists(str(self.path) + ext) for ext in ("-journal", "-wal", "-shm")):
            raise ke.KnowledgeError("索引文件缺失，检测到遗留日志，请先核对备份", "invalid_index")
        return False

    def _initialize(self):
        """Publish a committed, empty schema first. A stopped creator cannot strand an empty index."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self._exists():
            return
        with file_lock(self.path):
            if self._exists():
                return
            with tempfile.TemporaryDirectory(prefix=".vectors-", dir=self.path.parent) as folder:
                candidate = Path(folder) / self.path.name
                with closing(sqlite3.connect(candidate, isolation_level=None, timeout=5)) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(self._schema)
                    conn.execute(f"PRAGMA application_id={_DB_APPLICATION_ID}")
                    conn.execute(f"PRAGMA user_version={API_VERSION}")
                    conn.commit()
                if not self._exists():
                    ke._publish_new(candidate, self.path)

    def _journal(self):
        # This adapter creates rollback-mode databases. Never follow a sidecar link
        # or open an unrelated WAL database under the local index name.
        if any(os.path.lexists(str(self.path) + ext) for ext in ("-wal", "-shm")):
            raise VectorError("检测到其他日志模式，原文件已保留")
        return ke._check(Path(str(self.path) + "-journal"), directory=False, max_bytes=None)

    @staticmethod
    def _verify_format(conn):
        app = conn.execute("PRAGMA application_id").fetchone()[0]
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if app != _DB_APPLICATION_ID or version != API_VERSION:
            raise VectorError("索引格式或版本不兼容，原文件保留")

    def _verify_schema(self, conn):
        # Identifiers alone do not validate the composite key and column types.
        definitions = conn.execute(
            "SELECT type,sql FROM sqlite_master WHERE tbl_name='vectors' "
            "AND name NOT GLOB 'sqlite_*' LIMIT 2"
        ).fetchall()
        if (len(definitions) != 1 or definitions[0][0] != "table"
                or not isinstance(definitions[0][1], str)
                or definitions[0][1].split() != self._schema.split()):
            raise VectorError("本地索引的表结构与版本不符，原文件已保留")

    def _snapshot(self):
        def signature(info):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

        journal_state = None
        if self._journal():
            # A process can exit before SQLite spills a single page. A zero
            # journal magic then accompanies the last committed main file.
            # Do not remove the journal. Only SQLite can perform recovery.
            journal = Path(str(self.path) + "-journal")
            before = journal.lstat()
            with journal.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if (not os.path.samestat(before, opened) or opened.st_nlink != 1
                        or stream.read(8) not in (b"", bytes(8))):
                    raise sqlite3.OperationalError("索引有待核对的回滚日志")
                journal_state = signature(opened)
        if not self._exists():
            raise VectorError("读取时索引文件不存在")
        return signature(self.path.lstat()), journal_state

    def _recover_manifest(self, scope):
        if not self._exists() or not self._journal():
            raise VectorError("索引需要检查，未发现可用的回滚日志")
        with file_lock(self.path):
            if not self._journal():
                return self.manifest(scope)
            with self._open(write=True) as conn:
                return self._records(conn, scope)

    @contextmanager
    def _open(self, *, write=False):
        # Even a closed WAL database can create -wal and -shm on a regular
        # mode=ro connection. Reads use a stable, self-contained snapshot.
        uri = self.path.as_uri()
        if not write:
            with file_lock(self.path, existing_only=True):
                before = self._snapshot()
                with closing(sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True)) as conn:
                    self._verify_format(conn)
                    self._verify_schema(conn)
                    yield conn
                if self._snapshot() != before:
                    raise VectorError("读取期间索引已改变，请重试")
            return

        # The caller holds the writer guard. Only explicit writes may
        # recover a hot journal. Verify table layout after SQLite recovery.
        self._journal()
        with closing(sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True)) as header:
            self._verify_format(header)
        with closing(sqlite3.connect(uri + "?mode=rw", uri=True,
                                     isolation_level=None, timeout=5)) as conn:
            if conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                raise VectorError("检测到其他日志模式，已停止更新索引")
            conn.execute("BEGIN IMMEDIATE")
            self._verify_format(conn)
            self._verify_schema(conn)
            yield conn

    def _records(self, conn, scope):
        rows = conn.execute("SELECT id, digest FROM vectors WHERE " + self._where, scope.params())
        return _validated_manifest(dict(rows))

    def manifest(self, scope: Namespace) -> Dict[str, str]:
        if not self._exists():
            return {}
        with self._open() as conn:
            return self._records(conn, scope)

    def apply(self, scope, upserts, removed, *, expected):
        expected = _validated_manifest(expected)
        removed = tuple(removed)
        rows, seen = [], set()
        for ident in removed:
            if not isinstance(ident, str) or ident not in expected or ident in seen:
                raise VectorError("移除的条目必须在原清单中且不重复")
            seen.add(ident)
        for item in upserts:
            if (not isinstance(item, Point) or not isinstance(item.id, str)
                    or not re.fullmatch("[0-9a-f]{32}", item.id) or item.id in seen
                    or not isinstance(item.digest, str) or not re.fullmatch("[0-9a-f]{64}", item.digest)):
                raise VectorError("条目标识或摘要无效，或同一批次重复修改")
            seen.add(item.id)
            if type(item.vector) is _SQLiteVector and len(item.vector) == scope.dimension:
                blob = item.vector.data
            else:
                blob = _SQLiteVector(item.vector, scope.dimension).data
            rows.append(scope.params() + (item.id, item.digest, blob))
        if not self._exists() and expected:
            raise VectorError("原索引已不存在，请重新计算增量")
        if not rows and not removed:
            if self.manifest(scope) != expected:
                raise VectorError("索引已发生变化")
            return
        if not self._exists():
            self._initialize()
        with file_lock(self.path), self._open(write=True) as conn:
            if self._records(conn, scope) != expected:
                raise VectorError("另一进程已更新索引，请重新计算增量")
            conn.executemany("DELETE FROM vectors WHERE " + self._where + " AND id=?",
                             (scope.params() + (key,) for key in removed))
            conn.executemany("INSERT OR REPLACE INTO vectors VALUES(?,?,?,?,?,?)", rows)
            conn.commit()

    def query(self, scope, vector, limit):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise VectorError("返回条数应为 1 到 100 的整数")
        if not self._exists():
            return []
        vector = _unit(vector, scope.dimension)

        def scores(conn):
            for ident, digest, blob in conn.execute(
                    f"SELECT id,digest,{self._blob} FROM vectors WHERE " + self._where, scope.params()):
                values = self._decode(blob, scope.dimension)
                if values is None:
                    raise VectorError("本地向量数据无效，请复核索引状态")
                score = _dot(vector, values)
                if not math.isfinite(score) or not -1.000001 <= score <= 1.000001:
                    raise VectorError("本地向量数值无效")
                yield Match(ident, digest, score)

        with self._open() as conn:
            return heapq.nsmallest(limit, scores(conn), key=lambda m: (-m.score, m.id))

    def _inspect(self, project: str, active: Dict[str, str], *, remove_stale=False):
        """Inspect all local model versions for a project. No model or text is needed."""
        if not self._exists():
            return [], 0
        lock = file_lock(self.path) if remove_stale else nullcontext()
        with lock, self._open(write=remove_stale) as conn:
            groups = {}
            removed = []
            rows = conn.execute(f"SELECT model,dimension,id,digest,{self._blob} FROM vectors WHERE project=? "
                                "ORDER BY model,dimension,id", (project,))
            for model, dimension, ident, digest, data in rows:
                scope = Namespace(project, model, dimension)
                if (not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{32}", ident)
                        or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
                    raise VectorError("索引中存在无效的标识或摘要")
                group = groups.setdefault(scope, dict(model_id=model, dimension=dimension,
                                                       current_count=0, stale_count=0, invalid_count=0))
                if active.get(ident) == digest:
                    valid = self._decode(data, dimension) is not None
                    group["current_count" if valid else "invalid_count"] += 1
                else:
                    group["stale_count"] += 1
                    if remove_stale:
                        removed.append(scope.params() + (ident, digest))
            for group in groups.values():
                group["missing_count"] = len(active) - group["current_count"] - group["invalid_count"]
                group["ready"] = bool(active and group["current_count"] == len(active)
                                      and not group["stale_count"])
            if remove_stale:
                if removed:
                    conn.executemany("DELETE FROM vectors WHERE " + self._where + " AND id=? AND digest=?",
                                     removed)
                    if conn.total_changes != len(removed):
                        raise VectorError("索引清理未完成，已停止操作")
                conn.commit()
            return list(groups.values()), len(removed)

    def count(self, project: str) -> int:
        ke.validate_project(project)
        if not self._exists():
            return 0
        with self._open() as conn:
            return conn.execute("SELECT count(*) FROM vectors WHERE project=?", (project,)).fetchone()[0]


def status(kb: ke.KnowledgeStore, project: str) -> dict:
    """Report counts only. A row for the same entry in a second model counts separately."""
    active = _current(kb, project)
    try:
        groups, _ = SQLiteVectorStore(kb)._inspect(project, active)
    except (sqlite3.Error, VectorError):
        raise ke.KnowledgeError("无法读取本地向量索引，原文件已保留", "invalid_index") from None
    invalid = sum(p["invalid_count"] for p in groups)
    count = invalid + sum(p["current_count"] + p["stale_count"] for p in groups)
    return {"api_version": API_VERSION, "project": project, "approved_count": len(active),
            "indexed_count": count, "activation": "explicit", "network": False,
            "stale_count": sum(p["stale_count"] for p in groups), "invalid_count": invalid,
            "partitions": groups}


def prune(kb: ke.KnowledgeStore, project: str, *, apply: bool = False) -> dict:
    """Remove obsolete local vectors across versions. Preview by default, never call external adapters."""
    ke.validate_project(project)
    result = {"project": project, "state": "applied" if apply is True else "preview",
              "stale_count": 0, "removed": 0, "network": False}
    index = SQLiteVectorStore(kb)
    if not index._exists():
        return result
    if apply is not True:
        result["stale_count"] = status(kb, project)["stale_count"]
        return result
    try:
        # Lock in review→SQLite order and recalculate from disk, even after a preview.
        with kb._lock():
            active = _current(kb, project)
            groups, count = index._inspect(project, active, remove_stale=True)
    except (sqlite3.Error, VectorError):
        raise ke.KnowledgeError("本地索引清理未获确认，请复核状态", "index_cleanup_failed") from None
    result.update(stale_count=sum(p["stale_count"] for p in groups), removed=count)
    return result
