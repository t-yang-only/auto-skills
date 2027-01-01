#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私有库入库范围。预览、建库、日常同步及回执使用相同的路径和内容检查。

只提交确定属于本次同步的工作树文件。用户已暂存的内容、已跟踪的排除项均留在原位。
推送前按实际目标检查每个未发布提交，预览只读本机跟踪引用。
"""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import hashlib
import importlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from typing import Dict, Optional, Tuple

# 足够容纳项目登记默认的 8 MiB 轮转文件，限制一次检查的内存上界。
MAX_BYTES = 32 * 1024 * 1024
GIT_TIMEOUT = 90
# 显式隔离的本机数据目录不得触发自动推送或默认私有库提醒。
ISOLATION_ENVS = (
    "AUTO_SKILLS_DB_ISOLATE", "AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_JOURNAL_DIR",
    "AUTO_SKILLS_REGISTRY_DIR", "AUTO_SKILLS_MEMORY_DIR", "AUTO_SKILLS_KNOWLEDGE_DIR",
    "KNOWLEDGE_BASE_REGISTRY", "KNOWLEDGE_BASE_BRIDGE_CFG",
)
TIMELINE_LOCAL_MARK = "<!-- private-sync: local-only -->"
MEMORY_EXCLUDE_MARK = "# auto-skills: memory/ 跨端同步关闭时的本机排除（由 sync_evolution.py 维护）"
# 旧版两行块继续识别。新版本仅在前一行原本没有换行时标记补入的分隔符，
# 这样移除块后可恢复该行的原字节。用户自写的单行 memory/ 永不移除。
_MEMORY_MARK = MEMORY_EXCLUDE_MARK.encode("utf-8")
_SEPARATOR_NOTE = b" [added-lf]"
_MEMORY_BLOCK = re.compile(
    rb"(?m)^" + re.escape(_MEMORY_MARK) + rb"(" + re.escape(_SEPARATOR_NOTE)
    + rb")?\r?\nmemory/(?:\r?\n|\Z)")
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
APPROVED = re.compile(r"knowledge/approved/([a-f0-9]{32})\.json")
_HOST = r"[a-zA-Z0-9_.-]+"
_JOURNAL = re.compile(r"journal/v1/ops-" + _HOST + r"\.jsonl")
_STATS = re.compile(r"stats/skill-usage-" + _HOST + r"\.jsonl")
_STREAM = r"(?:v2\+)?" + _HOST
_REGISTRY = re.compile(
    r"registry/(?:hosts/" + _HOST + r"\.json|index/(?:summary(?:-v2)?\.md|(?:aliases|projects)-"
    + _STREAM + r"\.jsonl)|projects/([a-f0-9]{2})/\1[a-f0-9]{8}/"
    r"(?:(?:project|portable)\.json|profile\.md|events-" + _STREAM + r"\.jsonl|history/" + _HOST +
    r"/events-[0-9]{6}(?:-[0-9]+)?\.jsonl))")
_ACTIVE_EVENT = re.compile(
    r"registry/projects/([a-f0-9]{2})/\1[a-f0-9]{8}/events-" + _STREAM + r"\.jsonl")
_RECEIPT = re.compile(r"chore: push receipts for [a-f0-9]{12}")
_MEMORY = re.compile(
    r"memory/(?:(?:USER|MEMORY)(?:-archive)?\.md|AGENTS\.md|TODOS-(?:life|work)\.md|"
    r"daily/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md|tombstones\.jsonl|projects/(?:"
    r"[\w.-]+/(?:MEMORY|KEY)(?:-archive)?\.md))")
_SKILL = re.compile(
    r"custom_skills/[\w.-]+/(?:SKILL\.md|README\.md|LICENSE|"
    r"references/(?:[^/]+/)*[^/]+\.md|scripts/(?:[^/]+/)*[^/]+\.(?:py|js|mjs|ts|sh|ps1))")
_HIDDEN = frozenset({"__pycache__", "node_modules", "tmp", "temp", "cache",
                     "attachments", "drafts", "logs", "raw", "backup", "backups"})
_CONFIG = frozenset({"config.yaml", "memory/config.yaml", "obsidian_sync/config.json",
                     "knowledge_bases.json"})
_DOCS = frozenset({".gitignore", "README.md", "PROJECT.md", "TIMELINE.md"})
_RAW_KEYS = frozenset({"prompt", "prompts", "userprompt", "rawprompt", "originalprompt",
                       "systemprompt", "prompttext", "query", "userquery", "rawrequest",
                       "rawinput", "messages", "conversation", "transcript"})
_RAW_TEXT = re.compile(
    r"(?im)^[ \t]*(?:(?:[-*>]|#{1,6})[ \t]*)?"
    r"(?:\[(?:id:[0-9a-f]{4,64}|[0-9]{4}-[0-9]{2}-[0-9]{2}|"
    r"[0-9]{2}:[0-9]{2}|git[ \t]+[^\]\r\n]{1,128})\][ \t]*){0,4}(?:\*\*)?"
    r"(?:(?:raw[_ -]?|user[_ -]?|system[_ -]?|original[_ -]?)?"
    r"(?:prompts?|user[_ -]?query|transcript)|原始提示词|用户原话|原始输入|原始对话|提示词原文|用户输入原文)"
    r"(?:\*\*)?[ \t]*(?:[:：=]|\r?$)")
_SPEAKER = re.compile(
    r"(?im)^[ \t]*(?:(?:[-*>]|#{1,6})[ \t]+)?"
    r"(?:\[(?:\d{4}-\d\d-\d\d(?:[ T])?)?(?:\d\d:\d\d(?::\d\d)?)?\][ \t]*){0,2}"
    r"(?:\*\*)?(user|assistant|用户|助手)(?:\*\*)?[ \t]*(?:[:：]|\r?$)")
_RAW_FIELD = re.compile(
    r"""(?im)(?:^|[{\[,])[ \t]*["'](?:raw[_ -]?(?:prompt|input)|user[_ -]?query|"""
    r"""system[_ -]?prompt|original[_ -]?prompt|原始提示词|原始输入|原始对话|用户原话|transcript)"""
    r"""["'][ \t]*:""")
_ROLE_TEXT = re.compile(
    r"""(?im)(?:^|[{\[,]|^-[ \t])[ \t]*["']?role["']?[ \t]*:[ \t]*["']?"""
    r"""(?:user|assistant|system|developer|tool|用户|助手)\b""")
_MESSAGE_TEXT = re.compile(r"""(?im)(?:^|[{\[,])[ \t]*["']?(?:content|parts|messages)["']?[ \t]*:""")
# 识别具体个人目录，不把常见示例、变量、URL 路径或系统程序目录当作个人定位。
# 个人记忆、登记与统计中会出现导出片段和机器定位。技术文档沿用通用检查。
_PERSONAL_PROMPT = re.compile(
    r"(?m)^[ \t]*(?:(?:[-*>]|#{1,6}|\d{1,4}[.)])[ \t]*){0,3}"
    r"(?:\*\*)?提示词(?:\*\*)?[ \t]*(?:[:：=]|\r?$)")
_RECORD_PROMPT = re.compile(
    r"""(?im)(?:^|[{\[,])[ \t]*["'](?:prompts?|user[_ -]?prompt)["'][ \t]*:[ \t]*["'\[]""")
_RECORD_ACTOR = re.compile(
    r"""(?im)(?:^|[{\[,\-])[ \t]*["']?(?:role|speaker|from)["']?[ \t]*:[ \t]*["']?"""
    r"""(?:user|assistant|system|tool|developer|human|gpt|用户|助手)\b""")
_RECORD_BODY = re.compile(r"""(?im)(?:^|[{\[,])[ \t]*["']?(?:content|parts|messages|text|value)["']?[ \t]*:""")
_RECORD_FIELDS = frozenset(("content", "parts", "messages", "text", "value"))
_RECORD_ROLES = frozenset(("user", "assistant", "system", "tool", "developer", "human", "gpt", "用户", "助手"))
_RECORD_TAG = re.compile(r"(?is)<(user|assistant|用户|助手)>[^<]+</\1>")
_RECORD_SPEAKER = re.compile(
    r"(?im)^[ \t]*(?:(?:[-*>]|#{1,6}|\d{1,4}[.)])[ \t]*){0,3}"
    r"(?:\|[ \t]*\d{4}-\d\d-\d\d[ \t]*\|[ \t]*)?"
    r"(?:\[(?:id:[0-9a-f]{4,64}|git[ \t]+[^\]\r\n]{1,128}|"
    r"(?:\d{4}-\d\d-\d\d[ T]?)?(?:\d\d:\d\d(?::\d\d(?:\.\d{1,9})?)?(?:Z|[+-]\d\d:?\d\d)?)?)\][ \t]*){0,4}"
    r"(?:\*\*)?(user|assistant|human|gpt|用户|助手)(?:\*\*)?[ \t]*(?:[:：]|\r?$)")
_RECORD_REPLY = re.compile(
    r"(?i)[ \t](?:\*\*)?(user|assistant|human|gpt|用户|助手)(?:\*\*)?[ \t]*[:：]")
_HOME_ALIAS = re.compile(
    r"(?i)(?<![a-z0-9_./-])(?:~|\$(?:HOME|\{HOME\}|env:(?:USERPROFILE|APPDATA|LOCALAPPDATA))"
    r"|%(?:USERPROFILE|APPDATA|LOCALAPPDATA)%)[\\/]")
_CONTACT = re.compile(r"(?ai)(?<=[\w.+-])@(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}(?![a-z0-9_-])")

_HOME_PATH = re.compile(
    r"""(?<![\w./-])(?:file://(?:localhost)?/?)?(?:[a-zA-Z]:[\\/]+(?i:users|documents and settings)[\\/]+"""
    r"""|/(?:home|Users)/)([\w.@+-]+(?: [\w.@+-]+){0,4})(?=[\\/]|$|[\s"'#;,)\]])""")
_HOME_EXAMPLES = frozenset({"user", "username", "yourname", "your-name", "your_user", "your_username",
                            "example", "sample", "demo", "test", "public", "default", "用户名", "你的用户名"})
_LOCATION_FIELD = (r"(?:workspace|(?:workspace|vault|project|repo|checkout|local|home|registry|working|data)"
                   r"[ _-]?(?:path|root|dir|directory|folder))")
_LOCATION_KEY = re.compile(_LOCATION_FIELD, re.IGNORECASE)
_LOCAL_LABEL = re.compile(
    r"""(?im)(?<![\w./-])(?:["']?\$?""" + _LOCATION_FIELD +
    r"""["']?[ \t]*[:：=][ \t]*|(?:本机|本地)(?:工作区|项目|仓库|资料库)?(?:根目录|目录|路径|位置)?"""
    r"""(?:[ \t]*[:：=][ \t]*|[ \t]+|位于|在|是))"""
    r"""(?:[rR]?["']|\x60)?((?:file://|[a-z]:[\\/]|/(?!/)|\\\\|\.\.[\\/])[^\r\n\t "'\x60]+)""")
_FILE_URI = re.compile(r"""(?i)(?<![\w/])file://[^\r\n\t "'\x60]+""")
# PureWindowsPath.as_posix() 保留共享目录的双斜杠。区分单段主机共享与公开网址。
_SHARED_FOLDER = re.compile(r"""(?<![a-zA-Z0-9_./:\\-])//[\w-]+/[^/\s"'\x60]+/[^\s/"'\x60]""")
_BARE_LOCATION = re.compile(
    r"""(?<![a-zA-Z0-9_./\\-])(?:[a-zA-Z]:[\\/]|\\\\[^\\/\s]+[\\/]|\.\.[\\/]"""
    r"""|/(?:Users|home|root|mnt|media|data|srv|Volumes|workspaces?|work|tmp|private|var/folders)/)"""
    r"""[^\r\n\t "'\x60)]+""")
_PLACEHOLDER_PATH = re.compile(
    r"(?i)^(?:file://)?(?:(?:[a-z]:)?[\\/]+path[\\/]to|/tmp/(?:demo|example|sample|repro))(?:[\\/]|$)")
_HOME_PLACEHOLDER = re.compile(
    r"^(?:[a-z]:[\\/](?:Users|Documents and Settings)[\\/]|/(?:Users|home)/)<(?:user|username|用户名)>(?:[\\/]|$)",
    re.IGNORECASE)
_ABSOLUTE = re.compile(r"^(?:[a-zA-Z]:[\\/]|/[^/]|\\\\[^\\]|file://)")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f]")


class PolicyError(Exception):
    """只携带可对用户公开的错误类别，不带 Git 输出、配置或文件名。"""


@dataclass(frozen=True)
class Scope:
    memory: bool = False
    auto_push: bool = True
    sync_registry: bool = True
    sync_stats: bool = True
    sync_journal: bool = True
    sync_approved: bool = False
    sync_handoffs: bool = False


def _module(name: str):
    return importlib.import_module("." + name, __package__) if __package__ else importlib.import_module(name)


def _link(st) -> bool:
    return _module("runtime_io").is_link_stat(st)


def _root_link(path: Path) -> bool:
    return _module("runtime_io").is_link_path(path)


def validate_evolution_root(path: Path) -> Path:
    """沿用私有同步错误契约，根目录判定与统计、配置和知识层共享。"""
    runtime = _module("runtime_io")
    try:
        return runtime.validate_evolution_root(path)
    except runtime.EvolutionRootError as exc:
        raise PolicyError(str(exc)) from None


def deployment_scope() -> tuple[bool, Optional[str]]:
    """返回仅本地标记和部署问题。任何无法确认的来源均不发起外部操作。"""
    try:
        config = _module("config_manager")
        with config.read_only_config(quiet=True):
            local, issue = config.deployment_write_scope()
    except (Exception, SystemExit):
        return True, "deployment-unavailable"
    if type(local) is not bool or issue is not None:
        return True, "deployment-unverified"
    return local, None


def outbound_issue() -> str:
    local, issue = deployment_scope()
    return issue or ("local-copy" if local else "")


def require_outbound() -> None:
    issue = outbound_issue()
    if issue:
        raise PolicyError(issue)


def yaml_mapping(text: str) -> dict:
    """安全读取映射，拒绝同一层显式重复的键，保留 YAML 锚点与正常的继承覆盖。"""
    import yaml

    try:
        data = _module("runtime_io").strict_yaml_load(text, yaml)
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ValueError("expected a mapping")
        return data
    except (yaml.YAMLError, TypeError, RecursionError) as exc:
        raise ValueError("invalid mapping") from exc


def load_scope(root: Path, memory: bool = False) -> Scope:
    """只从本机覆盖层取同步选项，配置不明确时停止，不修改配置。"""
    validate_evolution_root(root)
    p = root / "config.yaml"
    try:
        st = p.lstat()
    except FileNotFoundError:
        return Scope(memory=memory)
    except OSError:
        raise PolicyError("config-unreadable") from None
    if _link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
        raise PolicyError("config-link")
    try:
        cfg = yaml_mapping(p.read_text(encoding="utf-8-sig"))
        private = cfg.get("private_sync", {})
        knowledge = cfg.get("knowledge", {})
        flags = {key: private.get(key, True) for key in
                 ("auto_push", "sync_registry", "sync_stats", "sync_journal")}
        flags["sync_approved"] = knowledge.get("sync_approved", False)
        flags["sync_handoffs"] = private.get("sync_handoffs", False)
        if not all(type(v) is bool for v in flags.values()):
            raise ValueError
    except ImportError:
        raise PolicyError("config-dependency") from None
    except Exception:
        raise PolicyError("config-invalid") from None
    return Scope(memory=memory, **flags)


def _prompt_in_identifier(rel: str, parts: list[str]) -> bool:
    """prompt-lab 可为项目、技能或主机名。只放行固定结构中的标识位。"""
    hits = [i for i, part in enumerate(parts) if "prompt" in part]
    if len(hits) != 1:
        return False
    index = hits[0]
    ident = parts[index]
    if _REGISTRY.fullmatch(rel) or _JOURNAL.fullmatch(rel) or _STATS.fullmatch(rel):
        if index == len(parts) - 1:
            ident = re.sub(r"\.jsonl?$", "", ident)
            ident = re.sub(r"^(?:ops|skill-usage|projects|aliases|events)-(?:v2\+)?", "", ident)
    elif index == 2 and parts[:2] == ["memory", "projects"] and _MEMORY.fullmatch(rel):
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}", rel.split("/")[2]):
            return False
    elif index == 1 and _SKILL.fullmatch(rel):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", rel.split("/")[1]):
            return False
    else:
        return False
    label = re.sub("[._-]", "", ident)
    return ("prompts" not in ident and "rawprompt" not in label
            and label not in _RAW_KEYS and ident.split(".", 1)[0] != "prompt")


def path_reason(rel: str, scope: Scope) -> Optional[str]:
    """允许返回 None，拒绝只返回原因。按 Git 路径的大小写和完整文件名匹配。"""
    if rel in _DOCS:
        return None
    if not rel or "\\" in rel or ":" in rel or _CONTROLS.search(rel) or "\n" in rel or "\r" in rel:
        return "invalid-path"
    folded = rel.casefold()
    parts = folded.split("/")
    if folded in _CONFIG:
        return "local-config"
    if parts[:2] == ["registry", ".local"]:
        return "local-registry"
    if parts == ["memory", "projects", "index.json"]:
        return "local-memory-index"
    if any(p in {"secrets", "credentials", ".env", "keys", "tokens"} for p in parts):
        return "local-private"
    if (any("transcript" in p or "原始提示词" in p for p in parts)
            or ("prompt" in folded and not _prompt_in_identifier(rel, parts))):
        return "raw-prompt"
    if (any(not p or p.startswith(".") or p in _HIDDEN or p.endswith((".", " ")) for p in parts)
            or re.search(r"\.(?:tmp|bak)-[^/]+$", parts[-1])
            or parts[-1].endswith((".log", ".tmp", ".lock", ".db", ".bak", ".pyc",
                                   ".orig", ".rej", ".autoskills.guard"))):
        return "runtime"
    if rel.startswith("memory/"):
        if not scope.memory:
            return "memory-off"
        return None if _MEMORY.fullmatch(rel) else "not-allowed"
    if rel.startswith("knowledge/"):
        if not APPROVED.fullmatch(rel):
            return "local-knowledge"
        return None if scope.sync_approved else "knowledge-off"
    if rel == "profile/persona_girlfriend.json":
        return "derived-cache"
    if rel == "custom_skills/registry.json":
        return "generated-index"
    if re.fullmatch(r"handoffs/[^/]+\.md", rel):
        return None if scope.sync_handoffs else "handoffs-off"
    if rel.startswith("handoffs/"):
        return "handoff-artifact"
    if rel == "profile/user_habits.yaml" or _SKILL.fullmatch(rel):
        return None
    if _REGISTRY.fullmatch(rel):
        return None if scope.sync_registry else "registry-off"
    if _JOURNAL.fullmatch(rel):
        return None if scope.sync_journal else "journal-off"
    if re.fullmatch(r"journal/ops-" + _HOST + r"\.jsonl", rel):
        return "legacy-journal"
    if rel.startswith("journal/local/"):
        return "local-journal"
    if _STATS.fullmatch(rel):
        return None if scope.sync_stats else "stats-off"
    return "not-allowed"


def _local_setting(value):
    text = value.strip()
    if not (_ABSOLUTE.match(text) or text.startswith(("../", "..\\"))):
        return False
    if _PLACEHOLDER_PATH.match(text):
        return False
    root = _HOME_PATH.match(text)
    return not (root and root[1].casefold() in _HOME_EXAMPLES)


def has_local_locator(text: str, *, technical_examples: bool = False) -> bool:
    """识别本机路径。通用技术文档可保留未指定个人位置的命令和相对链接。"""
    if not text or ("/" not in text and "\\" not in text):
        return False
    if not technical_examples and _SHARED_FOLDER.search(text):
        return True
    if any(match[1].casefold() not in _HOME_EXAMPLES for match in _HOME_PATH.finditer(text)):
        return True
    if any(_local_setting(match[1]) for match in _LOCAL_LABEL.finditer(text)):
        return True
    if any(_local_setting(match[0]) for match in _FILE_URI.finditer(text)):
        return True
    return not technical_examples and any(_local_setting(m[0]) for m in _BARE_LOCATION.finditer(text))


def _personal_reason(text: str) -> Optional[str]:
    if "@" in text:
        for match in _CONTACT.finditer(text):
            # 公开的 Git SCP 地址有固定 git 用户和后续仓库路径。
            prefix = text[max(0, match.start() - 4):match.start()]
            suffix = text[match.end():match.end() + 256]
            if (re.fullmatch(r"(?:[^a-zA-Z0-9_.+-])?git", prefix)
                    and re.match(r":[\w.-]+/", suffix)):
                continue
            if (text[max(0, match.start() - 9):match.start()] == "ssh://git"
                    and re.match(r"(?::\d+)?/[\w.-]+/", suffix)):
                continue
            return "personal-contact"
    if "/" in text or "\\" in text:
        if _HOME_ALIAS.search(text) or _SHARED_FOLDER.search(text):
            return "local-path"
        for match in _BARE_LOCATION.finditer(text):
            value = match[0]
            if value.startswith(("../", "..\\")) or _HOME_PLACEHOLDER.match(value):
                continue
            if _local_setting(value):
                return "local-path"
    return None


def contains_session_export(text: str, *, personal: bool = True, query: bool = False) -> bool:
    """记忆、知识、查询和 Git 准入共用检查。单个搜索词不带正文，允许查找 prompt。"""
    if not query or any(ch in text for ch in "\n:：="):
        if _RAW_TEXT.search(text) or _RAW_FIELD.search(text) or (personal and _PERSONAL_PROMPT.search(text)):
            return True
    if not personal and _ROLE_TEXT.search(text) and _MESSAGE_TEXT.search(text):
        return True
    if personal and ((":" in text and (_RECORD_PROMPT.search(text)
                                       or (_RECORD_ACTOR.search(text) and _RECORD_BODY.search(text))))
                     or ("<" in text and _RECORD_TAG.search(text))):
        return True
    if "\n" not in text and (not personal or (":" not in text and "：" not in text)):
        return False
    # 一个 User: 参数名或角色标题很常见。只有两方对话都出现才按会话处理。
    first = None
    for match in (_RECORD_SPEAKER if personal else _SPEAKER).finditer(text):
        if personal and text.startswith("# TIMELINE · "):
            return True
        user = match.group(1).lower() in ("user", "human", "用户")
        if personal:
            # append_daily 会把同次输入里的换行折成空格，仍需识别一行内的双方发言。
            end = text.find("\n", match.end())
            for reply in _RECORD_REPLY.finditer(text, match.end(), end if end >= 0 else len(text)):
                if user != (reply.group(1).lower() in ("user", "human", "用户")):
                    return True
        if first is not None and user != first:
            return True
        first = user
    return False


def _diagnostic(obj, *, technical_examples=True, personal=False) -> Optional[str]:
    """原始输入与错误日志只留本机。query_len 等数字统计正常保留。"""
    if isinstance(obj, dict):
        if (personal and not _RECORD_FIELDS.isdisjoint(obj)
                and any(str(obj.get(k)).casefold() in _RECORD_ROLES for k in ("role", "speaker", "from"))):
            return "raw-prompt"
        if {"content", "messages", "parts"}.intersection(obj) and str(obj.get("role")).casefold() in {
                "user", "assistant", "system", "developer", "tool", "用户", "助手"}:
            return "raw-prompt"
        for k, v in obj.items():
            # 统计维度和登记扩展可能用动态字符串作键，键和值接受相同的个人信息检查。
            if personal and isinstance(k, str):
                reason = _diagnostic(k, technical_examples=technical_examples, personal=True)
                if reason:
                    return reason
            key = re.sub("[^a-zA-Z0-9]", "", str(k)).lower()
            if isinstance(v, str) and _LOCATION_KEY.fullmatch(key) and _local_setting(v):
                return "local-path"
            if key in _RAW_KEYS:
                return "raw-prompt"
            if key in {"error", "errors", "stderr", "traceback", "exception"} and v:
                return "diagnostic"
            reason = _diagnostic(v, technical_examples=technical_examples, personal=personal)
            if reason:
                return reason
    elif isinstance(obj, list):
        for v in obj:
            reason = _diagnostic(v, technical_examples=technical_examples, personal=personal)
            if reason:
                return reason
    elif isinstance(obj, str):
        if contains_session_export(obj, personal=personal):
            return "raw-prompt"
        if has_local_locator(obj, technical_examples=technical_examples):
            return "local-path"
        if personal:
            return _personal_reason(obj)
    return None


def _parse_row(text: str | bytes):
    # Git 数据限定 UTF-8。不能让 json.loads 根据开头字节猜测 UTF-16/32。
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    return _module("runtime_io").strict_json_load(text)


def _record_rows(text: str):
    """逐行校验，不为大文件的全部行额外建列表。JSON 字符串内的 U+2028 不是行界。"""
    decode = _module("runtime_io").StrictJSONDecoder().decode
    for match in re.finditer(r"[^\n]+", text):
        line = match.group()
        if line.strip():
            yield decode(line)


def local_locator(value):
    """旧登记的目录、文件远端与相对路径均不可作为跨设备身份文本。"""
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(_ABSOLUTE.match(text) or text.startswith(("./", "../", ".\\", "..\\", "~/", "~\\", "//"))
                or _HOME_ALIAS.match(text) or text.lower().startswith("file:"))


def legacy_registry_record(row: dict) -> bool:
    """只检查旧版登记的已知定位字段，项目 PID 和普通仓库名继续使用。"""
    if any(row.get(key) for key in ("path", "paths", "top", "tops", "registry_root", "ip", "user")):
        return True
    if any(local_locator(row.get(k)) for k in ("alias", "alias_norm", "name")):
        return True
    for k in ("aliases", "names"):
        if isinstance(row.get(k), list) and any(local_locator(v) for v in row[k]):
            return True
    ident = str(row.get("identity") or "")
    if ident.startswith("path:") or (ident.startswith("git:") and local_locator(ident[4:])):
        return True
    machine = row.get("machine")
    if isinstance(machine, dict) and (machine.get("ip") or machine.get("user")):
        return True
    for group in ("repo", "pushed", "last_push"):
        data = row.get(group)
        if isinstance(data, dict) and any(local_locator(data.get(k)) for k in ("remote", "normalized", "repo")):
            return True
    return False


def legacy_registry_markdown(text: str) -> bool:
    return ("| 项目目录 | " in text or "| 其他路径 | " in text or "| 身份键 | \x60path:" in text
            or "| 项目 | 目录 | 作用 |" in text)


def valid_portable_record(row, pid):
    """迁移摘要的固定形状，禁止携带原事件、路径、未知附加字段或其他项目身份。"""
    if (not isinstance(row, dict)
            or set(row) != {"v", "pid", "identity", "slug", "names", "aliases"}
            or type(row["v"]) is not int or row["v"] != 1
            or not re.fullmatch(r"[a-f0-9]{10}", pid) or row["pid"] != pid
            or row["identity"] != "project:" + pid or not isinstance(row["slug"], str)
            or not re.fullmatch(r"[\w.-]{1,40}", row["slug"]) or not row["names"]):
        return False
    for key in ("names", "aliases"):
        labels = row[key]
        if (not isinstance(labels, list) or len(labels) > 64
                or any(not isinstance(item, str) or not item.strip() or len(item) > 120
                       or local_locator(item) or "\n" in item or "\r" in item for item in labels)):
            return False
    return True


def payload_reason(rel: str, data: bytes, scope: Optional[Scope] = None) -> Optional[str]:
    """文本内容检查。不可解析的文件保留在本地，绝不改写或截断原件。"""
    if len(data) > MAX_BYTES:
        return "oversize"
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        return "binary"
    if _CONTROLS.search(text):
        return "binary"
    if rel.startswith("registry/") and rel.endswith(".md") and legacy_registry_markdown(text):
        return "legacy-registry-path"
    if rel == "TIMELINE.md" and TIMELINE_LOCAL_MARK in text:
        return "timeline-local"
    if rel == "TIMELINE.md" and scope and text.startswith("# TIMELINE · "):
        # 含日记正文的旧时间线在关闭记忆同步后也须排除。
        for enabled, source in ((scope.memory, "daily"), (scope.sync_stats, "stats"),
                                (scope.sync_journal, "journal")):
            if not enabled and ("<!-- private-sync: omit-" + source + " -->") not in text:
                return "timeline-local"
    match = APPROVED.fullmatch(rel)
    if match:
        try:
            validate = _module("knowledge_entries").is_approved_payload
        except (ImportError, AttributeError):
            return "validator-missing"
        except Exception:
            return "validator-error"
        try:
            if validate(data, match.group(1)) is not True:
                return "not-approved"
        except Exception:
            return "validator-error"
    try:
        registry = _module("project_registry")
        personal = (rel.startswith(("memory/", "registry/", "stats/", "handoffs/"))
                    or rel in ("TIMELINE.md", "COMMIT_MESSAGE"))
        if rel.endswith((".jsonl", ".json", ".yaml")):
            if rel.endswith(".yaml"):
                rows = (yaml_mapping(text),)
            elif rel.endswith(".json"):
                rows = (_parse_row(text),)
            else:
                rows = _record_rows(text)
            summary = _module("op_journal").is_summary_record if _JOURNAL.fullmatch(rel) else None
            seen = set()
            for row in rows:
                if not isinstance(row, dict):
                    return "invalid-record"
                if rel.startswith("registry/") and legacy_registry_record(row):
                    return "legacy-registry-path"
                if (rel.startswith("registry/projects/") and rel.endswith("/portable.json")
                        and not valid_portable_record(row, rel.split("/")[-2])):
                    return "invalid-portable"
                if summary is not None and summary(row):
                    # 固定事件只有时间、枚举、计数和提交 ID，不含可选正文。
                    continue
                # The validated project slug is a single identifier, never a
                # transcript heading. Keep every field in the redaction check.
                content = {k: v for k, v in row.items() if k != "project"} if match else row
                reason = _diagnostic(content, technical_examples=not match, personal=personal)
                if reason:
                    return reason
                if summary is not None:
                    return "journal-format"
                # 清洗会改变的内容只在本机保留，避免本地与远端出现被静默改写的两个版本。
                if registry._redact_tree(row, _seen=seen) != row:
                    return "sensitive"
            if rel.endswith(".yaml"):
                # 保留注释的配置文件还需检查原文。
                return _text_reason(text, registry, personal=personal)
            return None
        return _text_reason(text, registry, personal=personal)
    except (ValueError, RecursionError, UnicodeError):
        return "invalid-record"
    except ImportError:
        return "validator-missing"
    except Exception:
        return "validation-error"


def _text_reason(text, registry, *, personal=False):
    if contains_session_export(text, personal=personal):
        return "raw-prompt"
    if has_local_locator(text, technical_examples=True):
        return "local-path"
    if personal:
        reason = _personal_reason(text)
        if reason:
            return reason
    # 每一段保留相邻上下文，避免分块边缘截断结构。过长的单行不做近似判断。
    limit = registry._REDACT_MAX_CHARS
    block = ""
    for ln in text.splitlines(keepends=True):
        if len(ln) > limit:
            return "oversize-record"
        if len(block) + len(ln) > limit:
            if registry._redact(block) != block:
                return "sensitive"
            block = block[-min(1024, limit - len(ln)):] if len(ln) < limit else ""
        block += ln
    return "sensitive" if registry._redact(block) != block else None


def git_environment(index=None) -> dict:
    """不继承调用方仓库或钩子的工作树、索引和路径匹配范围。"""
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX",
                "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):
        env.pop(key, None)
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_NO_LAZY_FETCH="1",
               GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_LITERAL_PATHSPECS="1")
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    return env


def _git(root: Path, *args, data=None, allow=(0,), index=None) -> Tuple[int, bytes]:
    """Git 输出按字节处理，文件列表使用 NUL 分割，不依赖外部仓库上下文。"""
    if args and args[0] in ("fetch", "ls-remote", "push"):
        require_outbound()
    env = git_environment(index)
    try:
        p = subprocess.run(["git", "--no-pager", "-c", "color.ui=false", "-c", "gc.auto=0",
                            "-c", "maintenance.auto=false", *args],
                           input=data, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=GIT_TIMEOUT, env=env, creationflags=0x08000000 if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError):
        raise PolicyError("git-unavailable") from None
    if p.returncode not in allow:
        raise PolicyError("git-" + args[0].lstrip("-") + "-failed")
    return p.returncode, p.stdout


def _records(raw):
    if raw and not raw.endswith(b"\0"):
        raise PolicyError("incomplete-git-output")
    try:
        return [r.decode("utf-8") for r in raw.split(b"\0")[:-1]]
    except UnicodeError:
        raise PolicyError("invalid-git-path") from None


def _reference(root, ref):
    rc, raw = _git(root, "rev-parse", "--verify", "-q", ref, allow=(0, 1))
    if rc:
        return ""
    oid = raw.strip().decode("ascii", "replace")
    if not OID.fullmatch(oid):
        raise PolicyError("invalid-reference")
    return oid


def repository_lock(root: Path, timeout: float = GIT_TIMEOUT):
    """同步、显式拉取、初始化与换绑远端使用同一把本机锁。"""
    validate_evolution_root(root)
    guard = root / ".private-sync.autoskills.guard"
    if os.path.lexists(guard):
        st = guard.lstat()
        if _link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise PolicyError("unsafe-lock")
    return _module("runtime_io").file_lock(root / "private-sync", timeout=timeout)


def _check_root(root):
    validate_evolution_root(root)
    try:
        git_data = (root / ".git").lstat()
    except FileNotFoundError:
        return False
    except OSError:
        raise PolicyError("repository-unreadable") from None
    try:
        if _link(git_data):
            raise PolicyError("git-link")
        top = _git(root, "rev-parse", "--show-toplevel")[1].decode("utf-8").rstrip("\n")
        if Path(top).resolve(strict=True) != root.resolve(strict=True):
            raise PolicyError("wrong-repository")
    except (OSError, ValueError, RuntimeError):
        raise PolicyError("wrong-repository") from None
    return True


def _exclude_state(root: Path):
    """只处理仓库内的普通 Git 目录，独立 worktree 的共用规则保持原样。"""
    path = root / ".git/info/exclude"
    for folder in (path.parent.parent, path.parent):
        try:
            st = folder.lstat()
        except FileNotFoundError:
            if folder == path.parent:
                break
            return None
        if _link(st):
            raise PolicyError("memory-filter-link")
        if not stat.S_ISDIR(st.st_mode):
            if folder == path.parent.parent and stat.S_ISREG(st.st_mode):
                return None
            raise PolicyError("memory-filter-location")
    try:
        st = path.lstat()
    except FileNotFoundError:
        return path, b"", None
    if _link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise PolicyError("memory-filter-link")
    if st.st_size > MAX_BYTES:
        raise PolicyError("memory-filter-unavailable")
    with path.open("rb") as stream:
        if not os.path.samestat(st, os.fstat(stream.fileno())):
            raise PolicyError("memory-filter-changed")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) != st.st_size:
        raise PolicyError("memory-filter-changed")
    return path, raw, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_mode)


def _memory_filter_issue(root: Path):
    try:
        state = _exclude_state(root)
        if state and _MEMORY_BLOCK.search(state[1]):
            return "memory-filter-pending"
    except (OSError, PolicyError):
        return "memory-filter-unavailable"
    return ""


def _update_memory_block(raw: bytes, enabled: bool) -> bytes:
    if enabled:
        updated = []
        start = 0
        for match in _MEMORY_BLOCK.finditer(raw):
            prefix = raw[start:match.start()]
            if match[1] and match.end() == len(raw) and prefix.endswith(b"\n"):
                prefix = prefix[:-1]
            updated.append(prefix)
            start = match.end()
        return b"".join(updated) + raw[start:]
    if _MEMORY_BLOCK.search(raw):
        return raw
    if raw and not raw.endswith(b"\n"):
        return raw + b"\n" + _MEMORY_MARK + _SEPARATOR_NOTE + b"\nmemory/\n"
    newline = b"\r\n" if raw.endswith(b"\r\n") else b"\n"
    return raw + _MEMORY_MARK + newline + b"memory/" + newline


def refresh_memory_exclude(root: Path, enabled: bool) -> None:
    """调用方已锁定并确认私有库。原样保留用户规则，遇并行编辑不替换。"""
    root = validate_evolution_root(root)
    state = _exclude_state(root)
    if state is None:
        return
    path, raw, signature = state
    updated = _update_memory_block(raw, enabled)
    if updated == raw:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".exclude-",
                                         suffix=".tmp", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(updated)
        if signature is not None:
            os.chmod(temp, signature[-1] & 0o777)
        if _exclude_state(root) != state:
            raise PolicyError("memory-filter-changed")
        if signature is None:
            # 不存在时用独占安装，避免覆盖并行首建的用户规则。
            _module("runtime_io").publish_new_file(temp, path)
        else:
            os.replace(temp, path)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _source_file(root, rel):
    """逐层 lstat，只有普通文件才可进入正文检查。"""
    p = root
    try:
        for part in rel.split("/"):
            p /= part
            st = p.lstat()
            if _link(st):
                return "link", None, None
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return "link", None, None
        if st.st_size > MAX_BYTES:
            return "oversize", None, None
        return None, p, st
    except FileNotFoundError:
        return "missing", None, None
    except OSError:
        return "unreadable", None, None


def _disk_bytes(root, rel):
    """工作区的链接、目录联接和硬链接不能作为同步来源。"""
    reason, p, st = _source_file(root, rel)
    if reason:
        return reason, None
    try:
        with p.open("rb") as f:
            if not os.path.samestat(st, os.fstat(f.fileno())):
                return "file-changed", None
            raw = f.read(MAX_BYTES + 1)
        return None, raw
    except OSError:
        return "unreadable", None


def _category(rel):
    # Only call after path_reason has accepted the name. Never expose unknown
    # directories (which can themselves contain personal information).
    return rel.split("/", 1)[0] if "/" in rel else "docs"


@dataclass
class Plan:
    scope: Scope
    repository: bool = False
    branch: str = ""
    head: str = ""
    selected: Dict[str, Optional[str]] = field(default_factory=dict)
    excluded: Counter = field(default_factory=Counter)
    tracked_excluded: Counter = field(default_factory=Counter)
    tracked_categories: Counter = field(default_factory=Counter)
    protected: set = field(default_factory=set, repr=False)
    prestaged: int = 0
    conflicts: int = 0

    def report(self):
        return {"repository": self.repository, "branch_main": self.branch == "main",
                "selected": len(self.selected),
                "categories": dict(Counter(map(_category, self.selected))),
                "tracked_in_scope": sum(self.tracked_categories.values()),
                "tracked_categories": dict(self.tracked_categories),
                "deletions": sum(v is None for v in self.selected.values()),
                "excluded": sum(self.excluded.values()), "reasons": dict(self.excluded),
                "tracked_excluded": sum(self.tracked_excluded.values()),
                "tracked_reasons": dict(self.tracked_excluded),
                "prestaged": self.prestaged, "conflicts": self.conflicts,
                "memory": self.scope.memory, "sync_approved": self.scope.sync_approved,
                "auto_push": self.scope.auto_push,
                "sync_stats": self.scope.sync_stats,
                "sync_registry": self.scope.sync_registry,
                "sync_journal": self.scope.sync_journal,
                "sync_handoffs": self.scope.sync_handoffs}


def _status_paths(root: Path, plan: Plan, *paths: str) -> dict:
    """读取完整 git 状态，路径参数限定范围，同名的暂存记录优先。"""
    _, raw = _git(root, "status", "--porcelain=v2", "--branch", "-z",
                  "--no-renames", "--untracked-files=all", "--ignore-submodules=all", "--", *paths)
    pending = {}
    for row in _records(raw):
        if row.startswith("# branch.oid "):
            plan.head = row[13:] if row[13:] != "(initial)" else ""
        elif row.startswith("# branch.head "):
            plan.branch = row[14:]
        elif row.startswith("# "):
            continue
        elif row.startswith("u "):
            plan.conflicts += 1
        else:
            if row.startswith("? "):
                # 暂存删除后重新放回的同名文件会再出现一条未跟踪记录；优先保留用户的暂存决定。
                pending.setdefault(row[2:], ("??", ""))
            elif row.startswith("1 "):
                fields = row.split(" ", 8)
                if len(fields) != 9 or len(fields[1]) != 2:
                    raise PolicyError("invalid-git-status")
                pending[fields[8]] = (fields[1], fields[3])
            else:
                raise PolicyError("unexpected-git-status")
    if not plan.branch or (plan.head and not OID.fullmatch(plan.head)):
        raise PolicyError("missing-branch-state")
    return pending


def dirty_paths(root: Path, *paths: str, scope: Optional[Scope] = None) -> set:
    """写入快照或回执前保护本地编辑，包含暂存删除与 --intent-to-add。"""
    status = Plan(scope or Scope())
    pending = _status_paths(root, status, *paths)
    if status.conflicts or status.branch != "main":
        raise PolicyError("working-copy-changed")
    return {rel for rel in pending if scope is None or path_reason(rel, scope) is None}


def _staged(flags):
    # --intent-to-add 在 v2 输出中为 .A，普通未跟踪文件为 ??。
    return flags[0] not in (".", "?") or flags == ".A"


def _selection(root, scope, rel, flags, old_mode):
    """全库计划与单项解释共用审核。返回排除原因、入选指纹及是否检查过正文。"""
    reason = path_reason(rel, scope)
    if reason or _staged(flags):
        return reason or "user-staged", None, False
    if old_mode not in ("", "000000", "100644", "100755"):
        return "link", None, False
    if flags == ".D":
        return None, None, False
    reason = _decision_reason(root, rel)
    if reason:
        return reason, None, False
    reason, data = _disk_bytes(root, rel)
    if reason:
        return reason, None, False
    reason = payload_reason(rel, data, scope)
    return reason, None if reason else _fingerprint(data), True


def _tracked_paths(root, pending):
    """Yield one mode per tracked path, with conflicts counted separately by status."""
    for rel, (flags, old_mode) in pending.items():
        if flags[0] == "D":
            # The index no longer lists a staged deletion. Include its original
            # path and mode from HEAD even when a new file has the same name.
            yield rel, old_mode
    for record in _records(_git(root, "ls-files", "--stage", "-z")[1]):
        info, _, rel = record.partition("\t")
        if info.endswith(" 0"):
            yield rel, info.partition(" ")[0]


def inspect(root: Path, scope: Scope, *, tracked=True) -> Plan:
    """只读计划。保留预暂存项，区分已跟踪排除项与本轮实际排除项。"""
    plan = Plan(scope, repository=_check_root(root))
    if not plan.repository:
        return plan
    pending = _status_paths(root, plan)
    for rel, (flags, old_mode) in pending.items():
        reason, fingerprint, _ = _selection(root, scope, rel, flags, old_mode)
        if _staged(flags):
            plan.prestaged += 1
        if not reason:
            plan.selected[rel] = fingerprint
            continue
        plan.excluded[reason] += 1
        plan.protected.add(rel)
    if tracked:
        decisions = None
        for rel, mode in _tracked_paths(root, pending):
            reason = path_reason(rel, scope)
            if mode not in ("100644", "100755"):
                reason = reason or "link"
            # 撤回中断时，原批准稿可能仍与 HEAD 一致。只看决定文件是否存在，
            # 不读已提交稿或决定正文。正常撤回已选中的删除不算受阻。
            if not reason and rel.startswith("knowledge/approved/") and rel not in plan.selected:
                if decisions is None:
                    decisions = _decisions_folder(root)
                reason = _decision_reason(root, rel, decisions=decisions)
            if reason:
                plan.tracked_excluded[reason] += 1
            else:
                plan.tracked_categories[_category(rel)] += 1
    return plan


def explain(root: Path, relative: str, *, memory_enabled=None) -> dict:
    """只读解释一个私有库相对路径。不读被排除的文件，不检查其他正文或远端。"""
    rel = relative.replace("\\", "/").removeprefix("./")
    if (not rel or any(part in ("", ".", "..") for part in rel.split("/"))
            or any(ch in rel for ch in (":", "\n", "\r")) or _CONTROLS.search(rel)):
        raise PolicyError("invalid-path")
    validate_evolution_root(root)
    # 对配置文件本身、凭据和运行时产物，连开关文件都不打开。
    reason = path_reason(rel, Scope(memory=True, sync_approved=True, sync_handoffs=True))
    if not reason:
        use_memory = rel.startswith("memory/") or rel == "TIMELINE.md"
        memory = bool(use_memory and memory_enabled and memory_enabled())
        scope = load_scope(root, memory=memory)
        reason = path_reason(rel, scope)
    result = {"repository": _check_root(root), "remote_checked": False,
              "path_allowed": reason is None, "reason": reason, "tracked": False,
              "selected": False, "content_checked": False, "staged": None}
    if not result["repository"]:
        result["reason"] = reason or "no-repository"
        return result
    source_issue = None
    if not reason:
        source_issue, _, _ = _source_file(root, rel)
        if source_issue in {"link", "unreadable"}:
            result.update(reason=source_issue, tracked=None)
            return result
    indexed = _records(_git(root, "ls-files", "--stage", "-z", "--", rel)[1])
    modes = [line.split(" ", 1)[0] for line in indexed if line.partition("\t")[2] == rel]
    result["tracked"] = bool(modes)
    if reason:
        # 暂存删除已从索引消失。只看索引与提交树的路径差异，初始库无 HEAD 时按空树比较。
        if not modes:
            deleted = _git(root, "diff", "--cached", "--name-only", "-z", "--diff-filter=D",
                           "--no-renames", "--no-ext-diff", "--no-textconv", "--", rel)[1]
            if rel in _records(deleted):
                result.update(tracked=True, staged=True)
        return result
    if indexed and not modes:
        result["reason"] = "path-mismatch"
        return result
    plan = Plan(scope)
    pending = _status_paths(root, plan, rel)
    if plan.conflicts:
        result["reason"] = "conflict"
        return result
    if pending and rel not in pending:
        result["reason"] = "path-mismatch"
        return result
    flags, mode = pending.get(rel, ("..", modes[0] if modes else ""))
    result["staged"] = _staged(flags)
    if flags[0] == "D":
        result["tracked"] = True
    approved = bool(APPROVED.fullmatch(rel))
    if approved:
        result.update(_approval_history(root, scope, plan.head, rel, indexed))
    if not modes and not pending:
        if approved and source_issue == "missing" and (decision := _decision_reason(root, rel)):
            result["reason"] = decision
            return result
        issue = _memory_filter_issue(root) if rel.startswith("memory/") and not source_issue else ""
        result["reason"] = source_issue or issue or "ignored"
        return result
    reason, _, checked = _selection(root, scope, rel, flags, mode)
    result.update(reason=reason or ("deletion" if flags == ".D" else "selected" if pending else "clean"),
                  content_checked=checked, selected=not reason and bool(pending))
    return result


def _decisions_folder(root):
    folder = root / "knowledge" / "decisions"
    try:
        for path in (folder.parent, folder):
            st = path.lstat()
            if _link(st):
                return None, "link"
            if not stat.S_ISDIR(st.st_mode):
                return None, "decision-unreadable"
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, "decision-unreadable"
    return folder, None


def _decision_reason(root, rel, *, decisions=None):
    match = APPROVED.fullmatch(rel)
    if not match:
        return None
    folder, issue = decisions if decisions is not None else _decisions_folder(root)
    if folder is None:
        return issue
    try:
        if _link((folder / (match[1] + ".json")).lstat()):
            return "link"
    except FileNotFoundError:
        return None
    except OSError:
        return "decision-unreadable"
    return "withdrawn"


def _fingerprint(data):
    # Git 按仓库选项处理文本换行，允许 CRLF 与 LF 的等价转换。
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _raw_entries(raw):
    """解析 --raw -z --no-renames。每次提交中的每个新版本都要检查。"""
    entries = _records(raw)
    if len(entries) % 2:
        raise PolicyError("invalid-git-diff")
    for i in range(0, len(entries), 2):
        header, name = entries[i], entries[i+1]
        match = re.fullmatch(r":([0-7]{6}) ([0-7]{6}) ([a-f0-9]+) ([a-f0-9]+) ([ADMT])", header)
        if not match or not name or not OID.fullmatch(match.group(4)):
            raise PolicyError("invalid-git-diff")
        old, mode, _, oid, op = match.groups()
        yield name, old, mode, oid, op


def _payloads(root, ids):
    """按批读 Git 数据，先取大小，超过上限的条目不载入内存。"""
    if not ids:
        return
    def feed(batch):
        return "".join(oid + "\n" for oid in batch).encode("ascii")

    def one_batch(batch):
        data = _git(root, "cat-file", "--batch", data=feed(batch))[1]
        start = 0
        for oid, size in batch.items():
            header = ("%s blob %d\n" % (oid, size)).encode("ascii")
            if not data.startswith(header, start):
                raise PolicyError("invalid-git-blob")
            start += len(header)
            end = start + size
            if data[end:end+1] != b"\n":
                raise PolicyError("incomplete-git-blob")
            yield oid, data[start:end]
            start = end + 1
        if len(data) != start:
            raise PolicyError("unexpected-git-blob")

    checked = _git(root, "cat-file", "--batch-check", data=feed(ids))[1].splitlines()
    if len(checked) != len(ids):
        raise PolicyError("incomplete-git-blobs")
    batch, total = {}, 0
    for oid, line in zip(ids, checked):
        parts = line.split()
        if len(parts) != 3 or parts[:2] != [oid.encode(), b"blob"] or not parts[2].isdigit():
            raise PolicyError("invalid-git-blob")
        size = int(parts[2])
        if size > MAX_BYTES:
            yield oid, None
            continue
        if total + size > MAX_BYTES or len(batch) >= 1024:
            yield from one_batch(batch)
            batch, total = {}, 0
        batch[oid] = size
        total += size
    if batch:
        yield from one_batch(batch)


def _last_event_fingerprint(data: bytes) -> str:
    """只给非回执结尾的已发布项目事件流发回执。按内容区分同一秒的多次写入。"""
    tail = data.rstrip().rsplit(b"\n", 1)[-1]
    if not tail:
        return ""
    try:
        row = _parse_row(tail)
        if isinstance(row, dict) and row.get("stage") and row.get("stage") != "push":
            return _fingerprint(data)
    except (ValueError, RecursionError):
        pass
    return ""


def _approval_errors(root: Path, versions: dict, *, index_records=None) -> Counter:
    """逐项核对未发布的批准版本。仅推送现时工作区和暂存区仍认可的正文。

    同一 ID 重新提议时本机撤回标记会消失。旧提交仍含旧版本，所以不能只查
    标记或分支首尾差异。此处每个不同 ID 最多报一次，不变更任何历史或暂存。
    """
    blocked = Counter()
    if not versions:
        return blocked
    staged = {}
    if index_records is None:
        raw = _git(root, "ls-files", "--stage", "-z", "--", "knowledge/approved")[1]
        index_records = _records(raw)
    for record in index_records:
        meta, sep, rel = record.partition("\t")
        if not sep:
            raise PolicyError("invalid-git-index")
        if rel not in versions:
            continue
        fields = meta.split()
        if (len(fields) != 3 or fields[0] not in ("100644", "100755")
                or fields[2] != "0" or rel in staged or not OID.fullmatch(fields[1])):
            staged[rel] = None
        else:
            staged[rel] = fields[1]

    alternate = {}
    for rel, known in versions.items():
        decision = _decision_reason(root, rel)
        if decision:
            blocked[decision] += 1
            continue
        oid = staged.get(rel)
        fingerprints = set(known.values())
        if not oid or len(fingerprints) != 1:
            blocked["approval-changed"] += 1
            continue
        expected = next(iter(fingerprints))
        reason, raw = _disk_bytes(root, rel)
        if reason or _fingerprint(raw) != expected:
            blocked["approval-changed"] += 1
        elif oid not in known:
            # 工作区和暂存区可分别采用 LF、CRLF。仅对不同的对象复核换行。
            alternate.setdefault(oid, []).append(expected)
    for oid, data in _payloads(root, list(alternate)):
        actual = None if data is None else _fingerprint(data)
        for expected in alternate[oid]:
            if actual != expected:
                blocked["approval-changed"] += 1
    return blocked


def _check_changes(root, scope, entries, selected=None, *, reviewed=None, approvals=None):
    blocked = Counter()
    blobs = {}
    for rel, old, mode, oid, op in entries:
        if reviewed is not None:
            if APPROVED.fullmatch(rel) and op != "D":
                reviewed["approved"].add(rel)
            if _ACTIVE_EVENT.fullmatch(rel):
                # git log --topo-order 先返回新版本。末次删除也要占位，以防用旧版本发回执。
                reviewed["events"].setdefault(rel, oid if op != "D" else "")
            if not rel.startswith(("registry/", "journal/")):
                reviewed["receipt_only"] = False
        reason = path_reason(rel, scope)
        if not reason and selected is not None and (
                rel not in selected or (op == "D") != (selected[rel] is None)):
            reason = "scope-changed"
        if not reason and (mode if op != "D" else old) not in ("100644", "100755"):
            reason = "link"
        if not reason and op != "D":
            reason = _decision_reason(root, rel)
        if reason:
            blocked[reason] += 1
        elif op != "D":
            blobs.setdefault(oid, set()).add(rel)
    for oid, data in _payloads(root, list(blobs)):
        for rel in blobs[oid]:
            if data is None:
                blocked["oversize"] += 1
            elif selected is not None and _fingerprint(data) != selected[rel]:
                blocked["file-changed"] += 1
            elif selected is None:
                reason = payload_reason(rel, data, scope)
                if reason:
                    blocked[reason] += 1
                elif approvals is not None and APPROVED.fullmatch(rel):
                    approvals.setdefault(rel, {})[oid] = _fingerprint(data)
                elif reviewed is not None and reviewed["events"].get(rel) == oid:
                    reviewed["events"][rel] = _last_event_fingerprint(data)
    return blocked


_HISTORY_LOG = ("log", "--topo-order", "--no-notes", "--no-show-signature", "--no-renames", "-z")


def _history_changes(root, revisions, *, approval_path=None):
    # 单项说明必须遍历合并前的版本，但只能把指定条目的路径和对象交给校验器。
    extra = ("--full-history",) if approval_path else ()
    paths = (approval_path,) if approval_path else ()
    raw = _git(root, *_HISTORY_LOG, *extra, "--format=", "--raw", "--no-abbrev", "-m", "--root",
               "--no-ext-diff", "--no-textconv", revisions, "--", *paths)[1]
    for entry in _raw_entries(raw):
        if approval_path and entry[0] != approval_path:
            raise PolicyError("path-mismatch")
        yield entry


def _approval_history(root, scope, head, rel, indexed):
    """用本地引用说明单项变更。工作区选中与整仓历史是否可发布分别报告。"""
    result = {"history_scope": "approved-path", "history_changes": 0, "incoming_changes": 0,
              "history_reasons": {}, "incoming_reasons": {}}
    base = _reference(root, "refs/remotes/origin/main")
    if base == head:
        return result
    incoming = not head
    if head and base:
        _, raw = _git(root, "merge-base", head, base, allow=(0, 1))
        ancestor = raw.strip().decode("ascii", "replace")
        if ancestor not in (head, base):
            result["history_reasons"] = {"remote-diverged": 1}
            return result
        incoming = ancestor == head
    newer, older = (base, head) if incoming else (head, base)
    revisions = older + ".." + newer if older else newer
    entries = list(_history_changes(root, revisions, approval_path=rel))
    if entries:
        versions = None if incoming else {}
        blocked = _check_changes(root, scope, entries, approvals=versions)
        if versions:
            blocked.update(_approval_errors(root, versions, index_records=indexed))
        side = "incoming" if incoming else "history"
        result[side + "_changes"] = len(entries)
        result[side + "_reasons"] = dict(blocked)
    return result


def history(root: Path, scope: Scope, head: str, base: str, *, _reviewed=None,
            _incoming=False) -> dict:
    """审查的是远端将收到的所有变更，不能只看首尾差异或最后一条提交。"""
    result = {"pending_commits": 0, "history_blocked": False, "history_reasons": {}}
    if not head or head == base:
        return result
    if not OID.fullmatch(head) or base and not OID.fullmatch(base):
        raise PolicyError("invalid-reference")
    if base and _git(root, "merge-base", "--is-ancestor", base, head, allow=(0, 1, 128))[0]:
        result.update(history_blocked=True, history_reasons={"remote-diverged": 1})
        return result
    revisions = base + ".." + head if base else head
    messages = _records(_git(root, *_HISTORY_LOG, "--format=%H%x00%B", revisions, "--")[1])
    if not messages or len(messages) % 2:
        raise PolicyError("invalid-git-history")
    blocked = Counter()
    result["pending_commits"] = len(messages)//2
    for i in range(0, len(messages), 2):
        if not OID.fullmatch(messages[i]):
            raise PolicyError("invalid-git-history")
        if _reviewed is not None and not _RECEIPT.fullmatch(messages[i+1].strip()):
            _reviewed["receipt_only"] = False
        if payload_reason("COMMIT_MESSAGE", messages[i+1].encode()):
            blocked["commit-message"] += 1
    approvals = None if _incoming else {}
    blocked.update(_check_changes(root, scope, _history_changes(root, revisions),
                                  reviewed=_reviewed, approvals=approvals))
    if approvals:
        blocked.update(_approval_errors(root, approvals))
        if _reviewed is not None:
            _reviewed["approval_versions"] = approvals
    result.update(history_blocked=bool(blocked), history_reasons=dict(blocked))
    return result


def preview(root: Path, scope: Scope) -> dict:
    """仅按本机 Git 引用判断待发和待收历史。尚无 HEAD 时也要提示远端兼容性。"""
    plan = inspect(root, scope)
    base = _reference(root, "refs/remotes/origin/main") if plan.repository else ""
    result = plan.report()
    result["memory_filter_issue"] = (
        _memory_filter_issue(root) if scope.memory and plan.repository else "")
    behind = bool(base and plan.head != base and (not plan.head or not _git(
        root, "merge-base", "--is-ancestor", plan.head, base, allow=(0, 1, 128))[0]))
    if behind:
        incoming = history(root, scope, base, plan.head, _incoming=True)
        result.update(pending_commits=0, history_blocked=False, history_reasons={},
                      incoming_commits=incoming["pending_commits"],
                      incoming_blocked=incoming["history_blocked"],
                      incoming_reasons=incoming["history_reasons"])
    else:
        result.update(history(root, scope, plan.head, base))
        result.update(incoming_commits=0, incoming_blocked=False, incoming_reasons={})
    result["remote_checked"] = False
    result["tracking_reference"] = bool(base)
    result["operation_pending"] = bool(plan.repository and _ongoing_operation(root))
    return result


def _paths(names):
    return b"".join(k.encode("utf-8") + b"\0" for k in names)


def _ongoing_operation(root):
    directory = _git(root, "rev-parse", "--absolute-git-dir")[1].decode("utf-8").strip()
    if not directory or not Path(directory).is_absolute():
        raise PolicyError("invalid-git-directory")
    return any(os.path.lexists(Path(directory) / marker) for marker in (
        "rebase-apply", "rebase-merge", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
        "sequencer", "BISECT_LOG", "index.lock"))


def _check_plan(root, plan):
    if not plan.repository or not _check_root(root):
        raise PolicyError("not-initialized")
    if plan.branch != "main" or plan.conflicts:
        raise PolicyError("not-on-clean-main")
    if _reference(root, "HEAD") != plan.head:
        raise PolicyError("head-changed")
    if _ongoing_operation(root):
        raise PolicyError("git-operation-in-progress")
    if _git(root, "symbolic-ref", "--quiet", "HEAD")[1].strip() != b"refs/heads/main":
        raise PolicyError("wrong-branch")
    for rel, expected in plan.selected.items():
        if path_reason(rel, plan.scope):
            raise PolicyError("scope-changed")
        if expected is None:
            if os.path.lexists(root / rel):
                raise PolicyError("file-changed")
        else:
            reason, data = _disk_bytes(root, rel)
            if reason or _decision_reason(root, rel) or _fingerprint(data) != expected:
                raise PolicyError("file-changed")


@contextmanager
def _knowledge_lock(root: Path, paths):
    """只在本机落地批准条目时与审核共用锁，删除也在保护范围内。

    先持有私库同步锁，再获取审核锁。fetch、推送、历史扫描与预览均不占用审核锁。
    """
    if not any(APPROVED.fullmatch(rel) for rel in paths):
        yield
        return
    validate_evolution_root(root)
    folder = Path(root).absolute() / "knowledge"
    with ExitStack() as stack:
        try:
            store = _module("knowledge_entries").KnowledgeStore(folder)
            stack.enter_context(store._lock())
        except TimeoutError:
            raise PolicyError("knowledge-busy") from None
        except Exception:
            raise PolicyError("knowledge-lock-unavailable") from None
        for directory in (folder, folder / "approved"):
            try:
                st = directory.lstat()
            except FileNotFoundError:
                if directory == folder:
                    raise PolicyError("knowledge-lock-unavailable") from None
                continue
            if _link(st) or not stat.S_ISDIR(st.st_mode):
                raise PolicyError("knowledge-lock-unavailable")
        yield


def stage(root: Path, plan: Plan, index=None):
    """按精确文件名暂存，不展开 Git 通配符，也不接管已有暂存。"""
    with _knowledge_lock(root, plan.selected):
        _stage_locked(root, plan, index)


def _stage_locked(root: Path, plan: Plan, index=None):
    if plan.selected:
        _check_plan(root, plan)
        _git(root, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
             data=_paths(plan.selected), index=index)


def _index_signature(index):
    try:
        st = index.lstat()
        if _link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise PolicyError("unexpected-index")
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    except FileNotFoundError:
        return None
    except OSError:
        raise PolicyError("index-unreadable") from None


def commit(root: Path, plan: Plan, message: str) -> dict:
    """用单独的索引构造提交，失败不改用户索引，成功只更新本轮明确的条目。"""
    result = {"ok": False, "committed": False, "reason": "", "error": "",
              "files": 0, "excluded": sum(plan.excluded.values())}
    try:
        if not plan.repository or plan.branch != "main" or plan.conflicts:
            raise PolicyError("not-on-clean-main")
        if not plan.selected:
            return dict(result, ok=True)
        if payload_reason("COMMIT_MESSAGE", message.encode()):
            raise PolicyError("commit-message")
        git_index = _git(root, "rev-parse", "--git-path", "index")[1].decode().rstrip("\n")
        real_index = root / git_index
        before = _index_signature(real_index)
        # 若预览后用户又暂存了本轮同名条目，不覆盖该选择。
        staged = _records(_git(root, "diff", "--cached", "--name-only", "-z", "--no-renames")[1])
        if set(staged).intersection(plan.selected):
            raise PolicyError("index-changed")
        with tempfile.TemporaryDirectory(prefix="private-index-") as tmp:
            index = Path(tmp) / "index"
            _git(root, "read-tree", plan.head or "--empty", index=index)
            with _knowledge_lock(root, plan.selected):
                _stage_locked(root, plan, index=index)
                raw = _git(root, "diff", "--cached", "--raw", "-z", "--no-renames",
                           "--no-abbrev", "--no-ext-diff", "--no-textconv", index=index)[1]
                entries = list(_raw_entries(raw))
                blocked = _check_changes(root, plan.scope, entries, plan.selected)
                if blocked:
                    raise PolicyError(next(iter(blocked)))
                if not entries:
                    return dict(result, ok=True)
                if _index_signature(real_index) != before or _reference(root, "HEAD") != plan.head:
                    raise PolicyError("working-copy-changed")
                _git(root, "commit", "-q", "-m", message, index=index)
                result.update(committed=True, files=len(entries))
                if _index_signature(real_index) != before:
                    # 此时 HEAD 已经前移，绝不覆盖另一个进程刚刚暂存的内容。
                    raise PolicyError("index-changed-after-commit")
                changes = "".join("%s %s\t%s\0" % ("0" if op == "D" else mode, oid, name)
                                  for name, _, mode, oid, op in entries)
                _git(root, "update-index", "-z", "--index-info", data=changes.encode("utf-8"))
        result["ok"] = True
    except (PolicyError, OSError, UnicodeError) as exc:
        reason = str(exc) if isinstance(exc, PolicyError) else "local-io"
        result.update(reason=reason, error=reason)
    return result


def receipt_batch(root: Path, plan: Plan, commit_id: str, allowed: set) -> bool:
    """校验补轮只追加本次回执。其他进程新写入的普通事件交给下一轮审核。"""
    if (not re.fullmatch(r"[0-9a-f]{7,64}", commit_id or "")
            or not plan.head.startswith(commit_id) or not plan.selected
            or not set(plan.selected).issubset(allowed)):
        return False
    ledgers = {p for p in plan.selected if _JOURNAL.fullmatch(p) or _ACTIVE_EVENT.fullmatch(p)}
    profiles = {p.rsplit("/", 1)[0] + "/profile.md" for p in ledgers if _ACTIVE_EVENT.fullmatch(p)}
    if (not ledgers or not set(plan.selected).issubset(ledgers | profiles)
            or any(plan.selected[p] is None for p in plan.selected)):
        return False
    for rel in profiles.intersection(plan.selected):
        # 只接纳由对应事件流实时重建的摘要，避免把其他编辑器刚写入的正文混入补轮。
        folder = (root / rel).parent
        expected = _module("project_registry").render_profile(folder.name, folder)
        if _fingerprint(expected.encode("utf-8")) != plan.selected[rel]:
            return False
    versions = {}
    _, raw = _git(root, "ls-tree", "-rz", plan.head, "--", "journal/v1", "registry/projects")
    for entry in _records(raw):
        fields, _, rel = entry.partition("\t")
        if rel in ledgers:
            parts = fields.split()
            if len(parts) != 3 or parts[1] != "blob" or not OID.fullmatch(parts[2]):
                return False
            versions.setdefault(parts[2], []).append(rel)
    old = {}
    for oid, payload in _payloads(root, list(versions)):
        if payload is None:
            return False
        content = payload.replace(b"\r\n", b"\n")
        signature = (len(content), hashlib.sha256(content).digest())
        for rel in versions[oid]:
            old[rel] = signature
    for rel in ledgers:
        reason, payload = _disk_bytes(root, rel)
        if reason or _fingerprint(payload) != plan.selected[rel]:
            return False
        payload = payload.replace(b"\r\n", b"\n")
        size, digest = old.get(rel, (0, None))
        if digest is not None and (len(payload) < size or hashlib.sha256(payload[:size]).digest() != digest):
            return False
        try:
            # 两行或更多新增记录也会解析失败，避免带出同期写入的普通事件。
            row = _parse_row(payload[size:])
            if not isinstance(row, dict):
                return False
            if rel.startswith("journal/"):
                if (not _module("op_journal").is_summary_record(row)
                        or row.get("event") != "repo.push" or row.get("commit") != commit_id):
                    return False
            else:
                pushed = row.get("pushed")
                if (set(row) != {"v", "at", "stage", "pid", "machine", "actor", "result", "pushed"}
                        or row.get("stage") != "push" or row.get("actor") != "sync_evolution"
                        or row.get("pid") != rel.split("/")[3] or row.get("result") != "pushed"
                        or not isinstance(pushed, dict) or set(pushed) != {"repo", "branch", "commit", "at"}
                        or pushed.get("branch") != "main" or pushed.get("commit") != commit_id):
                    return False
        except (ValueError, RecursionError):
            return False
    return True


def _origin(root):
    # 只认在当前仓库配置的 origin，避免沿用全局设置或父仓库的推送目标。
    rc, configured = _git(root, "config", "--local", "--get-all", "remote.origin.url",
                          allow=(0, 1))
    if rc or not configured.strip():
        raise PolicyError("no-local-origin")
    if len(configured.splitlines()) != 1:
        raise PolicyError("ambiguous-origin")
    if _git(root, "config", "--bool", "--get", "remote.origin.mirror",
            allow=(0, 1))[1].strip() == b"true":
        raise PolicyError("mirror-origin")
    urls = []
    for kind in ((), ("--push",)):
        vals = _git(root, "remote", "get-url", *kind, "--all", "origin")[1].splitlines()
        if len(vals) != 1 or not vals[0].strip():
            raise PolicyError("ambiguous-origin")
        urls.append(vals[0])
    if urls[0] != urls[1]:
        raise PolicyError("different-push-target")
    return urls[0]


def _remote_oid(root):
    code, raw = _git(root, "ls-remote", "--exit-code", "--refs", "origin",
                     "refs/heads/main", allow=(0, 2))
    if code == 2 and not raw:
        return ""
    fields = raw.strip().split(b"\t")
    if len(fields) != 2 or fields[1] != b"refs/heads/main":
        raise PolicyError("unknown-remote-state")
    value = fields[0].decode("ascii", "replace")
    if not OID.fullmatch(value):
        raise PolicyError("unknown-remote-state")
    return value


def pull(root: Path, scope: Scope, *, current_scope=None) -> dict:
    """仅显式拉取时获取远端对象，审核通过后才快进，不做 stash、变基或冲突清理。"""
    result = {"ok": False, "changed": False, "files": 0, "reason": ""}
    try:
        require_outbound()
        if not _check_root(root):
            raise PolicyError("not-initialized")
        if _git(root, "symbolic-ref", "--quiet", "HEAD")[1].strip() != b"refs/heads/main":
            raise PolicyError("wrong-branch")
        if _ongoing_operation(root) or _git(root, "ls-files", "--unmerged", "-z")[1]:
            raise PolicyError("git-operation-in-progress")
        if current_scope is not None and current_scope() != scope:
            raise PolicyError("scope-changed")
        origin = _origin(root)
        before = _reference(root, "HEAD")
        result["before"] = before[:12]
        _git(root, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
             "origin", "refs/heads/main")
        incoming = _reference(root, "FETCH_HEAD")
        if not incoming:
            raise PolicyError("no-remote-commit")
        if incoming == before or (before and not _git(
                root, "merge-base", "--is-ancestor", incoming, before, allow=(0, 1))[0]):
            return dict(result, ok=True, after=before[:12])

        reviewed = {"events": {}, "approved": set(), "receipt_only": False}
        review = history(root, scope, incoming, before, _reviewed=reviewed, _incoming=True)
        if review["history_blocked"]:
            result["history_reasons"] = review["history_reasons"]
            raise PolicyError("incoming-history-blocked")
        if before:
            diff = _git(root, "diff", "--raw", "-z", "--no-renames", "--no-abbrev",
                        "--no-ext-diff", "--no-textconv", before, incoming, "--")[1]
            changes = {rel: op for rel, _, _, _, op in _raw_entries(diff)}
        else:
            paths = _records(_git(root, "ls-tree", "-rz", "--name-only", incoming)[1])
            changes = {rel: "A" for rel in paths}

        # Git 快进可能默认覆盖已忽略的本地文件。未跟踪的同名文件也要先让用户处理。
        with _knowledge_lock(root, changes):
            if any(op == "A" and os.path.lexists(root / rel) for rel, op in changes.items()):
                raise PolicyError("local-file-exists")
            for flags in ((), ("--cached",)):
                changed = _records(_git(root, "diff", *flags, "--name-only", "-z", "--no-renames",
                                        "--no-ext-diff", "--no-textconv", "--")[1])
                if set(changed).intersection(changes):
                    raise PolicyError("local-file-changed")
            if (origin != _origin(root) or before != _reference(root, "HEAD")
                    or _git(root, "symbolic-ref", "--quiet", "HEAD")[1].strip() != b"refs/heads/main"
                    or _ongoing_operation(root)):
                raise PolicyError("working-copy-changed")
            if current_scope is not None and current_scope() != scope:
                raise PolicyError("scope-changed")
            if any(_decision_reason(root, rel) for rel in reviewed["approved"]):
                raise PolicyError("withdrawn")
            _git(root, "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore",
                 "--no-edit", "--no-stat", incoming)
            if _reference(root, "HEAD") != incoming:
                raise PolicyError("pull-unverified")
        result.update(ok=True, changed=True, after=incoming[:12], files=len(changes))
    except (PolicyError, OSError, UnicodeError) as exc:
        result["reason"] = str(exc) if isinstance(exc, PolicyError) else "local-io"
    return result


def push(root: Path, scope: Scope, *, collect_receipts=False, current_scope=None,
         expected_origin=None) -> dict:
    """只把审查过的精确提交快进推到唯一的 origin/main。分歧交给显式拉取处理。"""
    result = {"pushed": False, "changed": False, "error": None}
    try:
        require_outbound()
        if not _check_root(root):
            raise PolicyError("not-initialized")
        if _git(root, "symbolic-ref", "--quiet", "HEAD")[1].strip() != b"refs/heads/main":
            raise PolicyError("wrong-branch")
        if _ongoing_operation(root):
            raise PolicyError("git-operation-in-progress")
        if current_scope is not None and current_scope() != scope:
            raise PolicyError("scope-changed")
        target = _origin(root)
        if expected_origin is not None and target != expected_origin:
            raise PolicyError("target-changed")
        head = _reference(root, "HEAD")
        if not head:
            raise PolicyError("no-commit")
        base = _remote_oid(root)
        reviewed = {"events": {}, "approved": set(), "receipt_only": True}
        review = history(root, scope, head, base, _reviewed=reviewed)
        result.update(review)
        if review["history_blocked"]:
            raise PolicyError("history-blocked")
        if current_scope is not None and current_scope() != scope:
            raise PolicyError("scope-changed")
        if (_git(root, "symbolic-ref", "--quiet", "HEAD")[1].strip() != b"refs/heads/main"
                or head != _reference(root, "HEAD") or _ongoing_operation(root)):
            raise PolicyError("working-copy-changed")
        if target != _origin(root):
            raise PolicyError("target-changed")
        if head == base:
            return dict(result, pushed=True)
        blocked = _approval_errors(root, reviewed.get("approval_versions", {}))
        if blocked:
            result.update(history_blocked=True, history_reasons=dict(blocked))
            raise PolicyError("history-blocked")
        _git(root, "push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
             "origin", head + ":refs/heads/main")
        if target != _origin(root) or _remote_oid(root) != head:
            raise PolicyError("push-unverified")
        result.update(pushed=True, changed=True)
        if collect_receipts:
            result["_events"] = {k: v for k, v in reviewed["events"].items() if v}
            result["_receipt_only"] = reviewed["receipt_only"]
            result["_head"] = head
    except (PolicyError, OSError, UnicodeError) as exc:
        result["error"] = str(exc) if isinstance(exc, PolicyError) else "local-io"
    return result
