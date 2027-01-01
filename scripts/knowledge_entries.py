"""Reviewed, project-scoped knowledge for the private vault.

Only approved records can be searched or sent to an optional index. Drafts,
withdrawal markers and index state stay local. No ambient context is collected.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
import stat
import tempfile
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

if __package__:
    from . import private_sync_policy, project_registry, untrusted_text
    from .nm_register import FileMutex
    from .runtime_io import publish_new_file as _publish_new
else:
    import private_sync_policy
    import project_registry
    import untrusted_text
    from nm_register import FileMutex
    from runtime_io import publish_new_file as _publish_new


KINDS = ("fact", "decision", "procedure", "lesson", "preference")
MAX_BYTES = 32768
MAX_TEXT = 8000
_VERIFIED_LIMIT = 4096
_ID = re.compile("[0-9a-f]{32}")
_PROJECT = re.compile(r"[\w][\w.-]{0,63}")
_TIMESTAMP = "%Y-%m-%dT%H:%M:%SZ"
_FIELDS = frozenset(("version", "id", "project", "title", "text", "kind", "source",
                     "state", "created_at", "reviewed_at", "digest"))
_SCHEMAS = {1: _FIELDS, 2: _FIELDS | {"submission_id"}}
# Raw transcripts and local identifiers belong to local logs, not reusable notes.
_TRANSCRIPT = re.compile(
    r"(?im)^[ \t]*(?:(?:[-*>]|#{1,6}|\d{1,4}[.)])[ \t]*){0,3}"
    r"(?:\[(?:\d{4}-\d\d-\d\d[ T]?)?(?:\d\d:\d\d(?::\d\d(?:\.\d{1,9})?)?"
    r"(?:Z|[+-]\d\d:?\d\d)?)?\][ \t]*)?"
    r"(?:\*\*)?"
    r"(?:user|assistant|system|developer|tool|用户|助手|原始(?:对话|输入|提示词)|用户原话|"
    r"(?:raw[_ -]?|user[_ -]?|system[_ -]?|original[_ -]?)?prompts?|"
    r"user[_ -]?query|transcript)(?:\*\*)?[ \t]*[:：=]"
)
_RAW_FIELD = re.compile(
    r"""(?im)(?:^|[{\[,])[ \t]*["']?(?:raw[_ -]?(?:prompt|input)|user[_ -]?query|"""
    r"""system[_ -]?prompt|original[_ -]?prompt|原始提示词|原始输入|原始对话|用户原话|transcript)"""
    r"""["']?[ \t]*(?:[:：=]|\r?$)""")
_LOCAL = re.compile(
    r"(?i)(?:(?<![a-z0-9])[a-z]:[\\/]|\\\\[^\\\s]+\\|(?<![a-z0-9_./-])~[\\/]|"
    r"\$(?:HOME|\{HOME\}|env:(?:USERPROFILE|APPDATA|LOCALAPPDATA))[\\/]|"
    r"file://|%(?:USERPROFILE|APPDATA|LOCALAPPDATA)%[\\/]|"
    r"(?<![a-z0-9./_-])/(?:users|home|root|var/folders)/|(?<=[\w.+-])@[\w.-]+\.[a-z]{2,}(?![a-z0-9_-])|"
    r"(?:https?|ssh)://[^\s]*[?@]|(?:https?|ssh)://(?:localhost|127\.0\.0\.1|\[::1\])(?:[/:]|$)|"
    r"\b(?:localhost|127\.0\.0\.1):\d+)"
)


class KnowledgeError(ValueError):
    """A stable, non-content error suitable for a command line response."""

    def __init__(self, message: str, code: str = "invalid_entry"):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).strftime(_TIMESTAMP)


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def _digest(record: dict) -> str:
    return hashlib.sha256(_json({k: v for k, v in record.items() if k != "digest"})).hexdigest()


def _identifier(project: str, text: str) -> str:
    # The title and source can vary between agents without creating two copies.
    canonical = [project, " ".join(text.split())]
    return hashlib.sha256(_json(canonical)).hexdigest()[:32]


def validate_project(project: str) -> str:
    if not isinstance(project, str) or not _PROJECT.fullmatch(project) or ".." in project:
        raise KnowledgeError("项目标识应为 1 到 64 个字母、数字、下划线、点或短横线")
    if unicodedata.normalize("NFC", project) != project:
        raise KnowledgeError("请使用规范化的项目标识")
    return project


def _validate_id(ident: str) -> None:
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        raise KnowledgeError("条目标识格式错误")


def _clean(value: str, length: int, *, multiline: bool = False) -> str:
    if not isinstance(value, str) or len(value) > length:
        raise KnowledgeError("字段类型不符或内容过长")
    value = unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n"))
    if value != untrusted_text.sanitize(value) or any(
        unicodedata.category(c) in ("Cf", "Cs", "Zl", "Zp") for c in value
    ):
        raise KnowledgeError("内容含不可见控制字符")
    if not multiline and ("\n" in value or "\t" in value):
        raise KnowledgeError("标题与来源必须为单行")
    value = value.strip()
    if not value or len(value) > length:
        raise KnowledgeError("内容为空或过长")
    return value


def _is_transcript(text: str, *, query=False) -> bool:
    return bool(_TRANSCRIPT.search(text) or _RAW_FIELD.search(text)
                or private_sync_policy.contains_session_export(text, query=query))


def _check_content(content: str, *, project: str = "", query=False) -> None:
    """同一内容规则用于新条目、已批准版本和可能发送给外部适配器的查询。"""
    # Keep the validated slug out of heading recognition. It still goes
    # through the same checks for sensitive values and local identifiers.
    if _is_transcript(content, query=query):
        raise KnowledgeError("请提炼结论，移除原始会话和提示词", "raw_transcript")
    combined = project + "\n" + content if project else content
    if _LOCAL.search(combined) or private_sync_policy.has_local_locator(combined):
        raise KnowledgeError("请移除个人标识或本机路径", "private_context")
    if untrusted_text.detect(combined):
        raise KnowledgeError("请移除控制指令", "untrusted_instruction")
    # Reuse the same field-level filter as project events. Never log rejected input.
    if project_registry._redact(combined) != combined:
        raise KnowledgeError("请移除敏感信息后再提交", "sensitive")


def requires_local_query(query: str) -> bool:
    """查询可以很短。含有本机信息或不能确认可外发时，只做本地文本检索。"""
    try:
        _check_content(_clean(query, 2048, multiline=True), query=True)
    except KnowledgeError:
        return True
    return False


def _fields(project: str, title: str, text: str, kind: str, source: str) -> dict:
    validate_project(project)
    if kind not in KINDS:
        raise KnowledgeError("未知知识类型")
    title = _clean(title, 160)
    text = _clean(text, MAX_TEXT, multiline=True)
    source = _clean(source, 180)
    if (not re.fullmatch(r"[\w][\w ._/-]*", source)
            or any(part in ("", ".", "..") for part in source.split("/"))):
        raise KnowledgeError("来源应为简短标签或相对文档路径")
    if sum(c.isalnum() for c in text) < 6:
        raise KnowledgeError("请提供可复用的完整结论", "insufficient_content")
    _check_content("\n".join([title, source, text]), project=project)
    return {"project": project, "title": title, "text": text, "kind": kind, "source": source}


def _timestamp(value: str) -> datetime:
    # strptime accepts variable width fields and lower-case T/Z.
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise KnowledgeError("时间戳不是规范的 UTC 秒值")
    return datetime.strptime(value, _TIMESTAMP)


def _check_size(data: bytes) -> None:
    # The canonical JSON ends in LF. A CRLF checkout gets one byte for the
    # terminator only. Schema validation still rejects extra records or data.
    if len(data) > MAX_BYTES + int(data.endswith(b"\r\n")):
        raise KnowledgeError("知识条目超出 32 KiB 上限", "entry_too_large")


def _decode(data: bytes, ident: str, state: str) -> dict:
    """Validate size, exact schema, canonical representation, IDs and policy."""
    _validate_id(ident)
    _check_size(data)
    try:
        obj = json.loads(data.decode("utf-8"))
        if (not isinstance(obj, dict) or type(obj.get("version")) is not int
                or set(obj) != _SCHEMAS.get(obj["version"])):
            raise KnowledgeError("知识条目格式不符")
        if any(not isinstance(v, str) for k, v in obj.items() if k != "version"):
            raise KnowledgeError("知识条目字段类型不符")
        if obj["version"] == 2 and not _ID.fullmatch(obj["submission_id"]):
            raise KnowledgeError("提交版本标识格式错误")
        if (obj["id"] != ident
                or obj["state"] != state or obj["digest"] != _digest(obj)):
            raise KnowledgeError("条目版本、标识、状态或校验值不符")
        if data.replace(b"\r\n", b"\n") != _json(obj):
            raise KnowledgeError("条目不是规范的单行 JSON")
        fields = _fields(obj["project"], obj["title"], obj["text"], obj["kind"], obj["source"])
        if any(obj[k] != v for k, v in fields.items()) or _identifier(obj["project"], obj["text"]) != ident:
            raise KnowledgeError("知识条目已发生变更")
        created = _timestamp(obj["created_at"])
        if state == "approved":
            reviewed = _timestamp(obj["reviewed_at"])
            if reviewed < created:
                raise KnowledgeError("审核时间早于创建时间")
        elif obj["reviewed_at"]:
            raise KnowledgeError("待审条目不能有审核时间")
        return obj
    except KnowledgeError:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError) as exc:
        raise KnowledgeError("无法解析知识条目") from exc


def _proposal_digest(approved: dict) -> str:
    """Recover the revision that was reviewed without trusting its mutable title or source."""
    return _digest(dict(approved, state="pending", reviewed_at=""))


def is_approved_payload(data: bytes, expected_id: str) -> bool:
    """Final read-only admission check for the private Git integration."""
    try:
        _decode(data, expected_id, "approved")
        return True
    except Exception:
        return False


def default_directory() -> Path:
    override = os.environ.get("AUTO_SKILLS_KNOWLEDGE_DIR", "").strip()
    if override:
        location = Path(override).expanduser()
        if not location.is_absolute():
            raise KnowledgeError("AUTO_SKILLS_KNOWLEDGE_DIR 必须是绝对路径")
        return location
    # Only a verified shared snapshot may resolve to the source vault.
    try:
        vault = private_sync_policy.validate_evolution_root(Path(__file__).resolve().parents[1] / ".evolution")
    except (private_sync_policy.PolicyError, RuntimeError, OSError):
        raise KnowledgeError("无法验证私有目录，请核对入口和共享快照", "invalid_vault") from None
    return vault / "knowledge"


def _check(path: Path, *, directory: bool, max_bytes: Optional[int] = MAX_BYTES) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", None)
            in (0xA0000003, 0xA000000C)):
        raise KnowledgeError("知识目录和文件不能是链接")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise KnowledgeError("知识目录不可用")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (max_bytes is not None and info.st_size > max_bytes):
        raise KnowledgeError("知识文件不是独立的普通小文件")
    return True


def _record_bytes(path: Path) -> Optional[bytes]:
    """Validate file identity and size before consuming a record, including during replacement."""
    try:
        st = path.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_BYTES + 1
                or getattr(st, "st_reparse_tag", None)):
            raise KnowledgeError("知识条目必须是独立的普通小文件")
        with path.open("rb") as f:
            opened = os.fstat(f.fileno())
            if opened.st_nlink != 1 or not os.path.samestat(st, opened):
                raise KnowledgeError("读取时知识条目发生变化，请重试")
            data = f.read(MAX_BYTES + 2)
        _check_size(data)
        return data
    except FileNotFoundError:
        return None


def _write(target: Path, record: dict) -> None:
    raw = _json(record)
    _check_size(raw)
    if _check(target, directory=False):
        raise KnowledgeError("目标条目已存在，已保留两份记录", "revision_conflict")
    with tempfile.NamedTemporaryFile(dir=str(target.parent), prefix=".entry-", suffix=".tmp",
                                     delete=False) as tmp:
        name = tmp.name
        try:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            os.unlink(name)
            raise
    try:
        # The review lock serializes cooperating writers. A concurrent import
        # must not be overwritten even if it appears after the existence check.
        _publish_new(name, target)
        name = None
    except FileExistsError:
        raise KnowledgeError("目标条目在写入期间出现，原件已保留", "revision_conflict") from None
    finally:
        if name is not None:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass


class KnowledgeStore:
    """Small review queue with one canonical record per project and normalized text."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root is not None else default_directory()
        # No plaintext or parsed objects are cached. A read always rechecks bytes,
        # file identity and withdrawal state, including edits with a restored mtime.
        self._approved_checks: dict[str, tuple[bytes, bytes, str]] = {}
        if not self.root.is_absolute():
            raise KnowledgeError("知识目录必须是绝对路径")

    def _path(self, state: str, ident: str, *, create: bool = False) -> Path:
        _validate_id(ident)
        if state not in ("pending", "approved", "decisions"):
            raise KnowledgeError("未知条目状态")
        folder = self.root / state
        for part in (self.root, folder):
            if not _check(part, directory=True) and create:
                part.mkdir(parents=True, exist_ok=True)
                _check(part, directory=True)
        return folder / (ident + ".json")

    def _lock(self):
        if not _check(self.root, directory=True):
            self.root.mkdir(parents=True, exist_ok=True)
            _check(self.root, directory=True)
        return FileMutex(self.root / ".review.lock", timeout=10.0, poll_interval=0.03)

    def _verified_revision(self, ident: str, data: bytes):
        fingerprint = hashlib.sha256(data).digest()
        known = self._approved_checks.get(ident)
        if known is not None and known[0] == fingerprint:
            return known, None
        record = _decode(data, ident, "approved")
        project_key = hashlib.sha256(record["project"].encode("utf-8")).digest()
        revision = (fingerprint, project_key, record["digest"])
        # Clearing a full cache would turn every sequential pass over a larger
        # library into a cold scan. Keep its verified subset and refresh changes.
        if known is not None or len(self._approved_checks) < _VERIFIED_LIMIT:
            self._approved_checks[ident] = revision
        return revision, record

    def _read(self, state: str, ident: str, *, approved_scope: Optional[bytes] = None) -> Optional[dict]:
        path = self._path(state, ident)
        data = _record_bytes(path)
        if data is None:
            return None
        if state == "approved":
            (_, scope, _), record = self._verified_revision(ident, data)
            if approved_scope is not None and scope != approved_scope:
                return None
            return record if record is not None else json.loads(data)
        if state != "decisions":
            return _decode(data, ident, state)
        try:
            marker = json.loads(data.decode("utf-8"))
            if (not isinstance(marker, dict) or marker.get("id") != ident or
                    marker.get("state") not in ("rejected", "revoked") or
                    set(marker) - {"target_digest"} != {"id", "project", "state", "at"}):
                raise KnowledgeError("撤回记录格式不符")
            if "target_digest" in marker and (
                    not isinstance(marker["target_digest"], str)
                    or not re.fullmatch("[0-9a-f]{64}", marker["target_digest"])):
                raise KnowledgeError("审核版本摘要格式错误")
            validate_project(marker["project"])
            _timestamp(marker["at"])
            if data.replace(b"\r\n", b"\n") != _json(marker):
                raise KnowledgeError("撤回记录不是规范 JSON")
            return marker
        except (TypeError, ValueError, RecursionError) as exc:
            raise KnowledgeError("无法解析撤回记录") from exc

    def propose(self, *, project: str, title: str, text: str, kind: str = "fact",
                source: str = "manual", dry_run: bool = False, reopen: bool = False) -> dict:
        fields = _fields(project, title, text, kind, source)
        ident = _identifier(project, fields["text"])
        if dry_run:
            return self._propose(fields, ident, True, reopen)
        with self._lock():
            return self._propose(fields, ident, False, reopen)

    def _propose(self, fields, ident, dry_run, reopen):
        marker = self._read("decisions", ident)
        if marker:
            if marker["project"] != fields["project"]:
                raise KnowledgeError("撤回记录与项目不匹配")
            if not reopen:
                return {"id": ident, "action": marker["state"]}
        rejected = None
        for state in ("approved", "pending"):
            old = self._read(state, ident)
            if old:
                if marker:
                    # Reopen writes pending first. If the process stopped before
                    # removing the marker, only the identical request can resume.
                    if state == "pending" and all(old[k] == v for k, v in fields.items()):
                        if marker["state"] == "rejected" and marker.get("target_digest") == old["digest"]:
                            # A crash after writing the rejection marker left the
                            # original submission. Never revive its review token.
                            rejected = old
                            continue
                        if "target_digest" not in marker:
                            raise KnowledgeError("旧审核标记缺少版本，请先核对保留的草稿", "revision_conflict")
                        if dry_run:
                            return {"id": ident, "action": "would_stage"}
                        self._remove_marker(marker)
                        return {"id": ident, "action": "staged"}
                    raise KnowledgeError("上次撤回尚未收尾，请重试原操作")
                changed = sorted(k for k, value in fields.items() if old[k] != value)
                return {"id": ident, "action": "duplicate", "state": state, "different_fields": changed}
        # Identical text may be reopened in the same second. A fresh submission
        # must never accept an old approval or withdrawal for that stable ID.
        record = dict(fields, version=2, id=ident, submission_id=uuid.uuid4().hex,
                      state="pending", created_at=_now(), reviewed_at="")
        record["digest"] = _digest(record)
        # The reviewed time has a fixed width and both digests have equal
        # lengths. A successful preview must leave room for approval.
        _check_size(_json(dict(record, state="approved", reviewed_at=record["created_at"])))
        if dry_run:
            return {"id": ident, "action": "would_stage"}
        if rejected:
            self._remove_matching("pending", rejected)
        _write(self._path("pending", ident, create=True), record)
        if marker:
            self._remove_marker(marker)
        return {"id": ident, "action": "staged"}

    def _remove_marker(self, marker: dict) -> None:
        ident = marker["id"]
        if self._read("decisions", ident) != marker:
            raise KnowledgeError("审核标记已更改，待审版本已保留", "revision_conflict")
        self._path("decisions", ident).unlink()

    def transition(self, project: str, ident: str, action: str, *,
                   expected_digest: Optional[str] = None) -> dict:
        """Optionally bind a reviewer decision to the exact version that was displayed."""
        validate_project(project)
        _validate_id(ident)
        if action not in ("approve", "reject", "revoke"):
            raise KnowledgeError("未知审核动作")
        if expected_digest is not None and (not isinstance(expected_digest, str)
                                            or not re.fullmatch("[0-9a-f]{64}", expected_digest)):
            raise KnowledgeError("审核版本摘要格式错误", "invalid_digest")
        with self._lock():
            approved = self._read("approved", ident)
            pending = self._read("pending", ident)
            marker = self._read("decisions", ident)
            if any(item and item["project"] != project for item in (approved, pending, marker)):
                raise KnowledgeError("当前项目无此条目")
            if expected_digest is not None and not marker:
                target = approved if action == "revoke" else pending
                current = target["digest"] if target else None
                if action == "approve" and approved and not pending:
                    current = _proposal_digest(approved)
                if expected_digest != current:
                    raise KnowledgeError("条目版本已变化，请重新审阅", "stale_review")
            if marker:
                if {"reject": "rejected", "revoke": "revoked"}.get(action) != marker["state"]:
                    raise KnowledgeError("该条目已拒绝或撤回，需要重新提交")
                if expected_digest is not None and marker.get("target_digest") != expected_digest:
                    raise KnowledgeError("条目版本已变化，请重新审阅", "stale_review")
                return self._finish_decision(marker, approved, pending, "unchanged")
            if approved and pending and pending["digest"] != _proposal_digest(approved):
                # Another machine may have approved the same normalized text with
                # different attribution. Only discard a draft on explicit rejection.
                if action == "reject":
                    self._remove_matching("pending", pending)
                    return {"id": ident, "action": "discarded_pending"}
                if action == "approve":
                    raise KnowledgeError("已批准内容与本机待审版本不同，请先核对来源", "revision_conflict")
            if action == "approve" and approved:
                if pending:
                    self._remove_matching("pending", pending)
                return {"action": "unchanged", "id": ident}
            if ((action == "revoke" and not approved)
                    or (action != "revoke" and (not pending or approved))):
                raise KnowledgeError("无此条目或审核状态不匹配")
            if action == "approve":
                record = dict(pending, state="approved", reviewed_at=_now())
                record["digest"] = _digest(record)
                _decode(_json(record), ident, "approved")
                _write(self._path("approved", ident, create=True), record)
                self._remove_matching("pending", pending)
                return {"id": ident, "action": "approved"}
            state = "revoked" if action == "revoke" else "rejected"
            target = approved if action == "revoke" else pending
            marker = {"id": ident, "project": project, "state": state, "at": _now(),
                      "target_digest": target["digest"]}
            _write(self._path("decisions", ident, create=True), marker)
            return self._finish_decision(marker, approved, pending, state)

    def _finish_decision(self, marker: dict, approved, pending, action: str) -> dict:
        """Delete only the reviewed revision. Preserve independent drafts after interruption."""
        ident = marker["id"]
        result = {"id": ident, "action": action}
        target = marker.get("target_digest")
        if marker["state"] == "rejected":
            if pending and pending["digest"] == target:
                self._remove_matching("pending", pending)
                pending = None
        elif approved:
            if target is not None and approved["digest"] != target:
                raise KnowledgeError("已批准版本发生变化，请核对来源", "revision_conflict")
            # An interrupted approval can leave its own pending file behind.
            # Remove that file first so a retry can still compare both revisions.
            if pending and pending["digest"] == _proposal_digest(approved):
                self._remove_matching("pending", pending)
                pending = None
            self._remove_matching("approved", approved)
        if pending:
            result["preserved_pending"] = True
        return result

    def _remove_matching(self, state: str, expected: dict) -> None:
        ident = expected["id"]
        current = self._read(state, ident)
        if current is None:
            return
        if current["digest"] != expected["digest"]:
            raise KnowledgeError("条目在审核期间发生变化，已保留当前版本", "revision_conflict")
        if state == "approved":
            self._approved_checks.pop(ident, None)
        self._path(state, ident).unlink()

    def audit(self, project: str, *, ident: Optional[str] = None, show_ids: bool = False,
              limit: Optional[int] = None, after: Optional[str] = None) -> dict:
        """Summarize validated project records. Only expose issue IDs on explicit request.

        Damaged records cannot safely be attributed to any project. Count them
        separately across the inspected files, without names, identifiers or text.
        """
        validate_project(project)
        if ident is not None:
            _validate_id(ident)
        if type(show_ids) is not bool or (show_ids and ident is not None):
            raise KnowledgeError("--show-ids 仅用于项目问题列表，不能和 --id 同用", "invalid_scope")
        if not show_ids and (limit is not None or after is not None):
            raise KnowledgeError("核查翻页需要明确指定 --show-ids", "invalid_cursor")
        if after is not None and (not isinstance(after, str) or not _ID.fullmatch(after)):
            raise KnowledgeError("请提供上一页末条标识", "invalid_cursor")
        limit = 20 if limit is None else limit
        if type(limit) is not int or not 1 <= limit <= 100:
            raise KnowledgeError("条数范围为 1 到 100")
        shown, affected, more = [], 0, False
        counts = dict(pending=0, approved=0, rejected=0, revoked=0)
        issues: dict[str, int] = {}
        unverified: dict[str, int] = {}

        def note(bucket, reason):
            bucket[reason] = bucket.get(reason, 0) + 1

        states = ("pending", "approved", "decisions")
        files: dict[str, list[str]] = {}
        if _check(self.root, directory=True):
            for state in states:
                folder = self.root / state
                if not _check(folder, directory=True):
                    continue
                if ident is not None:
                    files.setdefault(ident, []).append(state)
                    continue
                for path in folder.iterdir():
                    if not path.name.casefold().endswith(".json"):
                        continue
                    if not _ID.fullmatch(path.stem) or path.suffix != ".json":
                        note(unverified, state + ".invalid_name")
                        continue
                    files.setdefault(path.stem, []).append(state)

        for key in sorted(files) if show_ids else files:
            records = {}
            failed = False
            for state in files[key]:
                try:
                    entry = self._read(state, key)
                except KnowledgeError as exc:
                    note(unverified, state + "." + exc.code)
                    failed = True
                except OSError:
                    note(unverified, state + ".unreadable")
                    failed = True
                else:
                    if entry is not None:
                        records[state] = entry
            if failed or not records:
                continue
            projects = {row["project"] for row in records.values()}
            if len(projects) > 1:
                note(unverified, "project_mismatch")
                continue
            if project not in projects:
                continue
            marker = records.get("decisions")
            pending = records.get("pending")
            approved = records.get("approved")
            reasons = []
            if marker:
                counts[marker["state"]] += 1
                if approved:
                    same = marker["state"] == "revoked" and marker.get("target_digest") == approved["digest"]
                    reasons.append("finish_withdrawal" if same else "revision_conflict")
                if pending:
                    same = marker["state"] == "rejected" and marker.get("target_digest") == pending["digest"]
                    reasons.append("finish_rejection" if same else "preserved_pending")
            else:
                if approved:
                    counts["approved"] += 1
                if pending and approved and _proposal_digest(approved) == pending["digest"]:
                    reasons.append("finish_approval")
                elif pending:
                    counts["pending"] += 1
                    if approved:
                        reasons.append("revision_conflict")
            if reasons:
                affected += 1
                for reason in reasons:
                    note(issues, reason)
                if show_ids and (after is None or key > after):
                    if len(shown) < limit:
                        shown.append({"id": key, "issues": reasons})
                    else:
                        more = True

        result = {"project": project, "ok": not (issues or unverified), "network": False,
                  "counts": counts, "issues": issues, "unverified": unverified}
        if show_ids:
            result.update(affected_count=affected, entries=shown, next_after=shown[-1]["id"] if more else None)
        return result

    def review_page(self, project: str, state: str = "pending", *, ident: Optional[str] = None,
                    query: Optional[str] = None, limit: int = 20, after: Optional[str] = None) -> dict:
        """Count all matches. Continue by stable ID even if an earlier draft was processed."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise KnowledgeError("条数范围为 1 到 100")
        if after is not None and (not isinstance(after, str) or not _ID.fullmatch(after) or ident is not None):
            raise KnowledgeError("--after 仅用于列表翻页，请提供完整的上一页末条标识", "invalid_cursor")
        if query is not None and (not isinstance(query, str) or len(query) > 2048):
            raise KnowledgeError("查询词最多 2048 个字符")
        term = query.casefold() if query else ""
        shown, count, more = [], 0, False
        for record in self.iter_entries(project, state, ident=ident):
            if term and term not in record["title"].casefold() and term not in record["text"].casefold():
                continue
            count += 1
            if after is not None and record["id"] <= after:
                continue
            if len(shown) == limit:
                more = True
                continue
            shown.append(record if ident else {k: v for k, v in record.items() if k != "text"})
        return {"project": project, "state": state, "count": count,
                "entries": shown, "next_after": shown[-1]["id"] if more else None}

    def list(self, project: str, state: str = "pending", *, ident: Optional[str] = None) -> list:
        return list(self.iter_entries(project, state, ident=ident))

    def iter_entries(self, project: str, state: str = "pending", *,
                     ident: Optional[str] = None) -> Iterator[dict]:
        """Keep only one decoded body at a time for callers that need counts or digests."""
        validate_project(project)
        if state not in ("pending", "approved"):
            raise KnowledgeError("未知条目状态")
        scope = hashlib.sha256(project.encode("utf-8")).digest() if state == "approved" else None
        for key in self._visible_ids(state, ident):
            record = self._read(state, key, approved_scope=scope)
            if not record or record["project"] != project:
                continue
            if state == "pending":
                published = self._read("approved", key)
                if published and record["digest"] == _proposal_digest(published):
                    continue
            yield record

    def _visible_ids(self, state: str, ident: Optional[str] = None) -> Iterator[str]:
        if ident is not None:
            _validate_id(ident)
        folder = self.root / state
        if not _check(self.root, directory=True) or not _check(folder, directory=True):
            return
        ids = ([ident] if ident is not None else
               sorted(p.stem for p in folder.iterdir() if p.name.endswith(".json")))
        if ident is None and state == "approved" and len(self._approved_checks) >= _VERIFIED_LIMIT:
            # Another client may have withdrawn previously cached entries.
            for missing in self._approved_checks.keys() - ids:
                self._approved_checks.pop(missing, None)
        decisions = self.root / "decisions"
        for key in ids:
            _validate_id(key)
            # Recheck for every entry. A missing directory rules out a marker
            # without probing its children. A present marker still needs full validation.
            if (_check(decisions, directory=True)
                    and _check(decisions / (key + ".json"), directory=False)
                    and self._read("decisions", key)):
                continue
            yield key

    def was_revoked(self, project: str, ident: str, digest: str) -> bool:
        """Only a matching approval revision proves withdrawal on this machine."""
        validate_project(project)
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise KnowledgeError("条目版本摘要格式错误")
        marker = self._read("decisions", ident)
        return bool(marker and marker["project"] == project and marker["state"] == "revoked"
                    and marker.get("target_digest") == digest)

    def approved_manifest(self, project: str) -> dict[str, str]:
        """Current approved digests only. Recheck every file, including when the mtime is unchanged."""
        project_key = hashlib.sha256(validate_project(project).encode("utf-8")).digest()
        result = {}
        for ident in self._visible_ids("approved"):
            data = _record_bytes(self._path("approved", ident))
            if data is None:
                continue
            (_, scope, digest), _ = self._verified_revision(ident, data)
            if scope == project_key:
                result[ident] = digest
        return result

    def search(self, project: str, query: str, limit: int = 20) -> list:
        if not isinstance(query, str) or not query.strip() or type(limit) is not int or not 1 <= limit <= 100:
            raise KnowledgeError("搜索词不能为空，条数范围为 1 到 100")
        term = query.casefold()
        matches = (r for r in self.iter_entries(project, "approved")
                   if term in r["title"].casefold() or term in r["text"].casefold())
        return heapq.nsmallest(limit, matches, key=lambda r: (term not in r["title"].casefold(), r["id"]))
