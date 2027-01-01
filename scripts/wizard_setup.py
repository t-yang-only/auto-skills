#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto-skills 首次配置与客户端部署。

无参数与 --status 只读。--auto 会初始化配置，并连接所有已安装的客户端。
先从源码目录运行 --check-deploy。需要修复时先用 --deploy --dry-run 预演。
--deploy 更新既有入口，不重新接入已卸载的客户端。

首次连接可用 --link --agent codex --agent zcode --dry-run 预览。
--agent 仅限定 --link、--unlink、--connect-agents、--check-deploy 的入口。
重建共享快照会更新所有指向该快照的客户端，包括此次未选中的入口。
--connect-agents 创建或更新独立副本，保留有效链接。--unlink 可把已知链接改成独立副本。

部署先在同级目录构建并校验候选。进程意外退出后，重跑 --deploy 恢复未完成的切换。
旧目录含额外资料或无法核实其内容时，保留同级 .<入口名>.previous-<标识> 备份。
遇到陌生目录不自动覆盖。明确 --link 替换其他指向的链接时会保留原链接。
备份可能含 .evolution 目录链接。检查和清理备份时切勿递归进入链接目标。
"""

import os
import sys
import json
import hashlib
import filecmp
import importlib.util
import stat
import time
import uuid
from contextlib import ExitStack, contextmanager
from functools import partial
import shutil
import argparse
import subprocess
from pathlib import Path
from typing import Dict, List, Any, Optional

_ENTRY_PATH = Path(__file__).absolute().parent.parent
SCRIPT_DIR = Path(__file__).resolve().parent


class _DeploymentError(RuntimeError):
    """向导已确认可以显示的诊断。不得拼接外部异常、用户配置或命令输出。"""


def _deployment_error(error: BaseException) -> str:
    """操作系统、配置库和外部工具的异常文本可能包含路径、远端地址或文件内容。"""
    if isinstance(error, _DeploymentError):
        return str(error)
    if isinstance(error, TimeoutError):
        hint = "请等待其他部署结束后重试"
    elif isinstance(error, PermissionError):
        hint = "请关闭占用文件的程序并核对写入权限"
    elif isinstance(error, FileNotFoundError):
        hint = "请核对源码、客户端目录和必要工具是否存在"
    elif isinstance(error, FileExistsError):
        hint = "目标已存在，请先核对原入口和备份"
    elif isinstance(error, OSError):
        hint = "请核对目录权限和文件占用情况"
    else:
        hint = "请用 --check-deploy 核对部署状态"
    code = getattr(error, "winerror", None) or getattr(error, "errno", None)
    suffix = f" {code}" if type(code) is int else ""
    return f"{hint}（{type(error).__name__}{suffix}）"


def _is_link(path: Path) -> bool:
    """先 lstat 再决定是否枚举目录。权限错误要上报，不能误判为普通目录。"""
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    tag = getattr(info, "st_reparse_tag", 0)
    if tag:
        return tag in (0xA0000003, 0xA000000C)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _points_to(link: Path, destination: Path) -> bool:
    """兼容冷启动时真源尚未生成的 .evolution。"""
    try:
        if not _is_link(link):
            return False
        actual, expected = link.resolve(), destination.resolve()
        if actual == expected:
            return True
        # 部分 Windows Python 版本创建的 Junction 在切换期间会保留 Global 设备路径前缀。
        # 仅当末级暂缺时核对同名和父目录实物，避免按字符串裁剪设备路径。
        return (os.name == "nt" and not os.path.lexists(destination)
                and actual.name == expected.name and actual.parent.samefile(expected.parent))
    except (OSError, RuntimeError):
        return False


def _installer_root(root: Path) -> Path:
    # 从宿主的链接启动时，__file__.resolve() 落在已发布的快照上。
    # 必须验证固定布局，禁止在快照内再建一层 .dist，或写入任意推断出的父目录。
    if os.path.normcase(root.name) != "snapshot" or os.path.normcase(root.parent.name) != ".dist":
        return root
    source = root.parent.parent
    vault = source / ".evolution"
    if (_is_link(root) or _is_link(root.parent) or _is_link(source / "SKILL.md")
            or not (source / "SKILL.md").is_file() or _is_link(vault) or not vault.is_dir()
            or not _points_to(root / ".evolution", vault) or not (root / ".evolution").is_dir()):
        raise _DeploymentError("无法确认分发快照的真源，请从真源运行 wizard_setup.py")
    return source


def _selected(names):
    """None 表示所有根。空列表、拼错的名字和多个根共用的别名不命中。"""
    if names is None:
        # 源码本身可能安装在客户端目录中，不能把它当成待覆盖的副本。
        return [(name, host) for name, host in KNOWN_AGENT_PATHS if host / "auto-skills" != SKILL_ROOT]
    selected = set()
    for value in names:
        matches = [name for name, path in KNOWN_AGENT_PATHS
                   if value in (name, path.parent.name, path.name, str(path))]
        if len(matches) == 1:
            selected.add(matches[0])
    return [(name, path) for name, path in KNOWN_AGENT_PATHS if name in selected]


def _agent_key(host: Path) -> str:
    return host.parent.name.lstrip(".").casefold()


def _requested_agents(parser, values):
    """命令行只接受已知客户端标识。路径、模糊缩写和空值一律报错。"""
    if not values:
        return None
    selected = []
    for value in values:
        key = value.strip().casefold()
        matches = [name for name, host in KNOWN_AGENT_PATHS
                   if key in (_agent_key(host), "." + _agent_key(host), name.casefold())]
        if len(matches) != 1:
            parser.error("--agent 需要有效的客户端标识，可选 " +
                         ", ".join(_agent_key(host) for _, host in KNOWN_AGENT_PATHS))
        if matches[0] not in selected:
            selected.append(matches[0])
    return selected


def _safe_host(host: Path) -> None:
    # 宿主允许通过上层安装目录重定向，但不能把目标设在真源本身或其内部。
    root = SKILL_ROOT.resolve()
    target = host.resolve(strict=True) / "auto-skills"
    if target == root:
        raise _DeploymentError("所选客户端入口是源码目录，不能原地覆盖")
    if (not host.is_dir() or _is_link(host) or _is_link(host.parent)
            or root in target.parents or target in root.parents):
        raise _DeploymentError(f"无法确认安全的宿主技能目录 {host.name}")


try:
    _ENTRY_SOURCE = _installer_root(SCRIPT_DIR.parent)
except (OSError, ValueError, RuntimeError):
    # 保持 --help 与导入可用，正式操作由 deployment_source_issue 明确拦截。
    _ENTRY_SOURCE = SCRIPT_DIR.parent
SKILL_ROOT = _ENTRY_SOURCE
CONFIG_DIR = SKILL_ROOT / "config"
CONFIG_FILE = CONFIG_DIR / "config.yaml"

if __package__:
    from . import config_manager
    from .runtime_io import file_lock, print_text, strict_json_load
else:
    # Windows 长路径直启有时会将 sys.path[0] 留空。只为脚本入口补回本包目录。
    if __name__ == "__main__" and not any(
            isinstance(entry, str) and Path(os.path.abspath(entry)) == SCRIPT_DIR for entry in sys.path):
        sys.path.insert(0, str(SCRIPT_DIR))
    import config_manager
    from runtime_io import file_lock, print_text, strict_json_load


def _pull_persona_traits():
    # 该模块导入时会加载配置。部署巡检、状态和预览不能触发配置初始化。
    if __package__:
        from .pull_persona_traits import pull_and_sync_traits
    else:
        from pull_persona_traits import pull_and_sync_traits
    return pull_and_sync_traits()


KNOWN_AGENT_PATHS = [
    ("Codex CLI / Extension", Path.home() / ".codex" / "skills"),
    ("Claude Code / ~/.agents", Path.home() / ".agents" / "skills"),
    ("DeepSeek Harness (DSH)", Path.home() / ".dsh" / "skills"),
    ("WorkBuddy AI", Path.home() / ".workbuddy-ai" / "skills"),
    ("Claude Code Dedicated", Path.home() / ".claude" / "skills"),
    ("Cursor IDE", Path.home() / ".cursor" / "skills"),
    ("ZCode", Path.home() / ".zcode" / "skills"),
    ("Gemini CLI", Path.home() / ".gemini" / "skills"),
]


_SOURCE_HINTS = {
    "DEPLOYED_COPY": "当前入口是客户端独立副本，或无法确认它是源码目录。请勿从此处分发或初始化配置。",
    "INVALID_SNAPSHOT": "无法确认分发快照的真源，请检查 .dist/snapshot 和 .evolution 链接。",
}


def _installed_source(root):
    """客户端内的 Git 检出或独立维护快照的原始目录可以给其他宿主分发。"""
    git = root / ".git"
    if not _is_link(git):
        if git.is_dir() and not _is_link(git / "HEAD") and (git / "HEAD").is_file():
            return True
        if git.is_file() and git.stat().st_size <= 8192:
            # worktree 的 .git 只有一行 gitdir。这里既不跟随指针，也不执行 Git。
            with git.open("rb") as stream:
                line = stream.read(8193).strip()
            if (line.startswith(b"gitdir: ") and line[8:].strip()
                    and not any(char in line for char in (b"\x00", b"\r", b"\n"))):
                return True
    snapshot = root / ".dist" / "snapshot"
    try:
        return (_installer_root(snapshot) == root and not _is_link(snapshot / "SKILL.md")
                and (snapshot / "SKILL.md").is_file())
    except (RuntimeError, OSError):
        return False


def deployment_source_issue() -> Optional[str]:
    """每次写入前重新核实当前入口。只读检查不能初始化配置或推断不明的真源。"""
    root = SKILL_ROOT
    try:
        if root == _ENTRY_SOURCE:
            # resolve() 会消去显示路径中的链接。仍要拒绝 .dist 或 snapshot 本身被替换。
            if (os.path.normcase(_ENTRY_PATH.parent.name) == ".dist"
                    and (_is_link(_ENTRY_PATH) or _is_link(_ENTRY_PATH.parent))):
                return "INVALID_SNAPSHOT"
            if _installer_root(SCRIPT_DIR.parent) != root:
                return "INVALID_SNAPSHOT"
        # 发布候选、保留的旧版与未通过布局核验的快照均不能充当下一次分发的源码。
        if os.path.normcase(root.parent.name) == ".dist":
            return "INVALID_SNAPSHOT"
        if os.path.normcase(root.name).startswith(".auto-skills.") and os.path.normcase(root.parent.name) == "skills":
            return "DEPLOYED_COPY"
        if os.path.normcase(root.name) != "auto-skills":
            return None
        if os.path.lexists(_metadata(root)):
            return "DEPLOYED_COPY"
        # 旧版独立副本没有记录。只在已知客户端位置要求额外的源码证据，
        # 普通目录中的无 Git 解压包可以照常初始化。
        if any(root.parent == host for _, host in KNOWN_AGENT_PATHS) and not _installed_source(root):
            return "DEPLOYED_COPY"
        return None
    except (OSError, ValueError, RuntimeError):
        return "INVALID_SNAPSHOT"


def _source_hint(issue):
    return (f"{_SOURCE_HINTS[issue]}\n"
            "请回到最初的源码目录或独立解压目录，运行 python scripts/wizard_setup.py --check-deploy。")


def _require_source():
    issue = deployment_source_issue()
    if issue:
        raise _DeploymentError(_source_hint(issue))


def _use_source_config():
    """从已验证的快照启动时，基础配置也应读写真源，避免在快照里触发二次初始化。"""
    if (SKILL_ROOT == _ENTRY_SOURCE and SKILL_ROOT != SCRIPT_DIR.parent
            and config_manager.SKILL_ROOT == SCRIPT_DIR.parent):
        config_manager.bind_skill_root(SKILL_ROOT, rebind_paths=True)


def _leave_deployment_cwd(agent_names):
    # Windows 进程自己的工作目录也会阻止切换。只处理独立 CLI，不改嵌入方的工作目录。
    if os.name != "nt":
        return
    if __name__ != "__main__":
        entry = getattr(sys.modules.get("__main__"), "__file__", None)
        if not entry or Path(entry).resolve() != SCRIPT_DIR / "auto_router.py":
            return
    cwd = Path.cwd().resolve()
    if (cwd.is_relative_to(SKILL_ROOT / ".dist" / "snapshot")
            or any(cwd.is_relative_to(host / "auto-skills") for _, host in _selected(agent_names))):
        os.chdir(SKILL_ROOT)


def scan_local_agents() -> List[Dict[str, Any]]:
    results = []
    for name, p in KNOWN_AGENT_PATHS:
        exists = p.exists()
        has_autoskills = (p / "auto-skills").exists() or (p / "auto-skills.lnk").exists()
        results.append({
            "name": name,
            "path": str(p),
            "exists": exists,
            "connected": has_autoskills
        })
    return results


# 本地凭据：绝不允许出现在任何分发副本里。
# 实测踩过两次：第一次是 robocopy 未排除 config/ 导致 4 个根各 3 个副本；
# 第二次是 .claude 与 .cursor 两个根因副本更早（早于首次修复）而清理循环
# 只覆盖"本轮连接成功"的根，所以那两处一直带着真实凭据留在磁盘上。
# 因此清理必须独立成全量巡检，不依赖本轮连了哪些根。
SECRET_FILES = ("config/db.password", "config/gateway.token", "config/gateway.url")
# 注：gateway.token / gateway.url 已于 2026-11-12 删除（无任何代码读取）。名字
# 仍留在这个列表里是**防复活**：万一旧副本回到某个 Agent 根的 config/ 下，本巡检
# 依然会清掉并报 leaked。db.password 是当前唯一在用的落库凭据。


def _known_install(target, data):
    """只接受本工具上次发布的原目录，或带有 auto-skills 声明的旧安装。"""
    recorded = bool(data.get("checksum")) and data.get("id") == _identity(target)
    doc = target / "SKILL.md"
    if _is_link(doc):
        return False
    if not doc.is_file():
        return recorded and not os.path.lexists(doc)
    with doc.open("r", encoding="utf-8-sig", errors="replace") as stream:
        header = stream.read(4096).splitlines()
    if not header or header[0].strip() != "---":
        return recorded
    for line in header[1:]:
        if line.strip() == "---":
            break
        field, _, value = line.partition(":")
        if field.strip() == "name":
            # 已登记的目录也可能被原地改装为另一套技能。新声明优先于旧目录 ID。
            return value.strip().strip("'\"") == "auto-skills"
    return recorded


def _known_payload(target, data=None):
    """兼容带包名的旧清单，以及与真源入口逐字一致的轻量安装。"""
    if _known_install(target, data or {}):
        return True
    source = SKILL_ROOT / "SKILL.md"
    doc = target / "SKILL.md"
    return (not _is_link(doc) and doc.is_file() and source.is_file()
            and doc.stat().st_size == source.stat().st_size <= 1024 * 1024
            and doc.read_bytes() == source.read_bytes())


def _foreign_link(target):
    """不可达的断链可以修复。对存活的陌生入口只报告，不自动接管。"""
    if not _is_link(target):
        return False
    snapshot = SKILL_ROOT / ".dist" / "snapshot"
    if _points_to(target, snapshot):
        try:
            _preflight_snapshot(snapshot)
        except (OSError, RuntimeError, ValueError):
            return True
        return False
    try:
        target.stat()
    except FileNotFoundError:
        return False
    return not target.is_dir() or not _known_payload(target)


def _purge_copy(target, name, verbose, *, failures=None):
    removed = []
    if failures is None:
        failures = PURGE_FAILURES
    if _is_link(target) or _is_link(target / "config"):
        raise _DeploymentError("拒绝通过链接清理旧副本凭据")
    for rel in SECRET_FILES:
        path = target / rel
        if not os.path.lexists(path):
            continue
        try:
            if _is_link(path) or not path.is_file():
                raise _DeploymentError("不是普通文件，已保留")
            path.unlink()
            removed.append(f"{name}:{rel}")
            if verbose:
                print_text(f"  [i] 已清除历史残留凭据: {name}/{rel}")
        except OSError as error:
            detail = _deployment_error(error)
            failures.append(f"{name}:{rel}: {detail}")
            if verbose:
                print_text(f"  [!] 清除失败 {name}/{rel}: {detail}")
    return removed


def purge_deployed_secrets(verbose: bool = True, agent_names=None) -> List[str]:
    """只巡检已确认的旧副本。全量操作和子集操作分别遵循调用者指定的范围。"""
    removed = []
    PURGE_FAILURES.clear()
    issue = deployment_source_issue()
    if issue:
        PURGE_FAILURES.append(_source_hint(issue))
        return removed
    for name, host in _selected(agent_names):
        target = host / "auto-skills"
        try:
            if not target.is_dir() or _is_link(target):
                continue
            _safe_host(host)
            if _is_link(target / "config"):
                raise _DeploymentError("config 是目录链接，已跳过清理")
            if not any(os.path.lexists(target / rel) for rel in SECRET_FILES):
                continue
            with _destination(target) as data:
                if _is_link(target) or not _known_install(target, data):
                    raise _DeploymentError("无法确认旧副本，已保留原始文件")
                _safe_to_replace(target, data)
                removed.extend(_purge_copy(target, name, verbose))
        except Exception as error:
            detail = _deployment_error(error)
            PURGE_FAILURES.append(f"{name}: {detail}")
            if verbose:
                print_text(f"  [!] {name}: {detail}")
    return removed


# 快照、实物副本与巡检共用同一份过滤规则。名字按路径分量匹配，
# 不能把真源绝对路径中的 .dist 计入，否则整个快照会被忽略。
_SKIP_DIRS = (".git", ".dist", ".evolution", "agent_word", "__pycache__", ".cache",
              ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "node_modules", "secrets")
_SKIP_FILES = ("*.pyc", "*.pyo", "*.mutpyc", "*.mutbak*", "*.bak", "*.bak-*", "*.orig",
               "*.rej", "*.autoskills.guard", "*.tmp", "*.private.*", ".sendkey",
               ".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx", "id_rsa",
               "id_ed25519", "credentials*.json", "db.password", "gateway.token", "gateway.url")
_SKIP = shutil.ignore_patterns(*_SKIP_DIRS, *_SKIP_FILES)


def _skip_legacy_template(root: Path, *, notify=False) -> bool:
    """客户端会发现根模板里的 SKILL.md。只在两个普通文件并存时分发新名。"""
    folder = root / "template"
    old, new = folder / "SKILL.md", folder / "SKILL.template.md"
    if _is_link(folder) or _is_link(old) or not old.is_file():
        return False
    if _is_link(new) or not new.is_file():
        if notify:
            print("[i] 缺少普通文件 template/SKILL.template.md，保留并继续分发旧版 template/SKILL.md。")
        return False
    if notify and not filecmp.cmp(old, new, shallow=False):
        print("[i] 模板内容不同，保留源文件 template/SKILL.md，仅分发 template/SKILL.template.md。")
    return True


def _template_notice():
    try:
        _skip_legacy_template(SKILL_ROOT, notify=True)
    except OSError:
        print("[!] 无法比较模板，请核对 template 目录，原文件将保留。")


def _ignored(root: Path, directory, names, *, source=False):
    skip = _SKIP(directory, names)
    if source and Path(directory) == root / "template" and _skip_legacy_template(root):
        skip.update(name for name in names if os.path.normcase(name) == os.path.normcase("SKILL.md"))
    for name in names:
        if name in skip:
            continue
        path = Path(directory) / name
        if not _is_link(path):
            continue
        # 唯一可以展开的是指向真源可分发普通文件的内部符号链接。
        # 不可把目录、外部文件或指向私有区的别名复制进快照。
        try:
            resolved = path.resolve(strict=True)
            parts = resolved.relative_to(root).parts
            if resolved.is_file() and not _SKIP(directory, parts):
                continue
        except (FileNotFoundError, NotADirectoryError, ValueError, RuntimeError):
            pass
        skip.add(name)
    return skip


def _file_map(d: Path, *, source: Optional[bool] = None) -> Dict[str, str]:
    """只有源码分发清单折叠双模板。巡检和回收要识别客户端自行放回的旧模板。"""
    out: Dict[str, str] = {}
    if source is None:
        source = d == SKILL_ROOT
    root = d.resolve()

    def failed(error):
        out[f"<{type(error).__name__}>"] = "<unreadable>"

    for cur, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        try:
            skip = _ignored(root, cur, dirs + files, source=source)
        except OSError as error:
            failed(error)
            dirs.clear()
            continue
        dirs[:] = [name for name in dirs if name not in skip]
        for name in files:
            if name in skip:
                continue
            path = Path(cur) / name
            rel = path.relative_to(root).as_posix()
            try:
                if not path.is_file():
                    out[rel] = "<unreadable>"
                    continue
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                out[rel] = digest.hexdigest()
            except OSError:
                out[rel] = "<unreadable>"
    return dict(sorted(out.items()))


def _signature(files):
    digest = hashlib.sha256()
    for rel, checksum in files.items():
        digest.update(f"{rel}|{checksum}\n".encode("utf-8", "replace"))
    return digest.hexdigest()


def _dir_signature(d: Path) -> str:
    return _signature(_file_map(d))[:16]


def _private_drift(snapshot: Path) -> List[str]:
    """比对快照私有区的链接身份，不读任何凭据内容。"""
    missing = []
    origin, shared = SKILL_ROOT / ".evolution", snapshot / ".evolution"
    if _is_link(origin) or (origin.exists() and not origin.is_dir()):
        missing.append(".evolution(真源目录异常)")
    elif origin.exists() and not shared.is_dir():
        missing.append(".evolution(快照里不可达)")
    elif (origin.exists() or os.path.lexists(shared)) and not _points_to(shared, origin):
        missing.append(".evolution(未指向真源)")
    if _is_link(snapshot / "config") or _is_link(SKILL_ROOT / "config"):
        missing.append("config(真源或快照配置目录是链接)")
        return missing
    for rel in SECRET_FILES:
        src, dest = SKILL_ROOT / rel, snapshot / rel
        if not (os.path.lexists(src) or os.path.lexists(dest)):
            continue
        try:
            if not _is_link(dest) and not _is_link(src) and src.is_file() and dest.samefile(src):
                continue
        except OSError:
            pass
        missing.append(f"{rel}(旧布局硬链接不一致)")
    return missing


def _deployment_guidance(rows):
    """用已检查的结果给出下一步，避免把尚未连接误报为已安装并通过。"""
    invalid = any(row.get("invalid_record") for row in rows)
    if invalid:
        print("[!] 部署记录无法核验，不能自动恢复。先关闭客户端，核对记录文件的读取权限。")
        print("    请保留入口、同级部署记录和上次切换的临时目录。备份时不要递归进入 .evolution 链接。")
        print("    如有与该目录对应的完整备份，核对后恢复，再运行 python scripts/wizard_setup.py --check-deploy。")
    for row in rows:
        if row.get("unmanaged") and "link" in row.get("record_issues", {}):
            target = Path(row["path"])
            print(f"[!] {row['name']} 的链接记录不符，先退出客户端，确认入口指向源码目录下的 .dist/snapshot。")
            print(f"    确认无误后，将 {_metadata(target)} 移到 skills 目录外备份，保留原链接。")
            print(f"    从源码目录复核：python scripts/wizard_setup.py --check-deploy --agent {_agent_key(target.parent)}")
    if any({"snapshot", "copy"}.intersection(r.get("record_issues", {})) for r in rows):
        print("[!] 请先核对部署目录并备份本地改动，再预演更新。")
    local = [r for r in rows if r.get("local_vault") and r["status"] != "ok"]
    if local:
        print("[!] 独立副本含本机私有区，需要手动刷新。退出客户端后，将整个副本和相邻的 "
              ".auto-skills.autoskills.json 一起移到同盘 skills 目录之外备份。")
        key = _agent_key(Path(local[0]["path"]).parent)
        print(f"    从源码目录预演新副本：python scripts/wizard_setup.py --connect-agents --agent {key} --dry-run")
        print("    核对后去掉 --dry-run 执行。确认新副本可用，再从备份恢复本机 .evolution 和自定义资料。")
    if not invalid and any(r["status"] in ("stale", "leaked", "broken")
                           and not r.get("unmanaged") and not r.get("local_vault") for r in rows):
        print("[i] 从源码目录预演修复：python scripts/wizard_setup.py --deploy --dry-run")
        print("    核对目标后运行 python scripts/wizard_setup.py --deploy，再用 --check-deploy 复核。")
    available = [Path(r["path"]).parent for r in rows
                 if r["status"] == "missing" and Path(r["path"]).parent.is_dir()]
    if available:
        key = _agent_key(available[0])
        print(f"[i] 首次连接可先预演：python scripts/wizard_setup.py --link --dry-run --agent {key}")
        print("    需要多个入口时可重复 --agent。核对后去掉 --dry-run 执行。")
    elif rows and all(r["status"] == "missing" for r in rows):
        print("[i] 未检测到这些客户端的技能目录。请确认安装位置后再连接。")


def _shared_notice():
    print("[i] 重建共享快照会同时更新所有指向它的客户端。")


def _deployment_diff(source, target):
    missing = sorted(source.keys() - target.keys())
    extra = sorted(target.keys() - source.keys())
    changed = sorted(k for k in source.keys() & target.keys()
                     if source[k] != target[k] or source[k] == "<unreadable>")
    return missing, extra, changed


def _record_issue(target, checksum):
    """记录描述的是上次交付的实物。旧版无记录，首次升级失败后也可能只留下空记录。"""
    data = _record(target)
    if "id" not in data or data.get("pending"):
        return None
    if data["id"] != _identity(target):
        return "id"
    if data["checksum"] != checksum:
        return "checksum"
    return None


def _record_detail(row):
    labels = {"snapshot": "共享快照", "copy": "独立副本", "link": "客户端链接"}
    details = []
    for kind, issue in row.get("record_issues", {}).items():
        field = "入口身份" if issue == "id" else ("链接类型" if kind == "link" else "内容校验值")
        details.append(f"  {labels[kind]}部署记录与当前{field}不符")
    return "".join(details)


def _inspect_entry(name, target, src_files, src_sig, checked):
    row = {"name": name, "path": str(target)}
    if issue := _recovery_issue(target):
        return dict(row, status="broken", **issue)
    # lstat 区分不存在、断链与权限不足。exists/lexists 会把后两种情况误报为未部署。
    try:
        target.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return dict(row, status="missing")
    if _is_link(target):
        expected = SKILL_ROOT / ".dist" / "snapshot"
        issue = _recovery_issue(expected)
        # 正确指向快照的入口仍可定位到具体的损坏记录。_foreign_link 的发布预检会拒绝它。
        if issue and _points_to(target, expected):
            return dict(row, status="broken", **issue)
        if _foreign_link(target):
            return dict(row, status="stale", unmanaged=True, missing=[], changed=[], extra=[])
        if issue:
            return dict(row, status="broken", **issue)
        if not target.exists() or not (target / "SKILL.md").exists():
            return dict(row, status="broken")
        # 多个入口通常共用同一份快照。每次巡检只散列一次，也核验私有区身份。
        resolved = target.resolve(strict=True)
        if _is_link(expected.parent) or _is_link(expected) or resolved != expected.resolve():
            row["link_wrong_target"] = str(resolved)
        if resolved not in checked:
            files = _file_map(resolved)
            issue = None if "link_wrong_target" in row else _record_issue(expected, _signature(files))
            checked[resolved] = files, _private_drift(resolved), issue
        snap_files, private, snapshot_issue = checked[resolved]
        missing, extra, changed = _deployment_diff(src_files, snap_files)
        missing.extend(private)
        # 链接记录只标识链接本身，更新共享快照不会改变链接 ID，也不应给它写内容摘要。
        link_issue = _record_issue(target, None)
        if link_issue:
            row["record_issues"] = {"link": link_issue}
            # 错指另一份已识别旧安装的链接仍可按原流程重建并备份。
            # 正确链接本身不会随快照重建，异常记录需单独核对。
            if "link_wrong_target" not in row:
                row["unmanaged"] = True
        if snapshot_issue:
            row.setdefault("record_issues", {})["snapshot"] = snapshot_issue
        if missing or changed or extra or row.get("link_wrong_target") or row.get("record_issues"):
            return dict(row, status="stale", missing=missing, changed=changed, extra=extra)
        return dict(row, status="linked")

    linked_config = _is_link(target / "config")
    leaked = [] if linked_config else [rel for rel in SECRET_FILES if (target / rel).exists()]
    try:
        if _preflight_host(target, inspect_only=True):
            row["local_vault"] = True
    except (ValueError, RuntimeError):
        return dict(row, status="leaked" if leaked else "stale", unmanaged=True,
                    leaked=leaked, missing=[], changed=[], extra=[])
    tgt_files = _file_map(target)
    missing, extra, changed = _deployment_diff(src_files, tgt_files)
    signature = _signature(tgt_files)
    issue = _record_issue(target, signature)
    if issue:
        row["record_issues"] = {"copy": issue}
    # 内容同步时也不能忽略实物副本中的凭据。
    status = "leaked" if leaked else ("stale" if missing or extra or changed or issue else "ok")
    return dict(row, status=status, src_sig=src_sig, tgt_sig=signature[:16],
                leaked=leaked, missing=missing, extra=extra, changed=changed)


def check_deployment(verbose: bool = True, suppress_ok: bool = False,
                     agent_names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """检查各 harness 根下的 auto-skills 副本是否与源同步。

    存在的理由：connect_agents 只在首次向导时跑一次，仓库之后每次提交
    都不会再分发——实测 6 个副本全部落后一个功能（缺 discover_skill_roots
    动态根发现），而没有任何机制会报出来。
    """
    src_files = _file_map(SKILL_ROOT)
    src_sig = _signature(src_files)[:16]
    checked = {}
    rows = []
    for name, p in _selected(agent_names):
        target = p / "auto-skills"
        try:
            row = _inspect_entry(name, target, src_files, src_sig, checked)
        except (OSError, RuntimeError) as error:
            # 一个宿主不可读时仍报告其余宿主，同时禁止自动接管问题入口。
            row = {"name": name, "path": str(target), "status": "broken",
                   "unmanaged": True, "inaccessible": type(error).__name__}
        rows.append(row)
    if verbose:
        icon = {"ok": "🟢 同步", "stale": "🟡 陈旧", "leaked": "🔴 含凭据",
                "missing": "⚪ 未部署", "linked": "🔗 链接快照",
                "broken": "💔 链接失效"}
        print(f"\n{'目标':<26} 状态")
        print("-" * 62)
        for r in rows:
            detail = ""
            if r.get("invalid_record"):
                print(f"  {r['name']:<24} 🔴 部署记录异常  {r['invalid_record']}")
                continue
            if r.get("pending"):
                print(f"  {r['name']:<24} 🟡 上次发布中断，需先恢复")
                continue
            if r.get("inaccessible"):
                detail = f"  无法读取入口（{r['inaccessible']}），请核对路径和读取权限 {r['path']}"
            elif r.get("unmanaged") and not r.get("record_issues"):
                detail = f"  未连接，无法确认归属，不可覆盖。请先核对 {r['path']}"
            elif r["status"] == "stale":
                if r.get("link_wrong_target"):
                    detail = f"  链接指向 {r['link_wrong_target']}，不是分发快照"
                    _n_drift = (len(r.get("missing") or []) + len(r.get("extra") or [])
                                + len(r.get("changed") or []))
                    if _n_drift:
                        detail += f"；另有 {_n_drift} 处内容差异"
                else:
                    parts = []
                    if r.get("missing"):
                        parts.append(f"缺 {len(r['missing'])}")
                    if r.get("extra"):
                        parts.append(f"多 {len(r['extra'])}")
                    if r.get("changed"):
                        parts.append(f"异 {len(r['changed'])}")
                    detail = "  " + " / ".join(parts)
                    sample = (r.get("changed") or r.get("missing") or [])[:2]
                    if sample:
                        detail += f"  如 {', '.join(sample)}"
            elif r["status"] == "linked":
                detail = "  与快照同一份内容"
            elif r["status"] == "broken":
                detail = "  链接目标不存在或缺少 SKILL.md"
            elif r.get("leaked"):
                detail = f"  泄漏={r['leaked']}"
            if r.get("local_vault"):
                detail += "  独立副本含本机私有区，自动更新时保留"
            detail += _record_detail(r)
            print(f"  {r['name']:<24} {icon[r['status']]}{detail}")
        bad = [r for r in rows if r["status"] in ("stale", "leaked", "broken")]
        if bad:
            unknown = sum(bool(r.get("unmanaged")) for r in bad)
            if unknown:
                print(f"\n[!] {unknown} 个入口无法确认归属，不自动覆盖")
        elif suppress_ok:
            # 调用方还有别的失败（修复/分发/快照错误）。此时绝不能打 [OK]：
            # 同一段输出里「[!] 失败」与「[OK] 全部一致」并存时，用户只会看到
            # 最后那行 [OK]（agy 第 72 轮实测）。
            print("\n[!] 上方存在失败项，本次尚未通过。")
        elif not any(r["status"] != "missing" for r in rows):
            print("\n[i] 尚无已部署入口，未检查到可复用的快照或副本。")
        else:
            n_link = sum(r["status"] == "linked" for r in rows)
            n_copy = sum(r["status"] == "ok" for r in rows)
            print(f"\n[OK] 已部署的入口校验通过，共享链接 {n_link} 个，独立副本 {n_copy} 个。")
        _deployment_guidance(rows)
    return rows


def deploy_agents(agent_names: Optional[List[str]] = None) -> Dict[str, Any]:
    """把仓库当前内容重新分发到各 harness 技能目录（**仅副本形态**）。

    链接形态的根由 build_dist() + link_agents() 负责，不要在这里处理：
    链接的目标就是快照目录，对它跑 robocopy 会把真源内容（含 agent_word/
    等被排除的运行时产物）镜像回快照。
    """
    result = connect_agents(agent_names=agent_names, copies_only=True)
    purged = purge_deployed_secrets(agent_names=agent_names)
    return {"connected": result, "purged": purged}


def _identity(path: Path):
    """使用入口本身的文件 ID。不可跟随失效的 junction 去取其目标身份。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not info.st_ino:
        raise _DeploymentError(f"无法确认部署对象身份 {path.name}")
    return [info.st_dev, info.st_ino]


def _windows_file_id(path):
    """用原生卷序列号和文件 ID 核验不同 Python 版本生成的部署记录。"""
    import ctypes as c
    from ctypes import wintypes as w

    kernel = c.WinDLL("kernel32", use_last_error=True)
    open_path = kernel.CreateFileW
    open_path.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    open_path.restype = w.HANDLE
    get_id = kernel.GetFileInformationByHandleEx
    get_id.argtypes = (w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
    get_id.restype = w.BOOL
    close = kernel.CloseHandle
    close.argtypes = (w.HANDLE,)
    close.restype = w.BOOL
    # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT，不跟随目录链接。
    handle = open_path(str(path), 0, 7, None, 3, 0x02200000, None)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        # FileIdInfo = 18，FILE_ID_INFO 由 64 位卷序列号和 128 位文件 ID 组成。
        info = (c.c_uint64 * 3)()
        if not get_id(handle, 18, c.byref(info), c.sizeof(info)):
            raise c.WinError(c.get_last_error())
        return [info[0], info[1] | (info[2] << 64)]
    finally:
        close(handle)



def _same_record_parent(data, parent, current):
    """换用不同 Python 解释器时，在内存中统一 Windows 卷编号，不改动源记录。"""
    previous = data["parent"]
    if previous == current:
        return True
    if os.name != "nt" or not current or previous[1] != current[1]:
        return False
    # Python 3.10/3.11 的 st_dev 在 NTFS 上只提供卷序列号的低 32 位。
    # 不可对所有设备 ID 取模，否则不同卷的高位差异也会被掩盖。
    narrow, wide = sorted((previous[0], current[0]))
    if narrow != (wide & 0xFFFFFFFF) or _windows_file_id(parent) != [wide, current[1]]:
        return False
    pending = data.get("pending", {})
    entries = [previous, data.get("id"), pending.get("old"), pending.get("new")]
    if any(entry and entry[0] != previous[0] for entry in entries):
        return False
    for entry in entries:
        if entry:
            entry[0] = current[0]
    return True


def _metadata(target):
    return target.with_name(f".{target.name}.autoskills.json")


def _record(target):
    """只信任当前物理父目录的部署记录，拒绝其他目录拷来的记录和异常字段。"""
    path = _metadata(target)
    empty = {"version": 1, "target": target.name, "parent": _identity(target.parent)}
    if not os.path.lexists(path):
        return empty
    info = path.lstat()
    if (_is_link(path) or not stat.S_ISREG(info.st_mode) or info.st_size > 4096
            or info.st_nlink != 1):
        raise _DeploymentError(f"无法确认部署记录 {path.name}")
    try:
        data = strict_json_load(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as error:
        raise _DeploymentError(f"部署记录损坏，保留原文件 {path.name}") from error

    def valid_id(value):
        return (isinstance(value, list) and len(value) == 2 and bool(value[1])
                and all(type(number) is int and number >= 0 for number in value))

    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or not valid_id(data.get("parent")) or data.get("version") != empty["version"]
            or data.get("target") != target.name
            or set(data) - {"version", "target", "parent", "id", "checksum", "pending"}
            or ("id" in data) != ("checksum" in data)
            or ("id" in data and not valid_id(data["id"]))):
        raise _DeploymentError(f"部署记录与目录身份不符 {path.name}")
    checksum = data.get("checksum")
    if checksum is not None and (not isinstance(checksum, str) or len(checksum) != 64
                                 or not all(c in "0123456789abcdef" for c in checksum)):
        raise _DeploymentError(f"部署校验值异常 {path.name}")
    if "pending" in data:
        change = data["pending"]
        required = {"token", "old", "new", "kind"}
        if (not isinstance(change, dict) or not required <= set(change) <= required | {"checksum"}
                or not valid_id(change["new"]) or change["old"] == change["new"]
                or (change["old"] is not None and not valid_id(change["old"]))
                or change["kind"] not in ("link", "copy")):
            raise _DeploymentError(f"部署恢复记录异常 {path.name}")
        pending_hash = change.get("checksum")
        if pending_hash is not None and (not isinstance(pending_hash, str) or len(pending_hash) != 64
                                         or not all(c in "0123456789abcdef" for c in pending_hash)):
            raise _DeploymentError("部署候选校验值不合法")
        try:
            _slots(target, change["token"])
        except ValueError as error:
            raise _DeploymentError(f"部署恢复标识不合法，保留原记录 {path.name}") from error
    if not _same_record_parent(data, target.parent, empty["parent"]):
        raise _DeploymentError(f"部署记录与目录身份不符 {path.name}")
    return data


def _recovery_issue(target):
    """仅有合法 pending 记录时可自动恢复，其他异常需保留现场。"""
    path = _metadata(target)
    if not os.path.lexists(path):
        return {}
    try:
        if not _is_link(target.parent):
            return {"pending": True} if _record(target).get("pending") else {}
    except (OSError, RuntimeError, ValueError):
        pass
    return {"invalid_record": str(path), "unmanaged": True}


def _needs_recovery(target):
    return bool(_recovery_issue(target))


def _retry_sharing(operation):
    """Windows 读者短暂打开文件会阻止更名。每次重试均重新核验目标身份。"""
    if os.name != "nt":
        return operation()
    until = time.monotonic() + 0.8
    delay = 0.01
    while True:
        try:
            return operation()
        except OSError as error:
            left = until - time.monotonic()
            if getattr(error, "winerror", None) not in (5, 32, 33):
                raise
            if left <= 0:
                raise _DeploymentError(
                    f"请将终端和 IDE 的工作目录切回源码目录，关闭占用文件的程序并核对写入权限后"
                    f"重试原命令（{type(error).__name__} {error.winerror}）"
                ) from error
            time.sleep(min(delay, left))
            delay = min(0.1, delay * 2)


def _write_record(target, data, *, expected):
    if _is_link(target.parent) or _identity(target.parent) != data["parent"]:
        raise _DeploymentError("部署记录父目录已变化")
    path = _metadata(target)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    stream = tmp.open("x", encoding="utf-8")
    token = _identity(tmp)

    def publish():
        if (_is_link(target.parent) or _identity(target.parent) != data["parent"]
                or _identity(tmp) != token or _record(target) != expected):
            raise _DeploymentError(f"部署记录在写入期间发生变化 {path.name}")
        os.replace(tmp, path)

    try:
        with stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        # 构建期间的非协作写者也可能更换记录。不能覆盖用户刚放入的同名文件。
        _retry_sharing(publish)
    finally:
        if _identity(tmp) == token:
            tmp.unlink(missing_ok=True)


def _slots(target, token):
    # 恢复记录不接受任何磁盘路径。临时目录名必须由当前目标和事务 ID 导出。
    if (not isinstance(token, str) or len(token) != 32
            or any(c not in "0123456789abcdef" for c in token)):
        raise ValueError("部署恢复标识不合法")
    return tuple(target.with_name(f".{target.name}.{part}-{token}") for part in ("stage", "previous"))


def _move(src: Path, dst: Path, expected):
    def move():
        if (not expected or src.parent != dst.parent or _is_link(src.parent)
                or _identity(src) != expected or os.path.lexists(dst)):
            raise _DeploymentError(f"部署目标已变化，保留现场 {src.name} → {dst.name}")
        src.rename(dst)

    _retry_sharing(move)


def _remove_owned(path: Path, expected, parent: Path):
    """仅删除本次创建或核实过的对象。绝不递归进入链接，尤其是 .evolution。"""
    if not expected or path.parent != parent or _is_link(parent) or _identity(path) != expected:
        raise _DeploymentError(f"拒绝清理无法确认的路径 {path.name}")
    if _is_link(path):
        if path.is_symlink():
            path.unlink()
        else:
            path.rmdir()
        return
    if not path.is_dir():
        path.unlink()
        return
    if path.name.casefold() == ".evolution":
        raise _DeploymentError("拒绝递归清理物理私有区")
    for child in path.iterdir():
        _remove_owned(child, _identity(child), path)
    path.rmdir()


def _recover(target, data):
    """只按目录 ID 回到上一版本。中断后新增的资料或被替换的临时入口原样保留。"""
    change = data.get("pending")
    if change is None:
        return
    stage, previous = _slots(target, change["token"])
    old, new = change["old"], change["new"]
    current, staged, saved = _identity(target), _identity(stage), _identity(previous)
    if current == new and saved == old and staged is None:
        _move(target, stage, new)
        current, staged = None, new
    if old and current is None and saved == old:
        # 候选缺失或被其他目录占据也不影响已确认的旧版本归位。
        # 不会覆盖已被其他程序占用的正式入口。
        _move(previous, target, old)
        current, saved = old, None
    if current != old or saved is not None:
        raise _DeploymentError(f"部署现场变化，保留恢复记录和已有入口 {target.name}")
    restored = {key: value for key, value in data.items() if key != "pending"}
    _write_record(target, restored, expected=data)
    del data["pending"]
    if staged is None:
        return
    candidate = {"target": target.name, "id": new, "checksum": change.get("checksum")}
    if staged == new and "checksum" in change and _disposable(stage, candidate):
        _remove_owned(stage, new, target.parent)
    else:
        print_text(f"  [i] 候选内容已变化或未能核验，原样保留在 {stage}")


@contextmanager
def _locked_destination(target):
    """锁与两次重命名都位于目标的物理父目录，进程崩溃后内核会释放锁。"""
    _require_source()
    snapshot = SKILL_ROOT / ".dist" / "snapshot"
    if target == snapshot:
        _preflight_snapshot(target)
        target.parent.mkdir(exist_ok=True)
    elif any(target == host / "auto-skills" for _, host in KNOWN_AGENT_PATHS):
        _preflight_host(target)
    else:
        raise _DeploymentError("目标不在已知部署范围内")
    owner = _identity(target.parent)
    _preflight_guard(target)
    with file_lock(target, timeout=60):
        if _identity(target.parent) != owner or _is_link(target.parent):
            raise _DeploymentError("部署目录在等待期间变化")
        yield


@contextmanager
def _destination(target):
    with _locked_destination(target):
        data = _record(target)
        _recover(target, data)
        if target == SKILL_ROOT / ".dist" / "snapshot" and _is_link(target):
            raise _DeploymentError("快照目录自身不能是链接")
        if os.path.lexists(target) and not _is_link(target) and not target.is_dir():
            raise _DeploymentError(f"目标是已有文件，拒绝覆盖 {target.name}")
        yield data


@contextmanager
def _deployment_transaction(mode):
    """从计划到复核共用发布锁，避免把另一进程的切换窗口误报为破损。

    先锁共享快照，再按固定顺序锁已确认的副本。内部发布与恢复会重入同一把锁。
    缺失、已卸载、未知或未选中的入口不能因为预检而被创建或改写。
    """
    snapshot = SKILL_ROOT / ".dist" / "snapshot"
    shared = mode != "copy" and _needs_recovery(snapshot)
    copies = []
    for _, host in _selected(None):
        target = host / "auto-skills"
        if not host.is_dir():
            continue
        try:
            if _is_link(target):
                if mode != "copy" and not _foreign_link(target):
                    shared = True
            elif mode != "link" and (os.path.lexists(target) or _needs_recovery(target)):
                _preflight_host(target)
                copies.append(target)
        except (OSError, RuntimeError, ValueError):
            # 交给逐入口巡检报告，不能在归属不明的目录里放置锁文件。
            continue
    with ExitStack() as locks:
        if shared:
            locks.enter_context(_locked_destination(snapshot))
        for target in sorted(copies):
            locks.enter_context(_locked_destination(target))
        yield


def _recover_deployment(mode):
    targets = [host / "auto-skills" for _, host in _selected(None)]
    if mode != "copy":
        targets.insert(0, SKILL_ROOT / ".dist" / "snapshot")
    for target in targets:
        if _is_link(target.parent) or not os.path.lexists(_metadata(target)):
            continue
        change = _record(target).get("pending")
        if not change:
            continue
        if mode != "auto" and change.get("kind") != mode:
            raise _DeploymentError(f"{target.name} 有未完成的其他类型部署，请使用默认模式恢复")
        with _destination(target):
            pass


def _preflight_guard(target):
    guard = target.with_name(f".{target.name}.autoskills.guard")
    if _is_link(guard) or _is_link(target.parent):
        raise _DeploymentError(f"部署目录或锁文件为链接 {guard.name}")
    if os.path.lexists(guard):
        info = guard.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 0:
            raise _DeploymentError(f"部署锁路径被其他文件占用 {guard.name}")


def _preflight_snapshot(target):
    """只读核对快照路径，未知目录和链接在创建锁文件前就应停止。"""
    if _is_link(SKILL_ROOT) or _is_link(target.parent) or _is_link(target):
        raise _DeploymentError("快照根、.dist 和快照目录自身不能是链接")
    if target.parent.exists() and not target.parent.is_dir():
        raise _DeploymentError(".dist 不是目录")
    _preflight_guard(target)
    data = _record(target)
    if not data.get("pending"):
        _safe_to_replace(target, data)
    return data


def _preflight_host(target, *, inspect_only=False):
    """返回是否为有本机私有区的已登记副本。允许只读核对，禁止自动替换。"""
    _safe_host(target.parent)
    _preflight_guard(target)
    data = _record(target)
    if not data.get("pending"):
        vault = target / ".evolution"
        if (data.get("checksum") and data.get("id") == _identity(target)
                and not _is_link(target) and not _is_link(vault) and vault.is_dir()
                and not _is_link(target / "config") and not os.path.lexists(target / ".git")
                and not os.path.lexists(target / ".dist") and _known_install(target, data)):
            if inspect_only:
                return True
            raise _DeploymentError(f"独立副本含本机私有区，不能自动覆盖。请先备份再手动刷新 {target.name}")
        _safe_to_replace(target, data)
    return False


def _safe_to_replace(target, data):
    """只处理本工具的目录。现有用户文件、独立真源和未知目录一律原地保留。"""
    if _is_link(target) or not target.exists():
        return
    if not target.is_dir():
        raise _DeploymentError(f"目标是已有文件，拒绝覆盖 {target.name}")
    if target.name == "snapshot":
        if not _known_payload(target, data):
            raise _DeploymentError(f"无法确认旧快照 {target.name}")
        return
    if (_is_link(target / "config") or os.path.lexists(target / ".git")
            or os.path.lexists(target / ".evolution") or os.path.lexists(target / ".dist")):
        raise _DeploymentError(f"宿主目标是独立安装或含本地数据，拒绝替换 {target.name}")
    if not _known_install(target, data):
        raise _DeploymentError(f"无法确认旧副本，保留现有目录 {target.name}")


def _generated_bytecode(root, path):
    """只回收当前解释器为同目录源码生成的标准缓存，缓存里的其他资料保留。"""
    if path.name == "__pycache__":
        return path.is_dir()
    if path.parent.name != "__pycache__" or not path.name.endswith(".pyc") or not path.is_file():
        return False
    try:
        source = Path(importlib.util.source_from_cache(str(path)))
        if not source.is_relative_to(root) or _is_link(source) or not source.is_file():
            return False
        with path.open("rb") as stream:
            return stream.read(4) == importlib.util.MAGIC_NUMBER
    except (OSError, NotImplementedError, ValueError):
        return False


def _expected_layout(root, *, snapshot, allow_cache=False):
    """候选中即便出现了巡检会忽略的文件，也必须拒绝发布。"""
    def failed(error):
        raise error

    for cur, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        for name in dirs + files:
            path = Path(cur) / name
            if snapshot and path == root / ".evolution" and _points_to(path, SKILL_ROOT / ".evolution"):
                if name in dirs:
                    dirs.remove(name)
                continue
            if _is_link(path):
                return False
            if snapshot and path.relative_to(root).as_posix() in SECRET_FILES:
                # 同名文件可能是用户后来加入的资料，也可能在凭据换代后已分离。
                # 只有真源仍保有同一个物理文件时，旧快照里的入口才可安全回收。
                original = SKILL_ROOT / path.relative_to(root)
                if (_is_link(original.parent) or _is_link(original) or not original.is_file()
                        or not path.is_file() or not path.samefile(original)):
                    return False
                continue
            if allow_cache and "__pycache__" in path.relative_to(root).parts:
                if not _generated_bytecode(root, path):
                    return False
                continue
            if _SKIP(cur, [name]):
                return False
    return True


def _disposable(previous, data):
    """仅回收由本工具发布且内容未被修改的旧目录。其余保留供人工核对。"""
    if _is_link(previous):
        # 旧版显式重链可能接管错误的文件/目录链接。保留原链接以便手动恢复。
        return _points_to(previous, SKILL_ROOT / ".dist" / "snapshot") and not _foreign_link(previous)
    if data.get("id") != _identity(previous) or not data.get("checksum"):
        return False
    return (_expected_layout(previous, snapshot=data["target"] == "snapshot", allow_cache=True)
            and _signature(_file_map(previous)) == data["checksum"])


def _publish(target, data, prepare, verify, *, link=False, verify_previous=None,
             keep_previous=False) -> Optional[str]:
    """先在同盘构建、校验，再短暂切换入口。返回值只报告提交后的旧副本清理问题。"""
    _safe_to_replace(target, data)
    old = _identity(target)
    token = uuid.uuid4().hex
    stage, previous = _slots(target, token)
    if os.path.lexists(stage) or os.path.lexists(previous):
        raise FileExistsError("部署临时路径冲突")
    created = None
    pending = False
    try:
        if not link:
            stage.mkdir()
            created = _identity(stage)
        prepare(stage)
        if link:
            created = _identity(stage)
        checksum = verify(stage)
        if (not created or created != _identity(stage) or _identity(target) != old
                or _identity(target.parent) != data["parent"] or _record(target) != data):
            raise _DeploymentError("构建期间部署目录或记录发生变化")
        if verify_previous:
            verify_previous(target)
        kind = "link" if link or target.name == "snapshot" else "copy"
        marker = dict(data, pending={"token": token, "old": old, "new": created,
                                     "kind": kind, "checksum": checksum})
        _write_record(target, marker, expected=data)
        pending = True
        try:
            if old:
                _move(target, previous, old)
            _move(stage, target, created)
            if _identity(target) != created or verify(target) != checksum:
                raise _DeploymentError("发布后复核失败")
            if verify_previous:
                verify_previous(previous)
            _write_record(target, dict(data, id=created, checksum=checksum), expected=marker)
        except BaseException:
            _recover(target, marker)
            raise
    finally:
        if not pending and created and _identity(stage) == created:
            _remove_owned(stage, created, target.parent)
    if old:
        try:
            if (target.name == "auto-skills" and not _is_link(previous)
                    and _identity(previous) == old):
                _safe_to_replace(previous, data)
                # 后续对现役入口的巡检会重置 PURGE_FAILURES。旧版问题须单独返回给本次发布，
                # 不重扫历次备份，也不能因清理失败回滚已提交的新入口。
                failures = []
                try:
                    _purge_copy(previous, "旧副本", verbose=False, failures=failures)
                except (OSError, _DeploymentError) as error:
                    failures.append(_deployment_error(error))
                if failures:
                    return (f"新版已发布，旧副本凭据清除失败。请核对该客户端 skills 目录中的 "
                            f"{previous.name}，仅手动清除确认残留的普通凭据文件，勿跟随链接。"
                            + "；".join(failures))
            if keep_previous and target.name == "snapshot" and not link:
                print_text(f"  [i] 已按要求保留上一个共享快照 {previous.name}")
            elif _disposable(previous, data):
                _remove_owned(previous, old, target.parent)
            else:
                print_text(f"  [i] 保留旧版未受管数据 {previous}")
        except (OSError, RuntimeError) as error:
            print_text(f"  [!] 新版已发布，旧版保留在 {previous}（{_deployment_error(error)}）")


def _make_dir_link(link: Path, dest: Path):
    if os.name == "nt":
        # 原生 API 不解释 %变量% 或 & 等 shell 特殊字符，创建 Junction 无需管理员权限。
        import _winapi
        create = getattr(_winapi, "CreateJunction", None)
        if create is not None:
            create(str(dest), str(link))
        else:
            link.symlink_to(dest, target_is_directory=True)
    else:
        link.symlink_to(dest, target_is_directory=True)


def _copy_tree(stage: Path):
    source = SKILL_ROOT.resolve()
    shutil.copytree(source, stage, dirs_exist_ok=True, ignore=partial(_ignored, source, source=True))


def _prepare_snapshot(stage: Path):
    _copy_tree(stage)
    origin = SKILL_ROOT / ".evolution"
    if not (stage / "SKILL.md").is_file():
        raise _DeploymentError("分发内容缺少 SKILL.md")
    # Windows 原生 Junction 需要已存在的目标。冷安装只补空目录，既有目录不改动。
    if not os.path.lexists(origin):
        origin.mkdir(mode=0o700, exist_ok=True)
    if _is_link(origin) or not origin.is_dir():
        raise _DeploymentError("真源 .evolution 必须是普通目录")
    try:
        _make_dir_link(stage / ".evolution", origin)
    except Exception as error:
        raise _DeploymentError(f"快照 .evolution 未能指回真源，{_deployment_error(error)}") from error
    # 兼容旧布局。新安装的凭据只在真源 .evolution 下，不进入复制流程。
    if _is_link(SKILL_ROOT / "config"):
        raise _DeploymentError("真源 config 是目录链接")
    for rel in SECRET_FILES:
        src, dest = SKILL_ROOT / rel, stage / rel
        if not os.path.lexists(src):
            continue
        if _is_link(src) or not src.is_file():
            raise _DeploymentError(f"旧布局凭据不是普通文件 {rel}")
        dest.parent.mkdir(exist_ok=True)
        os.link(src, dest)


def _verify_payload(path, expected, *, snapshot):
    if _is_link(path) or not (path / "SKILL.md").is_file():
        raise _DeploymentError("分发内容缺少 SKILL.md")
    if snapshot:
        if not _points_to(path / ".evolution", SKILL_ROOT / ".evolution"):
            raise _DeploymentError("快照 .evolution 没有指回真源")
        issues = _private_drift(path)
        if issues:
            raise _DeploymentError(f"快照链接校验失败 {issues}")
    elif any(os.path.lexists(path / rel) for rel in (*SECRET_FILES, ".evolution")):
        raise _DeploymentError("副本混入私有文件")
    if path.name.startswith("."):
        if not _expected_layout(path, snapshot=snapshot):
            raise _DeploymentError("分发候选混入运行期文件或未授权链接")
        if _file_map(SKILL_ROOT) != expected:
            raise _DeploymentError("构建期间真源发生变化，请重试")
    actual = _file_map(path)
    if "<unreadable>" in expected.values() or actual != expected:
        raise _DeploymentError("分发内容校验与真源不一致")
    return _signature(actual)


def build_dist(*, keep_previous: bool = False) -> Path:
    """构建一份已校验快照。失败计入 CLI 退出码，保留既有宿主入口。"""
    target = SKILL_ROOT / ".dist" / "snapshot"
    BUILD_DIST_WARNINGS.clear()
    try:
        with _destination(target) as data:
            _template_notice()
            expected = _file_map(SKILL_ROOT)
            verify = partial(_verify_payload, expected=expected, snapshot=True)
            _publish(target, data, _prepare_snapshot, verify, keep_previous=keep_previous)
    except Exception as error:
        detail = _deployment_error(error)
        BUILD_DIST_WARNINGS.append(detail)
        print(f"  [!] 快照构建或切换失败，未确认发布: {detail}", file=sys.stderr)
    return target


def _verify_link(link, snapshot):
    if not _points_to(link, snapshot) or not (link / "SKILL.md").is_file():
        raise _DeploymentError("链接未指向可用的分发快照")
    return None


class _LinkUnavailable(OSError):
    pass


def _prepare_link(link, snapshot):
    try:
        _make_dir_link(link, snapshot)
    except (OSError, NotImplementedError) as error:
        raise _LinkUnavailable from error


def link_agents(agent_names: Optional[List[str]] = None, mode: str = "auto", *,
                snapshot: Optional[Path] = None) -> Dict[str, Any]:
    """在目标同级预建链接。限定修复模式只能替换现存链接，不能新接入其他宿主。"""
    result = {"linked": [], "copied": [], "skipped": [], "errors": []}
    selected = _selected(agent_names)
    repairing = snapshot is not None
    if not repairing:
        BUILD_DIST_WARNINGS.clear()
    todo = []
    for name, host in selected:
        if not host.is_dir() or (mode == "copy" and _is_link(host / "auto-skills")):
            result["skipped"].append(name)
        else:
            try:
                _preflight_host(host / "auto-skills")
            except (OSError, RuntimeError, ValueError) as error:
                result["errors"].append(f"{name}: {_deployment_error(error)}")
                continue
            todo.append((name, host))
    if not todo:
        return result
    if mode == "copy":
        if not _copy_config_ready():
            result["errors"].append("连接配置不可用，未更新独立副本")
            return result
        _template_notice()
        before = len(CONNECT_FAILURES)
        result["copied"] = connect_agents([name for name, _ in todo], copies_only=True)
        result["errors"].extend(CONNECT_FAILURES[before:])
        return result
    if not repairing:
        snapshot = build_dist()
    if BUILD_DIST_WARNINGS or not (snapshot / "SKILL.md").is_file():
        result["errors"].append("分发快照未就绪，保留现有入口")
        return result
    for name, host in todo:
        target = host / "auto-skills"
        try:
            warning = None
            with _destination(target) as data:
                if repairing and (not _is_link(target) or _foreign_link(target)):
                    raise _DeploymentError("待修复链接已变化，保留现有入口")
                if _points_to(target, snapshot):
                    _verify_link(target, snapshot)
                else:
                    prepare = partial(_prepare_link, snapshot=snapshot)
                    verify = partial(_verify_link, snapshot=snapshot)
                    warning = _publish(target, data, prepare, verify, link=True)
            result["linked"].append(name)
            if warning:
                result["errors"].append(f"{name}: {warning}")
            else:
                print_text(f"  [+] 已链接至分发快照: {host}")
        except _LinkUnavailable as error:
            detail = _deployment_error(error.__cause__ or error)
            if mode != "auto" or _is_link(target):
                result["errors"].append(f"{name}: 链接失败 {detail}")
                continue
            # 只有系统明确不支持链接且原入口不是链接时才允许回退。
            if not _copy_config_ready():
                result["errors"].append(f"{name}: 连接配置不可用，未回退到独立副本")
                continue
            print_text(f"  [!] 无法创建链接（{detail}），尝试复制")
            before = len(CONNECT_FAILURES)
            copied = connect_agents(agent_names=[name], copies_only=True)
            if name in copied:
                result["copied"].append(name)
                result["errors"].extend(CONNECT_FAILURES[before:])
            else:
                result["errors"].append(f"{name}: 复制回退失败")
        except Exception as error:
            result["errors"].append(f"{name}: {_deployment_error(error)}")
    return result


def unlink_agents(agent_names: Optional[List[str]] = None) -> Dict[str, Any]:
    """先建可验证的独立副本，再替换链接。复制失败时宿主仍能访问快照。"""
    result = {"copied": [], "skipped": [], "errors": []}
    _template_notice()
    for name, host in _selected(agent_names):
        target = host / "auto-skills"
        try:
            if not _is_link(target):
                result["skipped"].append(name)
                continue
            with _destination(target) as data:
                if not _is_link(target) or _foreign_link(target):
                    raise _DeploymentError("原链接已变化或无法确认归属，未替换")
                warning = _publish_copy(target, data)
            result["copied"].append(name)
            if warning:
                result["errors"].append(f"{name}: {warning}")
        except Exception as error:
            result["errors"].append(f"{name}: {_deployment_error(error)}")
    return result


def _is_junction(p: Path) -> bool:
    """判断路径是否为 Windows Junction。

    不能用 Path.is_symlink()：它对 Junction 返回 False（Junction 是
    reparse point 的一个子类型，不是 symlink）。这里直接读 Windows
    属性位 FILE_ATTRIBUTE_REPARSE_POINT(0x400)，并且要求 Path.is_symlink()
    为假，避免把普通符号链接也算进来。
    """
    try:
        if os.name != "nt":
            return False
        if Path(str(p)).is_symlink():
            return False
        st = os.lstat(str(p))
        tag = getattr(st, "st_reparse_tag", None)
        if tag:
            # 只有 symlink(0xA000000C) 与 mount point(0xA0000003) 才是「指向别处」的链接。
            # OneDrive 云端占位(0x9000xxxx)、APPEXECLINK(0x8000001b) 也带 0x400 属性位，
            # 但指向的就是它自己那份数据；误判会让部署把这些正常目录当链接跳过（agy 第 42 轮实测）。
            return tag in (0xA000000C, 0xA0000003)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except Exception:
        return False


# 本轮连接或旧副本清理失败的 Agent 名。CLI 用它决定退出码 —— 旧实现在 robocopy 失败时
# 照样打印「成功连接」并以 rc=0 退出，CI/自动化完全看不出没连上
# （agy 第 55 轮 High #8）。
CONNECT_FAILURES: List[str] = []

# 凭据清理失败（purge_deployed_secrets 删除失败）。只打印「[!] 清除失败」
# 而进程照样 rc=0 时，用户会以为凭据已清干净、其实真实密码还留在副本里
# （agy 第 75 轮）。与 CONNECT_FAILURES 同型：模块级累加、由 CLI 映射成退出码。
PURGE_FAILURES: List[str] = []
# build_dist 里「关键链接建立失败」以前只打印一行警告、返回值看不出问题，
# --deploy 因此照样 rc=0（agy 第 72 轮）。用可见的累积表把失败带进退出码。
BUILD_DIST_WARNINGS: List[str] = []


def _source_has_links() -> bool:
    """遇到目录或文件链接，改用可精确控制展开范围的 Python 路径。"""
    for cur, dirs, files in os.walk(SKILL_ROOT, followlinks=False):
        skip = _SKIP(cur, dirs + files)
        dirs[:] = [name for name in dirs if name not in skip]
        if any(_is_link(Path(cur) / n) for n in dirs + files if n not in skip):
            return True
    return False


def _copy_payload(stage):
    # 不能把 SKILL.md 加入全局 /XF，否则真正的技能入口也会被排除。
    if os.name != "nt" or _skip_legacy_template(SKILL_ROOT) or _source_has_links():
        _copy_tree(stage)
        return
    _robocopy(stage)


def _robocopy(stage):
    # 只向本轮空目录复制。绝不 /MIR 真实入口，失败/中断不会清掉旧副本或用户文件。
    # 直接获取 robocopy 的原始返回值，避免 PowerShell 把所有非零码折叠为 1。
    proc = subprocess.run(
        ["robocopy", str(SKILL_ROOT), str(stage), "/E", "/XJ",
         "/XD", *_SKIP_DIRS, *_SKIP_FILES, "/XF", *_SKIP_FILES, *_SKIP_DIRS,
         "/R:1", "/W:1", "/NP", "/NFL", "/NDL"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if proc.returncode not in range(8):
        raise _DeploymentError(f"robocopy 返回 {proc.returncode}")


def _publish_copy(target, data) -> Optional[str]:
    expected = _file_map(SKILL_ROOT)
    verify = partial(_verify_payload, expected=expected, snapshot=False)
    return _publish(target, data, _copy_payload, verify)


_PENDING_SHARED = ("共享快照正在发布或上次发布中断。请等待其他部署结束，"
                   "再从源码目录运行 python scripts/wizard_setup.py --deploy 恢复。")


def _blocked_connections(selected):
    """两次重命名之间的临时断链和已移入的未提交候选，都不能作为连接依据。"""
    snapshot = SKILL_ROOT / ".dist" / "snapshot"
    linked = [name for name, host in selected if _points_to(host / "auto-skills", snapshot)]
    if linked and _recovery_issue(snapshot).get("pending"):
        print_text(f"[!] {'、'.join(linked)}：{_PENDING_SHARED}", file=sys.stderr)
        return linked
    return []


def connect_agents(agent_names: Optional[List[str]] = None, *, copies_only=False) -> List[str]:
    """只同步命中筛选的根，既有链接保持原样。失败的根不能写成已连接。"""
    connected = []
    issue = deployment_source_issue()
    if issue:
        CONNECT_FAILURES.append(_source_hint(issue))
        return connected
    _use_source_config()
    selected = _selected(agent_names)
    if not selected:
        return connected
    if not copies_only:  # 内部副本分发已在顶层操作中提示过。
        blocked = _blocked_connections(selected)
        if blocked:
            CONNECT_FAILURES.extend(blocked)
            return connected
        _template_notice()
    snapshot = SKILL_ROOT / ".dist" / "snapshot"
    for name, host in selected:
        if not host.is_dir():
            continue
        target = host / "auto-skills"
        try:
            with ExitStack() as guards:
                # 预检后另一进程仍可发布。沿用全量部署的先快照、后入口顺序，
                # 只等待已有快照锁，不因为连接旧安装而创建 .dist 或快照守卫。
                if not copies_only and _points_to(target, snapshot) and not _is_link(snapshot.parent):
                    guards.enter_context(file_lock(snapshot, timeout=10, existing_only=True))
                    if _recovery_issue(snapshot).get("pending"):
                        raise _DeploymentError(_PENDING_SHARED)
                data = guards.enter_context(_destination(target))
                if _is_link(target):
                    if copies_only:
                        raise _DeploymentError("目标已成为链接，跳过副本分发")
                    if target.is_dir() and _foreign_link(target):
                        raise _DeploymentError("未知目录链接，已保留现有入口")
                    if (target / "SKILL.md").is_file():
                        if not _points_to(target, snapshot):
                            raise _DeploymentError("链接指向错误，请运行 --deploy 修复")
                        connected.append(name)
                        continue
                warning = _publish_copy(target, data)
            connected.append(name)
            if warning:
                CONNECT_FAILURES.append(name)
                print_text(f"  [!] {name}: {warning}", file=sys.stderr)
            else:
                print_text(f"  [+] 成功连接至: {host}")
        except Exception as error:
            CONNECT_FAILURES.append(name)
            print(f"  [-] {name} 连接失败: {_deployment_error(error)}", file=sys.stderr, flush=True)

    key = "agent_connections.connected_agents"

    def merge(prior):
        if prior is not None and (not isinstance(prior, list) or any(not isinstance(n, str) for n in prior)):
            raise ValueError("连接配置应为字符串列表")
        scope = {name for name, _ in selected}
        merged = [name for name in (prior or []) if name not in scope]
        merged.extend(name for name in connected if name not in merged)
        return merged

    try:
        # 分发已经完成，此时初始化公共配置会让新入口立刻陈旧。
        # 缺基础层时只写私有连接清单，保留显式 --auto 的首次初始化行为。
        with config_manager.preserve_missing_base():
            if agent_names is None:
                saved = config_manager.set_value(key, connected)
            else:
                saved = config_manager.update_value(key, merge)
        if saved is False:
            raise RuntimeError("保存失败")
    except Exception as error:
        CONNECT_FAILURES.append(key)
        detail = f"已连接 {len(connected)} 个入口，请用 --check-deploy 核对。" if connected else ""
        print_text(f"  [-] 连接配置未保存（{type(error).__name__}）。{detail}", file=sys.stderr)
    return connected


def _configuration_issue(cfg):
    """仅检查本向导要读写的层级，诊断只带键名，不包含配置原文。"""
    if not isinstance(cfg, dict):
        return "顶层配置必须是映射"
    for key in ("nm_skills", "persona", "evolution_vault", "agent_connections"):
        if key in cfg and not isinstance(cfg[key], dict):
            return f"{key} 必须是映射"
    if not isinstance(cfg.get("persona", {}).get("talk_like_girlfriend", {}), dict):
        return "persona.talk_like_girlfriend 必须是映射"
    agents = cfg.get("agent_connections", {}).get("connected_agents", [])
    if not isinstance(agents, list) or any(not isinstance(item, str) for item in agents):
        return "agent_connections.connected_agents 必须是字符串列表"
    return None


def _valid_setup_config(cfg) -> bool:
    # 覆盖层读失败时 cfg 只是「默认值 + 基础层」：继续引导不但会拉人格、连 Agent，
    # 最后还会把这份缺陷快照写回磁盘、覆盖掉用户真实私有配置（agy 第 84 轮 N2）。
    _ov_err = getattr(config_manager, "_LOAD_ERRORS", {}).get("override")
    if _ov_err:
        _ov_err = getattr(config_manager, "error_hint", str)(_ov_err)
        if config_manager._is_skill_root_err(_ov_err):
            # 技能根不可信时，提示「移走 .evolution」是错的（照做也解不开）。
            print(f"[!] {_ov_err}：本次引导中止（不会去拉人格、连 Agent）。",
                  file=sys.stderr)
            print("    技能根被换链/搬走后，请在原路径恢复真源，或重启进程后再跑。",
                  file=sys.stderr)
            return False
        if str(_ov_err).startswith("覆盖层不可用："):
            # 链接/硬链接/目录链接不是「解析失败」（agy 第 97 轮 Low #3）：目录 junction
            # 下 config.yaml 可能根本不存在，「移走文件」解不开链接。
            print(f"[!] 私有覆盖层 {config_manager.EVOLUTION_OVERRIDE} 不可用（{_ov_err}）："
                  f"本次引导中止（不会去拉人格、连 Agent）。", file=sys.stderr)
            print("    请先换成本层内的普通文件（文件链接 del，目录链接 rmdir、"
                  "硬链接先复制出内容再删）后重跑。", file=sys.stderr)
            return False
        print(f"[!] 私有覆盖层 {config_manager.EVOLUTION_OVERRIDE} 无法解析（{_ov_err}），"
              f"本次引导中止：继续会把现有内容整份覆盖。", file=sys.stderr)
        print("    修好它，或把它移走/改名后重跑（移走后会自动重建）。", file=sys.stderr)
        return False
    if getattr(config_manager, "_LOAD_ERRORS", {}).get("base"):
        print("[!] 基础层不可用，请检查 config/config.yaml 的路径和 YAML 格式。", file=sys.stderr)
        return False
    issue = _configuration_issue(cfg)
    if issue:
        print(f"[!] 配置结构错误（{issue}），请修复后重试。", file=sys.stderr)
        return False
    return True


def _preflight_setup(*, initialize: bool = False):
    """坏配置即使处于冷启动，也不得先建基础层、拉取人格或覆盖宿主。"""
    if not config_manager.yaml:
        print("[!] 缺少 pyyaml 依赖，配置无法解析，请先安装依赖。", file=sys.stderr)
        print(f"    请安装：\"{sys.executable}\" -m pip install -r "
              f"\"{SKILL_ROOT / 'requirements.txt'}\"", file=sys.stderr)
        return None
    with config_manager.read_only_config():
        cfg = config_manager.load_config()
    if not _valid_setup_config(cfg):
        return None
    if initialize and not config_manager.CONFIG_FILE.exists():
        # 初始化可能复制范本，必须再次校验新出现的基础层。
        cfg = config_manager.load_config()
        if not _valid_setup_config(cfg):
            return None
    return cfg


def _copy_config_ready() -> bool:
    """仅在确实要更新连接清单时检查。缺 PyYAML 的旧安装仍可恢复文件，保存失败单独报告。"""
    return config_manager.yaml is None or _preflight_setup() is not None


def _setup_links(snapshot):
    """首次配置只能刷新有部署记录的共享入口，旧版无记录入口交给显式部署处理。"""
    links = {}
    for _, host in _selected(None):
        entry = host / "auto-skills"
        if not _points_to(entry, snapshot):
            continue
        _safe_host(host)
        data = _record(entry)
        if (not data.get("id") or data.get("pending") or data.get("checksum") is not None
                or data["id"] != _identity(entry)):
            raise _DeploymentError("无法确认客户端链接记录")
        links[entry] = data
    return links


def _refresh_setup_snapshot() -> bool:
    """先链接、后首次初始化时，仅补上新生成的基础配置。其他差异必须由用户核对。"""
    snapshot = SKILL_ROOT / ".dist" / "snapshot"
    rel = "config/config.yaml"
    try:
        if (not (SKILL_ROOT / rel).is_file() or _is_link(snapshot.parent) or _is_link(snapshot)
                or not snapshot.is_dir() or _is_link(snapshot / "config") or os.path.lexists(snapshot / rel)):
            return True
        links = _setup_links(snapshot)
        if not links:
            return True
        data = _preflight_snapshot(snapshot)
        if (_installer_root(snapshot) != SKILL_ROOT or data.get("pending")
                or not data.get("checksum") or data.get("id") != _identity(snapshot)):
            raise _DeploymentError("无法确认共享快照的完整部署记录")
        with _locked_destination(snapshot):
            expected = _file_map(SKILL_ROOT)
            prior = dict(expected)
            if (prior.pop(rel, None) in (None, "<unreadable>") or _signature(prior) != data["checksum"]
                    or data != _record(snapshot)):
                raise _DeploymentError("源码或快照记录还有其他差异")

            def verify_previous(path):
                # 构建前、切换前、切换后均核对原件，最后一次在写入提交记录之前。
                if (_is_link(path) or _private_drift(path) or not _disposable(path, data)
                        or _setup_links(snapshot) != links or _file_map(SKILL_ROOT) != expected):
                    raise _DeploymentError("快照、客户端链接或源码发生变化")

            verify_previous(snapshot)
            _shared_notice()
            verify = partial(_verify_payload, expected=expected, snapshot=True)
            _publish(snapshot, data, _prepare_snapshot, verify, verify_previous=verify_previous)
        print_text("[i] 已将首次生成的基础配置同步到共享快照。")
        return True
    except (OSError, RuntimeError, ValueError) as error:
        print_text(f"[!] 基础配置已就绪，共享快照未完成刷新。{_deployment_error(error)}。"
                   "请在源码目录运行 python scripts/wizard_setup.py --deploy --dry-run，"
                   "核对原件和备份后再部署并重试 --auto。", file=sys.stderr)
        return False


def run_auto_setup(
    always_nm: bool = True,
    girlfriend_mode: bool = False,
    kb_sync_gf: bool = False,
    private_git: str = "",
    connect_all_agents: bool = True
) -> bool:
    """自动完成基础配置并标记 is_configured: true"""
    issue = deployment_source_issue()
    if issue:
        print(f"[!] {_source_hint(issue)}", file=sys.stderr)
        return False
    _use_source_config()
    print("\n" + "=" * 72)
    print_text("🚀 正在执行 auto-skills 基础配置自动化引导 (v3.0 旗舰版)...")
    print("=" * 72)

    if connect_all_agents and _blocked_connections(_selected(None)):
        return False
    if _preflight_setup(initialize=True) is None:
        return False
    if connect_all_agents and not _refresh_setup_snapshot():
        return False

    # 只记录向导负责的键。扫描和连接期间其他进程写入的设置必须保留。
    changes = {
        "nm_skills.always_enable_project_ledger": always_nm,
        "nm_skills.auto_claim_before_edit": True,
        "nm_skills.auto_check_file_conflicts": True,
        "nm_skills.auto_clean_stale_locks": True,
        "persona.talk_like_girlfriend.default_enabled": girlfriend_mode,
        "persona.talk_like_girlfriend.kb_sync_traits": kb_sync_gf,
    }
    print_text(f"[*] nm-skills 协同防撞与项目台账 (agent_word/): {'永远默认启用' if always_nm else '按需手动启用'}")

    if girlfriend_mode and kb_sync_gf:
        print_text("[*] 正在从知识库拉取女友人格特性...")
        _pull_persona_traits()  # 路径由 pull_persona_traits 按已保存配置解析
    print_text(f"[*] 女友人格模式: {'默认启用' if girlfriend_mode else '默认关闭 (可通过 /gf 显式触发)'}")

    # 4. 私有 Git 仓库（可选：先提醒，用户同意才建）
    if not private_git:
        print_text("[*] 私有库是可选功能。本次引导不会建库或推送。")
        print_text("    运行 python scripts/wizard_setup.py --init-private-repo --dry-run 查看建库计划。")
        print_text("    确认后去掉 --dry-run 执行，系统会按当前规则提交并尝试推送。")
        print_text("    记忆同步默认关闭。用 python scripts/sync_evolution.py --plan 核对同步范围。")
    if private_git:
        changes["evolution_vault.private_git_remote"] = private_git
        # 联动同步脚本
        try:
            if __package__:
                from .sync_evolution import set_private_remote_url
            else:
                from sync_evolution import set_private_remote_url
            if not set_private_remote_url(private_git):
                print("[!] 私有远端设置失败，已停止引导", file=sys.stderr)
                return False
        except Exception as error:
            print(f"[!] 未能设置私有远端（{type(error).__name__}）", file=sys.stderr)
            return False

    # 5. Agent 扫描与连接
    scanned = scan_local_agents()
    detected_existing = [a for a in scanned if a["exists"]]
    print_text(f"[*] 本机扫描到 {len(detected_existing)} 个活跃 Agent 环境:")
    for a in detected_existing:
        print_text(f"    - {a['name']} ({a['path']})")

    if connect_all_agents:
        CONNECT_FAILURES.clear()
        conn_list = connect_agents()
        if CONNECT_FAILURES:
            print(f"[!] {len(CONNECT_FAILURES)} 项连接、清理或保存操作失败，引导未完成", file=sys.stderr)
            return False
        # 连接列表已由 connect_agents 在锁内写入，不能拿旧值再次覆盖。
        print_text(f"[OK] 已成功为 {len(conn_list)} 个 Agent 建立 auto-skills 连接！")

    changes["is_configured"] = True
    if not config_manager.update_values(changes):
        print("[!] 配置未能写入：本次引导未生效（配置文件不可写或覆盖层无法解析）。",
              file=sys.stderr)
        print(f"    若 {config_manager.EVOLUTION_OVERRIDE} 已损坏，把它改名/移走后重跑本脚本即可重建：",
              file=sys.stderr)
        print(f"    move \"{config_manager.EVOLUTION_OVERRIDE}\" \"{config_manager.EVOLUTION_OVERRIDE}.broken\"",
              file=sys.stderr)
        return False
    print("=" * 72)
    print_text("🎉 auto-skills 首次基础配置已圆满完成！后续调用将畅通无阻。")
    print("=" * 72 + "\n")
    return True


def print_status() -> bool:
    _template_notice()
    cfg = _preflight_setup()
    if cfg is None:
        return False

    def flag(value):
        return config_manager._enabled(value) if value is not None else None

    is_conf = flag(cfg.get("is_configured", False))
    rows = check_deployment(verbose=False)

    print("\n" + "=" * 72)
    print("📋 auto-skills 配置与环境集成总览")
    print("=" * 72)
    print(f"- 首次引导配置状态 : {'✅ 已配置 (Configured)' if is_conf else '⚠️ 待首次配置 (Unconfigured)'}")
    print(f"- 源码目录         : {SKILL_ROOT}")
    print(f"- 配置文件绝对路径 : {CONFIG_FILE}")
    print(f"- nm-skills 默认启用: {flag(cfg.get('nm_skills', {}).get('always_enable_project_ledger'))}")
    print(f"- 女友人格默认启用 : {flag(cfg.get('persona', {}).get('talk_like_girlfriend', {}).get('default_enabled'))}")
    remote = cfg.get("evolution_vault", {}).get("private_git_remote")
    print(f"- 私有 Git 远端    : {'已绑定' if remote else '未绑定'}")
    print("-" * 72)
    print("🤖 本机 Agent 环境连接状态：")
    labels = {"linked": "🟢 已连接，共享快照", "ok": "🟢 已连接，独立副本",
              "stale": "🟡 内容或链接有差异", "broken": "🔴 链接失效或发布中断",
              "leaked": "🔴 独立副本含凭据"}
    for row in rows:
        target = Path(row["path"])
        if row.get("invalid_record"):
            label = f"🔴 部署记录异常 {row['invalid_record']}"
        elif row.get("inaccessible"):
            label = "无法读取入口，请核对路径和读取权限"
        elif row.get("unmanaged") and not row.get("record_issues"):
            label = "未连接，无法确认归属，不可覆盖"
        elif row["status"] == "missing":
            label = "🟡 已就绪未连接" if target.parent.is_dir() else "⚪ 未安装"
            if os.path.lexists(target.with_suffix(".lnk")):
                label = "仅有旧快捷方式，未核验"
        else:
            label = labels[row["status"]]
        if row.get("local_vault"):
            label += "，含本机私有区，自动更新时保留"
        label += _record_detail(row)
        print(f"  - {row['name']:<24}: {label} ({target})")
    if not is_conf:
        print("[i] 首次引导会连接所有已安装的宿主：python scripts/wizard_setup.py --auto")
    print("[i] 详查入口差异：python scripts/wizard_setup.py --check-deploy")
    _deployment_guidance(rows)
    print("=" * 72 + "\n")
    return True


def _deployment_preview(args):
    """只读预演。不取文件锁，不做恢复、清理或配置初始化。"""
    print("[预演] 以下操作尚未执行。")
    if args.keep_previous:
        print("[预演] 如需重建共享快照，将保留上一份目录。私有区仍由两份快照共用。")
    if args.connect_agents and _blocked_connections(_selected(args.agent_names)):
        return 1
    failed = False
    writes_connections = False
    rows = check_deployment(verbose=False, agent_names=args.agent_names)
    # 最后一个客户端改用副本后，正式部署仍会先检查上次共享快照的恢复记录。
    if args.deploy and args.mode != "copy":
        recovery = _recovery_issue(SKILL_ROOT / ".dist" / "snapshot")
        if recovery.get("invalid_record"):
            print(f"[!] 共享快照部署记录异常，保留 {recovery['invalid_record']}。请先核对读取权限和备份。")
            installed = [r for r in rows if r["status"] != "missing"]
            if installed and all("tgt_sig" in r and not r.get("local_vault") for r in installed):
                print("[i] 仅需更新独立副本时，可预演 python scripts/wizard_setup.py --deploy --mode copy --dry-run")
            return 1
        if recovery.get("pending"):
            print("[i] 将先尝试恢复上次未完成的共享快照发布。")
    if args.deploy and all(r["status"] == "missing" for r in rows):
        print("[i] 没有已部署的入口，本次不会新建任何连接。")
        _deployment_guidance(rows)
        return 0
    if args.mode != "copy" and (args.link or (args.deploy and any(
            not r.get("unmanaged") and _is_link(Path(r["path"])) for r in rows))):
        _shared_notice()
    for row in rows:
        target = Path(row["path"])
        host = target.parent
        if row.get("invalid_record"):
            print(f"  {row['name']}: 部署记录异常，保留 {row['invalid_record']}，请先用 --check-deploy 核对。")
            failed = True
            continue
        if row.get("unmanaged") and "link" in row.get("record_issues", {}):
            print(f"  {row['name']}:{_record_detail(row)}，请先用 --check-deploy 核对。")
            failed = True
            continue
        if row.get("local_vault"):
            print(f"  {row['name']}: 独立副本含本机私有区，保留原样 {target}")
            if not args.unlink and not (args.deploy and row["status"] == "ok"):
                failed = True
            continue
        if row.get("inaccessible"):
            print(f"  {row['name']}: 无法读取入口，请核对路径和读取权限 {target}")
            failed = True
            continue
        if not host.is_dir():
            continue
        linked = _is_link(target)
        if args.deploy:
            if row["status"] == "missing":
                continue
            if linked:
                action = "重建快照"
                if row["status"] == "broken" or row.get("link_wrong_target"):
                    action += "并重建入口"
                if args.mode == "copy":
                    action = "略过链接"
            else:
                action = "更新副本" if args.mode != "link" else "略过副本"
        elif args.unlink:
            if not linked:
                continue
            action = "替换为独立副本"
        elif args.link:
            if args.mode == "copy":
                action = "略过链接" if linked else "建立副本"
            else:
                action = ("保留原链接备份并重建入口" if row.get("unmanaged")
                          else "重建快照并确认入口")
        elif linked and (target / "SKILL.md").is_file():
            action = "保留已有链接"
        else:
            action = "建立副本"
        try:
            _safe_host(host)
            _preflight_guard(target)
            record = _record(target)
            needs_snapshot = args.mode != "copy" and (args.link or (args.deploy and linked))
            if needs_snapshot:
                snapshot_state = _preflight_snapshot(SKILL_ROOT / ".dist" / "snapshot")
                if snapshot_state.get("pending"):
                    action = "需先恢复上次快照"
            if (row.get("unmanaged") and not (args.link and linked)
                    and not (args.connect_agents and linked and target.is_file())):
                raise _DeploymentError("无法确认归属，保留现有入口")
            copy_target = not linked
            if pending := record.get("pending"):
                action = "需先恢复上次部署"
                if args.deploy:
                    # 恢复后以原入口为准。已登记副本有校验值，链接和无记录旧安装不作推断。
                    copy_target = bool(record.get("checksum") and record.get("id") == pending["old"])
            elif not action.startswith("略过"):
                _safe_to_replace(target, record)
                if row.get("link_wrong_target") and args.connect_agents:
                    raise _DeploymentError("链接指向错误，需先运行 --deploy")
            if copy_target and ((args.link and args.mode == "copy") or (args.deploy and args.mode != "link")):
                writes_connections = True
        except (OSError, ValueError, RuntimeError) as error:
            failed = True
            action = f"拒绝操作（{_deployment_error(error)}）"
        print(f"  {row['name']}: {action}  {target}")
    if writes_connections and not _copy_config_ready():
        return 1
    return int(failed)


def _deploy(mode, *, keep_previous=False):
    # 先处理上次中断的已知目标。尤其是两次重命名之间中断的副本，
    # 否则巡检会把临时缺位的入口当成从未部署，永远跳过。
    try:
        _recover_deployment(mode)
    except Exception as error:
        print(f"[!] 恢复部署失败，保留现场: {_deployment_error(error)}", file=sys.stderr)
        sys.exit(1)
    rows0 = check_deployment(verbose=False)
    links, copies, repair = [], [], []
    _repair_errors = []
    for row in rows0:
        if row.get("local_vault"):
            print(f"[i] {row['name']} 独立副本含本机私有区，保留原样")
            if row["status"] != "ok":
                _repair_errors.append(f"{row['name']}: 需要手动刷新独立副本")
            continue
        if row.get("unmanaged"):
            _repair_errors.append(f"{row['name']}: 无法确认归属，保留原入口 {row['path']}")
            continue
        status = row["status"]
        if status == "missing":
            continue
        if status in ("linked", "broken") or (status == "stale" and _is_link(Path(row["path"]))):
            links.append(row)
            if status == "broken" or row.get("link_wrong_target"):
                repair.append(row)
        elif status in ("stale", "ok", "leaked"):
            copies.append(row)

    # 先恢复上轮事务，再核对本轮会写入的连接清单，避免混合部署只发布了一半。
    if copies and mode != "link" and not _copy_config_ready():
        sys.exit(1)

    BUILD_DIST_WARNINGS.clear()
    if links and mode != "copy":
        _shared_notice()
        # 保持默认部署与按旧接口提供的无参构建器兼容。
        dist = build_dist(keep_previous=True) if keep_previous else build_dist()
        if not BUILD_DIST_WARNINGS:
            print(f"[*] 已重建分发快照（{len(links)} 个链接根） {dist}")
            rebuild = []
            for row in repair:
                # 这里不先删除链接。link_agents 会在每个目标的锁内重新核验，
                # 并先建好同级候选，避免创建失败时丢掉原入口。
                if not _is_link(Path(row["path"])):
                    _repair_errors.append(f"{row['name']}: 无法移除失效链接，入口已变化")
                else:
                    rebuild.append(row["name"])
            if rebuild:
                result = link_agents(mode="link", agent_names=rebuild, snapshot=dist)
                _repair_errors.extend(result["errors"])
                _repair_errors.extend(f"{name}: 待修复入口不可用" for name in result["skipped"])
                print(f"  [+] 已确认 {len(result['linked'])} 个链接")
    elif repair:
        _repair_errors.extend(f"{row['name']}: --mode copy 不修复链接，请使用默认模式或 --mode link"
                              for row in repair)
    _build_warnings = list(BUILD_DIST_WARNINGS)
    for error in _repair_errors + _build_warnings:
        print(f"  [!] {error}")
    copy_roots = copies
    _dist_errors = []
    _purge_errors = []
    _dist_ok_msg = None
    if copy_roots and mode != "link" and not _build_warnings:
        if not links or mode == "copy":
            _template_notice()
        _nf0 = len(CONNECT_FAILURES)
        PURGE_FAILURES.clear()
        # 只重拷 copy_roots：不带 agent_names 会把刚修复失败的链接根、以及从未
        # 部署过的 missing 根一起 robocopy 成副本，绕过 --mode link 的「不回退」约束。
        out = deploy_agents(agent_names=[r["name"] for r in copy_roots])
        # connect_agents 把 robocopy 失败记进 CONNECT_FAILURES 并继续；
        # 这里不接住的话，会打印 [OK] 并以 rc=0 冒充成功（agy 第 70 轮实测）。
        _dist_errors = list(CONNECT_FAILURES[_nf0:])
        _purge_errors = list(PURGE_FAILURES)
        if _dist_errors:
            print(f"\n[!] {len(_dist_errors)} 项副本分发或清理失败: {', '.join(_dist_errors)}")
        elif _build_warnings:
            # 快照的关键链接没建起来：绝不能打 [OK]，否则 --deploy 会在
            # 「7 个链接根读不到凭据」时仍以 rc=0 收场（agy 第 72 轮）。
            print("\n[!] 分发快照未完整，本次尚未通过。")
        elif _repair_errors:
            # 修复失败（含 --mode copy 下拒绝修复的链接）同样是失败：
            # 先打「[OK] 已重新分发」会让用户以为整体成功（agy 第 77 轮）。
            print("\n[!] 有链接未能修复，本次尚未通过。")
        elif _purge_errors:
            # 凭据没删掉同样是失败：先打「[OK] 已重新分发」再打发 [!] 会让
            # 用户只记住那句 OK（agy 第 76 轮复现）。
            print("\n[!] 有历史凭据没能清除，本次尚未通过。")
        else:
            # 这句话留到 check_deployment 之后再说（见下方 _dist_ok_msg）：
            # 四个错误表只覆盖分发/修复/构建/清除失败，而「内容陈旧、快照多出
            # 文件、链接指错」只有最终巡检能发现——提前打 [OK] 会让同一次运行
            # 既报成功又 rc=1（codex 第 127 轮复核）。
            _dist_ok_msg = (f"\n[OK] 已重新分发到 {len(out['connected'])} 个副本根；"
                            f"清除凭据 {len(out['purged'])} 个")
    elif not copy_roots and not repair and not _repair_errors:
        if rows0 and all(r["status"] == "missing" for r in rows0):
            print("[!] 所有 Agent 根都还没有 auto-skills（先跑 --link 或首次向导）")
        elif any(r.get("local_vault") for r in rows0):
            print("[i] 没有需要自动更新的独立副本")
        else:
            print("[i] 全部根都是链接形态，无需副本同步")
    if _purge_errors:
        print(f"\n[!] {len(_purge_errors)} 处历史凭据清除失败（真实凭据可能仍在副本里）:")
        for _e in _purge_errors:
            print(f"    {_e}")
    rows = check_deployment(suppress_ok=bool(
        _repair_errors or _dist_errors or _build_warnings or _purge_errors))
    bad = [r for r in rows if r["status"] in ("stale", "leaked", "broken")]
    # 重建失败的目标在 check_deployment 里会变成 "missing"（原链接已被删），
    # 只看状态会漏——与 --link 一样把 repair 的错误也算失败（agy 第 69 轮实测 rc=0）。
    _failed = bool(bad or _repair_errors or _dist_errors
                   or _build_warnings or _purge_errors)
    if _dist_ok_msg and not _failed:
        print(_dist_ok_msg)
    sys.exit(1 if _failed else 0)


def _private_setup_failure(reason) -> str:
    """私有库可能返回命令原文、设备名或远端地址。仅展示已知原因和处置建议。"""
    hints = {
        "no-consent": "请先用 --init-private-repo --dry-run 查看计划",
        "no-git": "请确认当前环境可使用 Git",
        "no-gh": "请安装 GitHub CLI 并确认登录状态",
        "unsafe-root": "无法确认私有目录，请核对路径、权限和目录链接",
        "unsafe-target": "目标不是可安全更新的普通文件，请保留原件并核对",
        "members-empty": "成员清单为空，请先核对技能安装和成员配置",
        "mkdir-failed": "请核对私有目录的创建权限",
        "not-writable": "请核对私有目录的写入权限",
        "local-io": "请检查本机存储和文件占用情况",
        "gitignore-unsafe": "无法更新忽略规则，已保留原文件",
        "git-init-failed": "请核对 Git 版本和仓库目录的写入权限",
        "no-commit": "请检查本地提交状态和 Git 身份设置",
        "history-blocked": "历史提交未通过检查，请先运行 python scripts/sync_evolution.py --plan",
        "wrong-branch": "请确认私有仓库当前使用 main 分支",
        "git-operation-in-progress": "请先检查私有仓库中尚未结束的 Git 操作",
        "index-conflict": "请先处理私有仓库的索引冲突",
        "scope-changed": "同步范围已发生变化，请先重新核对计划",
        "target-changed": "远端或目标文件发生变化，请先核对仓库状态",
        "memory-directory": "记忆目录与私有库的 memory/ 不一致，请核对目录设置",
        "memory-config-location": "记忆配置位置异常，请保留原件并核对文件和目录链接",
        "memory-config-unreadable": "请核对记忆配置的位置及读取权限，默认文件为 .evolution/memory/config.yaml",
        "memory-config-invalid": "请检查记忆配置的 YAML 格式及 sync.enabled（true 或 false），默认文件为 .evolution/memory/config.yaml",
        "gh-create-failed": "请核对 GitHub CLI 登录状态和建库权限",
    }
    if isinstance(reason, str) and reason in hints:
        return f"{reason}，{hints[reason]}"
    return "请先运行 python scripts/private_repo.py status 核对仓库状态"


def _run_cli():
    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description="auto-skills 配置向导 · 部署分发 · 环境集成",
        epilog=(
            "常用命令：\n"
            "  python scripts/wizard_setup.py              裸跑 = 看当前配置与各入口连接状态\n"
            "  python scripts/wizard_setup.py --auto       初始化配置并连接已有 Agent 环境\n"
            "  python scripts/wizard_setup.py --link --agent codex --dry-run  预演连接单个宿主\n"
            "  python scripts/wizard_setup.py --deploy --dry-run  预览本次分发范围\n"
            "  python scripts/wizard_setup.py --deploy     更新已部署的入口\n"
            "  python scripts/wizard_setup.py --check-deploy  检查各入口是否与仓库一致\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    g_setup = parser.add_argument_group("首次配置")
    g_setup.add_argument("--auto", action="store_true", help="初始化配置并连接所有已安装的客户端")
    g_setup.add_argument("--connect-agents", action="store_true",
                         help="创建或更新独立副本，保留已有的有效链接")

    g_deploy = parser.add_argument_group("部署与分发（日常最常用）")
    g_deploy.add_argument("--agent", action="append", metavar="NAME",
                          help="限定 --link、--unlink、--connect-agents、--check-deploy 的入口。可重复。支持 "
                          + ", ".join(_agent_key(host) for _, host in KNOWN_AGENT_PATHS))
    g_deploy.add_argument("--deploy", action="store_true",
                          help="更新已部署的副本和共享快照，所有指向该快照的客户端都会更新")
    g_deploy.add_argument("--link", action="store_true",
                          help="改用目录链接指向分发快照（各根共用一份内容）")
    g_deploy.add_argument("--unlink", action="store_true",
                          help="把链接形态改回独立副本（某些工具不跟随 Junction 时用）")
    g_deploy.add_argument("--mode", choices=["auto", "link", "copy"],
                          help="仅用于 --link 或 --deploy。auto 默认，link 只处理链接，copy 只处理副本")
    g_deploy.add_argument("--keep-previous", action="store_true",
                          help="仅用于 --deploy。重建共享快照时保留上一份目录，不复制私有区")
    g_deploy.add_argument("--check-deploy", action="store_true",
                          help="检查各 Agent 技能目录是否与仓库同步（含凭据残留巡检）")

    g_state = parser.add_argument_group("状态查看")
    g_state.add_argument("--status", action="store_true", help="只读查看当前配置与客户端连接状态（默认）")

    g_set = parser.add_argument_group("设置项")
    g_set.add_argument("--always-nm", choices=["true", "false"], help="设置是否永远默认启用 nm-skills 台账")
    g_set.add_argument("--gf-mode", choices=["true", "false"], help="设置是否默认开启女友人格")
    g_set.add_argument("--set-private-remote", help="设置个人私有 Git 仓库 URL")
    g_set.add_argument("--dry-run", action="store_true",
                       help="预览部署、链接、连接或私有库初始化计划，不执行写入")
    g_set.add_argument("--init-private-repo", action="store_true",
                       help="按当前规则建立私有库并尝试推送，可先加 --dry-run 查看计划")

    args = parser.parse_args()
    setting = any((args.always_nm, args.gf_mode, args.set_private_remote is not None))
    deployment = any((args.deploy, args.link, args.unlink, args.connect_agents))
    if sum(bool(option) for option in (args.deploy, args.link, args.unlink, args.connect_agents,
                                      args.auto, args.status, args.check_deploy,
                                      args.init_private_repo, setting)) > 1:
        parser.error("一次只能执行一种操作。配置项可在同一条命令中设置")
    if args.mode and not (args.deploy or args.link):
        parser.error("--mode 需要与 --deploy 或 --link 一起使用")
    if args.keep_previous and (not args.deploy or args.mode == "copy"):
        parser.error("--keep-previous 仅用于 --deploy 的共享快照，不适用于独立副本")
    args.mode = args.mode or "auto"
    if args.set_private_remote is not None and not args.set_private_remote.strip():
        parser.error("--set-private-remote 需要非空远端地址")
    if args.agent and not (args.link or args.unlink or args.connect_agents or args.check_deploy):
        parser.error("--agent 仅支持 --link、--unlink、--connect-agents 或 --check-deploy")
    if args.dry_run and not (deployment or args.init_private_repo or args.status or args.check_deploy):
        parser.error("--dry-run 需要指定部署命令或 --init-private-repo")
    args.agent_names = _requested_agents(parser, args.agent)
    issue = deployment_source_issue()
    if issue:
        status_only = not (deployment or args.check_deploy or args.auto or setting or args.init_private_repo)
        if status_only and issue == "DEPLOYED_COPY":
            print(f"[i] {_source_hint(issue)}")
            return 0
        print(f"[!] {_source_hint(issue)}", file=sys.stderr)
        return 1
    _use_source_config()
    if (deployment and args.dry_run) or args.check_deploy:
        _template_notice()
    scope = {"agent_names": args.agent_names} if args.agent_names else {}
    if scope and (args.link or args.connect_agents):
        missing = [name for name, host in _selected(args.agent_names) if not host.is_dir()]
        if missing:
            print(f"[!] 找不到客户端技能目录，未执行连接：{'、'.join(missing)}", file=sys.stderr)
            return 1
    if args.connect_agents and _preflight_setup() is None:
        return 1
    if deployment:
        if SKILL_ROOT != SCRIPT_DIR.parent and SKILL_ROOT == _ENTRY_SOURCE:
            print(f"[i] 已核实当前快照的源码目录 {SKILL_ROOT}")
        if args.dry_run:
            return _deployment_preview(args)
        _leave_deployment_cwd(args.agent_names)

    if args.status:
        return 0 if print_status() else 1

    if args.connect_agents:
        # 与下面的 PURGE_FAILURES.clear() 同口径：connect_agents 正常会自己 clear()
        # 但在异常路径上不会，上一轮的残留会被当成本轮失败（agy 第 86 轮缺陷 5）。
        CONNECT_FAILURES.clear()
        connect_agents(**scope)
        # 默认巡检全部宿主。显式选定入口后，清理同样只能作用于指定范围。
        # 调用前先清空：purge 正常会自己 clear()，但它抛异常时不会，
        # 上一轮的残留就会被当成这一轮的失败（agy 第 76 轮）。
        PURGE_FAILURES.clear()
        purge_deployed_secrets(**scope)
        # 凭据没删掉比没连上更严重：连不上只是功能缺失，密码还留在盘上是安全事故。
        _pg_fail = list(PURGE_FAILURES)
        if _pg_fail:
            print(f"[!] {len(_pg_fail)} 处历史凭据清除失败（真实凭据可能仍在副本里）：",
                  file=sys.stderr, flush=True)
            for _e in _pg_fail:
                print(f"    {_e}", file=sys.stderr, flush=True)
        if CONNECT_FAILURES:
            print(f"[!] {len(CONNECT_FAILURES)} 项 Agent 连接或清理失败：{'、'.join(CONNECT_FAILURES)}",
                  file=sys.stderr, flush=True)
            sys.exit(1)
        sys.exit(1 if _pg_fail else 0)

    if args.check_deploy:
        rows = check_deployment(**scope)
        # "broken" 必须算失败：链接失效时 README 承诺 exit 1，漏掉它会让门禁在
        # 所有 Agent 根的链接都断掉时仍返回 0（agy 第 68 轮实测）。
        bad = [r for r in rows if r["status"] in ("stale", "leaked", "broken")]
        sys.exit(1 if bad else 0)

    if args.link:
        if args.mode != "copy":
            _shared_notice()
        res = link_agents(mode=args.mode, **scope)
        # link_agents 内部会重建快照：快照关键链接失败只写进 BUILD_DIST_WARNINGS，
        # 不读它的话 `--link` 会在「7 个根都读不到凭据」时打印 [OK] 并 exit 0
        # （agy 第 73 轮 F2）。
        _lw = list(BUILD_DIST_WARNINGS)
        _bad_link = bool(res["errors"] or _lw)
        for e in res["errors"]:
            print(f"    {e}")
        for e in _lw:
            print(f"    [!] 快照: {e}")
        rows = check_deployment(suppress_ok=_bad_link, **scope)
        # "broken" 必须算失败：链接失效时 README 承诺 exit 1，漏掉它会让门禁在
        # 所有 Agent 根的链接都断掉时仍返回 0（agy 第 68 轮实测）。
        bad = [r for r in rows if r["status"] in ("stale", "leaked", "broken")]
        # 总结必须在巡检之后打印：先打 [OK] 再报 broken 会让同一段输出自相矛盾
        # （agy 第 74 轮 N4）。
        if _bad_link or bad:
            print(f"\n[!] 链接完成但存在失败项：linked={len(res['linked'])} "
                  f"copied={len(res['copied'])} skipped={len(res['skipped'])}")
        else:
            print(f"\n[OK] 链接 {len(res['linked'])} 个；复制回退 {len(res['copied'])} 个；"
                  f"跳过 {len(res['skipped'])} 个")
        sys.exit(1 if bad or _bad_link else 0)

    if args.unlink:
        res = unlink_agents(**scope)
        # 退回副本形态后这些根里可能还留着更早版本写的真实凭据：必须巡检一次，
        # 否则 --unlink 会在「兄弟根带着密码」时打 [OK] 并 exit 0（agy 第 74 轮 N4）。
        PURGE_FAILURES.clear()
        try:
            purge_deployed_secrets(**scope)
        except Exception as _e_pg:
            res["errors"].append("凭据巡检失败: %s" % _deployment_error(_e_pg))
        # 删除失败必须在退出码里可见：否则「改回副本」会把真凭据留在兄弟根上，
        # 而 --unlink 照样打印 [OK]（agy 第 75 轮）。
        for _e_pf in PURGE_FAILURES:
            res["errors"].append("凭据清除失败: %s" % _e_pf)
        if res["errors"]:
            print(f"\n[!] 改回独立副本未全部成功：copied={len(res['copied'])} "
                  f"skipped={len(res['skipped'])}")
        else:
            print(f"\n[OK] 已改回独立副本: {len(res['copied'])} 个；跳过 {len(res['skipped'])} 个")
        if res["errors"]:
            print("[!] 错误:")
            for e in res["errors"]:
                print(f"    {e}")
        sys.exit(1 if res["errors"] else 0)

    if args.deploy:
        try:
            with _deployment_transaction(args.mode):
                return _deploy(args.mode, keep_previous=args.keep_previous)
        except (OSError, ValueError, RuntimeError) as error:
            print(f"[!] 部署未完成，请核对入口与恢复记录：{_deployment_error(error)}", file=sys.stderr)
            return 1

    if setting:
        # 多项配置在同一把锁下合并，任一项无效时不能留下部分成功的结果。
        changes = {}
        if args.always_nm:
            changes["nm_skills.always_enable_project_ledger"] = args.always_nm == "true"
        if args.gf_mode:
            changes["persona.talk_like_girlfriend.default_enabled"] = args.gf_mode == "true"
        if args.set_private_remote:
            changes["evolution_vault.private_git_remote"] = args.set_private_remote
        try:
            if len(changes) == 1:
                saved = config_manager.set_value(*next(iter(changes.items())))
            else:
                saved = config_manager.update_values(changes)
        except Exception as error:
            print(f"[!] 配置写入异常（{type(error).__name__}）", file=sys.stderr)
            return 1
        if not saved:
            print("[!] 配置未写入，请检查配置结构和文件权限。", file=sys.stderr)
            return 1
        for key, value in changes.items():
            if key == "evolution_vault.private_git_remote":
                print("[OK] 私有远端配置已更新")
            else:
                print(f"[OK] {key} 已更新为: {str(value).lower()}")
        return 0

    if getattr(args, "init_private_repo", False):
        # 用户显式同意才走到这里。这是**独立动作**：做完就返回，绝不落进下面的
        # run_auto_setup——那会顺手改写配置并 connect_agents() 同步全部宿主目录，
        # 用户只是同意建私有库，不该被顺带做这些。
        try:
            if __package__:
                from . import private_repo
            else:
                import private_repo
            _r = private_repo.init(consent=not getattr(args, "dry_run", False),
                                   dry_run=bool(getattr(args, "dry_run", False)))
        except Exception as e:
            print(f"[!] 私有库初始化失败（{type(e).__name__}），请先核对本机配置和仓库状态。", file=sys.stderr)
            return 1
        if not isinstance(_r, dict):
            print("[!] 无法确认私有库初始化结果，请先核对仓库状态。", file=sys.stderr)
            return 1
        rebuild = ("如需重建，请先备份手动编辑的内容。以下两条命令仅更新本机文件。\n"
                   "    运行 python scripts/private_repo.py project 重建项目说明。\n"
                   "    运行 python scripts/private_repo.py timeline --for-sync 按同步开关重建时间线摘要。\n"
                   "    重建后用 python scripts/sync_evolution.py --plan 预演并核对同步范围。")
        if _r.get("reason") == "dry-run":
            print("[i] 私有库建立计划（尚未执行）")
            print("    1. 检查忽略规则，按需初始化本地 Git 仓库。")
            print("    2. 项目说明和时间线仅生成缺失入口，保留现有文件及已有暂存。")
            print("    3. 按同步规则审核并提交，关闭 sync.enabled 时排除 memory/。")
            print("    4. 按需创建私有远端，检查待发布历史后向 origin/main 快进推送。")
            print(f"    {rebuild}")
            return 0
        kept = _r.get("preserved_entries")
        keep_hint = "已有入口原样保留。" + rebuild
        if _r.get("created") is True and _r.get("pushed") is True:
            print("[OK] 私有库已建立并推送")
            # 路径从 private_repo 的常量取：两份入口 2026-12-05 已搬到私有库根目录，
            # 这里写死旧路径会让用户建库成功后去读一份不存在（甚至已被删）的文件。
            _p_rel = getattr(private_repo, "PROJECT_REL", "PROJECT.md")
            _t_rel = getattr(private_repo, "TIMELINE_REL", "TIMELINE.md")
            print(f"     项目说明: .evolution/{_p_rel}  时间线: .evolution/{_t_rel}")
            if type(kept) is int and kept > 0:
                print(f"[i] {keep_hint}")
            return 0
        if _r.get("created") is True:
            # 仓库建好了但没推上去：**不能**说「已建立并推送」。数据此刻只在本机。
            print("[!] 私有库已建立但未推送，请先检查同步计划和远端状态。", file=sys.stderr)
            print("     确认原因并处理后，可重跑 python scripts/private_repo.py init --yes",
                  file=sys.stderr)
            if type(kept) is int and kept > 0:
                print(f"[i] {keep_hint}", file=sys.stderr)
            return 1
        state = "未生成初始化计划" if args.dry_run else "私有库初始化未完成"
        if _r.get("committed") is True:
            state = "已生成本机提交，私有远端尚未就绪"
        print(f"[!] {state}。{_private_setup_failure(_r.get('reason'))}", file=sys.stderr)
        return 1

    if args.auto:
        _leave_deployment_cwd(None)
        return 0 if run_auto_setup(
            always_nm=True,
            girlfriend_mode=False,
            kb_sync_gf=True,
            private_git="",
            connect_all_agents=True
        ) else 1

    # 首次使用也只展示状态。实际初始化由 --auto 或路由器显式触发。
    return 0 if print_status() else 1


def main():
    """保留参数错误和既有退出码，避免外部异常的回溯暴露本地数据。"""
    try:
        return _run_cli()
    except Exception as error:
        print(f"[!] 向导操作中断，请先确认当前状态。{_deployment_error(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if __package__:
        from .runtime_io import configure_cli_streams
    else:
        from runtime_io import configure_cli_streams
    configure_cli_streams()
    # 必须把 main() 的返回值交给 sys.exit：`--init-private-repo` 失败时 return 1，
    # 写成裸 main() 会让进程退出码恒为 0（agy 第 67 轮实测）。
    sys.exit(main())
