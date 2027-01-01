#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aoci_inventory.py — AOCI-CODE 代码项目规模探测、有效源码筛选与阈值判定引擎
=============================================================================
功能：
1. 识别代码项目物理根目录（Git 根或工作目录）；
2. 尊重 .gitignore 标准忽略规则，安全枚举受管有效源码；
3. 硬安全排除私有区、依赖包、构建产物与敏感凭据；
4. 统计有效源码文件数、物理非空代码行、源码字节量与语言分布；
5. 根据可配置的阈值规则进行三值规模评估 (eligible / below_threshold / unknown)；
6. 为 auto_router / aoci_cognition 提供纯只读、无副作用的项目认知决策输入。
"""

import os
import re
import subprocess
import stat
from contextlib import contextmanager
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Dict, Iterable, List, Tuple, Any, Optional, Set

# 默认有效源码/脚本后缀
DEFAULT_SOURCE_EXTENSIONS: Set[str] = {
    ".py", ".pyw",
    ".js", ".mjs", ".cjs", ".jsx",
    ".ts", ".mts", ".cts", ".tsx",
    ".go",
    ".rs",
    ".java", ".kt", ".scala",
    ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hxx",
    ".cs",
    ".sh", ".bash", ".zsh", ".ps1", ".psm1",
    ".sql",
    ".vue", ".svelte",
    ".rb", ".php",
    ".swift",
    ".lua",
    ".yaml", ".yml", ".json", ".toml"
}

# 独立特别文件（无后缀或特殊名）
SPECIAL_FILENAMES: Set[str] = {
    "dockerfile", "makefile", "cmakelists.txt", "gemfile", "rakefile"
}

# 硬安全排除目录名（全深度过滤，防止误入依赖海或私有敏感区）
HARD_EXCLUDE_DIR_NAMES: Set[str] = {
    ".git", ".evolution", "agent_word", ".dist", ".aoci",
    "node_modules", "vendor", "venv", ".venv", "env", ".env",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "build", "dist", "out", "target", "bin", "obj",
    ".idea", ".vscode", ".vs", ".aoci-runtime", "secrets", ".secrets",
    ".ssh", ".aws", ".gnupg", ".cache", ".tox", "logs", "coverage"
}

# 敏感文件检测正则（排除真实私钥和凭据进入源码度量）
SENSITIVE_FILE_PATTERN = re.compile(
    r"^(?:\.env(?:$|\.)|aoci(?:\.[^.]+)?\.txt$|(?:id_rsa|id_ed25519|db\.password|gateway\.token)(?:\.|$))"
    r"|(?:^|[._-])(?:credentials?|secrets?|private|passwd|password|apikey|api[_-]key|sendkey|tokens?)(?:\.|$)"
    r"|\.(?:pem|key|pfx|p12)(?:\.|$)",
    re.IGNORECASE
)


def _git_root(path: Path) -> Optional[Path]:
    """Git 工作树的 .git 也可能是文件。子目录使用同一套 Git 忽略规则。"""
    for directory in (path, *path.parents):
        if os.path.lexists(directory / ".git"):
            return directory
    return None


def resolve_project_root(target: Optional[str] = None) -> Path:
    """显式工程目录优先，缺省使用当前 Git 工作树根或当前工作目录。"""
    if target is not None:
        if str(target).strip():
            path = Path(target).resolve()
            if path.is_dir():
                return path
        raise FileNotFoundError("指定的项目目录不可用")
    cwd = Path.cwd().resolve()
    return _git_root(cwd) or cwd


def is_safe_source_file(rel_path: str, extra_extensions: Optional[Set[str]] = None) -> bool:
    """判断项目内的相对路径是否可作为源码候选，不依赖具体的宿主操作系统。"""
    if not rel_path or ":" in rel_path or not rel_path.isprintable():
        return False
    parts = rel_path.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    if any(part.casefold() in HARD_EXCLUDE_DIR_NAMES for part in parts[:-1]):
        return False
    name = parts[-1].lower()
    if SENSITIVE_FILE_PATTERN.search(name):
        return False
    if name in SPECIAL_FILENAMES:
        return True
    ext = Path(name).suffix
    if ext in DEFAULT_SOURCE_EXTENSIONS:
        return True
    return bool(ext and extra_extensions and any(
        isinstance(item, str) and "." + item.lower().lstrip(".") == ext for item in extra_extensions))


def _link(st: os.stat_result) -> bool:
    return bool(stat.S_ISLNK(st.st_mode) or
                getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def plain_file(path: Path) -> bool:
    """排除链接、目录、设备与多处共享同一文件内容的硬链接。"""
    try:
        st = path.lstat()
        return not _link(st) and stat.S_ISREG(st.st_mode) and st.st_nlink == 1
    except OSError:
        return False


def _child_dir(path: Path) -> bool:
    try:
        st = path.lstat()
        return not _link(st) and stat.S_ISDIR(st.st_mode) and not os.path.lexists(path / ".git")
    except OSError:
        return False


@contextmanager
def open_plain(path: Path):
    """打开前与取得句柄后都确认文件身份，拒绝链接或等待输入的管道。"""
    st = path.lstat()
    if _link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise OSError("需要普通文件")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        actual = os.fstat(stream.fileno())
        if not os.path.samestat(st, actual) or not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
            raise OSError("文件已被替换")
        yield stream, actual


def iter_source_files(
    project_root: Path,
    extra_excludes: Optional[List[str]] = None,
    extra_extensions: Optional[List[str]] = None
) -> Tuple[Iterable[Path], str]:
    """枚举 Git 选中的相对路径或遍历非 Git 目录。Git 不可用时不退回全盘遍历。"""
    root = Path(project_root).resolve()
    if not root.is_dir():
        return [], "unavailable"
    extensions = {s for s in extra_extensions if isinstance(s, str)} if isinstance(
        extra_extensions, (list, tuple, set)) else set()
    exclusions = [s.replace("\\", "/").rstrip("/") for s in (extra_excludes or []) if isinstance(s, str) and s]
    def excluded(rel: str) -> bool:
        return any(rel == p or rel.startswith(p + "/") or fnmatchcase(rel, p) for p in exclusions)

    if _git_root(root) is not None:
        cmd = ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
        try:
            env = {k: v for k, v in os.environ.items() if k not in (
                "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")}
            env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
            res = subprocess.run(cmd, capture_output=True, timeout=15, env=env)
        except (OSError, subprocess.SubprocessError):
            return [], "unavailable"
        if res.returncode != 0:
            return [], "unavailable"
        # 不能 strip 文件名或用替换字符猜测另一条真实路径。
        trusted = {root: True}
        def inside(directory: Path) -> bool:
            if directory not in trusted:
                trusted[directory] = inside(directory.parent) and _child_dir(directory)
            return trusted[directory]
        def from_git():
            seen = set()
            for match in re.finditer(rb"[^\0]+", res.stdout):
                try:
                    rel = match.group().decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if "\\" in rel or not is_safe_source_file(rel, extensions) or excluded(rel):
                    continue
                path = root / rel
                if path not in seen and inside(path.parent) and plain_file(path):
                    seen.add(path)
                    yield path

        return from_git(), "git"

    def from_walk():
        for directory, dirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            dirs[:] = [d for d in dirs if d.casefold() not in HARD_EXCLUDE_DIR_NAMES and
                       d.isprintable() and not excluded((parent / d).relative_to(root).as_posix())
                       and _child_dir(parent / d)]
            for name in names:
                path = parent / name
                rel = path.relative_to(root).as_posix()
                if ("\\" not in rel and is_safe_source_file(rel, extensions)
                        and not excluded(rel) and plain_file(path)):
                    yield path

    return from_walk(), "walk"


def scan_source_files(
    project_root: Path,
    extra_excludes: Optional[List[str]] = None,
    extra_extensions: Optional[List[str]] = None
) -> Tuple[List[Path], str]:
    """完整清单保持稳定的排列顺序；路由提示可按需消费同一枚举器。"""
    files, authority = iter_source_files(project_root, extra_excludes, extra_extensions)
    return sorted(set(files)), authority


def _measure(path: Path, max_bytes: int = 1048576) -> Tuple[int, int, bool]:
    """每个文件只取一次有界样本。截断时行数只作下界，不外推。"""
    with open_plain(path) as (stream, st):
        data = stream.read(min(max_bytes, st.st_size))
    if b"\0" in data:
        raise ValueError("二进制内容")
    return st.st_size, sum(1 for line in data.splitlines() if line.strip()), len(data) < st.st_size


def count_file_nonblank_lines(file_path: Path, max_bytes: int = 1048576) -> int:
    """返回物理非空行数，二进制和不可读文件返回零。"""
    try:
        return _measure(file_path, max(0, max_bytes))[1]
    except (OSError, ValueError):
        return 0


def calculate_metrics(files: Iterable[Path], project_root: Path, *,
                      stop_at: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """默认完整统计。仅在给定路由阈值且已达标时，提前返回实测下界。"""
    total_files = total_bytes = total_lines = truncated = skipped = 0
    lang_dist: Dict[str, int] = {}
    # 父目录在本次测量内只解析一次。每个文件仍由 open_plain 单独核对 lstat 和句柄。
    root = Path(project_root).resolve()
    verified = {root}
    for path in files:
        try:
            parent = path.parent
            if parent not in verified:
                if ".." in parent.relative_to(root).parts or parent.resolve(strict=True) != parent:
                    raise ValueError("无效的项目路径")
                verified.add(parent)
            size, lines, partial = _measure(path)
        except (OSError, RuntimeError, ValueError):
            skipped += 1
            continue
        total_files += 1
        total_bytes += size
        total_lines += lines
        truncated += int(partial)
        ext = path.suffix.lower() or path.name.lower()
        lang_dist[ext] = lang_dist.get(ext, 0) + 1
        if stop_at is not None:
            sample = {"source_files": total_files, "source_bytes": total_bytes, "code_lines": total_lines}
            if evaluate_thresholds(sample, stop_at)[0] == "eligible":
                break
    return {
        "project_root": str(project_root),
        "source_files": total_files,
        "source_bytes": total_bytes,
        "code_lines": total_lines,
        "skipped_files": skipped,
        "truncated_files": truncated,
        "language_distribution": dict(sorted(lang_dist.items(), key=lambda x: x[1], reverse=True)[:8]),
    }


def evaluate_thresholds(
    metrics: Dict[str, Any],
    thresholds: Optional[Dict[str, Any]] = None
) -> Tuple[str, List[str]]:
    """
    根据度量数据与配置阈值，进行三值状态评估。
    返回: (status: 'eligible' | 'below_threshold' | 'unknown', reasons: List[str])
    """
    n_files = int(metrics.get("source_files", 0))
    n_lines = int(metrics.get("code_lines", 0))
    n_bytes = int(metrics.get("source_bytes", 0))

    if n_files <= 0:
        return "unknown", ["未扫描到有效源码文件"]

    # 默认阈值口径：中大型项目标准
    cfg = thresholds or {}
    try:
        def threshold(key: str, default: int) -> int:
            value = cfg.get(key, default)
            if isinstance(value, bool) or not str(value).isdecimal() or int(value) <= 0:
                raise ValueError
            return int(value)
        th_files = threshold("source_files", 40)
        th_lines = threshold("code_lines", 4000)
        th_bytes = threshold("source_bytes", 1048576)
        min_files_bytes = threshold("min_files_for_bytes", 20)
    except (AttributeError, TypeError, ValueError):
        return "unknown", ["规模阈值需要正整数"]

    reasons: List[str] = []

    # 判定规则 1: 文件数达标
    if n_files >= th_files:
        reasons.append(f"有效源码数达到阈值 ({n_files} >= {th_files})")

    # 判定规则 2: 代码行达标
    if n_lines >= th_lines:
        reasons.append(f"代码行数达到阈值 ({n_lines} >= {th_lines})")

    # 判定规则 3: 源码体积达标（配合最小文件数，防大单文件误触）
    if n_bytes >= th_bytes and n_files >= min_files_bytes:
        reasons.append(f"源码体积与分布达到阈值 ({n_bytes // 1024}KB >= {th_bytes // 1024}KB 且文件数 {n_files} >= {min_files_bytes})")

    if reasons:
        return "eligible", reasons

    if metrics.get("truncated_files"):
        return "unknown", ["大文件仅取得部分行数，现有下界不足以判断"]

    return "below_threshold", [
        f"项目规模未达认知索引门槛 (文件数: {n_files}/{th_files}, 行数: {n_lines}/{th_lines}, 体积: {n_bytes // 1024}KB)"
    ]
