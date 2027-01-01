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
`.evolution/memory/`（私有库 skills-private，不是公开库），给所有 agent 同一套入口：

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
2. **跨端同步默认关闭**。每台机器在 .evolution/memory/config.yaml 设置 sync.enabled。
   开启后只有审核通过的记忆文件会进入私有库，配置本身与本机运行状态始终排除。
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
from contextlib import contextmanager
import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

if __package__:
    from .runtime_io import configure_cli_streams, file_lock
    from . import private_sync_policy as _policy
else:
    _scripts = str(Path(__file__).resolve().parent)
    if _scripts not in sys.path and not any(
            os.path.normcase(os.path.abspath(p)) == os.path.normcase(_scripts)
            for p in sys.path if isinstance(p, str)):
        sys.path.insert(0, _scripts)
    from runtime_io import configure_cli_streams, file_lock
    import private_sync_policy as _policy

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
# 本文件只留本机。每台机器单独设置跨端同步开关 sync.enabled。
# projects/index.json 只记录本机路径。换机后在对应目录运行 bind . --id 原项目ID。
# 已跟踪的旧配置保留原状，自动同步不再提交该文件的变更。
version: 1

sync:
  # false = 只在本地（当前设置）：记忆照常读写，但不提交、不推送、不跨机器。
  # true  = 将审核通过的记忆文件纳入私有库同步。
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
def _unresolvable_link(p: Path) -> bool:
    """p 是否是**存在但无法解析**的 reparse point（自环 / 循环 / 目标缺失）。

    为什么需要这道显式判断：Python 3.13 起 `Path.resolve()` 改用非严格语义，
    **遇到符号链接自环不再抛 RuntimeError**（3.11/3.12 会抛），而是把链接自身的
    路径原样返回；junction 环更会解析成环里的另一头（均实测）。于是「靠
    resolve() 抛异常去发现自环」的围栏在 3.13 上静默失效。

    判据改用 stat：链接存在（lexists）且 `os.stat` 失败 ⇒ 不可解析
    （自环/循环抛 OSError [WinError 1921]；目标缺失抛 FileNotFoundError）。
    """
    try:
        if not os.path.lexists(str(p)):
            return False
        is_reparse = os.path.islink(str(p))
        if not is_reparse:
            _isj = getattr(os.path, "isjunction", None)
            is_reparse = bool(_isj and _isj(str(p)))
        if not is_reparse:
            return False
        os.stat(str(p))
        return False
    except OSError:
        return True


def memory_dir() -> Path:
    """记忆层根目录。环境变量优先，便于测试完全隔离。"""
    raw = (os.environ.get(MEMORY_ENV) or "").strip()
    if raw:
        # 3.13 的 resolve() 不抛自环异常，先显式判一次（见 _unresolvable_link）
        if _unresolvable_link(Path(os.path.expanduser(raw))):
            raise OSError(f"记忆层根无法解析（自环/循环链接/目标缺失）: {raw}")
        # 根自身可能是自环/循环链接：`resolve()` 抛 RuntimeError。统一收口成 OSError
        # （与 read_scope 的契约一致），否则 export_to / _rel_of_path 等直调方会撞出
        # 未捕的 RuntimeError（agy 第 42 轮实测：AUTO_SKILLS_MEMORY_DIR 指向自环时 export 直接崩）。
        try:
            return Path(os.path.expanduser(raw)).resolve()
        except (OSError, RuntimeError) as exc:
            raise OSError(f"记忆层根无法解析（疑似自环/循环链接）: {raw}（{exc}）") from exc
    try:
        approved = _policy.validate_evolution_root(DEFAULT_MEMORY_DIR.parent) / DEFAULT_MEMORY_DIR.name
        if _is_link_like(approved):
            raise OSError("默认记忆目录不可通过链接指向其他位置")
        return approved
    except _policy.PolicyError as exc:
        raise OSError("私有目录不可用（%s）" % exc) from None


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


SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}\Z")

# Windows 设备名与尾随点是「字符白名单」看不见的两种非法段名（AGY 第 23 轮复核实测）：
# · `projects/con/KEY.md` 被 NTFS 当成设备，写进去是 Errno 2（读回来恒空）；
# · `bind --id foo.` 成功，但 `projects/foo./KEY.md` 落盘时点被静默截掉，
#   于是 `append --project foo.` 写进了 `projects/foo/`，而 `read --project foo.`
#   又按字面找 `projects/foo./` —— 写进去就再也读不出来。
_WIN_RESERVED = ({"con", "prn", "aux", "nul"}
                 | {f"com{i}" for i in range(1, 10)}
                 | {f"lpt{i}" for i in range(1, 10)})


def safe_segment(seg: str) -> bool:
    """单层目录名能否安全落盘：字符白名单 + 非 Windows 保留名 + 不以点结尾。

    `CON.txt` 同样是设备（保留名只看首个点之前的部分），所以按 `split(".")[0]` 判。
    """
    if not seg or not SAFE_ID_RE.match(seg):
        return False
    if seg.endswith("."):
        return False
    if seg.split(".")[0].strip().lower() in _WIN_RESERVED:
        return False
    return True


def safe_project_id(seg: str) -> bool:
    """项目 id 是否可落盘**且**可寻址：`safe_segment` + 保留名 `ids`。

    `ids` 是 index.json 里 `projects.ids` 的保留键（`bind --id ids` 早就拒绝），
    但 `import` / `_expected_parent` 没拦：`projects/ids/KEY.md` 能导进来，
    之后 `resolve_project("ids")` 永远走「按 id 认」而不是这个目录，文件写进去就丢。
    守卫必须收在一处，否则又会多出一条只拦一半的路径（AGY 第 25 轮实测 landed=True）。
    """
    # 必须大小写不分：Windows 上 `projects/IDS` 与 `projects/ids` 是同一个目录，
    # 只挡小写等于没挡 —— 索引把 `ids` 当保留键，而目录系统把它当成普通名字。
    return safe_segment(seg) and seg.lower() != "ids"


SAFE_FILE_RE = re.compile(r"^\.?[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}\Z")


def safe_file_segment(seg: str) -> bool:
    """单层**文件名**能否安全落盘：允许点开头（`.gitignore`），其余同 `safe_segment`。

    为什么不直接复用 `safe_segment`：它的白名单首字符不接点，那是给目录名/项目 id 用的；
    拿它判根级文件会把记忆层自己的 `.gitignore` 骨架判成非法 —— `ensure_layout()` 里
    `_landing(".gitignore")` 返回 None，`.gitignore` 被静默丢掉（第 32 轮实测）。
    设备名仍按首个点之前的部分判（`con.txt` 同样是设备），尾随点/空白照样拒。
    """
    if not seg or not SAFE_FILE_RE.match(seg):
        return False
    if seg.endswith("."):
        return False
    if seg.split(".")[0].strip().lower() in _WIN_RESERVED:
        return False
    return True


def _inside_memory(path: Path) -> bool:
    """落点必须在记忆层内（预置 junction / 符号链接越界一律拒绝）。"""
    # 3.13 的 resolve() 对自环返回自身而不是抛异常，光靠下面的 relative_to 判不出来
    if _unresolvable_link(path):
        return False
    try:
        path.resolve().relative_to(memory_dir().resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        # ValueError=越界；OSError=解析失败（权限等）；RuntimeError=自环/循环链接
        # （3.11 的 resolve() 抛 `RuntimeError: Symlink loop from ...`，不是 OSError）。
        # 三者都按「不在层内」处理；漏捕 RuntimeError 会让读/写在自环上崩栈
        # 而不是拒绝（agy 第 40 轮同类残留实测）。
        return False


def _expected_parent(root_res: Path, rel: str) -> Optional[Path]:
    """rel 应当落在哪个目录（**按字面拼**，不 resolve）。非记忆形状返回 None。"""
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
    if any(p in (".", "..") for p in parts):
        # `daily/.` / `daily/..` 一律拒绝。这是**纵深防御**：全路径比较本身已能挡住
        # （`want` 保留未解析的 `..`，与解析后的 actual 不等）——变异 M33 实测 175/175
        # 仍全绿，故不把它当独立守卫；保留是为了「比较方式以后改宽」时仍有这道闸。
        return None
    low = [p.lower() for p in parts]
    if len(parts) == 1:
        # 根级文件同样要过 safe_segment：`con.md` 在 Win32 上是设备名（`daily/con.md`
        # 早已拒绝，根级此前漏了）；`MEMORY.md ` 的尾随空白也在这里被拒——Win32 会把它
        # 裁掉，于是与 `MEMORY.md` 落到同一个文件，「按字面比较」这道闸被绕过
        # （AGY 第 30 轮复核 P2）。
        return root_res if safe_file_segment(parts[0]) else None
    if len(parts) == 2 and low[0] == "daily":
        # 文件名也必须是安全段：`daily/con.md` 会被 Win32 当设备名（AGY 第 24 轮实测可导入）。
        return (root_res / "daily") if safe_segment(parts[1]) else None
    if len(parts) == 2 and low[0] == "projects" and low[1] == "index.json":
        return root_res / "projects"
    if len(parts) == 3 and low[0] == "projects" and safe_project_id(parts[1]):
        # 第 3 段（项目文件名）同样是落盘名：`projects/p1/con.md` 与根级 `con.md` 同类。
        # 目录段按小写比较是安全的：最终仍要逐字比「解析后的全路径」，Linux 上
        # `Daily/` 与 `daily/` 不是同一目录，比较不过照样拒。
        return (root_res / "projects" / parts[1]) if safe_file_segment(parts[2]) else None
    return None


def _ordinary_windows_target(value: str) -> Optional[str]:
    """仅将语义不变的 Windows 扩展盘符或标准 UNC 路径转换为普通形式。"""
    if not value.startswith("\\\\?\\"):
        return None
    tail = value[4:]
    if re.match(r"^[a-zA-Z]:\\", tail):
        ordinary = tail
        parts = tail[3:].split("\\")
    elif tail[:4].lower() == "unc\\":
        ordinary = "\\\\" + tail[4:]
        parts = tail[4:].split("\\")
        if (len(parts) < 3 or len(parts[0]) > 253
                or any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                       for label in parts[0].split("."))
                or parts[1].lower() in ("pipe", "mailslot", "ipc$")):
            return None
    else:
        return None
    for part in parts:
        if (not part or part.endswith(".") or part[-1].isspace()
                or re.search(r'[\x00-\x1f<>:"/|?*]', part)):
            return None
        stem = part.split(".", 1)[0].rstrip().lower()
        if (stem in _WIN_RESERVED or stem in ("conin$", "conout$", "clock$")
                or re.fullmatch(r"(?:com|lpt)[0¹²³]", stem)):
            return None
    return ordinary


def _same_landing(actual: Path, want: Path) -> bool:
    """并发创建目录时，Windows 的 resolve 可能仅一侧保留扩展路径前缀。"""
    left, right = os.path.normcase(str(actual)), os.path.normcase(str(want))
    if left == right:
        return True
    if os.name != "nt":
        return False
    return _ordinary_windows_target(left) == right or _ordinary_windows_target(right) == left


def _landing(rel: str, *, quiet=False) -> Optional[Path]:
    """记忆层内的相对落点 -> 可写路径；越界 / 跨轨 / 被链接改道一律 None。

    为什么不能只判「解析后仍在层内」（`_inside_memory`）：若 `memory/projects`
    本身被预置成指向层外的 junction，落点与根**同向解析**，检查恒真——实测
    `append key` 直接把 KEY.md 写到层外、`bind` 把 index.json 写到层外。
    这里改成比较「**解析后的父目录 == 该 rel 字面应在的目录**」：
      · projects 被换成层外链接 -> 父目录落到层外，与字面值不等 ⇒ 拒绝；
      · projects/<id> 指回记忆根（跨轨覆写全局 MEMORY.md）-> 同理拒绝；
      · MEMORY.md 被换成指向层外文件的链接 -> 文件解析到层外，父目录也不等 ⇒ 拒绝。
    """
    try:
        root_res = memory_dir().resolve()
    except (OSError, RuntimeError) as exc:
        if not quiet:
            print(f"[ERROR] 记忆层根无法解析，拒绝写入: {exc}", file=sys.stderr)
        return None
    exp = _expected_parent(root_res, rel)
    if exp is None:
        if not quiet:
            print(f"[ERROR] 落点形状非法（不属于记忆层任何一轨），已拒绝: {rel}", file=sys.stderr)
        return None
    path = memory_dir() / rel
    want = exp / Path(rel).name
    try:
        actual = path.resolve()
    except (OSError, RuntimeError):
        actual = None
    # 比「父目录相等」更严：同目录里把 `MEMORY.md` 指向 `config.yaml` 时父目录仍相等，
    # 只判父目录会放行，随后 `_append_text` 就把记忆追加进配置文件（第 21 轮实测）。
    # 注意：这一条与下面的 `path.is_symlink()` 功能重叠——变异 M24（把比较退回父目录）
    # 实测 170/170 仍全绿，因为同目录 symlink 已被 is_symlink 拦下。保留它是为了
    # 平台兜底（某些文件系统/挂载点上 is_symlink 与 resolve 的行为不一致）。
    if actual is None or not _same_landing(actual, want):
        if not quiet:
            print(f"[ERROR] 落点不在记忆层内（预置 junction/链接或跨轨），已拒绝: {path}", file=sys.stderr)
        return None
    try:
        st = path.stat()
    except FileNotFoundError:
        st = None
    except OSError as exc:
        if not quiet:
            print(f"[ERROR] 落点无法探测，拒绝写入: {path}: {exc}", file=sys.stderr)
        return None
    # is_symlink 不能挂在 `st is not None` 之下：悬空链接的 stat() 抛 FileNotFoundError，
    # 那样就永远跳过 symlink 检查（第 22 轮复核指出）。
    # POSIX 目录本身及其子目录的 .. 都计入链接数，不属于文件硬链接。
    if st is not None and rel in ("daily", "projects"):
        if _is_link_like(path) or not stat.S_ISDIR(st.st_mode):
            if not quiet:
                print(f"[ERROR] 记忆目录不可用，已拒绝: {path}", file=sys.stderr)
            return None
        return path
    if path.is_symlink() or (st is not None and (not stat.S_ISREG(st.st_mode) or st.st_nlink > 1)):
        # 硬链接（NTFS 上无管理员也能建）resolve 看不出来，写进去等于写到层外那个文件；
        # symlink 已被上面的全路径比较挡住，这里再判一次防平台差异。
        if not quiet:
            print(f"[ERROR] 落点是链接/硬链接（可能指向层外），已拒绝: {path}", file=sys.stderr)
        return None
    return path


def _layer_read(rel: str) -> str:
    """读记忆层内的相对文件，**必经 `_landing`**；越界/被链接改道一律抛 OSError。

    为什么「读」也要过围栏：`memory/MEMORY.md -> config.yaml`、`memory/projects/p1`
    被预置成层外 junction 时，export / search / list / load_index / drop_archived /
    _tomb_load 都会把层外内容当成记忆读出来，再由 export 原样写出去
    （AGY 第 23 轮复核实测：copied=5，`config.yaml` 与层外 `OUT/KEY.md` 真的被写出）。
    读失败绝不返回空串——空串在上层等于「零字节文件」，会顺手把目标侧内容覆盖掉。
    """
    path = _landing(rel)
    if path is None:
        raise OSError(f"落点不在记忆层内，拒绝读取: {rel}")
    return _read_strict(path)


def _fenced_child(root: Path, rel: str) -> Optional[Path]:
    """`root/rel` 必须按字面落在 `root` 内（不跟着链接走）；越界返回 None。

    语义与 `_landing` 相同，只是根目录可换 —— export 写的是**别人的 agent 目录**，
    那里同样可能被预置 junction / symlink：`dst/projects/p1` 指向 dst 之外时，
    `dst/rel` 会把 KEY.md 写到 dst 之外，而 rc 还是 0（AGY 第 24 轮复核实测）。
    """
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        print(f"[ERROR] 目标落点形状非法，已拒绝: {rel}", file=sys.stderr)
        return None
    if "\x00" in str(rel or ""):
        # 含 NUL 的路径会让 `path.resolve()` 抛 ValueError（不是 OSError），
        # 下面那个 `except (OSError, RuntimeError)` 接不住 —— 直接崩到调用方（agy 第 42 轮实测）。
        print(f"[ERROR] 目标落点含非法字符，已拒绝: {rel!r}", file=sys.stderr)
        return None
    path = root / rel
    try:
        want = root.resolve().joinpath(*parts)
    except (OSError, RuntimeError) as exc:
        print(f"[ERROR] 目标根无法解析，已拒绝: {root}（{exc}）", file=sys.stderr)
        return None
    try:
        actual = path.resolve()
    except (OSError, RuntimeError):
        actual = None
    if actual is None or os.path.normcase(str(actual)) != os.path.normcase(str(want)):
        print(f"[ERROR] 目标落点不在目标目录内（预置链接/跨轨），已拒绝: {path}",
              file=sys.stderr)
        return None
    try:
        st = path.stat()
    except OSError:
        st = None
    # 硬链接同样能把内容搬出目录：NTFS 上普通用户就能 `os.link()`，resolve() 看不出来。
    # AGY 第 25 轮实测：目标侧预置 `MEMORY-archive.md` 硬链接指向层外文件后 export
    # 把层外 SECRET_TOKEN 读出来并入导出、还留档进 archive/，下轮 import 即污染私有库。
    if path.is_symlink() or (st is not None and (not stat.S_ISREG(st.st_mode) or st.st_nlink > 1)):
        print(f"[ERROR] 目标是链接/硬链接（可能指向目录外），已拒绝: {path}", file=sys.stderr)
        return None
    return path
TOMBSTONE_FILE = "tombstones.jsonl"


def _read_source(path: Path) -> str:
    """读**来源**文件：FileNotFoundError **抛出**（与 `_read_strict` 相反）。

    来源在「枚举到」与「读取」之间消失时，若按空串处理，`--force` 会把目标写成
    0 字节还报 copied（独立复核第 20 轮第三轮用替身复现）。真正的零字节文件仍然
    读得到空串，语义不受影响。
    """
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        # errors="replace" 会把非 UTF-8 字节静默换成 U+FFFD 再写回，等于永久改写
        # 别人的正文（实测 GBK 中文整条变乱码、还报 copied=1）。
        raise OSError(f"{path} 不是 UTF-8（{exc.reason}），拒绝按替换字符写回") from exc


def _read_strict(path: Path) -> str:
    """严格读：文件不存在=空串；其它 OSError **抛出**。

    不能用 `_read`（它把 OSError 也吞成空串）：归档轨读失败会被当成「空归档」，
    随后写回就只剩新移入的那条——既有归档被整份抹掉（独立复查实测过）。
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError:
        raise OSError("记忆文件不是 UTF-8，已保留原始内容") from None


def _project_file(pid: str, name: str) -> Optional[Path]:
    """`projects/<pid>/<name>`，并保证落点在该目录内；非法 pid 一律拒绝。

    `pid` 必须是单层安全名：`..`/`.`/绝对路径/带分隔符/带盘符一律拒绝——
    `memory_dir()/"projects"/".."` 会退化成记忆根，`key` 就会写进全局 `MEMORY.md`。
    """
    if not safe_project_id(pid):
        return None
    # 换 `_landing`：它比「解析后仍在层内」强——`projects/` 或 `projects/<id>` 被预置成
    # 层外/跨轨链接时，旧的相对判断两边同向解析、恒为真（第 20 轮实测可写到层外）。
    return _landing(f"projects/{pid}/{name}")


def _read(path: Path) -> str:
    """宽松读：失败返回空串（只给展示类兜底；记忆内容一律 `_read_strict`）。

    错误走 stderr：stdout 是 `inject --json` 之类机器可读通道，把 `[ERROR]` 打进
    stdout 会让调用方 json.loads 直接炸（第 20 轮实测），而退出码还是 0。
    """
    try:
        return _read_strict(path)
    except OSError as exc:
        print(f"[ERROR] 读取失败 {path}: {exc}", file=sys.stderr)
        return ""


@contextmanager
def _mutation_lock(path: Path):
    """同一文件的追加、重写和迁移共用锁。数据文件可在锁内原子替换。"""
    guard = path.with_name("." + path.name + ".autoskills.guard")
    if _link_unsafe(guard) or _link_unsafe(path):
        raise OSError("记忆文件或其锁不是可写的普通文件")
    with file_lock(path):
        if _link_unsafe(path):
            raise OSError("记忆文件在等待期间发生变化")
        yield


def _replacement_state(path: Path):
    """在等待 Windows 读句柄关闭时识别文件被替换、删除和就地修改。"""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if _policy._link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise OSError("写入落点不是普通单链接文件")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _write(path: Path, text: str, *, expected: Optional[str] = None) -> bool:
    """仅重试 Windows 短暂占用。每次重试前核对目录、原件与临时文件。"""
    tmp = tmp_state = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        parent = path.parent.stat()
        before = _replacement_state(path)
        candidate = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex[:12])
        with open(candidate, "x", encoding="utf-8", newline="\n") as fh:
            tmp = candidate
            fh.write(text)
        tmp_state = _replacement_state(tmp)
        delays = iter((.005, .01, .02, .04, .08, .16))
        while True:
            if (not os.path.samestat(parent, path.parent.stat())
                    or _replacement_state(path) != before
                    or _replacement_state(tmp) != tmp_state
                    or (expected is not None and _read_strict(path) != expected)):
                raise OSError("等待写入期间内容已更改，已保留现有文件，请重新核对")
            try:
                os.replace(tmp, path)
            except OSError as exc:
                if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                delay = next(delays, None)
                if delay is None:
                    raise
                time.sleep(delay)
            else:
                tmp = None
                return True
    except OSError as exc:
        print(f"[ERROR] 写入失败 {path}: {exc}", file=sys.stderr)
        return False
    finally:
        if tmp is not None:
            try:
                if (os.path.samestat(parent, path.parent.stat())
                        and (tmp_state is None or _replacement_state(tmp) == tmp_state)):
                    tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _append_text(path: Path, text: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return True
    except OSError as exc:
        print(f"[ERROR] 追加失败 {path}: {exc}", file=sys.stderr)
        return False


def _basic_memory_config(text: str) -> Dict[str, str]:
    """无 PyYAML 时仅支持本工具生成的两层格式，不推测复杂结构和重复项。"""
    error = "配置超出简写格式或存在重复键，请安装项目 requirements.txt 后核对原件"
    out: Dict[str, str] = {}
    seen = set()
    section = ""
    for line in text.removeprefix("\ufeff").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        entry = re.fullmatch(r"(  )?([A-Za-z_][\w-]*):(?: +([^#]*?))?(?: +#.*)? *", line)
        if not entry:
            raise OSError(error)
        indent, key, value = entry.groups()
        value = (value or "").strip()
        if not indent:
            if key in seen or not ((key in {"sync", "agents"} and not value)
                                   or (key == "version" and value == "1")):
                raise OSError(error)
            seen.add(key)
            section = key if key != "version" else ""
            continue
        dotted = f"{section}.{key}"
        if dotted in out or not section or not value:
            raise OSError(error)
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise OSError(error) from exc
        elif not re.fullmatch(r"[\w~./\\-]+", value):
            raise OSError(error)
        out[dotted] = value
    return out


def _memory_config(text: str) -> Dict[str, str]:
    """保留两层字符串接口，按配置文件真实层级读值，歧义键不得启用同步。"""
    if not text.strip():
        return {}
    try:
        parsed = _policy.yaml_mapping(text)
    except ModuleNotFoundError as exc:
        if exc.name != "yaml":
            raise OSError("配置模块缺失，未启用同步") from exc
        return _basic_memory_config(text)
    except ImportError as exc:
        raise OSError("配置解析依赖不可用，请安装项目 requirements.txt") from exc
    except (ValueError, TypeError) as exc:
        raise OSError("记忆配置格式无效或包含重复键，未启用同步") from exc
    out = {}
    for section, values in parsed.items():
        if not isinstance(values, dict):
            if section in ("sync", "agents") and values is not None:
                raise OSError("记忆配置分组无效，未启用同步")
            continue
        for name, value in values.items():
            if isinstance(value, (dict, list, set)):
                if section == "sync" and name == "enabled":
                    raise OSError("记忆同步开关必须是单个值")
                continue
            if isinstance(value, bool):
                value = "true" if value else "false"
            out[f"{section}.{name}"] = "" if value is None else str(value)
    return out


def read_config(strict: bool = False) -> Dict[str, str]:
    """读取配置。CLI 要求严格读取，其他场景出错时关闭记忆同步。"""
    try:
        return _memory_config(_layer_read("config.yaml"))
    except OSError as exc:
        if strict:
            raise
        print(f"[ERROR] 记忆配置读取失败，已关闭记忆同步（{type(exc).__name__}）", file=sys.stderr)
        return {}


def truthy(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    txt = str(value).strip().lower()
    if txt in ("1", "true", "yes", "on", "y"):
        return True
    if txt in ("0", "false", "no", "off", "n", ""):
        return False
    return default


def sync_config_status(expected_directory: Optional[Path] = None) -> Tuple[bool, str]:
    """私库只读预览与正式同步共用配置判定。失败时仅返回稳定原因，不回显路径。"""
    try:
        current = memory_dir()
        if expected_directory is not None and current != expected_directory:
            return False, "memory-directory"
        path = _landing("config.yaml", quiet=True)
        if path is None or path.parent != current:
            return False, "memory-config-location"
        text = _read_strict(path)
    except (OSError, RuntimeError, ValueError):
        return False, "memory-config-unreadable"
    try:
        value = _memory_config(text).get("sync.enabled", "false")
        enabled = truthy(value, default=None)
    except OSError:
        return False, "memory-config-invalid"
    return (False, "memory-config-invalid") if enabled is None else (enabled, "")


def sync_enabled() -> bool:
    """跨端同步默认关闭。只有能明确读取且已启用才允许共享。"""
    enabled, issue = sync_config_status()
    if issue:
        print(f"[ERROR] 记忆同步未启用，请核对记忆配置（{issue}）", file=sys.stderr)
    return enabled


def _refresh_default_sync_rule(path: Path) -> None:
    """仅为本安装的默认私库刷新忽略块。显式独立记忆目录不接管上级 Git。"""
    if os.environ.get(MEMORY_ENV, "").strip() or DEFAULT_MEMORY_DIR != SKILL_ROOT / ".evolution/memory":
        return
    try:
        root = _policy.validate_evolution_root(SKILL_ROOT / ".evolution")
        if path != root / "memory/config.yaml" or not os.path.lexists(root / ".git"):
            return
        manifest = root.parent / "SKILL.md"
        if (_is_link_like(manifest) or not manifest.is_file() or not _policy._check_root(root)):
            return
        with _policy.repository_lock(root, timeout=3):
            enabled = truthy(read_config(strict=True).get("sync.enabled"), default=False)
            _policy.refresh_memory_exclude(root, enabled)
    except (OSError, ValueError, RuntimeError, _policy.PolicyError) as exc:
        print(f"[WARN] 同步配置已保存，忽略规则未更新（{type(exc).__name__}）。"
              "请检查私有库和 .git/info/exclude 后重试本命令。", file=sys.stderr)


def set_config(dotted: str, value: str) -> Tuple[bool, str]:
    """就地改一行，保留注释与排版（不做整文件重排）。"""
    path = _landing("config.yaml")
    if path is None:
        return False, "配置落点不在记忆层内（预置链接），未写入"
    try:
        with _mutation_lock(path):
            result = _set_config_locked(path, dotted, value)
    except OSError as exc:
        return False, f"配置未写入（{type(exc).__name__}）"
    if result[0] and dotted == "sync.enabled":
        _refresh_default_sync_rule(path)
    return result


def _set_config_locked(path: Path, dotted: str, value: str) -> Tuple[bool, str]:
    if (not re.fullmatch(r"[\w-]+\.[\w-]+", dotted)
            or any(ch in value for ch in "\r\n\0")):
        return False, "只支持 section.key 和单行值，如 sync.enabled=true"
    section, key = dotted.split(".")
    if dotted == "sync.enabled":
        if truthy(value, default=None) is None:
            return False, "记忆同步开关必须是明确的布尔值"
        value = "true" if truthy(value) else "false"
    try:
        previous = _read_strict(path)
        text = previous if previous.strip() else DEFAULT_CONFIG
        old = _memory_config(text)
    except OSError as exc:
        return False, f"配置读取失败，已保留原件（{exc}）"

    lines = text.splitlines()
    heading = re.compile(r"^" + re.escape(section) + r"\s*:\s*(?:#.*)?$")
    top = next((i for i, line in enumerate(lines) if heading.fullmatch(line.lstrip("\ufeff"))), None)
    written = value if dotted == "sync.enabled" else json.dumps(value, ensure_ascii=False)
    if top is None:
        lines += ["", f"{section}:", f"  {key}: {written}"]
    else:
        replaced = False
        for j in range(top + 1, len(lines)):
            ln = lines[j]
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            if not ln.startswith((" ", "\t")):
                break
            prefix = re.match(r"^([ \t]+)" + re.escape(key) + r"\s*:", ln)
            if prefix:
                comment = re.search(r"([ \t]+#.*)$", ln)
                lines[j] = f"{prefix.group(1)}{key}: {written}" + (comment.group(1) if comment else "")
                replaced = True
                break
        if not replaced:
            lines.insert(top + 1, f"  {key}: {written}")
    updated = "\n".join(lines) + "\n"
    try:
        if _memory_config(updated) != {**old, dotted: value}:
            return False, "配置不能原位更新，已保留原件"
    except OSError:
        return False, "配置不能原位更新，已保留原件"
    return (updated == text or _write(path, updated, expected=previous), dotted)


# --------------------------------------------------------------------------- #
# 目录骨架
# --------------------------------------------------------------------------- #
def _ensure_file(path: Path, body: str) -> bool:
    try:
        with _mutation_lock(path):
            return not path.exists() and _write(path, body)
    except OSError as exc:
        print(f"[ERROR] 创建记忆文件失败（{type(exc).__name__}）", file=sys.stderr)
        return False


def ensure_layout() -> List[str]:
    """建骨架，返回「本次新建了什么」（已存在的不动）。幂等。"""
    created: List[str] = []
    for sub in ("daily", "projects"):
        d = _landing(sub)
        if d is None:          # 预置成层外链接：不建，交给 init 报「不完整」
            continue
        if not d.exists():
            try:
                d.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                # 悬空 junction / 权限问题：不要在这里抛栈（否则 init 直接失败）。
                print(f"[ERROR] 目录创建失败 {sub}/: {exc}", file=sys.stderr)
                continue
            created.append(f"{sub}/")
    for name, body in (("config.yaml", DEFAULT_CONFIG),
                       ("MEMORY.md", ""), ("USER.md", ""),
                       ("MEMORY-archive.md", ARCHIVE_HEADER),
                       ("USER-archive.md", ARCHIVE_HEADER)):
        # 骨架文件一律经 `_landing`：被换成层外链接时不能「照写」（否则写到层外），
        # 也不能因为 `exists()` 跟着链接返回真就报「就绪」（AGY 第 23 轮复核实测）。
        p = _landing(name)
        if p is None or p.exists():
            continue
        if _ensure_file(p, body):
            created.append(name)
    gi = _landing(".gitignore")
    if gi is not None and not gi.exists():
        if _ensure_file(
            gi,
            "# 记忆层只收「记忆形状」的文件；其它落到这里的运行期产物不进版本库\n"
            "/config.yaml\n/projects/index.json\n*.tmp*\n*.log\n__pycache__/\n**/.git/\n"
            "*.lock\n*.autoskills.guard\n",
        ):
            created.append(".gitignore")
    return created


# --------------------------------------------------------------------------- #
# 条目格式
# --------------------------------------------------------------------------- #
def make_entry(text: str, branch: str = "") -> str:
    """一条记忆的标准行：`[id:xxx] [日期] [git 分支] 正文`；分支可缺省=全部分支可见。"""
    body = " ".join(str(text).strip().split())
    # 分支标记必须折叠空白并去掉 `[`/`]`：`--branch $'dev\n§\ninjected'` 会把独立一行
    # 的 § 写进条目，切出没有 id 的残片——那条记忆从此无法按 id 管理（第 20 轮实测）。
    br = " ".join(str(branch or "").replace("[", " ").replace("]", " ").split())
    tag = f" [git {br}]" if br else ""
    return f"[id:{uuid.uuid4().hex[:8]}] [{datetime.now().strftime('%Y-%m-%d')}]{tag} {body}"


def _append_entry_once(path: Path, text: str, branch: str = "") -> Tuple[bool, bool]:
    """返回（操作成功，本次有新写入）。只在同一文件、同一分支比较完整正文。"""
    if not str(text).strip():
        return False, False
    fresh = make_entry(text, branch)
    try:
        with _mutation_lock(path):
            existing = _read_strict(path)
            body = entry_body(fresh)
            if path.name in {"USER.md", "MEMORY.md", "KEY.md"} and body and body in existing:
                tag = entry_branch(fresh)
                if any(body in item and entry_branch(item) == tag and entry_body(item) == body
                       for item in split_entries(existing)):
                    return True, False
            chunk = ""
            if existing.strip() and not re.search(rf"(^|\n)\s*{re.escape(SEP)}\s*$", existing):
                chunk = f"\n{SEP}\n"
            elif existing and not existing.endswith("\n"):
                chunk = "\n"
            ok = _append_text(path, chunk + fresh + f"\n{SEP}\n")
            return ok, ok
    except OSError as exc:
        print(f"[ERROR] 读取或锁定失败，未追加 {path}: {exc}", file=sys.stderr)
        return False, False


def append_entry(path: Path, text: str, branch: str = "") -> bool:
    """追加长期记忆。相同作用域中已有的完整记忆视作成功，保留原日期和编号。"""
    return _append_entry_once(path, text, branch)[0]


def append_daily(text: str, when: Optional[datetime] = None,
                 branch: Optional[str] = None) -> Tuple[bool, Path]:
    """每日日志：一天一个文件，`- [HH:MM] [git 分支] 正文` 追加。

    分支标记跟着**写入时的**分支走（`branch=None` 时自动探测）：日志是逐日流水，
    跨分支回顾时没有它就会把「dev 上做的事」当成 main 上做的。
    """
    when = when or datetime.now()
    rel = f"daily/{when.strftime('%Y-%m-%d')}.md"
    landed = _landing(rel)
    path = landed or (memory_dir() / rel)
    if not str(text).strip():
        return False, path
    if landed is None:
        return False, path
    br = " ".join(str(branch if branch is not None else _current_branch(Path.cwd()))
                  .replace("[", " ").replace("]", " ").split())
    tag = f" [git {br}]" if br else ""
    line = f"- [{when.strftime('%H:%M')}]{tag} {' '.join(str(text).strip().split())}\n"
    try:
        with _mutation_lock(path):
            # 日志记录每次发生的事件。内容相同依然保留，日期标题仅生成一次。
            if not path.exists() or not path.stat().st_size:
                prefix = f"# {when.strftime('%Y-%m-%d')}\n\n"
            else:
                with path.open("rb") as stream:
                    stream.seek(-1, os.SEEK_END)
                    prefix = "" if stream.read(1) == b"\n" else "\n"
            return _append_text(path, prefix + line), path
    except OSError as exc:
        print(f"[ERROR] 日志未追加（{type(exc).__name__}）", file=sys.stderr)
        return False, path


# --------------------------------------------------------------------------- #
# 五轨记忆：条目级操作（分支感知 / 分层注入 / 归档维护）
# --------------------------------------------------------------------------- #
# 与 DSH 五轨对齐的口径（换成任何 agent 都能用同一套文件）：
#   user    → USER.md                   每会话注入
#   memory  → MEMORY.md                 每会话注入
#   key     → projects/<id>/KEY.md      只在当前项目注入，并按 git 分支过滤
#   project → projects/<id>/MEMORY.md   不注入，按需读取
#   daily   → daily/<date>.md           不注入，按需读取
# 条目格式：[id:xxxxxxxx] [YYYY-MM-DD] [git <分支>] 正文。
# `[git <分支>]` 可缺省 = 全部分支可见；有标记则只在对应分支可见。
# 一条记忆的「头」：`[id:<hex>]` + 可选 `[日期]` + 可选 `[git <分支>]`。
# 取 id / 取分支 / 剥正文前缀三处必须共用同一个正则 —— 此前各写一套，
# 「有 id 无日期」取得到 id 却剥不掉正文前缀，「[git dev] 顶在日期位」被当日期剥走、
# 分支又认不出来 ⇒ `[git dev]` 条目被当成「全分支可见」注入 main（AGY 第 28 轮实测）。
# 段间空白只允许**行内**空白与 BOM：`\s` 会跨换行，`[id:..]\n[TODO] x` 的正文首行
# 会被当作日期方括号吞掉（AGY 第 29 轮实测归档按正文匹配直接失效）。
_SEP = "[ \t\ufeff\u00a0]*"
ENTRY_HEAD_RE = re.compile(
    r"^\[id:([0-9a-fA-F]+)\]"
    r"(?:" + _SEP + r"\[(\d{4}-\d{2}-\d{2}[^\]]*)\])?"
    r"(?:" + _SEP + r"\[(?i:git)[ \t\ufeff\u00a0]+([^\]\r\n]*)\])?"
)
# 日期位上的 `[git dev]`：分支名分组忽略大小写与空白形态（`GIT` / `git\t`）
_GIT_SLOT_RE = re.compile(r"^git[ \t\ufeff\u00a0]+(.*)\Z", re.IGNORECASE)
SEP_LINE_RE = re.compile(r"^\s*§\s*$", re.M)


def _current_branch(cwd: Optional[Path] = None) -> str:
    """当前目录的 git 分支名；不在仓库里（或取不到）返回空串，调用方按「未知」处理。"""
    try:
        proc = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                              cwd=str(cwd or Path.cwd()), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=10)
        if proc.returncode == 0:
            name = (proc.stdout or "").strip()
            return "" if name in ("HEAD", "") else name
    except Exception:
        pass
    return ""


def _prologue_cut(text: str) -> int:
    """「前言」在（已去 BOM 的）文本里的结束下标：前导 HTML 注释块 + 紧跟的 `# 标题` 行。

    为什么标题也算前言：`# KEY` 黏进首条后，`entry_id()` 在行首匹配不到 id，
    「按 8 位 id 归档/删除第一条」永远命中不了（第 20 轮实测：首条 id 为 ''）。
    前言必须**原样保留**在重写后的文件里，所以由 `_entry_header` 取回。
    """
    i, n = 0, len(text)
    while True:
        while i < n and text[i] in " \t\r\n":
            i += 1
        if text.startswith("<!--", i):
            end = text.find("-->", i)
            if end < 0:
                # 未闭合的注释**不**当前言：否则整份文件都会被当成前言，
                # `split_entries` 恒为空 → export 会把有内容的归档误判成「私有层为空」
                # 直接跳过、import 则把它当空来源（第 22 轮实测）。
                break
            i = end + 3
            continue
        break
    # 只吃**一行**一级标题，不吃 `##`/`###` 小标题、也不吃其后的第二个 `#` 行：
    # 贪婪吃掉所有 `#` 开头行会把 `# 用户要求：回复简洁`、`## 分组` 一起当前言，
    # 于是 `split_entries` 返回空 —— 合法内容被当成「空来源」拒绝导入，小标题也被
    # 永久吞掉（AGY 第 24 轮复核实测）。
    j = i
    while j < n and text[j] in " \t\r\n":
        j += 1
    if text.startswith("#", j) and not text.startswith("##", j):
        nl = text.find("\n", j)
        i = n if nl < 0 else nl
    return i


def _entry_header(text: str) -> str:
    """文件开头那段前言（HTML 注释块 + `# 标题`），保留它才不会被当成第一条记忆。"""
    t = (text or "").lstrip("\ufeff")
    head = t[:_prologue_cut(t)].strip()
    return (head + "\n\n") if head else ""


def split_entries(text: str) -> List[str]:
    """按单独一行的 `§` 切条目（跳过前言：注释块与 `# 标题` 行）。"""
    body = (text or "").lstrip("\ufeff")
    return [p.strip() for p in SEP_LINE_RE.split(body[_prologue_cut(body):]) if p.strip()]


def _marker_split(entry: str) -> Tuple[int, str]:
    """(标记行在条目里的行号, 标记行文本)；没有可信标记返回 (-1, "")。

    返回**行号**而不是让调用方再 `text.find(marker)`：全文子串查找会在前导注释/标题
    里出现同样文本时切错位置（AGY 第 27 轮实测：`delete_entry`/`archive_entry` 按正文
    匹配直接失效）。
    """
    lines = [ln for ln in (entry or "").splitlines()]

    def _cue(s: str) -> str:
        """去掉行首空白与 U+FEFF 后的行文本。

        BOM 必须单独剥：`str.strip()` 不去 U+FEFF，而 `split_entries` 只在**整文件开头**
        去一次 BOM —— `§` 之后的第 2 条记忆、或外部工具写进来的行首仍可能带 BOM。
        带 BOM 的标记行既不算注释也不算 `[id:`，条目身份直接为空：按 id 删不掉，
        `[git dev]` 条目还会被当成「无分支标记」注入 main（AGY 第 28 轮实测泄漏）。
        """
        # 不能用 `lstrip("\ufeff")`：`\ufeff \ufeff[id:..]` 这种「空格隔开的双 BOM」
        # 只会剥掉第一个，行首仍不是 `[id:`（AGY 第 29 轮实测）。
        return re.sub(r"^[\s\ufeff]+|[\s\ufeff]+$", "", s)

    i = 0
    while i < len(lines):
        s = _cue(lines[i])
        if not s or s.startswith("#"):
            i += 1
            continue
        if s.startswith("<!--"):
            end = s.find("-->")
            if end >= 0:
                # 同一行注释后面还可能有标记（`<!-- a --> [id:..] ...`）：把该行就地
                # 换成注释之后的部分继续判断，而不是整行跳过。
                rest = _cue(s[end + 3:])
                if not rest:
                    i += 1
                    continue
                lines[i] = rest
                continue
            j = i + 1
            while j < len(lines) and "-->" not in lines[j]:
                j += 1
            if j >= len(lines):
                return -1, ""          # 未闭合注释：整条没有可信标记
            rest = _cue(lines[j].split("-->", 1)[1])
            if not rest:
                i = j + 1
                continue
            lines[j] = rest
            i = j
            continue
        break
    if i < len(lines):
        s = _cue(lines[i])
        if s.startswith("[id:"):
            return i, s
    return -1, ""


def _marker_line(entry: str) -> str:
    """条目的标记行（`[id:..] [日期] [git ..]`）；没有标记返回空串。

    规则：**只跳过条目开头的那几种结构**——空行、`#`/`##` 小标题、单行 HTML 注释块，
    然后看紧接的那一行；它必须以 `[id:` 开头才算标记行，否则本条没有标记。

    为什么不能「前 4 行里找第一个 `[id:`」：正文里写一句
    `[id:deadbeef] ... [git dev] 示例` 会被当成条目身份与分支，把本该对 main 可见的
    条目藏掉；`[id:说明]`（非 8 位十六进制）又会抢在真标记行之前，让 `[git dev]`
    条目泄漏进 main —— 两个方向都能打穿（AGY 第 26 轮实测）。
    """
    return _marker_split(entry)[1]


def _entry_head(marker: str) -> Tuple[str, str, int]:
    """(id, 分支, 正文起点下标)；不是合法条目头返回 ("", "", -1)。"""
    m = ENTRY_HEAD_RE.match(marker or "")
    if not m:
        return "", "", -1
    # id 一律小写：`[id:ABCDEF12]` 与 `[id:abcdef12]` 是同一个 id，否则按大写 id
    # 删不掉、分支也判不出来（AGY 第 29 轮实测 dev 条目泄漏进 main）。
    ident = m.group(1).lower()
    b1 = (m.group(2) or "").strip()
    b2 = (m.group(3) or "").strip()
    branch = ""
    m_git = _GIT_SLOT_RE.match(b1)
    if m_git:
        # `[git dev]` / `[GIT dev]` / `[git\tdev]` 顶在日期位（没有日期）时它是分支标签，
        # 不是日期。用正则而不是 `startswith("git ")`：后者只认字面空格，`GIT` 与 `\t`
        # 都会漏判（AGY 第 29 轮实测泄漏）。
        branch = m_git.group(1).strip()
    branch = b2 or branch
    return ident, branch, m.end()


def entry_branch(entry: str) -> str:
    return _entry_head(_marker_line(entry))[1]


def entry_id(entry: str) -> str:
    return _entry_head(_marker_line(entry))[0]


def entry_visible(entry: str, branch: str) -> bool:
    """无分支标记=全部可见；有标记=只在当前分支可见。

    当前分支未知（不在 git 仓库里）时只给无标记条目——宁可少注入，也不把
    「别的分支的约定」当成当前分支的约定塞进上下文。
    """
    tagged = entry_branch(entry)
    if not tagged:
        return True
    return bool(branch) and tagged == branch


def read_entries(scope: str, project: Optional[str] = None,
                 strict: bool = False) -> List[str]:
    """读一轨的 § 条目。空文件=[]；未知作用域/读失败上抛（strict）或留痕后返回 []。

    「静默返回 []」在这里是最坏的形状：作用域拼错、非 UTF-8、落点被链接改道，全都表现
    成「这轨是空的」，而调用方据此做的判断（有没有条目、要不要归档）都是错的
    （AGY 第 30 轮复核 P2）。默认仍返回 [] 以兼容既有调用方，但一定会打 [ERROR]；
    需要「失败即停」的调用方传 strict=True。
    """
    path = scope_file(scope, project)
    if path is None:
        msg = f"未知作用域或落点被拒: {scope}（可用：{', '.join(SCOPES)}）"
        if strict:
            raise OSError(msg)
        print(f"[ERROR] {msg}", file=sys.stderr)
        return []
    try:
        return split_entries(_read_strict(path))
    except OSError as exc:
        if strict:
            raise
        print(f"[ERROR] 读取 {scope} 失败（未当空内容）: {exc}", file=sys.stderr)
        return []


ARCHIVE_REL_RE = re.compile(r"^projects/([^/]+)/(MEMORY|KEY)\.md$", re.IGNORECASE)

# 「按 § 条目管理」的轨：只有这类文件能用「有没有条目」判空来源。
ENTRY_TRACK_RE = re.compile(
    r"^(?:MEMORY|USER)(?:-archive)?\.md\Z"
    r"|^projects/[^/]+/(?:MEMORY|KEY)(?:-archive)?\.md\Z",
    re.IGNORECASE,
)


def _entry_managed(rel: str) -> bool:
    """该相对路径是否「按 § 条目管理」（而不是整份自由文本）。"""
    r = _norm_rel(rel)
    if not r or _has_parent_ref(r):
        # `projects/../KEY.md` 会被 `[^/]+` 当项目段匹配上：必须在入口拒绝，
        # 否则这两个工具函数本身就能算出越出 projects/ 的形状（AGY 第 29 轮实测）。
        return False
    return bool(ENTRY_TRACK_RE.match(r))


def _archive_rel(rel: str) -> Optional[str]:
    """主轨相对路径 -> 归档轨相对路径；不是条目式主轨返回 None。

    比较必须**大小写不敏感**并回传规范文件名：NTFS 上 `memory.md` 与 `MEMORY.md`
    是同一个文件，按字面比较时 `memory.md` / `PROJECTS/MyProj/KEY.md` 一律返回 None
    ⇒ `drop_archived` 直接返回 0（归档轨与墓碑都不查，已删条目静默复活，
    AGY 第 28 轮实测）。
    """
    r = _norm_rel(rel)
    if not r or _has_parent_ref(r):
        return None
    low = r.lower()
    if low == "memory.md":
        return "MEMORY-archive.md"
    if low == "user.md":
        return "USER-archive.md"
    m = ARCHIVE_REL_RE.match(r)
    if m:
        return f"projects/{m.group(1)}/{m.group(2).upper()}-archive.md"
    return None


def _merge_archive(base_text: str, add_text: str) -> str:
    """归档轨按条目并集合并（有 id 按 id、无 id 按整条正文），保留前言。

    为什么不能按 mtime 整份覆盖：另一端（DSH / 另一台机器）也会写它自己那份
    `*-archive.md`，整份覆盖会把对面独有的历史归档条目永久丢掉（第 21 轮实测）。
    """
    header = _entry_header(base_text) or _entry_header(add_text)
    out: List[str] = []
    seen_ids, seen_text = set(), set()
    for entry in split_entries(base_text) + split_entries(add_text):
        ident = entry_id(entry)
        if ident:
            if ident in seen_ids:
                continue
            seen_ids.add(ident)
        else:
            if entry in seen_text:
                continue
            seen_text.add(entry)
        out.append(entry)
    if not out:
        # 两侧都没有条目：**原样返回 base**，一个字都不动。
        # 此前返回 `header`，而 `_entry_header` 补的是 `"\n\n"`、ARCHIVE_HEADER 只有单个
        # `"\n"` ——「只有表头」的空归档每轮都被多写一个换行，于是 import/export 永远
        # 判不出「没变化」，不报幂等跳过而是反复重写（AGY 第 23 轮复核实测）。
        return base_text
    body = "\n\n§\n\n".join(out).strip()
    return header + body + "\n"


def drop_archived(text: str, rel: str) -> Tuple[str, int]:
    """把「已归档」的条目从待导入正文里剔掉，返回 (新正文, 剔除条数)。

    为什么必须做：归档只改私有层，源 agent（DSH）那份并不知道；下一次
    `pull_from_dsh` 会把源文件整份复制回来，归档条目于是复活——「归档」等于没做
    （实测：归档 A 之后跑一次 import，A 又回到主轨）。判据按 id 优先，无 id 时按
    整条正文精确比对；子串不算，非条目式文件（自由文本）原样返回、绝不猜。
    """
    # 入口先归一：`./MEMORY.md` / `projects\\MyProj\\KEY.md` / 结尾空格如果按字面去
    # 算归档轨，`_archive_rel` 直接返回 None → 归档与墓碑都不查，已删条目静默复活
    # （AGY 第 27 轮实测 dropped=0）。
    rel = _norm_rel(rel)
    if not rel or _has_parent_ref(rel):
        # `..` / 空串都不是合法的记忆轨形状（`_landing` 与 `_expected_parent` 同样拒绝）：
        # 明确不处理，而不是按字面算归档轨失败后让人以为「本来就没有归档」。
        return text, 0
    arc_rel = _archive_rel(rel)
    if not arc_rel:
        return text, 0
    # 不要前置 `.exists()`：悬空 symlink 与 3.14+ 的 OSError 都返回 False，会绕过
    # `_read_strict` 把归档轨当空 → 已归档条目静默复活（第 21 轮实测）。
    archived = split_entries(_layer_read(arc_rel))
    # 查询侧同样归一：源目录写法与墓碑里记的写法可能只差大小写/`./`（NTFS 不分）。
    tomb = _tomb_load().get(_tomb_key(rel), {})
    tomb_ids = set(tomb.get("ids", set()))
    tomb_texts = set(tomb.get("texts", set()))
    if not archived and not tomb_ids and not tomb_texts:
        return text, 0
    arc_ids = {entry_id(e) for e in archived if entry_id(e)}
    arc_text = set(archived)
    entries = split_entries(text)
    if not entries:
        return text, 0
    kept = [e for e in entries
            if not ((entry_id(e) and (entry_id(e) in arc_ids or entry_id(e) in tomb_ids))
                    or e in arc_text or e in tomb_texts)]
    dropped = len(entries) - len(kept)
    if not dropped:
        return text, 0
    return (("\n\n§\n\n".join(kept).strip() + "\n") if kept else ""), dropped


def _norm_rel(rel: str) -> str:
    """相对路径的规范形态：去空白、反斜杠转正斜杠、去 `./`、折叠空段与 `.`。"""
    r = str(rel or "").strip().replace("\\", "/")
    while r.startswith("./"):
        r = r[2:]
    parts = [p for p in r.split("/") if p not in ("", ".")]
    return "/".join(parts)


def _has_parent_ref(rel: str) -> bool:
    """路径里是否含 `..` 段（`/` 与 `\\` 都算分隔符）。

    必须在 `normcase` **之前**判断：Windows 的 `os.path.normcase` 会把 `/` 全部换成
    `\\`，此后 `rel.split("/")` 只有一个元素、`".." in [...]` 恒为假 ——
    `../outside.md`、`projects/A/../B/KEY.md` 就是这样被静默入表的（AGY 第 28 轮实测）。
    """
    return any(seg.strip() == ".." for seg in re.split(r"[\\/]", str(rel or "")))


def _tomb_key(rel: str) -> str:
    """墓碑键的规范形态：去空白、反斜杠转正斜杠、去掉 `./` 前缀、大小写归一。

    为什么必须归一：NTFS 不分大小写，`projects/MyProj/KEY.md` 与
    `projects/myproj/KEY.md` 是同一个文件。墓碑按字面比较时，用另一种大小写
    （或写成 `./MEMORY.md`）导入就把已删条目写回主轨（AGY 第 26 轮实测）。
    """
    # 分隔符统一回 `/`：normcase 在 Windows 上把 `/` 换成 `\\`，调用方按 `/` 切段做的
    # 越界检查会全部失效（AGY 第 28 轮实测）。
    return os.path.normcase(_norm_rel(rel)).replace("\\", "/")


def _tomb_load() -> Dict[str, Dict[str, set]]:
    """读删除墓碑：rel -> {"ids": set, "texts": set}。任一行不合法就整份抛错，绝不猜。"""
    out: Dict[str, Dict[str, set]] = {}
    # 读失败必须向上抛：把墓碑读成空 = 已删除的条目会被重新拉回主轨。
    # 调用方（import_from）按文件兜底，个别文件读失败只跳过该文件。
    # 走 `_layer_read` 而不是直接拼路径：墓碑被换成层外链接时不能跟着去读。
    # JSON 文本里的 U+2028、U+0085 等不是记录分隔符。
    lines = _layer_read(TOMBSTONE_FILE).removeprefix("\ufeff").split("\n")
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = _policy._parse_row(line)
        except (ValueError, RecursionError):
            raise OSError(f"墓碑第 {number} 行损坏，拒绝继续以保留已删除条目状态") from None
        if not isinstance(rec, dict):
            raise OSError(f"墓碑第 {number} 行不是 JSON 对象")
        rel_raw = rec.get("rel")
        if not isinstance(rel_raw, str) or not rel_raw.strip():
            raise OSError(f"墓碑第 {number} 行缺少有效的 rel")
        rel = _tomb_key(rel_raw)
        if not rel or _has_parent_ref(rel_raw) or ".." in rel.split("/"):
            raise OSError(f"墓碑第 {number} 行的 rel 无效")
        tid = rec.get("id")
        ttext = rec.get("text")
        for key, value in (("id", tid), ("text", ttext)):
            if value is not None and not isinstance(value, str):
                raise OSError(f"墓碑第 {number} 行的 {key} 不是字符串")
        tid = (tid or "").strip().lower()
        ttext = (ttext or "").strip()
        if not tid and not ttext:
            raise OSError(f"墓碑第 {number} 行缺少 id 和 text，拒绝继续以保留已删除条目状态")
        slot = out.setdefault(rel, {"ids": set(), "texts": set()})
        if tid:
            slot["ids"].add(tid)
        else:
            slot["texts"].add(ttext)
    return out


# Windows 重解析标签：只有这两种才是「链接」。别的标签同样带
# FILE_ATTRIBUTE_REPARSE_POINT，但指向的是**真实可读内容**——APPEXECLINK（0x8000001b，
# 如 %LOCALAPPDATA%\Microsoft\WindowsApps\bash.exe）与 OneDrive Files On-Demand
# 的 CLOUD_*（0x9000xxxx）。只看属性位会把它们当链接误拒（agy 第 39 轮 E 实测）。
_IO_REPARSE_TAG_SYMLINK = 0xA000000C
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


def _is_link_like(path: Path) -> bool:
    """符号链接或 Windows junction（含悬空）。

    不用裸 `is_symlink()`：Windows 的 junction 在 Python 3.11 上返回 False
    （3.12 才补 `os.path.isjunction`）。于是「把锁文件预置成指向记忆层外的 junction」
    能穿过链接闸，锁写到层外同一个目标上（agy 第 38 轮实测：`_link_unsafe` 对 valid
    junction 返回 False）。symlink 与 junction 都置 FILE_ATTRIBUTE_REPARSE_POINT，
    按这一位判断跨版本都成立；但该位并非链接专属（见下），还要看重解析标签。
    """
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not (getattr(st, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        return False
    # 属性位不够：非链接重解析点（APPEXECLINK / OneDrive 云端占位）也置这一位，它们是
    # 真实可读内容，当链接处理会误拒。只认 symlink / mount point 两个标签（agy 第 39 轮 E）。
    tag = getattr(st, "st_reparse_tag", None)
    if not tag:
        # 属性位说「这是重解析点」，但标签拿不到（非 Windows / 老版本）或为 0（远程共享、
        # 虚拟文件系统只回填属性位不填标签）：保守按链接处理（fail-closed）。只判 `is None`
        # 会漏掉 tag==0 这条更常见的真实分支（agy 第 40 轮 E 实测）。
        return True
    return tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT)


def _link_stays_inside(link_path: Path, root: Path) -> bool:
    """链接/目录解析后是否仍在 `root` 之内（并再判一次记忆层）。

    抽成谓词而不是写在 `projects` 分支里，是为了让判据在**建不出 junction 的环境**里
    也能直接验这个判定——agy 第 45 轮 C1 实测：评审方沙箱里 `mklink /J` 失败，端到端
    判据只剩 SKIP，等于「层内链接不误判」这条从未被执行。`projects` 分支与判据共用同一份
    实现，改这里就是改那里。
    """
    try:
        _link_real = Path(os.path.realpath(str(link_path)))
        _root_real = Path(os.path.realpath(str(root)))
        _link_real.relative_to(_root_real)
        return _inside_memory(_link_real)
    except (ValueError, OSError):
        return False


def _link_unsafe(path: Path) -> bool:
    """`path` 被预置成链接/硬链接（含悬空链接）时返回 True。

    锁文件不走 `_landing`（锁建不出来就当「没有锁」，等于悄悄放开并发），所以必须自带
    这道闸：悬空 symlink 会在记忆层外建出 0 字节文件，硬链接会让锁写到层外同一个 inode
    （AGY 第 28 轮实测）。
    """
    try:
        if _is_link_like(path):
            return True
        st = path.stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return not stat.S_ISREG(st.st_mode) or st.st_nlink > 1


def _file_lock(lock_path: Path):
    """跨进程互斥锁的上下文管理器（Windows 用 msvcrt.locking，POSIX 用 fcntl.flock）。"""
    import contextlib

    @contextlib.contextmanager
    def _cm():
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        locked = False
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
            yield
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)

    return _cm()


def _tomb_append_locked(path: Path, rec: dict) -> None:
    """持锁追加一条墓碑：**一次 write** 写完整行，避免并发下被撕成半行。

    `ab+` 里先探测末字节再加换行，然后 `b"\n" + payload` 合并成单次写入。
    """
    payload = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
    with open(path, "ab+") as fh:
        fh.seek(0, os.SEEK_END)
        prefix = b""
        if fh.tell() > 0:
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                prefix = b"\n"
        fh.write(prefix + payload)


def _tomb_add(rel: str, entry: str) -> bool:
    """记一条删除墓碑。没有它，被删的条目会在下一次快照里被原样拉回来。"""
    # 这里是最早的入口，`..` 一旦写进 JSONL，`_tomb_load` 会整份拒绝加载 ——
    # 记忆层的删除能力从此不可用（AGY 第 30 轮实测 tomb_add("../evil.md") → True）。
    norm = _norm_rel(rel) if rel else ""
    if not norm or _has_parent_ref(rel) or _has_parent_ref(norm):
        print(f"[ERROR] 墓碑 rel 非法（空或含 ..），拒绝写入: {rel!r}", file=sys.stderr)
        return False
    rec = {"rel": rel, "id": entry_id(entry),
           "text": "" if entry_id(entry) else entry}
    try:
        path = _landing(TOMBSTONE_FILE)
        if path is None:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        # **跨进程互斥**：两个 agent 同时删条目时，`ab+` 的定位+写是分开的两次系统调用，
        # 并发会互相覆写 —— 实测 4/5 轮静默丢墓碑，行长不同时还会把 JSONL 撕成半行，
        # 之后 `_tomb_load` 整份抛错、导入被阻断（AGY 第 27 轮实测）。
        lock_path = path.parent / (path.name + ".lock")
        if _link_unsafe(lock_path):
            print(f"[ERROR] 锁文件位置是链接/硬链接，拒绝写墓碑: {lock_path}",
                  file=sys.stderr)
            return False
        with _file_lock(lock_path):
            _tomb_append_locked(path, rec)
        return True
    except OSError as exc:
        print(f"[WARN] 删除墓碑写入失败（该条下次快照可能被拉回）: {exc}", file=sys.stderr)
        return False


def _rel_of_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(memory_dir().resolve())).replace("\\", "/")
    except (ValueError, OSError, RuntimeError):
        # 记忆根自环时 memory_dir() 现已收口为 OSError；RuntimeError 兜住旧调用面。
        return ""


def _rewrite_entries(path: Path, entries: List[str], default_header: str = "", *,
                     expected: Optional[str] = None) -> bool:
    """把条目列表写回文件：保留原文件头（或补 default_header），条目间用单独一行 `§` 分隔。"""
    try:
        existing = _read_strict(path) if expected is None else expected
    except OSError as exc:
        # 读失败不能退化成「空文件头」：那会把文件头（如 `# MEMORY`）写没，
        # 且调用方拿到的仍是 True——归档/删除都走这里。
        print(f"[ERROR] 读取失败，未重写 {path}: {exc}", file=sys.stderr)
        return False
    header = _entry_header(existing) if existing.strip() else ""
    if not header:
        header = default_header
    body = "\n\n§\n\n".join(entries).strip()
    text = header + (body + "\n" if body else "")
    return _write(path, text, expected=existing)


def _archive_target(scope: str, project: Optional[str] = None) -> Optional[Path]:
    """主轨 -> 归档轨的落点；不支持的作用域返回 None。"""
    if scope == "memory":
        return _root_file("MEMORY-archive.md")
    if scope == "user":
        return _root_file("USER-archive.md")
    if scope in ("key", "project"):
        pid, _ = resolve_project(project)
        return _project_file(pid, "KEY-archive.md" if scope == "key" else "MEMORY-archive.md")
    return None


# 兼容旧引用：正文前缀的判定与剥离统一用 `ENTRY_HEAD_RE`（口径只有一个真相）。
BODY_PREFIX_RE = ENTRY_HEAD_RE


def entry_body(entry: str) -> str:
    """去掉标记前缀后的正文（用户口中的「正文」）。

    小标题在标记行之前时，正文从**标记行**开始算：旧实现只对整段开头做前缀剥离，
    `## 分组\n[id:..] 正文` 会被整条当成正文，归档/删除的比对基准跟着变。
    """
    text = entry or ""
    idx, marker = _marker_split(text)
    # 只有**合法条目头**（`[id:<hex>]`，其后可跟日期/分支）才从标记行开始算正文；
    # 否则（如 `[id:说明] 正文`）原样保留前导小标题，避免把正文内容切丢。
    cut = _entry_head(marker)[2] if marker else -1
    if idx >= 0 and cut >= 0:
        lines = text.splitlines()[idx:]
        lines[0] = marker[cut:]        # 按**切点**切：正则 sub 会跨行吞掉正文首行的 `[...]`
        text = "\n".join(lines)
    return text.strip()


def _match_entries(entries: List[str], ident: str) -> List[int]:
    """按 8 位 id、整条原文、或「去掉前缀后的完整正文」匹配；**绝不做子串匹配**。

    子串匹配会在「短条目包含于长条目」时删错那条（实测踩过）。三种形态按顺序尝试，
    正文形态只在前两种都没命中时启用，且只认完全相等。
    """
    needle = (ident or "").strip()
    if not needle:
        return []
    # 与 ENTRY_HEAD_RE 的 `[0-9a-fA-F]+` 对齐（至少 4 位，避免把正文当成 id）
    if re.fullmatch(r"[0-9a-fA-F]{4,}", needle):
        # entry_id 已统一小写：`--id ABCDEF12` 与 `abcdef12` 必须都能删
        hits = [i for i, e in enumerate(entries) if entry_id(e) == needle.lower()]
        if hits:
            return hits
    hits = [i for i, e in enumerate(entries) if e == needle]
    if hits:
        return hits
    return [i for i, e in enumerate(entries) if entry_body(e) == needle]


def archive_entry(scope: str, ident: str, project: Optional[str] = None) -> Dict[str, object]:
    """把一条记忆从主轨移到对应归档轨（不再注入、保留备查）。"""
    if scope in ("daily", "agents", "archive-memory", "archive-user"):
        return {"ok": False, "reason": f"作用域 {scope} 不支持归档（可用：memory/user/key/project）"}
    src = scope_file(scope, project)
    dst = _archive_target(scope, project)
    if src is None or dst is None:
        return {"ok": False, "reason": f"作用域 {scope} 没有可用的归档轨"}
    try:
        with _mutation_lock(src), _mutation_lock(dst):
            return _archive_locked(src, dst, ident)
    except OSError as exc:
        return {"ok": False, "reason": f"归档未完成（锁或 IO 失败）：{exc}"}


def _archive_locked(src: Path, dst: Path, ident: str) -> Dict[str, object]:
    try:
        before_src = _read_strict(src)
        entries = split_entries(before_src)
        before_dst = _read_strict(dst)  # 不前置 exists：见 drop_archived 的注释
        archived = split_entries(before_dst)
    except OSError as exc:
        # 归档轨或主轨读失败时**必须中止**：把读失败当成「空归档」写回去，
        # 会把既有归档整份抹掉（只剩这次移入的一条）。
        return {"ok": False, "reason": f"读取失败，未改动任何文件：{exc}"}
    hits = _match_entries(entries, ident)
    if not hits:
        return {"ok": False, "reason": "没有精确匹配的条目（要求条目 id、整条原文或去前缀后的完整正文）"}
    if len(hits) > 1:
        return {"ok": False, "reason": f"匹配到 {len(hits)} 条，请改用条目 id 或更精确的正文"}
    moved = entries.pop(hits[0])
    if moved not in archived:
        archived.append(moved)
    if not _rewrite_entries(dst, archived, default_header=ARCHIVE_HEADER, expected=before_dst):
        return {"ok": False, "reason": f"写入归档轨失败，主轨未改动：{dst}"}
    if not _rewrite_entries(src, entries, expected=before_src):
        return {"ok": False, "reason": f"归档已写入但主轨写回失败（请核对现有内容后重试）：{src}"}
    return {"ok": True, "from": str(src), "to": str(dst), "moved": moved,
            "message": f"已归档到 {dst.name}：{moved[:60]}"}


def delete_entry(scope: str, ident: str, project: Optional[str] = None) -> Dict[str, object]:
    """按精确匹配删除一条记忆（不可恢复；只删条目，不动同文件其它条目）。

    `daily/` 与 `AGENTS.md` 不按 `§` 分条：整份文件会被 `split_entries` 视作一条，
    「删一条」等于清空当天日志或改写全局规则——所以这两个作用域直接拒绝。
    删除会写一条墓碑（`memory/tombstones.jsonl`），否则下一次 `pull_from_dsh`
    会把被删的条目从源侧原样拉回来。
    """
    if scope in ("daily", "agents", "archive-memory", "archive-user"):
        return {"ok": False, "reason": f"作用域 {scope} 不支持逐条删除（不按 § 分条）"}
    src = scope_file(scope, project)
    if src is None:
        return {"ok": False, "reason": f"未知作用域 {scope}"}
    # 读-改-写必须整段持锁：两个 agent 同时删同一文件的不同条目时，后写者会拿自己
    # 读到的旧快照覆盖前者的删除（AGY 第 30 轮实测：40 条并发删只剩 37 条，其中两条
    # 还撞上 os.replace 的 WinError 5）。
    lock_path = src.parent / (src.name + ".lock")
    # 锁文件不走 `_landing`，所以必须自带这道闸：悬空 symlink 会在记忆层外建出
    # 0 字节文件，硬链接会把「锁」写到层外同一个 inode（AGY 第 31 轮实测）。
    if _link_unsafe(lock_path):
        return {"ok": False,
                "reason": f"锁文件位置是链接/硬链接，拒绝删除：{lock_path}"}
    try:
        with _mutation_lock(src), _file_lock(lock_path):
            return _delete_locked(src, ident)
    except OSError as exc:
        return {"ok": False, "reason": f"删除未完成（锁/IO 失败，未改动主轨）：{exc}"}


def _delete_locked(src: Path, ident: str) -> Dict[str, object]:
    """持锁状态下完成「匹配 -> 落墓碑 -> 改主轨」。

    顺序是墓碑在前：反序时墓碑写失败会留下「主轨已删、墓碑没有」的状态，
    下一次 `import` 把条目原样拉回来，而命令已经报了成功（AGY 第 30 轮实测 del_rc=0、
    resurrected=True）。宁可这次不删，也不要删了又复活。
    """
    try:
        before_src = _read_strict(src)
        entries = split_entries(before_src)
    except OSError as exc:
        return {"ok": False, "reason": f"读取失败，未删除：{exc}"}
    hits = _match_entries(entries, ident)
    if not hits:
        return {"ok": False, "reason": "没有精确匹配的条目（要求条目 id、整条原文或去前缀后的完整正文）"}
    if len(hits) > 1:
        return {"ok": False, "reason": f"匹配到 {len(hits)} 条，请改用条目 id 或更精确的正文"}
    removed = entries.pop(hits[0])
    if not _tomb_add(_rel_of_path(src), removed):
        return {"ok": False,
                "reason": "墓碑写入失败，为免条目下次快照被拉回，本次未删除"}
    if not _rewrite_entries(src, entries, expected=before_src):
        return {"ok": False,
                "reason": f"写回失败，未删除：{src}（墓碑已记录，可直接重试）"}
    return {"ok": True, "removed": removed, "message": f"已删除：{removed[:60]}"}


INJECT_PLAN = (
    ("user", "用户档案"),
    ("memory", "长期记忆"),
    ("key", "项目关键记忆"),
)


def inject_build(project: Optional[str] = None, branch: Optional[str] = None,
                 budget: int = 6000) -> Dict[str, object]:
    """拼出「会话开头要注入」的那一段：user + memory + 当前项目的 key（按分支过滤）。

    daily 与 project 两轨**不注入**——它们是流水与工作日志，按需读取即可，塞进上下文
    只会稀释真正要遵守的约定。预算按字符计，从最新条目往回取，超了就截断并报出。
    """
    try:
        pid, how = resolve_project(project)
        pid_err = ""
    except OSError as exc:
        # 项目解析失败（索引损坏 / 落点被拒）也要产出合法 JSON：`--json` 的消费方应当
        # 拿到 errors，而不是一句 traceback（AGY 第 23 轮复核口径：errors 非空即非零退出）。
        pid, how, pid_err = "", "未解析", str(exc)
    errors: List[str] = []
    if pid_err:
        errors.append(f"project: {pid_err}")
    if branch is None:
        # 只有「没传」才自动探测；显式传 "" 表示「按未知分支处理」（只给无标记条目）。
        probe = None
        # 已绑定的项目 id **优先**：cwd 里恰好有同名目录时，不能让那个目录抢走分支探测
        # （agy 第 34 轮 M3：`--project myid` 探到 ./myid 的 main，KEY.md 按错分支过滤）。
        try:
            # 一旦索引里有这个 id 的绑定路径，`--project <id>` 就**不再当相对路径**去探 cwd：
            # 旧版跨机同步的 index.json 可能包含异机绑定，而 cwd 恰有同名目录，
            # 那个目录会冒充真实项目探出错误分支（agy 第 44 轮 C2 实测）。
            _bound_known = False
            if project and not pid_err:
                try:
                    meta = (load_index(strict=True).get("projects", {}) or {}).get(pid, {})
                except OSError as exc:
                    # 索引坏了只影响「探分支」这一件事：记进 errors 后仍要输出合法 JSON。
                    # 此处无保护调用会让 `inject --json` 吐空 stdout（AGY 第 24 轮复核实测）。
                    meta = {}
                    errors.append(f"branch: {exc}")
                if isinstance(meta, dict) and meta.get("path"):
                    _bound_known = True
                    _bp = Path(str(meta["path"]))
                    if _bp.is_dir():
                        probe = _bp
            if probe is None and project and not _bound_known:
                _dp = Path(str(project)).expanduser()
                if _dp.is_dir():
                    probe = _dp
        except Exception:
            probe = None
        br = _current_branch(probe or Path.cwd())
    else:
        br = str(branch).strip()
    used = 0
    truncated = False
    sections: List[Dict[str, object]] = []
    for scope, title in INJECT_PLAN:
        path = None
        path_err = ""
        try:
            path = scope_file(scope, project)
        except OSError as exc:
            path_err = str(exc)
        all_entries: List[str] = []
        if path_err:
            errors.append(f"{scope}: {path_err}")
        elif path is None and scope in ("user", "memory", "key"):
            errors.append(f"{scope}: 落点被拒（预置链接/跨轨，或项目未解析）")
        if path is not None:
            try:
                all_entries = split_entries(_read_strict(path))
            except OSError as exc:
                # 读失败绝不能当「没有记忆」：那会让整轨在会话注入里静默归零。
                errors.append(f"{scope}: {exc}")
                print(f"[ERROR] 注入跳过 {scope} 轨（读取失败）: {exc}", file=sys.stderr)
        visible = [e for e in all_entries if entry_visible(e, br)]
        picked: List[str] = []
        for e in reversed(visible):        # 新条目优先保留
            if used + len(e) > max(0, int(budget)):
                truncated = True
                break
            picked.append(e)
            used += len(e)
        picked.reverse()
        sections.append({"scope": scope, "title": title,
                         "path": str(path) if path else "", "entries": picked,
                         "visible": len(visible), "total": len(all_entries)})
    lines = [f"<!-- auto-skills 五轨记忆注入 · 项目 {pid}（{how}） · 分支 {br or '未知'} "
             f"· 预算 {budget} 字符 · 已用 {used} -->"]
    if errors:
        lines.append(f"<!-- 读取失败 {len(errors)} 处（未当空内容）：{'; '.join(errors)[:300]} -->")
    for s in sections:
        lines.append("")
        lines.append(f"### {s['title']}")
        if not s["entries"]:
            lines.append("（无）")
        for e in s["entries"]:
            lines.append(f"- {e}")
        if s["visible"] > len(s["entries"]):
            lines.append(f"（共 {s['visible']} 条可见，按预算取最新 {len(s['entries'])} 条）")
    text = "\n".join(lines).rstrip() + "\n"
    return {"branch": br, "project": pid, "budget": budget, "used": used,
            "truncated": truncated, "sections": sections, "text": text,
            "errors": errors}


# --------------------------------------------------------------------------- #
# 作用域解析
# --------------------------------------------------------------------------- #
SCOPES = ("memory", "user", "agents", "daily", "archive-memory", "archive-user", "project", "key")


def index_path() -> Path:
    return memory_dir() / "projects" / "index.json"


def load_index(strict: bool = False) -> Dict[str, Dict[str, str]]:
    """读 index.json。`strict=True` 时读失败**抛出**。

    写回前必须用 strict：读失败被当成空索引，`bind` 会把既有绑定整份清掉
    （第 20 轮实测：PermissionError 后 bind 返回 0、index.json 里一条不剩）。
    """
    try:
        raw = _layer_read("projects/index.json")
    except OSError:
        if strict:
            raise
        print("[ERROR] 项目索引读取失败，按空索引继续（不写回）", file=sys.stderr)
        return {"projects": {}}
    if not raw.strip():
        return {"projects": {}}
    try:
        data = _policy._parse_row(raw.removeprefix("\ufeff"))
    except (ValueError, RecursionError):
        if strict:
            raise OSError("index.json 格式有误，请检查重复键与数值范围。已保留原索引") from None
        print("[ERROR] index.json 损坏，按空索引继续（不写回）", file=sys.stderr)
        return {"projects": {}}
    if (not isinstance(data, dict)
            or not isinstance(data.get("projects", {}), dict)
            or not isinstance(data.get("ids", {}), dict)
            or not isinstance((data.get("projects") or {}).get("ids", {}), dict)):
        if strict:
            raise OSError("index.json 结构异常（projects 不是对象），拒绝当作空索引")
        print("[ERROR] index.json 结构异常，按空索引继续（不写回）", file=sys.stderr)
        return {"projects": {}}
    data.setdefault("projects", {})
    return data


def save_index(data: Dict[str, Dict[str, str]]) -> bool:
    path = _landing("projects/index.json")
    if path is None:
        print("[ERROR] 索引落点不在记忆层内，未写入", file=sys.stderr)
        return False
    return _write(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _project_key(path_like: str) -> str:
    """与绑定写入使用同一种绝对路径。仅 Windows 折叠路径大小写。"""
    return os.path.normcase(os.path.abspath(os.path.expanduser(str(path_like))))


def _bound_project(data: dict, key: str) -> Optional[str]:
    for pid, meta in data.items():
        if pid == "ids" or not isinstance(meta, dict):
            continue
        path = meta.get("path")
        if isinstance(path, str) and path and os.path.normcase(os.path.normpath(path)) == key:
            return pid
    return None


def derive_id(path_like: str) -> str:
    """没有绑定时给路径派生稳定 id（md5 前 12 位）。绑定始终优先。"""
    import hashlib

    return hashlib.md5(_project_key(path_like).encode("utf-8")).hexdigest()[:12]


def _legacy_project_hint(key: str, data: dict, *, dirs=None) -> None:
    """提示 POSIX 旧版折叠大小写的未绑定目录，不猜测归属或自动迁移。"""
    if os.name == "nt" or key == key.lower():
        return
    old = derive_id(key.lower())
    if old in data or old in (data.get("ids") or {}):
        return
    if dirs is not None:
        if old not in dirs:
            return
    else:
        root = _landing("projects")
        if root is None or _is_link_like(root / old) or not (root / old).is_dir():
            return
    print(f"[WARN] 检测到旧版忽略大小写的项目目录 {old}。"
          f"确认属于当前项目后，在该项目目录运行 agent_memory.py bind . --id {old}。", file=sys.stderr)


def resolve_project(project: Optional[str]) -> Tuple[str, str]:
    """返回 (id, 说明)。project 可以是目录名 id、路径，或 None=当前工作目录。

    索引读不出来时**抛 OSError**，不再退化成空索引：空索引会让未绑定的路径一路走到
    `derive_id`，把记忆写进 `projects/<hash>/` —— 一个与既有绑定毫无关系的目录，而 CLI
    还返回 0（AGY 第 23 轮复核实测：index.json 写坏后 `append key --project myboundid`
    返回 0 并写进 `projects/f7daf3ca31f2/`）。
    """
    if project is not None and not str(project).strip():
        # 纯空白不等于「没传」：静默当成当前目录会写进一个随 cwd 漂移的项目
        # （AGY 第 26 轮实测 `--project "   "` 在 cwd1/cwd2 派生出两个不同 id）。
        raise OSError("--project 不能是空串或纯空白；要当前目录请省略该参数")
    proj = (project or "").strip()
    whole = load_index(strict=True)
    data = whole.get("projects", {}) or {}
    # `bind --id` 把映射写在 index.json 的**顶层** ids 里，而项目路径映射在
    # projects.<pid> 下；两边都要读，否则绑定过的 id 传过来会被当成「未绑定」派生出新 id。
    ids = dict(data.get("ids", {}) or {})
    ids.update({k: v for k, v in (whole.get("ids", {}) or {}).items() if k})
    if proj and proj in ids:
        return proj, "按 id"
    if proj and proj in data and proj.lower() != "ids":
        # 旧版/手写索引可能只有 projects.<pid>、没有顶层 ids：直接按 id 认，
        # 别去派生（派生 id 依赖 cwd，会静默写到另一个项目目录，第 21 轮实测）。
        return proj, "按已登记项目"
    raw = proj or os.getcwd()
    norm = _project_key(raw)
    bound = _bound_project(data, norm)
    if bound is not None:
        return bound, f"按路径绑定 {data[bound].get('path')}"
    # 只接受「纯目录名」形态的 id。此前这里直接 `memory_dir()/"projects"/proj`，
    # 而 pathlib 拼接绝对路径时会**替换掉**基路径：传 `--project C:\x\y` 时
    # `.../projects/C:\x\y` 变成 `C:\x\y` 本身，`is_dir()` 为真 → 把整条绝对路径
    # 当成项目 id 返回，随后 scope_file 就把 KEY.md 写进了**项目目录**（逃出记忆层）。
    # 端到端实测踩到：`append key --project <未绑定的绝对路径>` 真的写到了项目里。
    if proj and safe_project_id(proj) and (memory_dir() / "projects" / proj).is_dir():
        return proj, "按已存在目录"
    pid = derive_id(raw)
    if proj:
        # `--project` 兼作路径参数（文档口径），但**只在它真的是路径时**才按路径派生：
        # 裸词/非法段名（`typoid` / `con` / `foo.`）当成 cwd 相对路径去哈希，会得到一个
        # 随 cwd 漂移、与 bind/import 命名规则打架的目录，而且 rc=0（AGY 第 24 轮复核实测：
        # 同一 `--project mynewproj` 在 dirA 写、在 dirB 读，两边 hash 不同、读回是空）。
        try:
            exists_dir = Path(os.path.expanduser(proj)).is_dir()
        except OSError:
            exists_dir = False
        # 盘符相对路径（`C:`、`C:foo`、`C:foo/bar`）解析结果取决于该盘当前目录，
        # 换 cwd 就换 id —— 与裸名同病，一律拒绝。盘符**绝对**路径（`C:\x`、`C:/x`）
        # 自带分隔符，下一行的 `any(sep ...)` 已经覆盖，所以不需要再单列一条盘符判据
        # （变异 M6 实测：那条判据删掉后行为不变 = 死代码，已移除）。
        drive_relative = bool(re.match(r"^[A-Za-z]:(?![\\/])", proj))
        path_like = (exists_dir
                     or any(sep in proj for sep in ("/", "\\"))
                     or proj.startswith("~"))
        if drive_relative or not path_like:
            raise OSError(
                f"--project {proj!r} 既不是已绑定的项目 id，也不是存在的目录；"
                f"裸名请先 `bind <路径> --id {proj}`（按路径派生会随 cwd 漂移，写进去也读不回）")
        print(f"[WARN] --project {proj!r} 不是已绑定 id，也不是已登记项目；"
              f"按路径派生 id={pid}（写 projects/{pid}/）", file=sys.stderr)
    _legacy_project_hint(norm, data)
    return pid, f"派生自 {raw}"


def _root_file(name: str) -> Optional[Path]:
    """记忆层根级文件（含 daily/）→ 路径；落点越界一律 None。

    项目轨走 `_project_file`（单层安全 id + projects/ 之内两道闸），根级此前没有对应闸，
    于是 `MEMORY.md` / `daily/` 被换成层外链接时，append / archive / delete 会写到记忆层外。
    """
    return _landing(name)


def scope_file(scope: str, project: Optional[str] = None) -> Optional[Path]:
    """作用域 -> 文件路径。project/key 需要项目解析。"""
    # 根级文件同样要过落点围栏：项目轨有 `_project_file`，根级此前直接拼路径——
    # 记忆根被预置成 junction / 符号链接时，append 与归档会写到层外去。
    if scope == "memory":
        return _root_file("MEMORY.md")
    if scope == "user":
        return _root_file("USER.md")
    if scope == "agents":
        return _root_file("AGENTS.md")
    if scope == "archive-memory":
        return _root_file("MEMORY-archive.md")
    if scope == "archive-user":
        return _root_file("USER-archive.md")
    if scope == "daily":
        return _root_file(f"daily/{datetime.now().strftime('%Y-%m-%d')}.md")
    if scope in ("project", "key"):
        pid, _ = resolve_project(project)
        # `_project_file` 内含「安全单层 id」与「落点在 projects/ 之内」两道闸：
        # 绝对路径、`.`/`..`、分隔符、盘符全部拒绝（`..` 曾让 key 写进全局 MEMORY.md）。
        return _project_file(pid, "MEMORY.md" if scope == "project" else "KEY.md")
    return None


# --------------------------------------------------------------------------- #
# import / export
# --------------------------------------------------------------------------- #
def _kind(path: Path) -> Optional[str]:
    """`"file"` / `"dir"` / `"other"` / `None`（不存在）；其它 OSError **抛出**。

    为什么不用 `Path.is_file()` / `exists()` 做「探测失败要计数」的依据：各版本对 OSError
    的处理不一致（3.13 只在 ENOENT/ENOTDIR 一类上返回 False、其余抛出；3.14 起统一返回
    False），一旦返回 False，外层 except 就永远不执行——权限错误被当成「不存在」，
    于是既计数不诚实，也可能悄悄换掉来源（独立复核第 20 轮第二轮指出）。`stat()` 在所有
    版本上都抛，是唯一稳定的探测原语。
    """
    try:
        st = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    if stat.S_ISREG(st.st_mode):
        return "file"
    return "other"


def _rel_files(src: Path, stats: Optional[Dict[str, int]] = None) -> List[Tuple[Path, str]]:
    """按白名单枚举 src 下属于「记忆形状」的文件 -> [(绝对路径, 相对路径)]。

    两条口径：
    1) 每一步探测都包 OSError：`Path.is_file()` / `is_dir()` / `iterdir()` 在「目录属性级
       权限拒绝」（EACCES）时是**抛出**而不是返回 False，不包的话一次快照会整条抛栈。
    2) 探测/枚举失败必须**计入 failed**（传入 stats 时）。只打印告警会让 CLI 在「有文件
       没同步到」的情况下照样报成功——那是最糟的静默漏同步（独立复核第 20 轮指出）。
    """
    out: List[Tuple[Path, str]] = []

    def _miss(what: str, exc: OSError) -> None:
        print(f"[WARN] 跳过不可读的{what}: {exc}", file=sys.stderr)
        if stats is not None:
            stats["failed"] = int(stats.get("failed", 0) or 0) + 1

    def _probe_file(path: Path) -> bool:
        try:
            kind = _kind(path)
        except OSError as exc:
            _miss(f"文件 {path}", exc)
            return False
        if kind is None and _is_link_like(path):
            # 悬空链接既不是「不存在」也不是可读文件：必须计 failed，否则 export 会
            # 报 0 失败却少同步一份（AGY 第 24 轮复核指出这与 init 的判定不一致）。
            _miss(f"文件 {path}（悬空链接）", OSError("dangling symlink"))
            return False
        return kind == "file"

    def _probe_dir(path: Path) -> bool:
        try:
            kind = _kind(path)
        except OSError as exc:
            _miss(f"目录 {path}", exc)
            return False
        if kind is None and _is_link_like(path):
            # 目录位和文件位同理：`daily/`（或 `projects/<id>/`）被预置成悬空链接时
            # `stat()` 跟随链接得 FileNotFoundError → `_kind` 返回 None，直接返回 False
            # 会让整层静默消失，list/export 仍报 [OK]（agy 第 39 轮 D）。
            _miss(f"目录 {path}（悬空链接）", OSError("dangling junction"))
            return False
        return kind == "dir"

    if not _probe_dir(src):
        return out
    for name in GLOBAL_FILES:
        f = src / name
        if _probe_file(f):
            out.append((f, name))
    daily = src / "daily"
    if _probe_dir(daily):
        # 不用 glob：`Path.glob()` 在 scandir 抛 PermissionError 时返回**空迭代**
        # （3.11/3.13 实测都是空列表，try/except 永远不触发），整个 daily/ 会静默漏同步
        # 还报成功。iterdir() 会把 OSError 抛出来，才能计入 failed。
        try:
            daily_entries = sorted(daily.iterdir())
        except OSError as exc:
            _miss(f"目录 {daily}", exc)
            daily_entries = []
        for f in daily_entries:
            if f.suffix.lower() != ".md":      # Windows 上 glob 本来不区分大小写，.MD 也是日志
                continue
            if _probe_file(f):
                out.append((f, f"daily/{f.name}"))
    proj_root = src / "projects"
    if _probe_dir(proj_root):
        try:
            entries = sorted(proj_root.iterdir())
        except OSError as exc:
            _miss(f"目录 {proj_root}", exc)
            entries = []
        for pdir in entries:
            if not _probe_dir(pdir):
                continue
            for name in PROJECT_FILES:
                f = pdir / name
                if _probe_file(f):
                    out.append((f, f"projects/{pdir.name}/{name}"))
    return out

def _backup(path: Path, tag: str, rel_hint: Optional[str] = None) -> None:
    """覆盖前留档：<记忆层父目录>/archive/<tag>/<相对路径>。失败不阻断（但会打印）。

    落点跟着 memory_dir() 走，而不是写死 SKILL_ROOT：否则跑隔离回归（记忆层指向临时目录）
    也会往真实 `.evolution/archive/` 里灌 memory-import-* 目录（实测攒了 26 个）。
    """
    # 直接 read_text，而不是 `_read_strict`：后者把 FileNotFoundError 也吞成 ""，
    # 于是「exists() 之后源被并发删掉」会走到 _write(dest, "")，把上一次留档覆盖成空
    # （独立复核第 20 轮用替身复现）。真的零字节文件仍照常备份（读得到就是空串）。
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except UnicodeDecodeError as exc:
        print(f"[WARN] 备份跳过（源非 UTF-8，旧留档保留） {path}: {exc}", file=sys.stderr)
        return
    except OSError as exc:
        print(f"[WARN] 备份跳过（源不可读，旧留档保留） {path}: {exc}", file=sys.stderr)
        return
    try:
        # `rel_hint` 用于「目标在记忆层外」的场景（export 往 agent 目录写）：不传的话
        # `relative_to` 必然失败，退化成只有文件名 → 不同项目的 KEY.md 会互相覆盖留档。
        rel = (Path(rel_hint) if rel_hint
               else path.resolve().relative_to(memory_dir().resolve()))
    except (ValueError, OSError, RuntimeError):
        rel = Path(path.name)
    dest = memory_dir().parent / "archive" / tag / rel
    if not _write(dest, text):
        print(f"[WARN] 备份失败（继续）: {dest}", file=sys.stderr)


def _bad_project_seg(rel: str) -> Optional[str]:
    """`projects/<seg>/...` 的 seg 不合规时返回 seg，否则 None。

    为什么不合规必须拒绝导入而不是原样落盘：`scope_file("key", <seg>)` 走
    `resolve_project`，名字不合规时回退到 `derive_id(seg)` —— 对裸名来说那是
    **cwd 相对的** abspath 的 md5（换目录就换 id）。导入若原样落 `projects/<seg>/`，
    两边永远对不上：inject / search / archive / delete 全都寻址不到，文件写进去就丢，
    而 `copied` 还会报成功。实测四类孤儿：`a b` / `中文项目` / 70 字长名 / `.hidden`。
    """
    parts = rel.split("/")
    # 用 `safe_segment` 而不是 `SAFE_ID_RE`：`con` / `NUL` / `foo.` 都过得了字符白名单，
    # 但落盘后读不回来（AGY 第 23 轮复核实测：import 含 `projects/con/KEY.md` 返回 copied=1）。
    if len(parts) >= 2 and parts[0] == "projects" and not safe_project_id(parts[1]):
        return parts[1]
    return None


def import_from(source: Optional[Path], dry: bool = False, force: bool = False,
                journal: bool = True) -> Dict[str, int]:
    """把一个 agent 的记忆目录按形状导入私有记忆层。幂等：只覆盖「源更新」的文件。

    `journal=False` 用于「推送到私有库之前自动快照」这条路径：import 会写一行
    journal/ 记录。自动快照不写这条日志，以免没有新记忆时依然产生空转提交。

    内容相同一律跳过（先比内容、再比 mtime）：DSH 每轮都会重写当天日志，
    光看 mtime 会把「内容没变只被 touch」也算成一次改动，凭空制造提交。
    """
    src = Path(source) if source else dsh_memories()
    stats = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0, "planned": 0,
             "archived_dropped": 0}
    try:
        src_kind = _kind(src)
    except OSError as exc:
        # 来源根目录探测失败（权限/占用）必须计 failed：抛栈会中断整条快照，
        # 当成 0 文件成功则会静默漏同步（独立复核第 20 轮指出）。
        print(f"[ERROR] 来源目录无法探测: {src}: {exc}", file=sys.stderr)
        return {"copied": 0, "skipped": 0, "missing": 0, "failed": 1, "planned": 0,
                "archived_dropped": 0}
    if src_kind != "dir":
        print(f"[ERROR] 来源目录不存在: {src}", file=sys.stderr)
        return {"copied": 0, "skipped": 0, "missing": 1, "failed": 0, "planned": 0,
                "archived_dropped": 0}
    if not dry:
        # `--dry-run` 不能再有副作用：此前无条件建骨架，预演会真的创建目录/配置/记忆
        # 文件，却照样报 copied=0（第 23 轮 codex 审查指出）。
        ensure_layout()
    tag = f"memory-import-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    for f, rel in _rel_files(src, stats):
        _archive_delta = False   # 每个文件独立：上一份归档的增量不能影响下一份的 mtime 判断
        bad_seg = _bad_project_seg(rel)
        if bad_seg is not None:
            # 不合规的项目名不能落盘：落地目录与 scope_file 的寻址规则不同源，
            # 写进去就是孤儿（读不回、搜不到、管不了），宁可计入 failed 让人看见。
            stats["failed"] += 1
            print(f"[ERROR] 跳过 {rel}（来源项目 id {bad_seg!r} 不合规：只接受 "
                  f"[A-Za-z0-9_-][A-Za-z0-9_.-]{{0,63}}，且不能是 Windows 设备名或以点结尾；"
                  f"导入后无法被 scope_file 寻址）", file=sys.stderr)
            continue
        # 与 `_project_file` 同一条闸：父目录必须正是该 rel 应在的目录，
        # 否则 `projects/<id>` 指回记忆根就会跨轨覆写全局 MEMORY.md（第 20 轮实测）。
        target = _landing(rel)
        if target is None:
            stats["failed"] += 1
            print(f"[ERROR] 跳过 {rel}（落点不在该轨目录内，可能是预置的 junction/链接或跨轨）", file=sys.stderr)
            continue
        try:
            # 严格读：单个文件读失败（占用/权限）只跳过该文件并计入 failed，
            # 绝不当成「空内容」继续写——那会把已归档/已删除的条目静默复活。
            raw_text = _read_source(f)
            target_text = _read_strict(target) if _kind(target) is not None else ""
            # 已归档/已删除的条目不再从源侧拉回（否则下一次同步就把它们撤回）。
            src_text, _dropped = drop_archived(raw_text, rel)
        except OSError as exc:
            stats["failed"] += 1
            print(f"[ERROR] 跳过 {rel}（读取失败，未写入）: {exc}", file=sys.stderr)
            continue
        stats["archived_dropped"] += _dropped
        if rel.endswith("-archive.md") and not force:
            # `--force` 是「我要照源侧覆盖」的逃生口：此时不做并集（否则永远清不掉）。
            merged = _merge_archive(target_text, src_text)
            if merged == target_text:
                # 目标已含并集：直接算「无需改动」。不能拿 merged 与 **源** 比——
                # 目标={A} 较新、源={A,B} 较旧时 merged 恰好等于源，会被 mtime 判成跳过，
                # B 永远进不来（第 22 轮复核实测）。
                stats["skipped"] += 1
                continue
            src_text = merged           # 并集：对面独有的归档条目不能被覆盖掉
            _archive_delta = True
        if target.exists() and not force:
            # `_dropped > 0` 表示「源侧这条已被本地归档/删除」：必须真的写回才能把它从
            # 主轨剔除；按 mtime 跳过会让它永远留在主轨（第 23 轮 codex 审查指出：
            # 首次导入先收下源主轨的 A，再合并源归档的 A，下一轮剔除却被 mtime 挡住）。
            # 空来源绝不覆盖有内容的私有层：DSH 侧被重置/清空（升级、重建 memories、
            # 写坏成 0 字节）时，这条快照会把已同步的记忆清空并推送上去，是单向且
            # 会跨端的丢数据。私有层里那份 `archive/` 留档不进版本库，救不回远端。
            # 判据看**剔除归档/墓碑之后**是否还有内容：源侧只剩已归档条目时，
            # 剔除后为空——此时若私有层还有其它有效条目，整份写空会灭掉那些记忆
            # （独立复查实测触发过，第 ⑧ 项测试当时也跟着假绿）。
            # 源侧归档轨「只有表头」同样算空来源：另一台机器/重置后 init 出来的
            # 表头文件 mtime 更新，会把私有层已有历史归档整份覆写掉（第 17 轮实测）。
            # 按条目管理的轨用「有没有条目」判空：只剩一行 `# 标题` 的源文件
            # （归档/删光最后一条后 `_rewrite_entries` 的形态）必须算空来源，否则
            # `strip()` 非空会放行，把有内容的私有层整份覆盖成一行标题，copied 还报成功
            # （AGY 第 23 轮复核实测）。自由文本轨（AGENTS.md）仍按 strip 判。
            src_empty = ((not split_entries(src_text)) if _entry_managed(rel)
                         else (not src_text.strip()))
            if src_empty:
                try:
                    kept_target, _ = drop_archived(target_text, rel)
                except OSError as exc:
                    stats["failed"] += 1
                    print(f"[ERROR] 跳过 {rel}（读归档/墓碑失败，未写入）: {exc}", file=sys.stderr)
                    continue
                kept_has = (bool(split_entries(kept_target)) if _entry_managed(rel)
                            else bool(kept_target.strip()))
                if kept_has:
                    stats["skipped"] += 1
                    print(f"  [=] {rel}：剔除归档/墓碑后源侧为空、私有层仍有有效条目，跳过"
                          f"（防止清空已同步记忆；确需清空请用 --force）")
                    continue
            if target_text == src_text:
                stats["skipped"] += 1
                continue
            # 空占位（init 建的空 MEMORY.md/USER.md）不算「已有内容」：
            # 它的 mtime 必然比源新，按 mtime 判会永久挡住首次导入。
            try:
                t_size = target.stat().st_size
                t_mtime = target.stat().st_mtime
                f_mtime = f.stat().st_mtime
            except OSError as exc:
                stats["failed"] += 1
                print(f"[ERROR] 跳过 {rel}（stat 失败，未写入）: {exc}", file=sys.stderr)
                continue
            # 归档轨的「只有 ARCHIVE_HEADER」是 init 建的空占位，不算已有内容：
            # 否则新库首次 import 会因它的 mtime 更新而永久跳过源侧历史归档，
            # 之后 export 还会把源侧历史覆写成只有表头的空文件（独立复查实测）。
            header_only = bool(rel.endswith("-archive.md")) and not split_entries(target_text)
            if header_only:
                skip_by_mtime = not split_entries(src_text)   # 源侧同样没条目才跳过
            else:
                skip_by_mtime = t_size > 0 and f_mtime <= t_mtime
            if skip_by_mtime and _dropped and not force:
                # 目标较新、而源侧有条目已被本地归档/删除：只把「本地内容减去这些条目」
                # 写回，**绝不**拿较旧的源整文件覆盖——那会抹掉本地新增条目
                # （codex 独立复核 P1：旧快照覆盖新内容）。
                _kept_local, _n2 = drop_archived(target_text, rel)
                if _n2:
                    src_text = _kept_local
                else:
                    stats["skipped"] += 1
                    continue
            elif skip_by_mtime and not _archive_delta:
                stats["skipped"] += 1
                continue
        print(("  [dry] " if dry else "  [+] ") + rel)
        if dry:
            stats["planned"] += 1
            continue
        try:
            with _mutation_lock(target):
                # 慢速读取、合并与比较均在锁外进行。期间有人追加就保留新版本，下次再合并。
                if _read_strict(target) != target_text:
                    raise OSError("本地记忆已更新，未覆盖")
                if target.exists():
                    _backup(target, tag)
                if not _write(target, src_text):
                    raise OSError("写入失败")
            stats["copied"] += 1
        except OSError as exc:
            stats["failed"] += 1
            print(f"[ERROR] 导入失败: {rel}（{exc}）", file=sys.stderr)
    if not dry and journal:
        # ok 必须跟着 failed 走：全失败还写 ok=True，等于账本自证成功。
        journal_record("memory", ok=(stats["failed"] == 0), action="import",
                       files=stats["copied"],
                       skipped=stats["skipped"], failed=stats["failed"])
    _tail_note = f" / 失败 {stats['failed']}" if stats["failed"] else ""
    if stats.get("archived_dropped"):
        _tail_note += f" / 归档跳过 {stats['archived_dropped']}"
    if dry:
        print(f"[dry] import: 将写入 {stats['planned']} / 跳过 {stats['skipped']}（来源 {src}）")
    else:
        # 前缀跟着事实走：全失败不能用 [OK]，部分失败用 [WARN]。
        _pfx = ("[ERROR]" if (stats["failed"] and not stats["copied"])
                else ("[WARN]" if stats["failed"] else "[OK]"))
        _msg = (f"{_pfx} import: 写入 {stats['copied']} / 跳过 {stats['skipped']}"
                f"{_tail_note}（来源 {src}）")
        # 通道纪律：失败/告警写 stderr，成功才写 stdout（stdout 留给机器可读消费方）。
        if _pfx == "[OK]":
            print(_msg)
        else:
            print(_msg, file=sys.stderr)
    return stats


def export_to(target: Optional[Path], dry: bool = False, force: bool = False) -> Dict[str, int]:
    """把私有记忆层的文件写回某个 agent 的记忆目录（私有层为准）。覆盖前留档。"""
    dst = Path(target) if target else dsh_memories()
    stats = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0, "planned": 0}
    try:
        dst_kind = _kind(dst)
    except OSError as exc:
        print(f"[ERROR] 目标目录无法探测: {dst}: {exc}", file=sys.stderr)
        return {"copied": 0, "skipped": 0, "missing": 0, "failed": 1, "planned": 0}
    if dst_kind != "dir":
        # 只要不是目录就拒绝：`--to` 指向一个已存在的**普通文件**时，旧代码只判 `is None`，
        # 于是 export 返回 0 并报「写入 0 / 跳过 0」——目标根本不可写，调用方会当成成功
        # （AGY 第 25 轮实测）。
        print(f"[ERROR] 导出目标不是目录（kind={dst_kind}）: {dst}", file=sys.stderr)
        # 用 missing 标失败，不要借用 skipped：「跳过」在导出里是幂等的正常结果，
        # 把它当失败会让「再导一次」永远非零退出。
        return {"copied": 0, "skipped": 0, "missing": 1, "failed": 0, "planned": 0}
    tag = f"memory-export-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    try:
        _src_files = list(_rel_files(memory_dir(), stats))
    except OSError as exc:
        # 记忆根不可用（自环/循环链接）必须报错返回，不能把 traceback 抛给调用方。
        print(f"[ERROR] 记忆层根不可用（疑似自环/循环链接）: {exc}", file=sys.stderr)
        return {"copied": 0, "skipped": 0, "missing": 0, "failed": 1, "planned": 0}
    for f, rel in _src_files:
        _archive_delta = False   # 每个文件独立（同 import）
        out = _fenced_child(dst, rel)
        if out is None:
            stats["failed"] += 1
            continue
        try:
            # 源侧**必经 `_landing`**：`MEMORY.md` 被换成层外/config.yaml 的链接、或
            # `projects/<id>` 被换成层外 junction 时，直接读路径会把层外内容当记忆导出去
            # （AGY 第 23 轮复核实测 copied=5：config.yaml 与 OUT/KEY.md 真被写出）。
            src_text = _layer_read(rel)
            out_text = _read_strict(out) if _kind(out) is not None else ""
        except OSError as exc:
            # 严格读：读失败绝不能当成空内容继续写（--force 下会把目标抹成 0 字节
            # 还报 copied 成功——第 17 轮实测到）。
            stats["failed"] += 1
            print(f"[ERROR] 跳过 {rel}（读取失败，未写入）: {exc}", file=sys.stderr)
            continue
        if rel.endswith("-archive.md") and not force:
            # `--force` 是逃生口：此时按源侧整份覆盖，不做并集。
            merged = _merge_archive(out_text, src_text)
            if merged == out_text:
                stats["skipped"] += 1
                continue
            src_text = merged
            _archive_delta = True
        if out_text == src_text and not force:
            # 内容一模一样就不写：两侧都是 0 字节时空来源守卫不触发（目标没内容）、
            # mtime 守卫又被 placeholder 挡掉，于是每轮都「写入」一次，报出一条假改动
            # （AGY 第 23 轮复核实测：连续两次 export，第二次仍打印「写入 2 / 跳过 2」）。
            stats["skipped"] += 1
            continue
        if out.exists() and not force:
            # 空来源不得抹掉目标侧内容（与 import 同一条守卫：防止一次 0 字节的
            # 私有层文件把 agent 自己正在用的记忆清空）。确需清空用 --force。
            # 归档轨「只有表头」同样按空来源处理：否则 export 会用空表头把目标侧
            # 的历史归档整份覆写掉。
            # 按条目管理的轨用「有没有条目」判空：只剩一行 `# 标题` 的源文件
            # （归档/删光最后一条后 `_rewrite_entries` 的形态）必须算空来源，否则
            # `strip()` 非空会放行，把有内容的私有层整份覆盖成一行标题，copied 还报成功
            # （AGY 第 23 轮复核实测）。自由文本轨（AGENTS.md）仍按 strip 判。
            src_empty = ((not split_entries(src_text)) if _entry_managed(rel)
                         else (not src_text.strip()))
            if src_empty and out_text.strip():
                stats["skipped"] += 1
                print(f"  [=] {rel}：私有层为空、目标有内容，跳过（防止清空；确需清空请用 --force）")
                continue
            # 目标侧归档轨可能只是 init 建的空表头（或 0 字节占位）：它 mtime 更新会让
            # export 永久跳过真实历史归档（与 import 侧同一条口径，第 20 轮实测）。
            try:
                placeholder = ((bool(rel.endswith("-archive.md")) and not split_entries(out_text))
                               or out.stat().st_size == 0)
                skip_by_mtime_out = (not placeholder) and out.stat().st_mtime >= f.stat().st_mtime
            except OSError as exc:
                stats["failed"] += 1
                print(f"[ERROR] 跳过 {rel}（stat 失败，未写入）: {exc}", file=sys.stderr)
                continue
            if skip_by_mtime_out and not _archive_delta:
                stats["skipped"] += 1
                continue
        print(("  [dry] " if dry else "  [>] ") + rel)
        if dry:
            stats["planned"] += 1
            continue
        if out.exists():
            _backup(out, tag, rel_hint=rel)
        if _write(out, src_text):
            stats["copied"] += 1
        else:
            stats["failed"] += 1
            print(f"[ERROR] 导出失败: {rel}", file=sys.stderr)
    if not dry:
        journal_record("memory", ok=(stats["failed"] == 0), action="export",
                       files=stats["copied"],
                       failed=stats["failed"])
    _tail_note = f" / 失败 {stats['failed']}" if stats["failed"] else ""
    if dry:
        print(f"[dry] export: 将写入 {stats['planned']} / 跳过 {stats['skipped']}（目标 {dst}）")
    else:
        _pfx = ("[ERROR]" if (stats["failed"] and not stats["copied"])
                else ("[WARN]" if stats["failed"] else "[OK]"))
        _msg = (f"{_pfx} export: 写入 {stats['copied']} / 跳过 {stats['skipped']}"
                f"{_tail_note}（目标 {dst}）")
        # 通道纪律同 import：失败/告警走 stderr。
        if _pfx == "[OK]":
            print(_msg)
        else:
            print(_msg, file=sys.stderr)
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
    src = None
    if source:
        # 显式指定的来源：探测失败（EACCES 等）必须报 error，**绝不**悄悄改用默认来源——
        # 那会用另一份规则覆盖共享 AGENTS.md，而用户以为自己指定的文件在同步
        # （独立复核第 20 轮抓到的行为回归）。
        cand0 = Path(source).expanduser()
        try:
            if _kind(cand0) == "file":
                src = cand0
        except OSError as exc:
            print(f"[ERROR] 无法探测指定来源，未写入共享规则: {cand0}: {exc}", file=sys.stderr)
            return "error"
        if src is None:
            print(f"[WARN] 指定的来源不存在或不是文件: {cand0}", file=sys.stderr)
            return "missing"
    else:
        for cand in (dsh_agents(), codex_agents()):
            try:
                if _kind(cand) == "file":
                    src = cand
                    break
            except OSError as exc:
                # 默认来源探测失败也不许猜：猜错就是把 A 的规则写成 B 的内容。
                print(f"[ERROR] 无法探测来源候选，未写入共享规则: {cand}: {exc}", file=sys.stderr)
                return "error"
    if src is None:
        print(f"[WARN] 未找到 agent 规则文件: {dsh_agents()} / {codex_agents()}", file=sys.stderr)
        return "missing"
    dst = _landing("AGENTS.md")
    if dst is None:
        # AGENTS.md 是「所有工作区生效」的共享规则：落点被预置成层外/跨轨链接时直接拒绝。
        print("[ERROR] AGENTS.md 落点不在记忆层内（预置 junction/链接），未写入", file=sys.stderr)
        return "error"
    try:
        # 严格读：读失败绝不能被当成"空内容"继续写——--force 下会把共享规则抹成 0 字节
        # 还报 OK（第 18 轮复查实测）。
        text = _read_source(src)
        dst_text = _read_strict(dst) if _kind(dst) is not None else ""
    except OSError as exc:
        print(f"[ERROR] 读取失败，未写入共享规则: {exc}", file=sys.stderr)
        return "error"
    if dst.exists() and not force:
        if dst_text == text:
            print(f"[=] AGENTS.md 已是最新（来源 {src}）")
            return "skipped"
        # 空来源不得清空已同步的全局规则：AGENTS.md 是「所有工作区生效」的规则文件，
        # 被一次 0 字节快照清掉会连同私有库一起跨端失效（与 import_from 同一守卫）。
        if not text.strip() and dst_text.strip():
            print(f"[WARN] 来源 AGENTS.md 为空、私有层有内容：跳过（防止清空共享规则；来源 {src}）", file=sys.stderr)
            return "skipped"
        try:
            src_older = src.stat().st_mtime <= dst.stat().st_mtime
        except OSError as exc:
            print(f"[ERROR] stat 失败，未写入共享规则: {exc}", file=sys.stderr)
            return "error"
        if src_older and not source:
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
    if ok:
        print(f"[OK] AGENTS.md 已收录共享规则（来源 {src}）")
    else:
        print("[ERROR] AGENTS.md 写入失败", file=sys.stderr)
    return "copied" if ok else "error"


def pull_from_dsh(journal: bool = False) -> Dict[str, int]:
    """把 DSH 的五轨记忆 + 全局规则快照进私有记忆层，供「调用即推送」链路调用。

    覆盖范围就是用户点名的九类：项目日志(projects/<id>/MEMORY.md)、项目关键记忆(KEY.md)、
    项目关键记忆归档(KEY-archive.md)、今日/历史日志(daily/*.md)、USER.md、MEMORY.md、
    USER-archive.md、MEMORY-archive.md，以及全局规则 AGENTS.md。

    每一步都独立兜底：记忆没能快照成功，也不能让私有库的其余内容推不上去。
    """
    stats = {"copied": 0, "skipped": 0, "missing": 0, "failed": 0,
             "archived_dropped": 0, "agents_md": "skipped"}
    try:
        one = import_from(None, journal=journal)
        for k in ("copied", "skipped", "missing", "failed", "archived_dropped"):
            stats[k] += int(one.get(k, 0) or 0)
    except Exception as exc:  # noqa: BLE001 - 快照失败不阻断推送
        print(f"[WARN] 记忆文件快照失败: {exc}", file=sys.stderr)
        stats["missing"] += 1
    try:
        stats["agents_md"] = import_agents_md()
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] 全局规则快照失败: {exc}", file=sys.stderr)
        stats["agents_md"] = "error"
    return stats


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def _tail(text: str, n: int) -> str:
    lines = text.rstrip().splitlines()
    return "\n".join(lines[-n:]) if n > 0 else text


def read_scope(scope: str, project: Optional[str] = None, tail: int = 0) -> str:
    """读一个作用域的正文。**空文件返回 ""，读失败抛 OSError**。

    两者绝不能混：此前读失败也返回 ""，CLI 便打印「[=] 空（...）」并返回 0 ——
    非 UTF-8 / 权限拒绝 / 落点越界全都表现成「这一轨是空的」（AGY 第 23 轮复核实测）。
    """
    path = scope_file(scope, project)
    if path is None:
        raise OSError(f"未知作用域或落点被拒: {scope}（可用：{', '.join(SCOPES)}）")
    try:
        if _kind(path) is None:
            return ""
    except OSError as exc:
        raise OSError(f"无法读取 {path}: {exc}") from exc
    return _tail(_read_strict(path), tail)


_SCOPE_ALIAS = {
    "memory": "MEMORY.md",
    "user": "USER.md",
    "agents": "AGENTS.md",
    "daily": "daily",
    "project": "projects",
    "key": "projects",
    "projects": "projects",
    "archive-memory": "MEMORY-archive.md",
    "archive-user": "USER-archive.md",
}


def _scope_matches(rel: str, scope: str) -> bool:
    """`search --scope` 的单条命中判定：按**路径段边界**比，不按首段前缀截断。

    旧实现 `r.startswith(s.split("/")[0])` 有两个实测缺陷（AGY 第 30 轮复核 P2）：
      · `--scope projects/p1` 被截成 `projects`，p2 的文件也进了结果；
      · `--scope memory` 永远映射不到 `MEMORY.md`（作用域名与文件名不同），
        「在 memory 里搜」实际一行都搜不到；`AGENTS.md` 同理。

    这里先按别名表把作用域名换成它的**落点**，再要求整段相等或是 `want/` 的前缀，
    因此 `projects` 不会命中 `projects-x`，`p1` 也不会命中 `p10`。
    """
    # `./projects` 与 `projects` 必须等价：`rel` 经 _norm_rel 已剥掉前导 `./`，
    # 而 want 若只 strip("/") 会保留它，于是 --scope ./projects 被误判成「没有匹配到任何文件」。
    want = _norm_rel(str(scope or ""))
    if not want:
        return False
    want = _SCOPE_ALIAS.get(want.lower(), want)
    want_l = want.lower().replace("\\", "/")
    rel_l = _norm_rel(rel).lower()
    if not rel_l:
        return False
    return rel_l == want_l or rel_l.startswith(want_l + "/")


def search(keyword: str, scopes: Optional[List[str]] = None,
           errors: Optional[List[str]] = None) -> int:
    """跨作用域搜索，命中输出 `相对路径:行号: 行内容`。返回命中数。

    `errors` 被填即「结果不完整」：读失败的文件不能既打 [ERROR] 又总结成 [OK]，
    那会让调用方把「有文件没搜到」当成「搜过了、没有」（AGY 第 30 轮复核 P2）。
    """
    kw = keyword.lower()
    hits = 0
    root = memory_dir()
    targets: List[Tuple[Path, str]] = []
    # 枚举失败必须进 errors：`projects/` 或 `daily/` 读不了时只打一行 [WARN]、
    # 汇总仍是 `[OK] 命中 N 行` + rc=0，等于把「有目录没搜」说成「搜过了没有」
    # （AGY 第 32 轮实测：iterdir() PermissionError 后 rc 仍为 0）。
    estats: Dict[str, int] = {"failed": 0}
    for f, rel in _rel_files(root, estats):
        targets.append((f, rel))
    if estats.get("failed") and errors is not None:
        errors.append(f"{estats['failed']} 个文件/目录无法探测（搜索结果不完整）")
    agents = root / "AGENTS.md"
    agents_err: Optional[str] = None
    try:
        _ak = _kind(agents)
        if _ak == "file":
            targets.append((agents, "AGENTS.md"))
        elif _ak is None and os.path.lexists(agents):
            # 悬空/循环链接：`_kind` 不抛异常而是返回 None，旧写法因此静默漏过，
            # 搜索照报 [OK] 但规则文件根本没参与（agy 第 34 轮 M1）。
            agents_err = "落点不可用（悬空/循环链接）"
    except OSError as exc:
        # 先只记下来：它是否属于本次搜索范围要等 scope 过滤之后才知道。
        agents_err = str(exc)
    if scopes:
        targets = [(f, r) for f, r in targets if any(_scope_matches(r, s) for s in scopes)]
        if not targets:
            # 只在**作用域名本身不像已知作用域**时报错：`--scope daily` 落在空的
            # daily/ 上是合法的 0 命中，旧写法报成「作用域不存在」并 rc=1
            # （agy 第 34 轮 M4）。
            _valid = set(_SCOPE_ALIAS) | {"AGENTS.md"}
            _bogus = []
            for _s in scopes:
                _head = _norm_rel(_s).split("/")[0]
                if _head in _valid:
                    continue
                try:
                    if (root / _head).is_dir():
                        continue
                except OSError:
                    pass
                _bogus.append(_s)
            if _bogus:
                # 拼错或用了不存在的别名：必须说出来，否则「0 命中」与
                # 「作用域根本不存在」在输出上完全一样。
                print(f"[ERROR] --scope 没有匹配到任何文件: {', '.join(_bogus)}"
                      f"（可用：{', '.join(sorted(_SCOPE_ALIAS))}，或直接写相对路径前缀）",
                      file=sys.stderr)
                if errors is not None:
                    errors.append(f"scope 未匹配: {', '.join(_bogus)}")
        if agents_err is not None and not any(_scope_matches("AGENTS.md", s) for s in scopes):
            # AGENTS.md 不在本次作用域里：它读不读得到，不影响这次搜索的完整性
            # （AGY 第 32 轮实测：`--scope memory` 曾被它的探测失败连带判成 rc=1）。
            agents_err = None
    if agents_err is not None:
        print(f"[ERROR] 规则文件不可读（未当空内容）: {agents}: {agents_err}", file=sys.stderr)
        if errors is not None:
            errors.append(f"AGENTS.md: {agents_err}")
    for f, rel in targets:
        try:
            raw = _layer_read(rel)
        except OSError as exc:
            print(f"[ERROR] 跳过不可读文件（未当空内容） {rel}: {exc}", file=sys.stderr)
            if errors is not None:
                errors.append(f"{rel}: {exc}")
            continue
        for i, line in enumerate(raw.splitlines(), 1):
            if kw in line.lower():
                print(f"{rel}:{i}: {line.strip()[:200]}")
                hits += 1
    if errors:
        print(f"[WARN] 命中 {hits} 行（关键词 {keyword!r}），但有 {len(errors)} 处没搜到，"
              f"结果不完整", file=sys.stderr)
    else:
        print(f"[OK] 命中 {hits} 行（关键词 {keyword!r}）")
    return hits


def list_tree() -> Dict[str, object]:
    root = memory_dir()
    # errors 是给 CLI 的「结果不完整」凭据：少列一个文件还报「共 N 个文件」且 rc=0，
    # 等于把「读不全」说成「就这些」（AGY 第 30 轮复核 P2）。
    info: Dict[str, object] = {"root": str(root), "files": [], "errors": []}
    errs: List[str] = info["errors"]  # type: ignore[assignment]
    stats: Dict[str, int] = {"failed": 0}
    for f, rel in _rel_files(root, stats):
        real = _landing(rel)
        if real is None:
            # 层内文件被换成层外链接：不计入清单（列出来等于把层外文件当成记忆），
            # 但必须记进 errors —— 少列一个文件还报「共 N 个文件」+ rc=0，
            # 等于把「被拒绝」说成「就这些」（AGY 第 32 轮实测：硬链接/junction 后仍 rc=0）。
            errs.append(f"{rel}: 落点不在记忆层内（已拒绝，未计入清单）")
            continue
        try:
            info["files"].append({"rel": rel, "bytes": real.stat().st_size})
        except OSError as exc:
            print(f"[ERROR] 跳过不可读文件 {rel}: {exc}", file=sys.stderr)
            errs.append(f"{rel}: {exc}")
    if stats.get("failed"):
        # 枚举阶段的失败（权限拒绝 / 悬空链接）由 _rel_files 计入 failed，这里必须
        # 把它抬到清单可见的位置，否则它只留在 stderr 里。
        errs.append(f"{stats['failed']} 个文件/目录无法探测")
    agents = _landing("AGENTS.md")
    if agents is None and os.path.lexists(root / "AGENTS.md"):
        # 文件在那儿、`_landing` 却拒绝（硬链接/junction 指向层外）：静默跳过会让
        # `list` 报 [OK] 且少一份规则文件，退出码却是 0（agy 第 34 轮 M1）。
        print("[ERROR] 规则文件落点被拒（未计入清单）: AGENTS.md", file=sys.stderr)
        errs.append("AGENTS.md: 落点不在记忆层内（已拒绝，未计入文件数）")
    try:
        if agents is not None and _kind(agents) == "file":
            info["files"].append({"rel": "AGENTS.md", "bytes": agents.stat().st_size})
    except OSError as exc:
        print(f"[ERROR] 规则文件不可读（未计入文件数）: {agents}: {exc}", file=sys.stderr)
        errs.append(f"AGENTS.md: {exc}")
    return info


def status() -> Dict[str, object]:
    root = memory_dir()
    tree = list_tree()
    errs: List[str] = list(tree.get("errors") or [])
    try:
        data = load_index(strict=True).get("projects", {})
    except OSError as exc:
        # status 是诊断入口：索引坏了更要出 JSON 并让退出码非零，而不是崩在输出之前
        # （agy 第 34 轮 M2：stdout 为空，等于什么都没诊断出来）。
        print(f"[ERROR] 项目索引读取失败（未当空索引）: {exc}", file=sys.stderr)
        errs.append(f"projects/index.json: {exc}")
        data = {}
    _pj = _landing("projects")
    try:
        real_projects = (sorted(p.name for p in _pj.iterdir() if p.is_dir())
                         if (_pj is not None and _pj.is_dir()) else [])
    except OSError as exc:
        print(f"[ERROR] 项目目录不可枚举（未计入项目数）: {exc}", file=sys.stderr)
        errs.append(f"projects 枚举失败: {exc}")
        real_projects = []
    try:
        config = read_config(strict=True)
    except OSError as exc:
        # 配置读失败时 status 仍要能出（它是诊断入口），但必须把失败写进 errors，
        # 让 CLI 用退出码表达「这份 status 不完整」。
        print(f"[ERROR] 配置读取失败（未当空配置）: {exc}", file=sys.stderr)
        errs.append(f"config.yaml: {exc}")
        config = {}
    return {
        "memory_dir": str(root),
        "exists": root.is_dir(),
        "sync_enabled": sync_enabled(),
        "config": config,
        "errors": errs,
        "files": len(tree["files"]),
        "bytes": sum(int(f["bytes"]) for f in tree["files"]),
        "projects": len(real_projects),
        "bound_projects": len([k for k in data if k != "ids"]),
        "dsh_memories": str(dsh_memories()),
        "dsh_agents": str(dsh_agents()),
        "codex_agents": str(codex_agents()),
        "current_branch": _current_branch(Path.cwd()),
    }


# --------------------------------------------------------------------------- #
# 日志（可选依赖，缺失不影响主流程）
# --------------------------------------------------------------------------- #
try:
    if __package__:
        from .op_journal import record as journal_record
    else:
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
    p_app.add_argument("--branch",
                       help="条目的 git 分支标记；不写=不加标记（所有分支可见，与显式传空串相同）")

    p_inj = sub.add_parser("inject", help="生成会话开头要注入的记忆段（五轨分层：user+memory+key）")
    p_inj.add_argument("--project", help="项目路径或 id（默认当前工作目录）")
    p_inj.add_argument("--branch", help="KEY 条目按哪个分支过滤（缺省自动探测）")
    p_inj.add_argument("--budget", type=int, default=6000, help="字符预算（默认 6000）")
    p_inj.add_argument("--json", action="store_true", help="输出 JSON（含各轨条目）而不是 Markdown")

    p_arc = sub.add_parser("archive", help="把一条记忆移到对应归档轨（按 id 或完整正文精确匹配）")
    p_arc.add_argument("scope", choices=SCOPES)
    p_arc.add_argument("ident", help="条目 id（8 位十六进制）或该条目的完整正文")
    p_arc.add_argument("--project", help="项目路径或 id（project/key 作用域用）")

    p_del = sub.add_parser("delete", help="删除一条记忆（按 id 或完整正文精确匹配）")
    p_del.add_argument("scope", choices=SCOPES)
    p_del.add_argument("ident", help="条目 id 或完整正文")
    p_del.add_argument("--project", help="项目路径或 id")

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
    try:
        return _dispatch(args, parser)
    except (OSError, RuntimeError) as exc:
        # 索引损坏 / 落点越界 / 读失败 / 自环链接（resolve() 抛 RuntimeError）统一在这里收口：
        # 一律 stderr + 非零退出。
        # 静默「当空索引继续」会让写操作落到 derive_id 派生出来的另一个项目目录，
        # 而 CLI 还返回 0（AGY 第 23 轮复核实测）。
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


def _dispatch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if not args.cmd:
        parser.print_help()
        return 0

    if args.cmd == "where":
        print(f"memory_dir    : {memory_dir()}")
        print(f"dsh_memories  : {dsh_memories()}")
        print(f"dsh_agents    : {dsh_agents()}")
        print(f"codex_agents  : {codex_agents()}")
        print(f"sync.enabled  : {sync_enabled()}")
        return 0

    if args.cmd == "init":
        created = ensure_layout()
        root = memory_dir()
        missing: List[str] = []
        for n in ("MEMORY.md", "USER.md", "MEMORY-archive.md",
                  "USER-archive.md", "config.yaml"):
            # 经 `_landing` 判而不是 `is_file()`：后者跟着链接返回真，于是「层外链接」
            # 这个状态也能报「就绪」并返回 0（AGY 第 23 轮复核实测）。
            p = _landing(n)
            try:
                if p is None or _kind(p) != "file":
                    missing.append(n)
            except OSError:
                missing.append(n)
        for d in ("daily", "projects"):
            p = _landing(d)
            try:
                if p is None or _kind(p) != "dir":
                    missing.append(d + "/")
            except OSError:
                missing.append(d + "/")
        if missing:
            # 骨架不完整时不能说「就绪」并返回 0：创建失败（悬空 junction / 权限）必须
            # 让调用方看得见（第 23 轮 codex 审查指出）。
            print(f"[ERROR] 记忆层不完整，缺少: {', '.join(missing)}", file=sys.stderr)
            print("  已新建: " + (", ".join(created) if created else "（无）"))
            return 1
        print(f"[OK] 记忆层就绪: {root}")
        print("  新建: " + (", ".join(created) if created else "（无，已存在）"))
        return 0

    if args.cmd == "config":
        if args.set:
            if "=" not in args.set:
                print("[ERROR] 用法：--set sync.enabled=true", file=sys.stderr)
                return 2
            key, value = args.set.split("=", 1)
            ok, detail = set_config(key.strip(), value.strip())
            if not ok:
                print(f"[ERROR] 写配置失败（{detail}）", file=sys.stderr)
                return 1
            print(f"[OK] {key.strip()} = {value.strip()}")
        try:
            cfg = read_config(strict=True)
        except OSError as exc:
            # 空清单 + rc=0 会让调用方认定「配置是空的」，真相是读不到（AGY 第 30 轮 P2）。
            print(f"[ERROR] 配置读取失败（未当空配置）: {exc}", file=sys.stderr)
            return 1
        for k, v in sorted(cfg.items()):
            print(f"{k} = {v}")
        return 0

    if args.cmd == "read":
        path = scope_file(args.scope, args.project)
        if path is None:
            print(f"[ERROR] 未知作用域或落点被拒（预置链接/跨轨）: {args.scope}",
                  file=sys.stderr)
            return 2
        try:
            text = read_scope(args.scope, args.project, args.tail)
        except OSError as exc:
            # 读失败必须非零退出：「这轨是空的」与「读不到」在脚本里是两回事。
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        if not text:
            print(f"[=] 空（{args.scope} -> {path}）")
            return 0
        print(text)
        return 0

    if args.cmd == "append":
        if args.scope in ("agents", "archive-memory", "archive-user"):
            # 这三轨是「整份文件」：AGENTS.md 是共享规则，两轨归档是归档动作的目的地。
            # 往里追加 § 条目会破坏文件格式，而 delete/archive 又不接受这些作用域——
            # 写进去就永远管不了（可用性验收实测：append agents 成功、delete 拒绝）。
            print(f"[ERROR] {args.scope} 不支持按条目追加（整份文件）："
                  f"规则用 import-agents 同步，归档用 archive 移入", file=sys.stderr)
            return 1
        if args.scope == "daily":
            ok, path = append_daily(args.text, branch=args.branch)
        else:
            path = scope_file(args.scope, args.project)
            if path is None:
                print(f"[ERROR] 未知作用域或落点被拒: {args.scope}", file=sys.stderr)
                return 2
            ok, created = _append_entry_once(path, args.text, branch=(args.branch or ""))
            if ok and not created:
                print(f"[OK] 相同记忆已存在，保留原记录 -> {path}")
                return 0
        if not ok:
            print("[ERROR] 追加失败（空文本或写入异常）", file=sys.stderr)
            return 1
        journal_record("memory", ok=True, action="append", scope=args.scope)
        print(f"[OK] 已追加 -> {path}")
        return 0

    if args.cmd == "inject":
        data = inject_build(args.project, args.branch, args.budget)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print(data["text"], end="")
        # 有读失败就非零退出：注入段「少了一轨」而退出码 0，调用方只会以为那轨是空的。
        return 0 if not data.get("errors") else 1

    if args.cmd in ("archive", "delete"):
        fn = archive_entry if args.cmd == "archive" else delete_entry
        res = fn(args.scope, args.ident, args.project)
        if not res.get("ok"):
            print(f"[ERROR] {res.get('reason')}", file=sys.stderr)
            return 1
        print(f"[OK] {res.get('message')}")
        return 0

    if args.cmd == "search":
        errs: List[str] = []
        hits = search(args.keyword, args.scope, errors=errs)
        # 有文件没搜到就不能报成功：否则「搜过了没有」与「没搜全」同一个退出码。
        return 0 if (hits and not errs) else 1

    if args.cmd == "list":
        info = list_tree()
        print(f"根目录: {info['root']}")
        for item in info["files"]:
            print(f"  {item['rel']:52s} {item['bytes']:>9d}B")
        print(f"共 {len(info['files'])} 个文件")
        errs = list(info.get("errors") or [])
        if errs:
            # 枚举/读取失败时「共 N 个文件」是残缺结论，必须非零退出（AGY 第 30 轮 P2）。
            print(f"[ERROR] 清单不完整，{len(errs)} 处未能列出: " + "; ".join(errs[:5]),
                  file=sys.stderr)
            return 1
        return 0

    if args.cmd == "status":
        data = status()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        # 有 errors 就说「这份 status 不完整」：否则读不全的统计与真实统计同码。
        return 1 if data.get("errors") else 0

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
        pid = args.pid or derive_id(args.path)
        if args.pid and not safe_project_id(pid):
            print("[ERROR] --id 只能是单层目录名（字母数字 _ - .；不能是 . / .. / 路径；"
                  "不能是 con/NUL/com1 等 Windows 设备名；不能以点结尾；不能叫 ids"
                  "——索引里 projects.ids 是保留键）", file=sys.stderr)
            return 2
        path = _landing("projects/index.json")
        if path is None:
            print("[ERROR] 项目索引读取失败，未写入", file=sys.stderr)
            return 1
        try:
            with _mutation_lock(path):
                data = load_index(strict=True)
                projects = data.setdefault("projects", {})
                previous = projects.get(pid, {})
                if not isinstance(previous, dict):
                    raise OSError("现有项目映射格式异常，已保留原件")
                current = dict(previous, path=os.path.abspath(os.path.expanduser(args.path)))
                changed = previous != current or data.get("ids", {}).get(pid) != pid
                projects[pid] = current
                data.setdefault("ids", {})[pid] = pid
                if changed and not save_index(data):
                    print("[ERROR] 写 index.json 失败", file=sys.stderr)
                    return 1
        except OSError as exc:
            print(f"[ERROR] 项目索引读取失败，未写入: {exc}", file=sys.stderr)
            return 1
        print(f"[OK] 绑定 {args.path} <-> {pid}")
        return 0

    if args.cmd == "projects":
        data = load_index(strict=True).get("projects", {})
        root = _landing("projects")
        enum_failed = False
        if root is None:
            # projects 被换成层外链接：不是「一个项目都没有」，是读不到。
            print("[ERROR] 项目目录落点不在记忆层内（拒绝当作空目录）", file=sys.stderr)
            enum_failed = True
        unreadable: List[str] = []
        try:
            dirs = []
            if root is not None and root.is_dir():
                for _p in root.iterdir():
                    if _p.is_dir():
                        # 指向记忆层外的 junction 不是「一个项目」：计错而不是悄悄计数
                        # （agy 第 34 轮 M2：层外 junction 被当成可用项目且 rc=0）。
                        if _is_link_like(_p):
                            # 判「链接解析后是否仍在 projects 目录内」。不能用
                            # `_landing(f"projects/{_p.name}")`：2 段 `projects/<id>` 在
                            # `_expected_parent` 里恒为 None（它只认 `projects/index.json`
                            # 与 3 段 `projects/<id>/<file>`），那个判据等于把所有 junction
                            # 项目目录都判成层外——层内 junction 与层外 junction 无法区分
                            # （agy 第 44 轮 C1 实测：层内 junction 也报「层外链接」）。
                            _link_inside = _link_stays_inside(_p, root)
                            if _link_inside:
                                dirs.append(_p.name)
                            else:
                                unreadable.append(_p.name + "（层外链接）")
                        else:
                            dirs.append(_p.name)
                    elif os.path.lexists(_p) and _is_link_like(_p):
                        # 悬空/循环链接的项目目录：不是「没有这个项目」，是读不到。
                        # 与 _rel_files / list 同口径计错，否则 projects 会把它们当成
                        # 0 个项目并 rc=0（agy 第 40 轮 D 实测）。
                        unreadable.append(_p.name)
                dirs.sort()
        except (OSError, RuntimeError) as exc:
            print(f"[ERROR] 项目目录不可枚举: {exc}", file=sys.stderr)
            dirs = []
            enum_failed = True
        if unreadable:
            print("[ERROR] 无法探测的项目目录（悬空/循环链接）: %s"
                  % ", ".join(sorted(unreadable)), file=sys.stderr)
            enum_failed = True
        print(f"记忆层项目目录 {len(dirs)} 个；已绑定 {len([k for k in data if k != 'ids'])} 个")
        if dirs and os.name != "nt":
            current = _project_key(os.getcwd())
            if _bound_project(data, current) is None:
                _legacy_project_hint(current, data, dirs=dirs)
        for pid in dirs:
            meta = data.get(pid) if isinstance(data.get(pid), dict) else {}
            print(f"  {pid}  {meta.get('path', '(未绑定)')}")
        return 1 if enum_failed else 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    json_output = ("--json" in sys.argv[1:] or sys.argv[1:2] == ["status"]) and not any(
        flag in sys.argv[1:] for flag in ("-h", "--help"))
    configure_cli_streams(json_output=json_output)
    sys.exit(main())
