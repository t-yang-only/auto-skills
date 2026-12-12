#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
config_manager.py — auto-skills 统一配置读写与状态管理模块 (v3.0)
==================================================================
管理 `config/config.yaml` 的加载、保存、迁移与首次配置检测。
"""

import copy
import os
import stat
import sys
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import yaml
except ImportError:
    yaml = None

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
CONFIG_DIR = SKILL_ROOT / "config"
CONFIG_FILE = CONFIG_DIR / "config.yaml"
EXAMPLE_CONFIG = CONFIG_DIR / "config.example.yaml"
EVOLUTION_OVERRIDE = SKILL_ROOT / ".evolution" / "config.yaml"

# 技能根基线（agy 第 92 轮 R92-1/R92-2）：逐层判 `_is_link_like(祖先)` 是无穷后退
# ——把 `repo`（SKILL_ROOT 的祖父）换成链接时，`os.lstat(SKILL_ROOT)` 会穿过它看到
# 普通目录、照样返回 False。一次性记下「启动时解析到哪」，运行期解析结果一变就
# 判不可信，任意深度的换链都能覆盖。
_BASELINE_ROOT_RESOLVED = None
_BASELINE_ROOT_EXISTED = False


def bind_skill_root(p, rebind_paths: bool = False) -> None:
    """显式重绑技能根（测试与嵌入方用），同时刷新基线。

    直接写 `config_manager.SKILL_ROOT = ...` 会让基线与实际不符、被误判为漂移，
    所以重绑必须走这里。

    - 相对路径先绝对化：否则嵌入方 `os.chdir()` 之后基线会「假漂移」（agy 第 93 轮 R93-3）。
    - `rebind_paths=True` 时连 CONFIG_DIR/CONFIG_FILE/EXAMPLE_CONFIG/EVOLUTION_OVERRIDE
      一起按新根重算；不重绑时调用方必须自己改这四个常量（测试就是这么做的）。
    - 只接受**真源/快照**路径：传 `--link` 的入口路径（本身是链接）会被守卫判成不可信。
    """
    global SKILL_ROOT, _BASELINE_ROOT_RESOLVED, _BASELINE_ROOT_EXISTED
    global CONFIG_DIR, CONFIG_FILE, EXAMPLE_CONFIG, EVOLUTION_OVERRIDE
    q = p if isinstance(p, Path) else Path(p)
    # 绝对路径里带 `.`/`..` 段时也要规范化，否则 SKILL_ROOT.parent 会留在错的层
    if (not q.is_absolute()) or any(part in (".", "..") for part in q.parts):
        q = Path(os.path.abspath(str(q)))
    # 已是的 Path 就直接引用，不再包一层 —— 否则每次重绑都造出新对象，
    # 收尾的「配置常量已还原」按同一性断言会假红。
    SKILL_ROOT = q
    try:
        _BASELINE_ROOT_EXISTED = bool(q.exists())
        _BASELINE_ROOT_RESOLVED = q.resolve(strict=False)
    except (OSError, RuntimeError):
        _BASELINE_ROOT_RESOLVED = None
        _BASELINE_ROOT_EXISTED = False
    # 重绑等价于「换了一个根」：旧根的缓存与读错误都作废（agy 第 94 轮缺陷 1）。
    _cache = globals().get("_CACHE")
    if isinstance(_cache, dict):
        _cache["key"] = None
        _cache["cfg"] = None
    for _name in ("_LOAD_ERRORS", "_LOAD_ERROR_SIG"):
        _errs = globals().get(_name)
        if isinstance(_errs, dict):
            _errs.pop("override", None)
    if rebind_paths:
        CONFIG_DIR = SKILL_ROOT / "config"
        CONFIG_FILE = CONFIG_DIR / "config.yaml"
        EXAMPLE_CONFIG = CONFIG_DIR / "config.example.yaml"
        EVOLUTION_OVERRIDE = SKILL_ROOT / ".evolution" / "config.yaml"


def _skill_root_drifted() -> bool:
    """技能根是否在运行期解析到了别处（祖先被换成链接/自环，或整棵树被搬走）。

    基线存在过时必须用 `strict=True`（agy 第 93 轮 R93-1）：Python 3.13 起
    `resolve(strict=False)` 对**自环**不再抛 RuntimeError 而是原样返回路径，
    于是「祖先被换成自环 junction」会被判成没漂移；而 `os.lstat` 那条路又会抛
    `FileNotFoundError` 被 `_is_link_like` 吞成 False —— 两个守卫同时失守。
    """
    if _BASELINE_ROOT_RESOLVED is None:
        return True
    if _unresolvable_prefix(SKILL_ROOT):
        return True
    try:
        now = SKILL_ROOT.resolve(strict=_BASELINE_ROOT_EXISTED)
    except (OSError, RuntimeError):
        return True
    return now != _BASELINE_ROOT_RESOLVED


bind_skill_root(SKILL_ROOT)

# ---- 进程内配置缓存 ----
# 为什么需要：get_value() 原本每次都完整走 load_config()（mkdir + 2 次文件读
# + 2 次 YAML 解析 + 2 次 deep_merge），实测 6.46ms/次；而一次路由分发要调
# get_value 17-18 次 —— 光配置读取就 ~110ms，比路由本身的工作还重（实测
# fast path 全程 1584ms 里配置读取占相当一块）。
#
# 缓存键取两份配置文件（基础层 + 覆盖层）的
# (mtime_ns, size, 链接形态, 重解析标签, inode, 硬链接数) 快照：
# 任一文件被改动即自动失效，因此长驻进程（定时器/看门狗）也能立刻看到
# 配置变更，不会读到陈旧值 —— 这是不用「无条件永久缓存」的原因。
#
# 取值一律返回 deepcopy：set_value 会原地修改拿到的 dict，
# 若直接把缓存对象交出去，一次 set_value 就会污染缓存。
_CACHE: Dict[str, Any] = {"key": None, "cfg": None}
# 覆盖层解析失败的记录（按层名）。存在的理由：覆盖层坏了以后 load_config 会
# 退回基础层/默认值继续跑，而 save_config 又把这份"合并结果"整体写回覆盖层
# —— 等于用一个默认配置把用户真实的数据库地址、路径、开关整份覆盖掉，并且
# 返回 True（agy 第 76 轮实测）。所以必须记住"这层读坏了"，写之前拒绝。
_LOAD_ERRORS: Dict[str, str] = {}
# 记录错误当时的文件签名：文件状态一变（链接被删/被换成普通文件）就必须重新判定，
# 否则旧错误会把恢复后的正常写入锁死（agy 第 81 轮）。
_LOAD_ERROR_SIG: Dict[str, Any] = {}

# Windows 的 FILE_ATTRIBUTE_REPARSE_POINT：junction 与符号链接都带它。
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


# 真正会「改道」的重解析标签：junction = MOUNT_POINT(0xA0000003)、
# symlink = SYMLINK(0xA000000C)。（早前注释把两者写反了。）
# OneDrive / 云同步占位也置 FILE_ATTRIBUTE_REPARSE_POINT(0x400)（tag 0x9000xxxx），
# 但它们就是普通文件、路径不会被改道 —— 只判 0x400 会把同步盘里的配置误拒。
_REPARSE_LINK_TAGS = (0xA000000C, 0xA0000003)


def _is_link_like(p: Path) -> bool:
    """路径本身是否是链接/重解析点（**不跟随**，悬空链接也算）。

    存在的理由：`Path.exists()` 跟随链接，悬空链接返回 False。覆盖层若被换成
    指向层外的链接（含悬空），旧实现会把它当"文件不存在"，save_config 直接
    write_text —— 结果是**穿过链接在记忆层外创建文件**并返回 True
    （agy 第 79 轮实测）。判断落点是不是链接必须用不跟随的原语。

    口径与同仓 `agent_memory._is_link_unsafe` / `private_repo._is_reparse_point`
    一致：属性位命中后还要看标签，否则 OneDrive 云占位（0x9000xxxx）会被误拒；
    判定不了时 fail-closed（宁可拒绝写入，也不穿链写层外）。
    """
    try:
        if p.is_symlink():
            return True
        st = os.lstat(str(p))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    if not (attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
        return False
    tag = getattr(st, "st_reparse_tag", 0) or 0
    if not tag:
        return True          # 平台不提供标签：保守按链接处理
    return tag in _REPARSE_LINK_TAGS


def _is_hardlinked(p: Path) -> bool:
    """普通文件但仍有多于一个硬链接入口。

    NTFS 的 `mklink /H` 同卷免管理员，且**不置重解析点属性** —— 只看链接位会
    完全放行；而原地 write_text 改的是同一个 inode，等于改了层外的另一份
    （agy 第 80 轮实测）。
    """
    try:
        st = os.lstat(str(p))
    except OSError:
        return False
    if _is_link_like(p):
        return False
    return int(getattr(st, "st_nlink", 1) or 1) > 1


def _dir_sig(p: Path):
    """目录层的形态签名：(存在, 是否链接, 重解析标签, inode)。

    必须进 `_config_sig`（agy 第 87 轮缺陷 4）：目录从 junction 换成真实目录
    （或反向）时，文件本身的 mtime/size/inode 可能完全不变（同卷 move 保留这些），
    只看文件签名会一直命中旧缓存。**目录 mtime 不能进**签名——子文件一写就变，
    缓存会永不命中。
    """
    try:
        st = os.lstat(str(p))
    except FileNotFoundError:
        return (0, 0, 0, 0)
    except OSError:
        return (1, 1, 0, 0)
    attrs = getattr(st, "st_file_attributes", 0) or 0
    linkish = 1 if ((attrs & _FILE_ATTRIBUTE_REPARSE_POINT)
                    or stat.S_ISLNK(getattr(st, "st_mode", 0) or 0)) else 0
    return (1, linkish, getattr(st, "st_reparse_tag", 0) or 0,
            getattr(st, "st_ino", 0) or 0)


def _snapshot_allowed():
    """快照布局的合法落点；非快照布局返回 None。

    三条都必须成立（agy 第 90 轮 R90-2）：
      ① 先**规范化** SKILL_ROOT 再判形态 —— 含 8.3 短名（`DIST~1`）的字面比较会判假；
      ② `.dist` / `snapshot` 自己不是链接 —— 否则字面的 parent.parent 与真实位置
         分处链接两侧，`allowed` 可被指到攻击者目录；
      ③ 返回值**不跟随**末段 `.evolution` 自身的链接（否则攻击点会变成 allowed）。
    """
    try:
        root = SKILL_ROOT.resolve(strict=False)
    except (OSError, RuntimeError):
        return None
    if not (root.name == "snapshot" and root.parent.name == ".dist"):
        return None
    if _is_link_like(SKILL_ROOT) or _is_link_like(SKILL_ROOT.parent):
        return None
    return root.parent.parent / ".evolution"


def _override_dir_unsafe() -> str:
    """覆盖层**所在目录**是否不可信；返回原因短语，空串表示没问题。

    文件级守卫（链接/硬链接）看不见「目录本身是 junction、文件还不存在」这种
    情况，而读写都会经它落到别处（agy 第 87 轮缺陷 1）。

    合法例外只有一种、且由**布局本身**判定（agy 第 88 轮 R88-2）：
    `build_dist()` 的快照固定是 `<root>/.dist/snapshot`，其中 `.evolution` 是指向
    `<root>/.evolution` 的 junction。不靠「向上找 .git」猜锚点——那会在
    「无 .git 的复制树被嵌进某个含 .git 的父仓库」时误放行，又会在
    「无 .git 的源码树做 --link」时误拒。
    """
    if _skill_root_drifted():
        return "技能根在运行期已解析到别处（祖先被换链）"
    # 必须先查技能根那两层（agy 第 91 轮 R91-1）：`a/.dist/snapshot` 或 `a/.dist`
    # 被换成指向别处的链接、而目标里的 `.evolution` 是**真实目录**时，
    # `os.lstat(a/.dist/snapshot/.evolution)` 会穿过外层链接看到普通目录，
    # `_is_link_like(parent)` 直接为假 —— 下面整段守卫连同 `_snapshot_allowed()`
    # 都不会执行，读会跨副本、写会改到另一份 `.evolution`。
    if _is_link_like(SKILL_ROOT) or _is_link_like(SKILL_ROOT.parent):
        return "技能根或其 .dist 是链接/重解析点（可能指向别的副本）"
    parent = EVOLUTION_OVERRIDE.parent
    if not _is_link_like(parent):
        return ""
    try:
        real = parent.resolve(strict=False)
    except (OSError, RuntimeError):
        # 符号链接环在 3.11 上抛 RuntimeError 而不是 OSError。
        return "所在目录是链接/重解析点（落点无法解析）"
    allowed = _snapshot_allowed()
    if allowed is None:
        return "所在目录是链接/重解析点（非快照布局）"
    if os.path.normcase(str(real)) != os.path.normcase(str(allowed)):
        return "所在目录是链接/重解析点（落点不在快照对应位置）"
    if _is_link_like(real):
        return "所在目录是链接/重解析点（落点 .evolution 自身又是链接）"
    return ""


def _unresolvable_prefix(p: Path) -> bool:
    """p 或其任一祖先是否是「存在但解析不了」的链接（自环、目标丢失）。

    Python 3.13 起 `resolve(strict=False)` 对自环不再抛异常、`os.lstat` 又抛
    `FileNotFoundError` 被 `_is_link_like` 吞成 False —— 两条路同时漏（agy 第 94 轮
    缺陷 2）。这里直接看「lexists 为真、是链接，但 stat 打不开」这一形状，
    与版本无关。
    """
    cur = Path(p)
    # 不用固定步数上限（agy 第 95 轮新缺陷 2）：深路径被截到 64 层后，第 65 层
    # 之外的顶层自环就漏检了，而 NTFS 260 字符上限内可以写出 70+ 段短名字。
    # `Path.parent` 严格缩短分段，靠 `parent == cur` 必然终止。
    while True:
        try:
            lex = os.path.lexists(str(cur))
        except OSError:
            return True
        if lex and _is_link_like(cur):
            try:
                os.stat(str(cur))
            except OSError:
                return True          # 自环 / 目标不在
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def _is_skill_root_err(msg) -> bool:
    """错误是否属于「技能根不可信」这一类（agy 第 96 轮 Low #2）。

    不能对消息搜子串：PyYAML 的 `MarkedYAMLError.__str__()` 会把出错位置的原文
    片段拼进消息，配置里恰好写着 `技能根: ...` 时就会被误判成本类错误 ——
    表现为把「语法损坏」提示成「技能根被换链」，甚至在缺 pyyaml 的路径上把这条
    真实错误当成陈旧错误清掉。

    本类错误一律以「技能根」开头（`技能根不可信…` / `技能根在运行期已解析到别处…`
    / `技能根或其 .dist 是链接…`），而 YAML 解析错误一律以解析描述开头
    （`while parsing …` / `expected …` 等），因此按前缀判定是精确的。
    """
    return str(msg or "").startswith("技能根")


def _file_sig(p: Path):
    """文件签名：(mtime_ns, size, 是否链接, 重解析标签, inode, 硬链接数)；不存在返回 None。

    必须用 **lstat（不跟随）** 并把「链接形态」纳入签名，两个原因（agy 第 81 轮实测）：
      ① `stat()` 跟随链接，悬空 junction 与"文件不存在"都得到 None —— 用户按提示
         删掉链接后签名不变，命中旧缓存，`_LOAD_ERRORS` 里的"覆盖层是链接"永不清除，
         正常写入被自己锁死；
      ② 链接恢复成普通文件时，`copy2` 会把 mtime/大小都保留下来，只看这两项无法
         区分「链接」与「普通文件」两种状态。
    """
    try:
        st = os.lstat(str(p))
    except FileNotFoundError:
        return None
    except OSError:
        return ("unstatable",)
    attrs = getattr(st, "st_file_attributes", 0) or 0
    # POSIX 上没有 st_file_attributes，符号链接只能靠 mode 位认（agy 第 82 轮指出）：
    # 漏掉它时 Linux 上「链接 → 普通文件」的形态变化只靠 inode 兜住，语义是错的。
    # 该分支在 Windows 上恒等于 False（符号链接另有 attrs 位、junction 不是 S_IFLNK），
    # 因此本机没有可判据，属已注明的 POSIX-only 分支。
    linkish = 1 if ((attrs & _FILE_ATTRIBUTE_REPARSE_POINT)
                    or stat.S_ISLNK(getattr(st, "st_mode", 0) or 0)) else 0
    tag = getattr(st, "st_reparse_tag", 0) or 0
    # st_ino 也要进签名：不同 inode 的两个普通文件可能 mtime/大小完全相同
    # （copy2 就会保留这两项），只比前四项会把"换了一个文件"当成"没变"。
    # 网络盘上 st_ino 可能恒为 0 —— 那只是退化成旧口径（更保守地命中缓存），
    # 不会造成误判为"变了"。
    ino = getattr(st, "st_ino", 0) or 0
    # 必须纳入硬链接数（agy 第 86 轮新缺陷 1）：硬链接的增删**不改** mtime/size/inode，
    # 只改 st_nlink。漏掉它会出现两个方向的错：
    #   ① 用户按提示删掉层外硬链接入口后，签名不变 → 缓存持续命中 →
    #      `_LOAD_ERRORS["override"]` 永不清除，同进程内 set_value 永久拒写；
    #   ② 先读过一次（缓存 nlink=1），之后有人把该文件硬链到层外（nlink=2）→
    #      缓存仍命中 → run_auto_setup 照旧先拉人格、连 Agent。
    nlink = int(getattr(st, "st_nlink", 1) or 1)
    return (st.st_mtime_ns, st.st_size, linkish, tag, ino, nlink)


def _override_target_dir_sig():
    """覆盖层目录若是链接，把落点的**路径与形态**一起纳入签名。

    `snap/.evolution -> <repo>/.evolution` 这种快照布局里，落点目录在
    「真实目录 ↔ 链接」之间切换**不会**改变 `snap/.evolution` 自己的 lstat
    （它一直挂着同一个 junction），只用链接本身的签名会漏掉这次变化
    （agy 第 89 轮 R89-1）。

    只取 `_dir_sig(real)` 仍不够（agy 第 90 轮 R90-1）：`os.replace(dir, evil)`
    后再建 `dir -> evil` 时 real 解析到 evil，而目录 inode 被 rename 原样保留，
    `_dir_sig` 完全相同；冷安装的「目标不存在」与「悬空链接指向别处」也都是
    `(0,0,0,0)`。所以把**规范化路径字符串**与**合法位自身的目录签名**一并带进来。
    """
    parent = EVOLUTION_OVERRIDE.parent
    if not _is_link_like(parent):
        return None
    try:
        real = parent.resolve(strict=False)
    except (OSError, RuntimeError):
        return ("unresolvable",)
    allowed = _snapshot_allowed()
    return (os.path.normcase(str(real)), _dir_sig(real),
            _dir_sig(allowed) if allowed is not None else None)


def _config_sig():
    """两份配置文件 + 两个所在目录 + 覆盖层落点目录 + 技能根两层的联合签名。

    目录形态必须一起进来（agy 第 87 轮缺陷 4）：把 `config/` 从 junction 换回
    真实目录、并把同一份文件 move 进去时，文件签名完全不变，只看文件会一直
    命中旧缓存，于是「修好之后仍按坏的那份跑」。落点目录见
    `_override_target_dir_sig()`（agy 第 89 轮 R89-1）。

    技能根两层（`SKILL_ROOT`、`SKILL_ROOT.parent` = `.dist`）也要进（agy 第 91 轮
    R91-1）：长驻进程里把 snapshot 整目录搬走再原位建链接时，覆盖层文件的
    lstat 会穿过链接看到同一份普通文件，只有这两层自己的形态会变。
    """
    return (_file_sig(CONFIG_FILE), _file_sig(EVOLUTION_OVERRIDE),
            _dir_sig(CONFIG_DIR), _dir_sig(EVOLUTION_OVERRIDE.parent),
            _override_target_dir_sig(),
            # 这两项在**加入漂移检测之前**是承重的（agy 第 92 轮 M92-2 实测：删掉会
            # 让同 inode 搬家后的缓存继续命中并泄露旧 secret）。现在同 inode 搬家
            # 已被 _skill_root_drifted() 兜住（M93-3 两边同删实测仍全绿），
            # 所以它们是**防御性冗余**，留着防漂移检测将来被改宽。
            _dir_sig(SKILL_ROOT), _dir_sig(SKILL_ROOT.parent),
            # 漂移状态 + 基线解析结果：祖先换链/整树搬迁时靠这一对识别（R92-1/R92-2）。
            _skill_root_drifted(), _BASELINE_ROOT_RESOLVED)


def invalidate_config_cache() -> None:
    """写配置后必须调它。save_config 已内置调用，正常无需手工调。"""
    _CACHE["key"] = None
    _CACHE["cfg"] = None


def deep_merge(base: dict, override: dict) -> dict:
    res = dict(base)
    for k, v in override.items():
        if k in res and isinstance(res[k], dict) and isinstance(v, dict):
            res[k] = deep_merge(res[k], v)
        else:
            res[k] = v
    return res


def get_default_config() -> Dict[str, Any]:
    return {
        "version": "3.0.0",
        "is_configured": False,
        "hk_channel": {
            "direct_host": "",
            "jump_host": ""
        },
        "notifications": {
            "enabled": None,
            "serverchan_sendkey": "",
        },
        "nm_skills": {
            "always_enable_project_ledger": None,
            "auto_claim_before_edit": True,
            "auto_check_file_conflicts": True,
            "auto_clean_stale_locks": True,
        },
        "persona": {
            "talk_like_girlfriend": {
                "default_enabled": None,
                "kb_sync_traits": None,
                "traits_cache_file": ".evolution/profile/persona_girlfriend.json"
            }
        },
        "evolution_vault": {
            "private_git_remote": "",
            "custom_skills_dir": ".evolution/custom_skills"
        },
        "agent_connections": {
            "connected_agents": []
        },
        "cognition": {
            "mode": "advisory",
            "thresholds": {
                "source_files": 40,
                "code_lines": 4000,
                "source_bytes": 1048576,
                "min_files_for_bytes": 20
            },
            "scope": {
                "extra_source_extensions": []
            }
        }
    }


def _clear_override_error() -> None:
    """错误和产生它的文件签名必须成对失效。"""
    _LOAD_ERRORS.pop("override", None)
    _LOAD_ERROR_SIG.pop("override", None)


def _reject_untrusted_root() -> bool:
    """两次检查共用同一条拒绝路径，避免缓存漂移后的基础层。"""
    if _skill_root_drifted() or _is_link_like(SKILL_ROOT) or _is_link_like(SKILL_ROOT.parent):
        # 必须记错误（agy 第 93 轮 R93-2）：`run_auto_setup` 只认
        # `_LOAD_ERRORS["override"]`，不记的话它会照旧拉人格、连 7 个 Agent，
        # 直到末尾 save_config 才失败 —— 与 T42/T43 同类的副作用逃逸。
        _LOAD_ERRORS["override"] = "技能根不可信（运行期漂移或本身是链接/重解析点）"
        _LOAD_ERROR_SIG["override"] = _file_sig(EVOLUTION_OVERRIDE)
        # 必须让缓存失效（agy 第 94 轮缺陷 1）：否则修好之后签名回到旧值、
        # 命中漂移前那份缓存直接返回，永远走不到「读成功就清错误」的分支，
        # 同进程内 set_value / run_auto_setup 被永久拒绝。
        invalidate_config_cache()
        print(f"[WARN] 技能根 {SKILL_ROOT} 在运行期已解析到别处或本身是链接/重解析点，"
              "拒绝读写基础层（只使用内置默认配置）。", file=sys.stderr)
        return True
    return False


def _prepare_base() -> tuple:
    """仅在可信目录中初始化基础配置，读失败仍由调用方决定如何回退。"""
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        # 目录建不出来（被文件占位/只读）不能抛出去：load_config 的契约是返回配置，
        # 调用方 save_config 更要求 `-> bool` 不崩（agy 第 84 轮 N3）。
        print(f"[WARN] 无法创建配置目录 {CONFIG_DIR}: {e}（将只用内置默认配置）",
              file=sys.stderr)
    base_dir_sig = _dir_sig(CONFIG_DIR)
    if not CONFIG_FILE.exists():
        # `CONFIG_FILE.exists()` **跟随链接**：悬空符号链接/悬空 junction 返回 False，
        # 旧实现会据此把范本内容 write_text 穿过链接在层外建出文件（agy 第 84 轮 N1）。
        # 先判形态：是链接/硬链接就一律不自动初始化。
        if _is_link_like(CONFIG_FILE) or _is_hardlinked(CONFIG_FILE):
            print(f"[WARN] {CONFIG_FILE} 是链接/重解析点或硬链接，拒绝自动初始化"
                  f"（会写到层外）：请换成本层内的普通文件后重跑。", file=sys.stderr)
        elif _is_link_like(CONFIG_DIR):
            # 目录本身是链接/junction 时 CONFIG_FILE 还不存在，文件级检查看不见它，
            # 但 write_text 会穿目录链接在层外建文件（agy 第 85 轮新缺陷 5）。
            print(f"[WARN] 配置目录 {CONFIG_DIR} 是链接/重解析点，拒绝自动初始化"
                  f"（会经它写到层外）：请先删掉目录链接后重跑。", file=sys.stderr)
        elif _is_link_like(EXAMPLE_CONFIG) or _is_hardlinked(EXAMPLE_CONFIG):
            # 范本被换成指向外部的链接/硬链接时，复制等于把外部内容读进基础层
            # （agy 第 88 轮 R88-5）。
            print(f"[WARN] 配置范本 {EXAMPLE_CONFIG} 是链接/硬链接，拒绝用它初始化"
                  f"（将使用内置默认配置）。", file=sys.stderr)
        elif EXAMPLE_CONFIG.exists():
            try:
                CONFIG_FILE.write_text(EXAMPLE_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception as e:
                # 首次初始化失败必须报出来：不然后续所有读取都走默认值，
                # 使用者会以为「配置好了」而实际什么都没落盘。
                print(f"[WARN] 初始化 {CONFIG_FILE} 失败: {e}（将使用内置默认配置）",
                      file=sys.stderr)
        else:
            save_config(get_default_config(), target="base")  # 首次初始化才写基础层
    return base_dir_sig


def _load_base() -> Dict[str, Any]:
    """读基础层。缺依赖时仍返回默认值，由入口跳过覆盖层。"""
    base = get_default_config()
    if not yaml:
        # 缺 pyyaml 时必须显式报出来，不能静默降级。
        # 实测后果：load_config 会跳过基础层与覆盖层的读取，返回**默认空配置**
        # —— database.enabled / type / host 全变成 None，而 is_db_enabled()
        # 会因此把落库判定为「已禁用」。使用者看到的是「功能没生效」，
        # 而不是「少了依赖」，排查方向会被完全带偏。
        # 必须走 stderr：`auto_router route` 的 stdout 就是 JSON 计划本身，
        # 往 stdout 打一行警告会让调用方 json.loads 直接失败（codex 独立复核 P2）。
        print("[WARN] 缺少 pyyaml 依赖：配置文件无法解析，"
              "数据库与私有覆盖层的设置都不会生效。", file=sys.stderr)
        # 必须带上「哪个解释器」：本机常有多个 python 各自带运行时（DSH、WorkBuddy、
        # Hermes、独立安装的 3.11/3.13 都会跑技能脚本），只写 `pip install` 会让人把
        # 包装进另一个解释器，然后再报一次同一句话（2026-11-12 实测：4 个解释器缺
        # pyyaml，而 PATH 上那个恰好有，排查方向被带偏）。
        print(f"       当前解释器：{sys.executable}", file=sys.stderr)
        print(f"       请安装：\"{sys.executable}\" -m pip install -r "
              f"\"{SKILL_ROOT / 'requirements.txt'}\"", file=sys.stderr)
        # 技能根守卫已在上面放行（走不到这里就 return 了），说明之前因「技能根不可信」
        # 记下的错误已不成立；而缺 pyyaml 时下面「读成功/文件不在就清错误」到不了，
        # 必须在这里清掉，否则修好漂移后同进程仍被判覆盖层不可解析、永久拒写
        # （agy 第 95 轮新缺陷 3）。
        if _is_skill_root_err(_LOAD_ERRORS.get("override")):
            _clear_override_error()
        return base
    if CONFIG_FILE.exists() and (_is_link_like(CONFIG_DIR) or _is_link_like(CONFIG_FILE)
                                 or _is_hardlinked(CONFIG_FILE)):
        # 读与写同口径，且**不按落点判断**（agy 第 87 轮缺陷 2/3）：硬链接没有
        # resolve 目标，`config -> .evolution` 这种树内跳转也照样能把私有覆盖层
        # 当基础层读进来。基础层只能是普通目录里的普通文件。
        print(f"[WARN] 基础层 {CONFIG_FILE} 或其所在目录是链接/硬链接，"
              "拒绝读取（只使用内置默认配置）。", file=sys.stderr)
    elif CONFIG_FILE.exists():
        try:
            content = CONFIG_FILE.read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            if isinstance(data, dict):
                base = deep_merge(base, data)
        except Exception as e:
            print(f"[WARN] 解析 config.yaml 失败: {e}，将采用默认空配置。",
                  file=sys.stderr)

    return base


def _override_path_problem() -> str:
    """按文件形态、父目录的顺序检查；每层只判一次。"""
    if _is_link_like(EVOLUTION_OVERRIDE):
        return "路径本身是链接/重解析点"
    if _is_hardlinked(EVOLUTION_OVERRIDE):
        return "路径本身是硬链接（同一内容还有层外入口）"
    return _override_dir_unsafe()


def _read_override_mapping() -> Dict[str, Any]:
    """读合并和写前校验共享相同的空文档与类型规则，不触碰缓存。"""
    data = yaml.safe_load(EVOLUTION_OVERRIDE.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("覆盖层顶层不是映射（mapping）")
    return data


def _merge_override(base: Dict[str, Any], ov_sig: Any) -> Dict[str, Any]:
    """使用读取前的签名记录错误，保护损坏的覆盖层不被后续写入覆盖。"""
    problem = _override_path_problem()
    if problem:
        # 链接形态一律不读也不写：读会读到层外内容，写会穿链在层外落文件。
        # 硬链接（mklink /H，同卷免管理员）**没有**链接形态却与层外同一 inode，
        # 原地写等于改层外那份 —— 只查链接会让 run_auto_setup 先拉人格、连 Agent，
        # 直到末尾 save_config 才失败（agy 第 85 轮新缺陷 4）。
        # 技能根类错误**不加前缀**（agy 第 97 轮 Low #2）：`_is_skill_root_err` 按
        # 「技能根」开头判定，加了前缀会让 set_value / run_auto_setup / 缺 pyyaml 的
        # 清除分支都把它当普通解析失败 —— 提示指向「移走文件」，清除也算错分支。
        _LOAD_ERRORS["override"] = (problem if _is_skill_root_err(problem)
                                    else f"覆盖层不可用：{problem}")
        # 变异检查结论（agy 第 81 轮 M82-3）：这行对"链接"分支而言**功能上冗余**
        # —— save_config 会先用实时 `_is_link_like` 直接拒绝，走不到签名比对。
        # 保留它只为让 `_LOAD_ERRORS` 与 `_LOAD_ERROR_SIG` 成对出现（读代码时
        # 不必担心某一侧漏记），以及将来若把拒绝顺序改成"先比对签名"时仍然自洽。
        _LOAD_ERROR_SIG["override"] = ov_sig
        print(f"[WARN] 覆盖层 {EVOLUTION_OVERRIDE} 不可用：{problem}（可能指向层外）:"
              " 拒绝读取与写入。", file=sys.stderr)
        if _is_skill_root_err(problem):
            # 技能根漂移时「删链接/换普通文件」照做也解不开（agy 第 98 轮 Low #1）：
            # 病根在 SKILL_ROOT，提示必须指向恢复真源，与 save_config / set_value /
            # run_auto_setup 同口径。
            print("       技能根被换链/搬走后，请在原路径恢复真源，或重启进程后再跑。",
                  file=sys.stderr)
        else:
            # 硬链接同样要给出处置（旧文案只讲链接）：它没有链接形态，
            # 却能改到层外的同一 inode，必须「先复制出内容再删」。
            print("       请先换成本层内的普通文件（文件链接 del，目录链接 rmdir，"
                  "硬链接先复制出内容再删）后重跑。", file=sys.stderr)
    elif EVOLUTION_OVERRIDE.exists():
        try:
            base = deep_merge(base, _read_override_mapping())
            _clear_override_error()
        except Exception as e:
            _LOAD_ERRORS["override"] = str(e)
            _LOAD_ERROR_SIG["override"] = ov_sig
            # 覆盖层解析失败**必须报出来**：它承载着真实数据库地址、凭据路径与
            # 各项开关，静默跳过会让程序用基础层的占位符继续跑，表现为
            # 「配置改了但没生效」——和缺 pyyaml 那类静默降级同一性质。
            print(f"[WARN] 解析私有覆盖层 {EVOLUTION_OVERRIDE} 失败: {e}",
                  file=sys.stderr)
            print("       将只用基础层配置；改动不会生效。", file=sys.stderr)
    else:
        # 文件不存在（首次运行/刚被用户移走）→ 不算"读坏了"，必须放开写入，
        # 否则删掉坏文件后仍会被锁死。
        # ⚠️ 这里必须是 `if` 的 else（4 空格），不能写成 `try` 的 else：
        # try/else 只在"没抛异常"时执行，而"文件不存在"这个分支根本不会进 try，
        # 于是删掉坏文件后旧错误仍在、写入被自己锁死（agy 第 78 轮实测）。
        _clear_override_error()

    return base


def load_config() -> Dict[str, Any]:
    """返回默认值、基础层和私有覆盖层合并后的独立副本。"""
    sig = _config_sig()
    if _CACHE["cfg"] is not None and _CACHE["key"] == sig:
        return copy.deepcopy(_CACHE["cfg"])
    if _reject_untrusted_root():
        return get_default_config()

    base_dir_sig = _prepare_base()
    # 文件签名必须在初始化后、解析前采样，解析期间变化留待下次重读。
    base_sig = _file_sig(CONFIG_FILE)
    base = _load_base()
    if not yaml:
        return base

    # 覆盖层签名只采样一次并复用（agy 第 82 轮）：`_LOAD_ERROR_SIG` 与
    # `_CACHE["key"]` 若各采一次，两次之间文件被改写就会把「旧错误签名 +
    # 新缓存签名」配成一对 —— save_config 的重判永远对不上、错误永不清除。
    # 基准点取在**解析之前**：解析期间文件又被改时缓存键仍是旧签名，
    # 下次必然重读，属安全侧。
    ov_sig = _file_sig(EVOLUTION_OVERRIDE)
    ov_dir_sig = _dir_sig(EVOLUTION_OVERRIDE.parent)
    ov_target_sig = _override_target_dir_sig()
    root_sig = (_dir_sig(SKILL_ROOT), _dir_sig(SKILL_ROOT.parent))

    # 两次读之间技能根仍可能换链。必须在文件级检查前早退，不缓存这份 base。
    if _reject_untrusted_root():
        return get_default_config()
    base = _merge_override(base, ov_sig)
    _CACHE["cfg"] = base
    # 顺序与 _config_sig 对齐，复用两次读取各自的原始签名。
    _CACHE["key"] = (base_sig, ov_sig, base_dir_sig, ov_dir_sig,
                     ov_target_sig, root_sig[0], root_sig[1],
                     _skill_root_drifted(), _BASELINE_ROOT_RESOLVED)
    return copy.deepcopy(base)


def _override_problem():
    """覆盖层**磁盘现值**能否解析为映射；返回问题描述，None 表示没问题。

    只读覆盖层这一个文件：不碰 CONFIG_DIR / CONFIG_FILE、不动缓存。
    save_config 的写前校验用它而不是再调一次 load_config()，三个原因（agy 第 84 轮 N3）：
        - load_config 会 `CONFIG_DIR.mkdir()`，目录被文件占位时抛未捕获异常，
        把 `save_config -> bool` 的契约打破；
        - 它会顺带创建 `config/config.yaml`（只为校验一份文件而写另一份）；
        - 它清空缓存，于是「每次写都全量重载一次」。
    """
    if not yaml or not EVOLUTION_OVERRIDE.exists():
        return None
    try:
        _read_override_mapping()
    except Exception as e:
        return str(e)
    return None


def save_config(cfg: Dict[str, Any], target: str = "override") -> bool:
    """保存配置。

    target 决定写到哪一层，默认 "override"（覆盖层）：

      "override" -> .evolution/config.yaml   （已 gitignore，本地私有状态）
      "base"     -> config/config.yaml       （被 git 跟踪，必须永远是可公开的占位符）

    为什么默认写覆盖层：load_config() 返回的是 base 与 override 的 deep_merge 结果，
    里面含用户真实值（数据库 IP、私有仓库地址、本地路径、密码文件路径等）。
    早期实现把合并结果整体写回基础层，于是「调用一次 mark_configured()」就会
    把真实 IP 落进被 git 跟踪的 config/config.yaml —— 2026-09-22 实测发生过一次，
    提交前被隐私闸门拦下。基础层只在首次初始化时写（见 load_config 的 else 分支）。

    这条约束是硬性的：新增任何写配置的路径都必须走本函数，不要直接 write CONFIG_FILE。
    """
    if not yaml:
        return False
    if not isinstance(cfg, dict):
        # 非映射写进去会得到 `- 1` 这种序列，下次读取判成「顶层不是映射」，
        # 后续所有写入被永久拒绝（agy 第 86 轮缺陷 4）。
        print(f"[ERROR] 拒绝写入：配置必须是字典（实际 {type(cfg).__name__}）。"
              "写出非映射内容会让后续读取永久失败。", file=sys.stderr)
        return False
    # 写目标层的链接/重解析点/硬链接守卫（agy 第 79/80/83 轮）：
    #  - 链接（含悬空）会穿链在层外造文件；
    #  - 硬链接（mklink /H，同卷免管理员）原地 write_text 会改到层外同一 inode。
    # 两种都"返回成功但改的不是本层那一个文件"。
    # **两层同口径**：`target="base"` 原先整段绕过守卫，硬链的基础层一样被原地改写。
    _target_path = CONFIG_FILE if target == "base" else EVOLUTION_OVERRIDE
    _layer = "基础层" if target == "base" else "覆盖层"
    _unsafe = ""
    # 技能根这一层必须挂在**文件级**守卫之前，与 load_config 同序（agy 第 97 轮 Low #1）：
    # 技能根被换成「带硬链接/符号链接的副本」时，先命中文件级分支会把「病根在
    # SKILL_ROOT」说成「这个文件是硬链接」，提示指向另一份副本里的文件，照做解不开。
    if _skill_root_drifted() or _is_link_like(SKILL_ROOT) or _is_link_like(SKILL_ROOT.parent):
        _unsafe = "技能根在运行期已解析到别处或本身是链接"
    elif _is_link_like(_target_path):
        _unsafe = "链接/重解析点（悬空或指向层外）"
    elif _is_hardlinked(_target_path):
        _unsafe = "硬链接（同一内容还有层外入口）"
    elif target == "base" and _is_link_like(CONFIG_DIR):
        # 目录本身是链接/junction 时 CONFIG_FILE 还/仍可能存在，单看文件看不见；
        # mkdir + write_text 会经它落到别处（agy 第 86/87 轮缺陷 2/3）。
        # 不按落点放行：`config -> .evolution` 也在树内，却能覆写私有覆盖层。
        _unsafe = "所在目录是链接/重解析点"
    elif target != "base":
        # 只调一次（agy 第 97 轮 Low #2）：两次调用之间状态若恢复，`_unsafe` 会落空，
        # 等于「判到了不可信却又放行写入」。
        _dir_unsafe = _override_dir_unsafe()
        if _dir_unsafe:
            _unsafe = _dir_unsafe
    if _unsafe:
        print(f"[ERROR] 拒绝写入{_layer}：{_target_path} 不可用：{_unsafe}。"
              "经它写入会改到记忆层外的同一份内容；", file=sys.stderr)
        if _is_skill_root_err(_unsafe):
            # 技能根漂移时「换成普通文件/删链接」照做也解不开（agy 第 96 轮 Low #1）：
            # 病根在 SKILL_ROOT，不在这个文件。与 set_value / run_auto_setup 同口径。
            print("        技能根被换链/搬走后，请在原路径恢复真源，或重启进程后再跑。",
                  file=sys.stderr)
        else:
            print(f"        请先换成本层内的普通文件（文件链接 del，目录链接 rmdir，"
                  f"硬链接先复制出内容再删）后重跑。", file=sys.stderr)
        return False
    # 覆盖层写坏前必须确认「磁盘现值」可解析：这次 save 的数据来自
    # "默认值 + 基础层"，写回去等于把用户真实配置整份覆盖。
    # 旧实现只在 `_LOAD_ERRORS` 有记录时重判，两条路都漏（agy 第 83 轮实测）：
    #   ① 冷写（进程没读过）根本没有错误记录；
    #   ② 上次读成功、之后磁盘才坏，错误同样是空的。
    # 判据改成「缓存键里的覆盖层签名 == 磁盘现值」：不相等说明手上这份内容不是
    # 从磁盘现值读出来的，必须重读校验（坏文件在这一步记错误，交给下面拒绝）。
    if target != "base":
        _problem = _override_problem()
        if _problem is None:
            _LOAD_ERRORS.pop("override", None)
            _LOAD_ERROR_SIG.pop("override", None)
        else:
            _LOAD_ERRORS["override"] = _problem
            _LOAD_ERROR_SIG["override"] = _file_sig(EVOLUTION_OVERRIDE)
    if target != "base" and _LOAD_ERRORS.get("override") and EVOLUTION_OVERRIDE.exists():
        print(f"[ERROR] 拒绝写入覆盖层：{EVOLUTION_OVERRIDE} 当前无法解析"
              f"（{_LOAD_ERRORS['override']}）。继续写会把现有内容整份覆盖成默认值。",
              file=sys.stderr)
        print(f"        修好它，或把它移走/改名后重跑（移走后会自动重建）："
              f" move \"{EVOLUTION_OVERRIDE}\" \"{EVOLUTION_OVERRIDE}.broken\"",
              file=sys.stderr)
        return False
    try:
        # 必须用 safe_dump：`yaml.dump` 会把 tuple/Path 写成 `!!python/tuple`
        # 这类私有标签，下次 `safe_load` 立刻 ConstructorError —— 一次写成功就把
        # 后续所有写永久锁死（agy 第 84 轮 N3）。safe_dump 在写之前就抛错，
        # 由下面的 except 转成 False，不会写出坏文件。
        text = yaml.safe_dump(cfg, allow_unicode=True, default_flow_style=False, sort_keys=False)
        # safe_dump 对「tuple 作字典键」会写成序列键并返回成功，但下次 safe_load
        # 立刻 `ConstructorError: found unhashable key` —— 与 `!!python/tuple` 同类：
        # 一次写就把后续所有写永久锁死（agy 第 85 轮新缺陷 7）。落盘前做往返校验。
        try:
            yaml.safe_load(text)
        except Exception as e:
            print(f"[ERROR] 拒绝写入{_layer}：内容无法被 safe_load 读回（{e}）。"
                  "这类值（如 tuple 作字典键）写进去会让后续读取永久失败。",
                  file=sys.stderr)
            return False
        if target == "base":
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            CONFIG_FILE.write_text(text, encoding="utf-8")
        else:
            _ov_parent = EVOLUTION_OVERRIDE.parent
            if _is_link_like(_ov_parent):
                # `build_dist()` 的快照里 `.evolution` 是指向 <root>/.evolution 的
                # junction；冷安装时落点还不存在，对悬空 junction 调 mkdir 会抛
                # FileExistsError(183)（agy 第 88 轮 R88-4）。它已通过
                # `_override_dir_unsafe()` 校验，所以直接建落点。
                try:
                    _ov_parent.resolve(strict=False).mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            _ov_parent.mkdir(parents=True, exist_ok=True)
            EVOLUTION_OVERRIDE.write_text(text, encoding="utf-8")
        # 写完必须让缓存过期：同进程内紧接着的读取否则会拿到旧值。
        # （mtime 签名通常也能兜住，但同一秒内的连续写可能 mtime 不变。）
        invalidate_config_cache()
        # 写成功说明这一层现在是合法的：必须清掉读错误，否则「删掉/修好坏文件
        # → 第一次写成功 → 第二次却被自己的旧错误拒绝」（agy 第 77 轮）。
        if target != "base":
            _LOAD_ERRORS.pop("override", None)
            _LOAD_ERROR_SIG.pop("override", None)
        return True
    except Exception as e:
        print(f"[ERROR] 保存配置失败 (target={target}): {e}", file=sys.stderr)
        return False


def is_configured() -> bool:
    cfg = load_config()
    return bool(cfg.get("is_configured", False))


def get_value(key_path: str, default: Any = None) -> Any:
    """例如 get_value('nm_skills.always_enable_project_ledger')"""
    cfg = load_config()
    parts = key_path.split(".")
    curr = cfg
    for p in parts:
        if isinstance(curr, dict) and p in curr:
            curr = curr[p]
        else:
            return default
    return curr if curr is not None else default


def configured_path(key: str, root: Path, fallback: Path) -> Path:
    """从合并配置解析路径：相对路径以调用方的技能根为准，不展开或重写绝对路径。"""
    try:
        value = get_value(key, "")
        if value not in (None, ""):
            path = Path(str(value))
            return path if path.is_absolute() else root / path
    except Exception as exc:
        print(f"[WARN] 无法读取路径配置 {key}（{type(exc).__name__}），使用默认路径。",
              file=sys.stderr)
    return fallback


def registry_enabled_override(path: Path) -> Optional[bool]:
    """登记开关只取私有层。不能读合并值或顺带初始化基础层。"""
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        print(f"[WARN] 无法读取登记开关（{type(exc).__name__}），使用默认值。", file=sys.stderr)
        return None
    if yaml:
        try:
            data = yaml.safe_load(text) or {}
        except Exception as exc:
            print(f"[WARN] 登记配置解析失败（{type(exc).__name__}），改用行扫描。", file=sys.stderr)
        else:
            node = data.get("registry") if isinstance(data, dict) else None
            if isinstance(node, dict) and "enabled" in node:
                return bool(node.get("enabled"))
            return None
    else:
        print("[WARN] 缺少 pyyaml，登记开关改用行扫描。", file=sys.stderr)
    # 行扫描兜底：只认「registry: 段落下缩进的 enabled:」
    in_reg = False
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw.startswith((" ", "\t")):
            in_reg = raw.split(":")[0].strip() == "registry"
            continue
        if in_reg:
            k, _, v = raw.strip().partition(":")
            if k.strip() == "enabled":
                return v.strip().lower() in ("true", "1", "yes", "on")
    return None


def set_value(key_path: str, value: Any) -> bool:
    """例如 set_value('nm_skills.always_enable_project_ledger', True)"""
    cfg = load_config()
    # 覆盖层读失败时 cfg 只是「默认值 + 基础层」，拿它写回等于把用户真实键整份
    # 抹掉；而用户可能在这次读**之后**才把文件修好，签名一变守卫就会放行，
    # 于是一份缺陷快照覆盖掉刚修好的文件（agy 第 83 轮 Probe B）。
    if _LOAD_ERRORS.get("override"):
        _ov_msg = str(_LOAD_ERRORS["override"])
        if _is_skill_root_err(_ov_msg):
            # 拒写来自 SKILL_ROOT 漂移/链接，不是那个文件本身有问题：
            # 照「移走即自动重建」去删文件，问题不会消失（agy 第 95 轮新缺陷 1）。
            print(f"[ERROR] 拒绝写入：{_ov_msg}。", file=sys.stderr)
            print("        技能根被换链/搬走后，请在原路径恢复真源，或重启进程后再跑。",
                  file=sys.stderr)
        elif _ov_msg.startswith("覆盖层不可用："):
            # 链接/硬链接/目录链接不是「解析失败」（agy 第 97 轮 Low #3）：目录 junction
            # 下 config.yaml 可能根本不存在，「移走文件」也解不开链接。
            print(f"[ERROR] 拒绝写入：{EVOLUTION_OVERRIDE} 不可用（{_ov_msg}）。",
                  file=sys.stderr)
            print("        请先换成本层内的普通文件（文件链接 del，目录链接 rmdir，"
                  "硬链接先复制出内容再删）后重跑。", file=sys.stderr)
        else:
            print(f"[ERROR] 拒绝写入：覆盖层 {EVOLUTION_OVERRIDE} 当前无法解析"
                  f"（{_ov_msg}）。改配置会把它整份覆盖掉。", file=sys.stderr)
            print("        修好它、或移走后重跑（移走后会自动重建）。", file=sys.stderr)
        return False
    parts = key_path.split(".")
    curr = cfg
    for p in parts[:-1]:
        if p not in curr or not isinstance(curr[p], dict):
            curr[p] = {}
        curr = curr[p]
    curr[parts[-1]] = value
    return save_config(cfg)


def mark_configured(status: bool = True) -> bool:
    return set_value("is_configured", status)
