#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
agent_memory.py — auto-skills 私有记忆层（任意 agent 共用一套记忆）

为什么需要它
------------
DSH / Codex / Claude / Cursor / Gemini 各自把「长期记忆 + 用户档案 + 项目关键记忆」
写在自己家的目录里（~/.dsh/memories、~/.codex/AGENTS.md …）。换一个 agent 就换一份
记忆，谁也读不到别人记下的东西；同一台机器上还会同时存在多份互相漂移的副本。

本模块把「记忆」从「某个 agent 的私有目录」里拆出来，放进 auto-skills 的**私有层**
`.evolution/memory/`（私有库 skills-Management，不是公开库），给所有 agent 同一套入口：

    python scripts/agent_memory.py status                # 我在哪、有什么、同步开没开
    python scripts/agent_memory.py read memory           # 读全局长期记忆
    python scripts/agent_memory.py append daily --text "今天做了什么"
    python scripts/agent_memory.py search 污染清理        # 跨文件搜索

设计约束（改之前先读）
----------------------
1. **只搬「记忆形状」的文件**：MEMORY.md / USER.md / *-archive.md / TODOS-*.md /
   daily/*.md / projects/<id>/{MEMORY,KEY}*.md。DSH 的 prompts.json（9.9MB）、
   *.bak-*、session-orch/、以及 3 个项目级嵌套 .git 一律不进来 —— 它们要么是
   运行期状态，要么会把私有库撑爆，要么会在 git 里变成子仓库引用（gitlink）。
   导入用**白名单**而不是黑名单：黑名单的宿命就是漏。
2. **跨端同步默认关闭**。开关是 `.evolution/memory/config.yaml` 的 `sync.enabled`；
   关闭时 scripts/sync_evolution.py 会把 memory/ 排除出提交（写进本机的
   .git/info/exclude，不动共享的 .gitignore），打开后才随私有库一起走。
3. **写入是追加式**，条目格式与 DSH 一致（`[id:xxxxxxxx] [YYYY-MM-DD] 正文`，
   条目之间单独一行 `§`），这样两个 agent 读同一份文件时格式不打架。
4. **失败必须可见**：写失败打印 `[ERROR]` 并非零退出，不静默吞（本项目踩过
   「静默失败看起来像成功」的坑）。

环境变量（测试与多机部署用）
----------------------------
- AUTO_SKILLS_MEMORY_DIR     记忆层根目录（默认 <仓库>/.evolution/memory）
- AUTO_SKILLS_DSH_MEMORIES   DSH 记忆目录（import/export 的来源/目标）
- AUTO_SKILLS_CODEX_AGENTS   Codex 规则文件（默认 ~/.codex/AGENTS.md）
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover - 老终端
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_MEMORY_DIR = SKILL_ROOT / ".evolution" / "memory"

MEMORY_ENV = "AUTO_SKILLS_MEMORY_DIR"
DSH_ENV = "AUTO_SKILLS_DSH_MEMORIES"
CODEX_ENV = "AUTO_SKILLS_CODEX_AGENTS"
DSH_AGENTS_ENV = "AUTO_SKILLS_DSH_AGENTS"

SEP = "§"

# 白名单：只有这些文件属于「记忆形状」，其余一律不导入
GLOBAL_FILES = (
    "MEMORY.md",
    "USER.md",
    "MEMORY-archive.md",
    "USER-archive.md",
    "TODOS-life.md",
    "TODOS-work.md",
)
PROJECT_FILES = (
    "MEMORY.md",
    "KEY.md",
    "MEMORY-archive.md",
    "KEY-archive.md",
)

DEFAULT_CONFIG = """\
# auto-skills 私有记忆层配置
# 本文件随私有库走；sync.enabled 是「跨端同步」的唯一开关。
# 因为它随库同步，它是**全局开关**而不是每台机器一份：克隆私有库的新机器一落地就是
# 库里记的值（`DEFAULT_CONFIG` 里的 false 只对「从没有过私有库」的首次初始化生效）。
version: 1

sync:
  # false = 只在本地（当前设置）：记忆照常读写，但不提交、不推送、不跨机器。
  # true  = 随私有库 skills-Management 一起同步（memory/ 会被纳入提交）。
  enabled: false
  remote: origin
  branch: main

# 各 agent 的记忆/规则落点：import / export 用它决定从哪读、往哪写。
# 换机器时只改这里，代码不用动。
agents:
  dsh_memories: ~/.dsh/memories
  dsh_agents: ~/.dsh/AGENTS.md
  codex_agents: ~/.codex/AGENTS.md
"""

ARCHIVE_HEADER = (
    "<!-- auto-skills 私有记忆层 · 归档轨\n"
    "     主文件里被替换/过期/超量的旧条目移到这里，保持主文件可读。\n"
    "     条目格式与主文件一致：[id:xxxxxxxx] [YYYY-MM-DD] 正文，条目间单独一行 § -->\n"
)


# --------------------------------------------------------------------------- #
# 基础 IO
# --------------------------------------------------------------------------- #
def memory_dir() -> Path:
    """记忆层根目录。环境变量优先，便于测试完全隔离。"""
    raw = (os.environ.get(MEMORY_ENV) or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).resolve()
    return DEFAULT_MEMORY_DIR


def dsh_memories() -> Path:
    raw = (os.environ.get(DSH_ENV) or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).resolve()
    return Path(os.path.expanduser(str(read_config().get("agents.dsh_memories") or "~/.dsh/memories")))


def codex_agents() -> Path:
    raw = (os.environ.get(CODEX_ENV) or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).resolve()
    return Path(os.path.expanduser(str(read_config().get("agents.codex_agents") or "~/.codex/AGENTS.md")))


def dsh_agents() -> Path:
    """DSH 的全局规则文件（所有工作区生效）。默认 ~/.dsh/AGENTS.md。"""
    raw = (os.environ.get(DSH_AGENTS_ENV) or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).resolve()
    return Path(os.path.expanduser(str(read_config().get("agents.dsh_agents") or "~/.dsh/AGENTS.md")))


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        print(f"[ERROR] 读取失败 {path}: {exc}")
        return ""


def _write(path: Path, text: str) -> bool:
    """原子写（同目录临时文件 + 替换）。newline='\\n' 保证跨端 diff 稳定。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex[:8])
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
        return True
    except OSError as exc:
        print(f"[ERROR] 写入失败 {path}: {exc}")
        return False


def _append_text(path: Path, text: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return True
    except OSError as exc:
        print(f"[ERROR] 追加失败 {path}: {exc}")
        return False


def read_config() -> Dict[str, str]:
    """极简两层 YAML 读取（section.key -> str）。只认本项目自己写的这几个键，
    避免为此引入新依赖；解析不了的复杂结构一律忽略而不是猜。"""
    out: Dict[str, str] = {}
    section = ""
    for raw in _read(memory_dir() / "config.yaml").splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).rstrip()
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            if line.strip().endswith(":"):
                section = line.strip()[:-1]
            continue
        m = re.match(r"^\s+([\w.-]+)\s*:\s*(.*)$", line)
        if m and section:
            out[f"{section}.{m.group(1)}"] = m.group(2).strip().strip("'\"")
    return out


def truthy(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    txt = str(value).strip().lower()
    if txt in ("1", "true", "yes", "on", "y"):
        return True
    if txt in ("0", "false", "no", "off", "n", ""):
        return False
    return default


def sync_enabled() -> bool:
    """跨端同步开关。默认 False：没写配置也当关闭，绝不让记忆悄悄进公开/私有库。"""
    return truthy(read_config().get("sync.enabled"), default=False)


def set_config(dotted: str, value: str) -> Tuple[bool, str]:
    """就地改一行，保留注释与排版（不做整文件重排）。"""
    path = memory_dir() / "config.yaml"
    parts = dotted.split(".")
    if len(parts) != 2:
        return False, "只支持 section.key 形式，如 sync.enabled"
    section, key = parts
    text = _read(path)
    if not text.strip():
        text = DEFAULT_CONFIG
    lines = text.splitlines()
    sec_idx = next(
        (i for i, ln in enumerate(lines) if ln.strip() == f"{section}:" and not ln.startswith((" ", "\t"))),
        None,
    )
    if sec_idx is None:
        lines += ["", f"{section}:", f"  {key}: {value}"]
        return (_write(path, "\n".join(lines) + "\n"), dotted)
    end = len(lines)
    for j in range(sec_idx + 1, len(lines)):
        ln = lines[j]
        if ln.strip() and not ln.startswith((" ", "\t")):
            end = j
            break
    for j in range(sec_idx + 1, end):
        m = re.match(r"^(\s+)" + re.escape(key) + r"\s*:", lines[j])
        if m:
            lines[j] = f"{m.group(1)}{key}: {value}"
            return (_write(path, "\n".join(lines) + "\n"), dotted)
    lines.insert(sec_idx + 1, f"  {key}: {value}")
    return (_write(path, "\n".join(lines) + "\n"), dotted)


# --------------------------------------------------------------------------- #
# 目录骨架
# --------------------------------------------------------------------------- #
def ensure_layout() -> List[str]:
    """建骨架，返回「本次新建了什么」（已存在的不动）。幂等。"""
    root = memory_dir()
    created: List[str] = []
    for sub in ("daily", "projects"):
        d = root / sub
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            created.append(f"{sub}/")
    if not (root / "config.yaml").exists():
        if _write(root / "config.yaml", DEFAULT_CONFIG):
            created.append("config.yaml")
    for name in ("MEMORY.md", "USER.md"):
        if not (root / name).exists():
            if _write(root / name, ""):
                created.append(name)
    for name in ("MEMORY-archive.md", "USER-archive.md"):
        if not (root / name).exists():
            if _write(root / name, ARCHIVE_HEADER):
                created.append(name)
    gi = root / ".gitignore"
    if not gi.exists():
        if _write(
            gi,
            "# 记忆层只收「记忆形状」的文件；其它落到这里的运行期产物不进版本库\n"
            "*.tmp*\n*.log\n__pycache__/\n**/.git/\n",
        ):
            created.append(".gitignore")
    return created


# --------------------------------------------------------------------------- #
# 条目格式
# --------------------------------------------------------------------------- #
def make_entry(text: str) -> str:
    body = " ".join(str(text).strip().split())
    return f"[id:{uuid.uuid4().hex[:8]}] [{datetime.now().strftime('%Y-%m-%d')}] {body}"


def append_entry(path: Path, text: str) -> bool:
    """追加一条记忆。非空文件先确保以 § 收尾，再加条目，保持 DSH 的段落约定。"""
    if not str(text).strip():
        return False
    existing = _read(path)
    chunk = ""
    if existing.strip() and not existing.rstrip().endswith(SEP):
        chunk += f"\n{SEP}\n"
    chunk += make_entry(text) + f"\n{SEP}\n"
    return _append_text(path, chunk)


def append_daily(text: str, when: Optional[datetime] = None) -> Tuple[bool, Path]:
    """每日日志：一天一个文件，`- [HH:MM] 正文` 追加。"""
    when = when or datetime.now()
    path = memory_dir() / "daily" / f"{when.strftime('%Y-%m-%d')}.md"
    if not str(text).strip():
        return False, path
    prefix = ""
    if not path.exists():
        prefix = f"# {when.strftime('%Y-%m-%d')}\n\n"
    line = f"- [{when.strftime('%H:%M')}] {' '.join(str(text).strip().split())}\n"
    return (_append_text(path, prefix + line)), path


# --------------------------------------------------------------------------- #
# 作用域解析
# --------------------------------------------------------------------------- #
SCOPES = ("memory", "user", "agents", "daily", "archive-memory", "archive-user", "project", "key")


def index_path() -> Path:
    return memory_dir() / "projects" / "index.json"


def load_index() -> Dict[str, Dict[str, str]]:
    raw = _read(index_path())
    if not raw.strip():
        return {"projects": {}}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"projects": {}}
    if not isinstance(data, dict):
        return {"projects": {}}
    data.setdefault("projects", {})
    return data


def save_index(data: Dict[str, Dict[str, str]]) -> bool:
    return _write(index_path(), json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def derive_id(path_like: str) -> str:
    """没有绑定时给路径派生一个稳定 id（md5 前 12 位）。
    注意：DSH 自己的 id 是它内部算法，与这里不同源——所以「绑定」优先于派生。"""
    import hashlib

    key = os.path.normcase(os.path.abspath(os.path.expanduser(str(path_like)))).lower()
    return hashlib.md5(key.encode("utf-8")).hexdigest()[:12]


def resolve_project(project: Optional[str]) -> Tuple[str, str]:
    """返回 (id, 说明)。project 可以是目录名 id、路径，或 None=当前工作目录。"""
    proj = (project or "").strip()
    data = load_index().get("projects", {})
    if proj and proj in data.get("ids", {}):
        return proj, "按 id"
    raw = proj or os.getcwd()
    norm = os.path.normcase(os.path.abspath(os.path.expanduser(raw))).lower()
    for pid, meta in data.items():
        if pid == "ids":
            continue
        if isinstance(meta, dict) and os.path.normcase(str(meta.get("path", ""))).lower() == norm:
            return pid, f"按路径绑定 {meta.get('path')}"
    if proj and (memory_dir() / "projects" / proj).is_dir():
        return proj, "按已存在目录"
    return derive_id(raw), f"派生自 {raw}"


def scope_file(scope: str, project: Optional[str] = None) -> Optional[Path]:
    """作用域 -> 文件路径。project/key 需要项目解析。"""
    root = memory_dir()
    if scope == "memory":
        return root / "MEMORY.md"
    if scope == "user":
        return root / "USER.md"
    if scope == "agents":
        return root / "AGENTS.md"
    if scope == "archive-memory":
        return root / "MEMORY-archive.md"
    if scope == "archive-user":
        return root / "USER-archive.md"
    if scope == "daily":
        return root / "daily" / f"{datetime.now().strftime('%Y-%m-%d')}.md"
    if scope in ("project", "key"):
        pid, _ = resolve_project(project)
        return root / "projects" / pid / ("MEMORY.md" if scope == "project" else "KEY.md")
    return None


# --------------------------------------------------------------------------- #
# import / export
# --------------------------------------------------------------------------- #
def _rel_files(src: Path) -> List[Tuple[Path, str]]:
    """按白名单枚举 src 下属于「记忆形状」的文件 -> [(绝对路径, 相对路径)]。"""
    out: List[Tuple[Path, str]] = []
    if not src.is_dir():
        return out
    for name in GLOBAL_FILES:
        f = src / name
        if f.is_file():
            out.append((f, name))
    daily = src / "daily"
    if daily.is_dir():
        for f in sorted(daily.glob("*.md")):
            if f.is_file():
                out.append((f, f"daily/{f.name}"))
    proj_root = src / "projects"
    if proj_root.is_dir():
        for pdir in sorted(p for p in proj_root.iterdir() if p.is_dir()):
            for name in PROJECT_FILES:
                f = pdir / name
                if f.is_file():
                    out.append((f, f"projects/{pdir.name}/{name}"))
    return out


def _backup(path: Path, tag: str) -> None:
    """覆盖前留档：<记忆层父目录>/archive/<tag>/<相对路径>。失败不阻断（但会打印）。

    落点跟着 memory_dir() 走，而不是写死 SKILL_ROOT：否则跑隔离回归（记忆层指向临时目录）
    也会往真实 `.evolution/archive/` 里灌 memory-import-* 目录（实测攒了 26 个）。
    """
    if not path.exists():
        return
    try:
        rel = path.resolve().relative_to(memory_dir().resolve())
    except ValueError:
        rel = Path(path.name)
    dest = memory_dir().parent / "archive" / tag / rel
    if not _write(dest, _read(path)):
        print(f"[WARN] 备份失败（继续）: {dest}")


def import_from(source: Optional[Path], dry: bool = False, force: bool = False,
                journal: bool = True) -> Dict[str, int]:
    """把一个 agent 的记忆目录按形状导入私有记忆层。幂等：只覆盖「源更新」的文件。

    `journal=False` 用于「推送到私有库之前自动快照」这条路径：import 会写一行
    journal/ 记录，而 journal/ 本身是要提交的内容之一，写在 `git add -A` 之前就等于
    「本轮必然有改动」，会让同步侧 `did_work` 的判空守卫失效（并发后到者每轮凭空
    产出两个纯噪音提交）。调用方只在真正写入文件时才需要那条日志。

    内容相同一律跳过（先比内容、再比 mtime）：DSH 每轮都会重写当天日志，
    光看 mtime 会把「内容没变只被 touch」也算成一次改动，凭空制造提交。
    """
    src = Path(source) if source else dsh_memories()
    stats = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0, "planned": 0}
    if not src.is_dir():
        print(f"[ERROR] 来源目录不存在: {src}")
        return {"copied": 0, "skipped": 0, "missing": 1, "failed": 0, "planned": 0}
    ensure_layout()
    tag = f"memory-import-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    for f, rel in _rel_files(src):
        target = memory_dir() / rel
        src_text = _read(f)
        if target.exists() and not force:
            target_text = _read(target)
            # 空来源绝不覆盖有内容的私有层：DSH 侧被重置/清空（升级、重建 memories、
            # 写坏成 0 字节）时，这条快照会把已同步的记忆清空并推送上去，是单向且
            # 会跨端的丢数据。私有层里那份 `archive/` 留档不进版本库，救不回远端。
            # 确需清空时用 --force（跳过全部「要不要覆盖」判断）。
            if not src_text.strip() and target_text.strip():
                stats["skipped"] += 1
                print(f"  [=] {rel}：来源为空、私有层有内容，跳过"
                      f"（防止清空已同步记忆；确需清空请用 --force）")
                continue
            if target_text == src_text:
                stats["skipped"] += 1
                continue
            # 空占位（init 建的空 MEMORY.md/USER.md）不算「已有内容」：
            # 它的 mtime 必然比源新，按 mtime 判会永久挡住首次导入。
            if target.stat().st_size > 0 and f.stat().st_mtime <= target.stat().st_mtime:
                stats["skipped"] += 1
                continue
        print(("  [dry] " if dry else "  [+] ") + rel)
        if dry:
            stats["planned"] += 1
            continue
        if target.exists():
            _backup(target, tag)
        # 只有真的写进去才算「写入」：先计数再写会让「拒绝访问/占用」也报成成功，
        # 而这条汇总正是事后判断「快照有没有生效」的唯一凭据。
        if _write(target, src_text):
            stats["copied"] += 1
        else:
            stats["failed"] += 1
            print(f"[ERROR] 导入失败: {rel}")
    if not dry and journal:
        # ok 必须跟着 failed 走：全失败还写 ok=True，等于账本自证成功。
        journal_record("memory", ok=(stats["failed"] == 0), action="import",
                       source=str(src), files=stats["copied"],
                       skipped=stats["skipped"], failed=stats["failed"])
    _tail_note = f" / 失败 {stats['failed']}" if stats["failed"] else ""
    if dry:
        print(f"[dry] import: 将写入 {stats['planned']} / 跳过 {stats['skipped']}（来源 {src}）")
    else:
        # 前缀跟着事实走：全失败不能用 [OK]，部分失败用 [WARN]。
        _pfx = ("[ERROR]" if (stats["failed"] and not stats["copied"])
                else ("[WARN]" if stats["failed"] else "[OK]"))
        print(f"{_pfx} import: 写入 {stats['copied']} / 跳过 {stats['skipped']}"
              f"{_tail_note}（来源 {src}）")
    return stats


def export_to(target: Optional[Path], dry: bool = False, force: bool = False) -> Dict[str, int]:
    """把私有记忆层的文件写回某个 agent 的记忆目录（私有层为准）。覆盖前留档。"""
    dst = Path(target) if target else dsh_memories()
    stats = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0, "planned": 0}
    if not dst.exists():
        print(f"[ERROR] 目标目录不存在: {dst}")
        # 用 missing 标失败，不要借用 skipped：「跳过」在导出里是幂等的正常结果，
        # 把它当失败会让「再导一次」永远非零退出。
        return {"copied": 0, "skipped": 0, "missing": 1, "failed": 0, "planned": 0}
    tag = f"memory-export-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    for f, rel in _rel_files(memory_dir()):
        out = dst / rel
        src_text = _read(f)
        if out.exists() and not force:
            # 空来源不得抹掉目标侧内容（与 import 同一条守卫：防止一次 0 字节的
            # 私有层文件把 agent 自己正在用的记忆清空）。确需清空用 --force。
            if not src_text.strip() and _read(out).strip():
                stats["skipped"] += 1
                print(f"  [=] {rel}：私有层为空、目标有内容，跳过（防止清空；确需清空请用 --force）")
                continue
            if out.stat().st_mtime >= f.stat().st_mtime:
                stats["skipped"] += 1
                continue
        print(("  [dry] " if dry else "  [>] ") + rel)
        if dry:
            stats["planned"] += 1
            continue
        if out.exists():
            _backup(out, tag)
        if _write(out, src_text):
            stats["copied"] += 1
        else:
            stats["failed"] += 1
            print(f"[ERROR] 导出失败: {rel}")
    if not dry:
        journal_record("memory", ok=(stats["failed"] == 0), action="export",
                       target=str(dst), files=stats["copied"],
                       failed=stats["failed"])
    _tail_note = f" / 失败 {stats['failed']}" if stats["failed"] else ""
    if dry:
        print(f"[dry] export: 将写入 {stats['planned']} / 跳过 {stats['skipped']}（目标 {dst}）")
    else:
        _pfx = ("[ERROR]" if (stats["failed"] and not stats["copied"])
                else ("[WARN]" if stats["failed"] else "[OK]"))
        print(f"{_pfx} export: 写入 {stats['copied']} / 跳过 {stats['skipped']}"
              f"{_tail_note}（目标 {dst}）")
    return stats


def import_agents_md(dry: bool = False, source: Optional[Path] = None,
                     force: bool = False) -> str:
    """把 agent 的全局规则（AGENTS.md）收进记忆层，作为共享规则文件。

    来源优先 DSH 的 `~/.dsh/AGENTS.md`（其适用范围是所有工作区，且本机真实在用），
    没有时才退回 Codex 的 `~/.codex/AGENTS.md`。内容相同一律跳过，避免制造无谓提交。

    `force=True` 跳过「空来源」与「mtime 更旧」这两道守卫（与 import/export 的
    `--force` 同义）：用户确实想把私有层那份清空或回退时，这是唯一逃生口——
    否则这条路径上没有任何办法覆盖（独立复查指出的不一致）。
    """
    src = Path(source).expanduser() if source else None
    if src is None or not src.is_file():
        for cand in (dsh_agents(), codex_agents()):
            if cand.is_file():
                src = cand
                break
    if src is None or not src.is_file():
        print(f"[WARN] 未找到 agent 规则文件: {dsh_agents()} / {codex_agents()}")
        return "missing"
    dst = memory_dir() / "AGENTS.md"
    text = _read(src)
    if dst.exists() and not force:
        dst_text = _read(dst)
        if dst_text == text:
            print(f"[=] AGENTS.md 已是最新（来源 {src}）")
            return "skipped"
        # 空来源不得清空已同步的全局规则：AGENTS.md 是「所有工作区生效」的规则文件，
        # 被一次 0 字节快照清掉会连同私有库一起跨端失效（与 import_from 同一守卫）。
        if not text.strip() and dst_text.strip():
            print(f"[WARN] 来源 AGENTS.md 为空、私有层有内容：跳过（防止清空共享规则；来源 {src}）")
            return "skipped"
        if src.stat().st_mtime <= dst.stat().st_mtime and not source:
            # 不覆盖是刻意的（私有层那份更新），但文案不能说「已是最新」：内容其实不同，
            # 这种口径差会让「为什么我的规则没被同步」变得查不出来。
            print(f"[=] AGENTS.md 未覆盖（来源 mtime 不新于私有层，来源 {src}）")
            return "skipped"
    if dry:
        print(f"  [dry] AGENTS.md  <- {src}")
        return "copied"
    if dst.exists():
        _backup(dst, f"memory-import-{datetime.now().strftime('%Y%m%dT%H%M%S')}")
    ok = _write(dst, text)
    print(f"[OK] AGENTS.md 已收录共享规则（来源 {src}）" if ok else "[ERROR] AGENTS.md 写入失败")
    return "copied" if ok else "error"


def pull_from_dsh(journal: bool = False) -> Dict[str, int]:
    """把 DSH 的五轨记忆 + 全局规则快照进私有记忆层，供「调用即推送」链路调用。

    覆盖范围就是用户点名的九类：项目日志(projects/<id>/MEMORY.md)、项目关键记忆(KEY.md)、
    项目关键记忆归档(KEY-archive.md)、今日/历史日志(daily/*.md)、USER.md、MEMORY.md、
    USER-archive.md、MEMORY-archive.md，以及全局规则 AGENTS.md。

    每一步都独立兜底：记忆没能快照成功，也不能让私有库的其余内容推不上去。
    """
    stats = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0, "agents_md": "skipped"}
    try:
        one = import_from(None, journal=journal)
        for k in ("copied", "skipped", "missing", "failed"):
            stats[k] += int(one.get(k, 0) or 0)
    except Exception as exc:  # noqa: BLE001 - 快照失败不阻断推送
        print(f"[WARN] 记忆文件快照失败: {exc}")
        stats["missing"] += 1
    try:
        stats["agents_md"] = import_agents_md()
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] 全局规则快照失败: {exc}")
        stats["agents_md"] = "error"
    return stats


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def _tail(text: str, n: int) -> str:
    lines = text.rstrip().splitlines()
    return "\n".join(lines[-n:]) if n > 0 else text


def read_scope(scope: str, project: Optional[str] = None, tail: int = 0) -> str:
    path = scope_file(scope, project)
    if path is None:
        print(f"[ERROR] 未知作用域: {scope}（可用：{', '.join(SCOPES)}）")
        return ""
    if not path.exists():
        return ""
    return _tail(_read(path), tail)


def search(keyword: str, scopes: Optional[List[str]] = None) -> int:
    """跨作用域搜索，命中输出 `相对路径:行号: 行内容`。返回命中数。"""
    kw = keyword.lower()
    hits = 0
    root = memory_dir()
    targets: List[Tuple[Path, str]] = []
    for f, rel in _rel_files(root):
        targets.append((f, rel))
    agents = root / "AGENTS.md"
    if agents.is_file():
        targets.append((agents, "AGENTS.md"))
    if scopes:
        wanted = tuple(scopes)
        targets = [(f, r) for f, r in targets
                   if any(r == s or r.startswith(s.split("/")[0]) or r.startswith(s) for s in wanted)]
    for f, rel in targets:
        for i, line in enumerate(_read(f).splitlines(), 1):
            if kw in line.lower():
                print(f"{rel}:{i}: {line.strip()[:200]}")
                hits += 1
    print(f"[OK] 命中 {hits} 行（关键词 {keyword!r}）")
    return hits


def list_tree() -> Dict[str, object]:
    root = memory_dir()
    info: Dict[str, object] = {"root": str(root), "files": []}
    for f, rel in _rel_files(root):
        info["files"].append({"rel": rel, "bytes": f.stat().st_size})
    agents = root / "AGENTS.md"
    if agents.is_file():
        info["files"].append({"rel": "AGENTS.md", "bytes": agents.stat().st_size})
    return info


def status() -> Dict[str, object]:
    root = memory_dir()
    tree = list_tree()
    data = load_index().get("projects", {})
    real_projects = sorted(
        p.name for p in (root / "projects").iterdir() if p.is_dir()
    ) if (root / "projects").is_dir() else []
    return {
        "memory_dir": str(root),
        "exists": root.is_dir(),
        "sync_enabled": sync_enabled(),
        "config": read_config(),
        "files": len(tree["files"]),
        "bytes": sum(int(f["bytes"]) for f in tree["files"]),
        "projects": len(real_projects),
        "bound_projects": len([k for k in data if k != "ids"]),
        "dsh_memories": str(dsh_memories()),
        "codex_agents": str(codex_agents()),
    }


# --------------------------------------------------------------------------- #
# 日志（可选依赖，缺失不影响主流程）
# --------------------------------------------------------------------------- #
try:
    from op_journal import record as journal_record
except Exception:  # pragma: no cover
    def journal_record(*_a, **_k):
        return False


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent_memory.py",
        description="auto-skills 私有记忆层：任意 agent 共用一套长期记忆/用户档案/项目关键记忆",
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("where", help="打印各落点路径")
    sub.add_parser("init", help="建目录骨架（幂等）")

    p_cfg = sub.add_parser("config", help="查看/修改配置")
    p_cfg.add_argument("--set", metavar="KEY.VALUE", help="如 --set sync.enabled=true")

    p_read = sub.add_parser("read", help="读某个作用域")
    p_read.add_argument("scope", choices=SCOPES)
    p_read.add_argument("--project", help="项目路径或 id（project/key 作用域用）")
    p_read.add_argument("--tail", type=int, default=0, help="只看最后 N 行")

    p_app = sub.add_parser("append", help="追加一条记忆")
    p_app.add_argument("scope", choices=SCOPES)
    p_app.add_argument("--text", required=True)
    p_app.add_argument("--project", help="项目路径或 id")

    p_search = sub.add_parser("search", help="跨文件搜索")
    p_search.add_argument("keyword")
    p_search.add_argument("--scope", action="append", help="只在某个作用域/前缀里搜（可重复）")

    sub.add_parser("list", help="列出记忆层文件清单")
    sub.add_parser("status", help="总体状态（含同步开关）")

    p_imp = sub.add_parser("import", help="从 agent 目录导入记忆（幂等）")
    p_imp.add_argument("--from", dest="src", help="来源目录（默认 DSH 记忆目录）")
    p_imp.add_argument("--dry-run", action="store_true")
    p_imp.add_argument("--force", action="store_true",
                       help="跳过全部「要不要覆盖」判断（含空来源守卫）：源更旧也覆盖")

    p_exp = sub.add_parser("export", help="写回 agent 目录（私有层为准）")
    p_exp.add_argument("--to", dest="dst", help="目标目录（默认 DSH 记忆目录）")
    p_exp.add_argument("--dry-run", action="store_true")
    p_exp.add_argument("--force", action="store_true",
                       help="跳过全部「要不要覆盖」判断（含空来源守卫）")

    p_agents = sub.add_parser("import-agents", help="收录 agent 的全局规则（AGENTS.md）为共享规则")
    p_agents.add_argument("--force", action="store_true",
                          help="跳过「空来源/mtime 更旧」守卫（确需清空或回退私有层那份时用）")

    p_bind = sub.add_parser("bind", help="绑定「项目路径 <-> 项目 id」")
    p_bind.add_argument("path")
    p_bind.add_argument("--id", dest="pid", help="不填则用已有目录名/派生 id")

    sub.add_parser("projects", help="列出项目记忆目录与绑定")

    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return 0

    if args.cmd == "where":
        print(f"memory_dir    : {memory_dir()}")
        print(f"dsh_memories  : {dsh_memories()}")
        print(f"codex_agents  : {codex_agents()}")
        print(f"sync.enabled  : {sync_enabled()}")
        return 0

    if args.cmd == "init":
        created = ensure_layout()
        print(f"[OK] 记忆层就绪: {memory_dir()}")
        print("  新建: " + (", ".join(created) if created else "（无，已存在）"))
        return 0

    if args.cmd == "config":
        if args.set:
            if "=" not in args.set:
                print("[ERROR] 用法：--set sync.enabled=true")
                return 2
            key, value = args.set.split("=", 1)
            ok, _ = set_config(key.strip(), value.strip())
            if not ok:
                print("[ERROR] 写配置失败")
                return 1
            print(f"[OK] {key.strip()} = {value.strip()}")
        for k, v in sorted(read_config().items()):
            print(f"{k} = {v}")
        return 0

    if args.cmd == "read":
        path = scope_file(args.scope, args.project)
        if path is None:
            print(f"[ERROR] 未知作用域: {args.scope}")
            return 2
        text = read_scope(args.scope, args.project, args.tail)
        if not text:
            print(f"[=] 空（{args.scope} -> {path}）")
            return 0
        print(text)
        return 0

    if args.cmd == "append":
        if args.scope == "daily":
            ok, path = append_daily(args.text)
        else:
            path = scope_file(args.scope, args.project)
            if path is None:
                print(f"[ERROR] 未知作用域: {args.scope}")
                return 2
            ok = append_entry(path, args.text)
        if not ok:
            print("[ERROR] 追加失败（空文本或写入异常）")
            return 1
        journal_record("memory", ok=True, action="append", scope=args.scope, target=str(path))
        print(f"[OK] 已追加 -> {path}")
        return 0

    if args.cmd == "search":
        hits = search(args.keyword, args.scope)
        return 0 if hits else 1

    if args.cmd == "list":
        info = list_tree()
        print(f"根目录: {info['root']}")
        for item in info["files"]:
            print(f"  {item['rel']:52s} {item['bytes']:>9d}B")
        print(f"共 {len(info['files'])} 个文件")
        return 0

    if args.cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "import":
        src = Path(os.path.expanduser(args.src)) if args.src else None
        stats = import_from(src, dry=args.dry_run, force=args.force)
        # 退出码要跟事实一致：目录缺失与写失败都是失败（早先只看 missing，
        # 「写失败」也返回 0，脚本里完全看不出来）。
        return 0 if (stats.get("missing", 0) == 0 and stats.get("failed", 0) == 0) else 1

    if args.cmd == "export":
        dst = Path(os.path.expanduser(args.dst)) if args.dst else None
        stats = export_to(dst, dry=args.dry_run, force=args.force)
        # 注意别再拿 skipped 当失败：导出的「跳过」是幂等的正常结果，早先
        # `skipped>0 → 1` 让「再导一次」永远非零，而真正写失败（failed>0）返回 0。
        return 0 if (stats.get("missing", 0) == 0 and stats.get("failed", 0) == 0) else 1

    if args.cmd == "import-agents":
        res = import_agents_md(force=getattr(args, "force", False))
        return 0 if res in ("copied", "skipped") else 1

    if args.cmd == "bind":
        data = load_index()
        proj = data.setdefault("projects", {})
        pid = args.pid or derive_id(args.path)
        proj[pid] = {"path": os.path.abspath(os.path.expanduser(args.path))}
        data.setdefault("ids", {})[pid] = pid
        if not save_index(data):
            print("[ERROR] 写 index.json 失败")
            return 1
        print(f"[OK] 绑定 {args.path} <-> {pid}")
        return 0

    if args.cmd == "projects":
        data = load_index().get("projects", {})
        root = memory_dir() / "projects"
        dirs = sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
        print(f"记忆层项目目录 {len(dirs)} 个；已绑定 {len([k for k in data if k != 'ids'])} 个")
        for pid in dirs:
            meta = data.get(pid) if isinstance(data.get(pid), dict) else {}
            print(f"  {pid}  {meta.get('path', '(未绑定)')}")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
