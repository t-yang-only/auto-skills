#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tool_onboarder.py — 新增工具与技能自动化纳管、双轨归类与私有 Git 同步引擎 (v3.0)
================================================================================
核心功能：
1. 【双轨归类收拢】：
   - `--target custom` (默认)：用户自行安装或动态生成的个性化技能，统一收拢到
     `.evolution/custom_skills/<tool_name>/` 专属私有目录下，绝不上报公开仓库；
   - `--target public`：官方或项目共享工具，收拢到 `tools/<tool_name>/` 目录下；
2. 【自适应元数据萃取】：解析技能的 `SKILL.md`（YAML frontmatter），自动萃取名称、功能说明与类别；
3. 【双轨台账维护】：
   - 公共工具维护 `tools/registry.json`
   - 私有自定义工具维护 `.evolution/custom_skills/registry.json`
   - 显式配置的私有技能目录若是经核实的 .evolution 独立子目录，仅在本机维护。
     外部目录只查询登记表，不接管、不自动迁移或修改文件。
4. 【私有技能的可选同步】：
   - 本地安装、更新或删除成功后，先记录操作，再按本机 private_sync.auto_push 和隔离设置检查同步。
   - 仅在已配置私有远端时逐文件审核，符合规则的变更才能提交和推送。
     --no-push、独立副本、禁用自动同步或隔离环境均保留本地修改。

用法示例：
    # 1. 纳管到个人私有目录，成功后按本机策略检查是否同步
    python scripts/tool_onboarder.py --add "C:/path/to/my-agent-skill"

    # 2. 扫描所有工具并刷新台账 (同时刷新公共与私有)
    python scripts/tool_onboarder.py --scan

    # 3. 查看当前已登记的工具与私有技能清单
    python scripts/tool_onboarder.py --list

    # 检查是否有正在处理或中断的安装、卸载及台账写入，不接管、不改动
    python scripts/tool_onboarder.py --status

    # 4. 卸下装错的技能（删目录 + 重扫台账 + 记 journal），先看计划再动手
    python scripts/tool_onboarder.py --remove my-agent-skill --dry-run
    python scripts/tool_onboarder.py --remove my-agent-skill

纳管前会过一道门禁（`preflight_skill_dir`）：缺 SKILL.md、SKILL.md 带 BOM、
description 缺失或为占位文本、正文含不可见字符/注入形状 → 直接拒绝且不写盘；
description 过短、没有触发条件、只有弱表述 → 放行但提示。
"""

import os
import sys
import json
import importlib
import stat
import tempfile
from collections import Counter
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import shutil
import argparse
import re
from pathlib import Path, PureWindowsPath
from typing import Dict, List, Any, NamedTuple, Optional, Tuple

if __name__ == "__main__" and any(arg in ("--list", "--status", "--dry-run", "--help", "-h") for arg in sys.argv[1:]):
    sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PUBLIC_TOOLS_DIR = SKILL_ROOT / "tools"
PUBLIC_REGISTRY_FILE = PUBLIC_TOOLS_DIR / "registry.json"

EVOLUTION_DIR = SKILL_ROOT / ".evolution"
CUSTOM_SKILLS_DIR = EVOLUTION_DIR / "custom_skills"
CUSTOM_REGISTRY_FILE = CUSTOM_SKILLS_DIR / "registry.json"
_DEFAULT_CUSTOM = CUSTOM_SKILLS_DIR, CUSTOM_REGISTRY_FILE

# description 契约词表的唯一来源在 skill_contract.py：判据（_test_registry.py）
# 与纳管入口（本文件）共用一份。此前这套词表只活在判据里、入口不查，于是
# `--add` 能把占位 description 或没有触发条件的技能写进台账，判据随后才变红。
if __package__:
    from .runtime_io import (
        EvolutionRootError, configure_cli_streams, file_lock, print_text, strict_json_load,
        strict_tool_registry, validate_evolution_root,
    )
    from .skill_contract import MIN_DESC_LEN, PLACEHOLDER_DESC_RE, TRIGGER_RE, WEAK_RE
else:
    if str(SCRIPT_DIR) not in sys.path and not any(
            isinstance(entry, str) and Path(os.path.abspath(entry)) == SCRIPT_DIR for entry in sys.path):
        sys.path.insert(0, str(SCRIPT_DIR))
    from runtime_io import (
        EvolutionRootError, configure_cli_streams, file_lock, print_text, strict_json_load,
        strict_tool_registry, validate_evolution_root,
    )
    from skill_contract import MIN_DESC_LEN, PLACEHOLDER_DESC_RE, TRIGGER_RE, WEAK_RE


def _sibling(name: str):
    if __package__:
        return importlib.import_module("." + name, __package__)
    return importlib.import_module(name)


# ---- 纳管前置门禁 ----------------------------------------------------------
# 旧流程「先 copytree → 再查 SKILL.md → 缺就写骨架」有三个问题：
#   1. 没有 SKILL.md 的目录会被"成功纳管"成一具骨架，而骨架的 description 里
#      带着 TODO 与「自动纳管占位」，正好命中 _test_registry.py 第 3b 节的占位守卫
#      ——工具自己制造了被判据抓住的状态（且 template/SKILL.md 本就不存在，
#      骨架恒走 fallback 分支，占位文本是必然结果）；
#   2. 带 UTF-8 BOM 的 SKILL.md 能顺利入库，台账 description 退化成「无描述」；
#   3. 拷进来之后才发现不行，只能靠人工删目录 + 手改 registry.json 回滚。
# 门禁前置后，坏输入在写盘前被拒绝，并给出「怎么改才能过」。
GATE_BLOCK = "block"
GATE_WARN = "warn"

# SKILL.md 天生就是「写给 agent 的指令」，所以指令类形状（角色伪装 / 指令覆盖 /
# 命令诱导 / 数据外带 / 凭据读取诱导 / 破坏诱导）在技能文档里是**正常语义**：
# 写一条 `system: 你是评审员` 的提示模板、教人跑 curl、要求删临时文件，都是本行话。
# 实测教训：按注入一律阻断会把自家 tools/find-skills 也拦下（正文里的 "user:" 命中
# 角色伪装）——门禁把正常正文当注入，等于用一个必然误伤的闸制造"假安全"。
# 真正与语义无关、只能是「藏东西」的只有两类：不可见字符、编码混淆（长 base64/hex）。
# 这两类阻断，其余一律降为提示，让人看上下文再决定。
_HARD_MARK_LABELS = ("不可见字符", "编码混淆")


def _untrusted_marks(text: str) -> List[str]:
    """不可信文本检测：返回 [注入形状标签..., 不可见字符]

    两类分开取：detect() 只认注入形状（外带/凭据读取/破坏/编码混淆），
    零宽与 C1 控制字符要靠 sanitize() 是否改动来判断（它同时会规范化行尾，
    所以先自行统一行尾再比，避免把 CRLF 文件误报成"有隐藏字符"）。
    """
    try:
        _ut = _sibling("untrusted_text")
    except Exception:
        return []
    marks: List[str] = []
    try:
        marks.extend(_ut.detect(text))
    except Exception:
        pass
    try:
        norm = text.replace("\r\n", "\n").replace("\r", "\n")
        if _ut.sanitize(norm) != norm:
            marks.append("不可见字符")
    except Exception:
        pass
    return marks


def preflight_skill_dir(src: Path) -> List[Tuple[str, str, str]]:
    """纳管前置门禁：返回 [(level, code, message)]，空列表＝可纳管。

    level 只有两种：GATE_BLOCK（拒绝纳管，一行都不写盘）、GATE_WARN（放行但提示，
    通常意味着该技能被发现的机会变低）。
    """
    out: List[Tuple[str, str, str]] = []
    skill_md = src / "SKILL.md"
    if _is_link_like(src) or _is_link_like(skill_md) or (skill_md.exists() and not skill_md.is_file()):
        return [(GATE_BLOCK, "unsafe-entry", "技能目录或 SKILL.md 是链接、特殊文件或不可访问。")]
    if not skill_md.exists():
        out.append((GATE_BLOCK, "no-skill-md",
                    "缺少 SKILL.md。frontmatter 至少要有单行 name 与 description，"
                    "并在 description 里写明「什么时候用」（Use when / 当…时）。补好再纳管。"))
        return out
    try:
        raw = skill_md.read_bytes()
    except Exception as e:
        out.append((GATE_BLOCK, "unreadable", "SKILL.md 读不出来: %s" % e))
        return out
    if raw[:3] == b"\xef\xbb\xbf":
        out.append((GATE_BLOCK, "bom",
                    "SKILL.md 带 UTF-8 BOM：frontmatter 的 ^--- 会匹配失败，"
                    "台账 description 退化成「无描述」，技能从此不可被发现。用无 BOM 的 UTF-8 重写。"))
    text = raw.decode("utf-8", errors="replace")
    meta = parse_skill_metadata(skill_md)
    desc = " ".join(str(meta.get("description") or "").split())
    if not desc or desc == "无描述":
        out.append((GATE_BLOCK, "no-description",
                    "frontmatter 里没有可解析的 description（description 是 agent 判断"
                    "「何时加载本技能」的唯一依据，缺了等于技能不可被发现）。"))
    elif PLACEHOLDER_DESC_RE.search(desc):
        out.append((GATE_BLOCK, "placeholder-description",
                    "description 是占位文本（%r）。写成「做什么 + 什么时候用」，"
                    "不要留 TODO / 自动纳管占位。" % desc[:60]))
    else:
        if len(desc) < MIN_DESC_LEN:
            out.append((GATE_WARN, "short-description",
                        "description 只有 %d 字符（基线 %d），多半没写清「什么时候用」。"
                        % (len(desc), MIN_DESC_LEN)))
        if not TRIGGER_RE.search(desc):
            out.append((GATE_WARN, "no-trigger",
                        "description 里找不到触发条件写法（Use when / 当…时 / 触发场景 …），"
                        "纳管后建议在 registry 的 keywords 字段手填触发词。"))
        # 与 _test_registry.py 第 12 节同口径：只有「弱表述且没有任何强触发词」才算
        # undertrigger。同时给了 `Use when` 的 description 里出现 helps with 是正常的，
        # 一律报 weak-only 会让提示变成噪音，久而久之没人再看它。
        if WEAK_RE.search(desc) and not TRIGGER_RE.search(desc):
            out.append((GATE_WARN, "weak-only",
                        "description 含「可以用于 / helps with」这类弱表述，"
                        "它说明「能做什么」而不说明「何时该用」。"))
    marks = _untrusted_marks(text)
    hard = [m for m in dict.fromkeys(marks) if m in _HARD_MARK_LABELS]
    soft = [m for m in dict.fromkeys(marks) if m not in _HARD_MARK_LABELS]
    if hard:
        out.append((GATE_BLOCK, "untrusted-text",
                    "SKILL.md 检出 %d 类「藏东西」信号（%s）——不可见字符与编码混淆"
                    "与正文语义无关，纳管前必须清干净。" % (len(hard), "、".join(hard))))
    if soft:
        out.append((GATE_WARN, "instruction-shape",
                    "正文含指令类形状（%s）。技能文档本来就是指令，通常正常；"
                    "但若这份 SKILL.md 来自不可信来源，请人工看一眼这些位置。"
                    % "、".join(soft)))
    return out


def parse_skill_metadata(skill_md_path: Path) -> Dict[str, str]:
    """
    解析 SKILL.md 中的 YAML frontmatter
    """
    meta = {"name": skill_md_path.parent.name, "description": "无描述"}
    if not skill_md_path.exists():
        return meta

    try:
        content = skill_md_path.read_text(encoding="utf-8-sig", errors="ignore")  # utf-8-sig 自动剥离 BOM
        fm_match = re.match(r"^\ufeff?---\s*\n(.*?)\n---", content, re.DOTALL)
        if fm_match:
            fm_text = fm_match.group(1)
            lines = fm_text.splitlines()
            i = 0
            while i < len(lines):
                line = lines[i]
                if ":" in line:
                    k, v = line.split(":", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    # YAML 块标量指示符不止 `>` 与 `|`：`>-`（folded + strip）、
                    # `|+`（literal + keep）、`>-2`（带缩进指示）都是合法写法。
                    # 旧判据 `v in (">", "|", "")` 只认裸符号，于是 `description: >-`
                    # 会整段被跳过多行收集，description 退化成字面量 ">-"——丢掉了
                    # 全部触发条件（实测 100x / 100x-judge / 100x-solo 三个技能
                    # 在台账里就是这个值，而 description 是 agent 判断"何时加载"的
                    # 唯一依据，退化成 ">-" 等于让技能不可被发现）。
                    if v == "" or re.fullmatch(r"[>|][+-]?\d*", v):
                        desc_parts = []
                        j = i + 1
                        while j < len(lines) and (lines[j].startswith("  ") or lines[j].strip() == ""):
                            if lines[j].strip():
                                desc_parts.append(lines[j].strip())
                            j += 1
                        v = " ".join(desc_parts)
                        i = j - 1
                    if k in ("name", "description", "x-category") and v:
                        meta[k] = v
                i += 1
        else:
            h1_match = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
            if h1_match:
                meta["name"] = h1_match.group(1).strip()
    except Exception:
        pass

    return meta


VALID_CATEGORIES = ("verify", "acquire", "implement", "design", "understand",
                    "handoff", "coordination", "persona", "general")


def infer_category(name: str, declared: str = "") -> str:
    """类别推断：frontmatter 显式声明优先，否则按名称关键词回退。

    显式声明是权威来源——技能自己最清楚它属于哪一类；靠名字猜关键词会随
    命名风格变化而失效。实测：finishing-a-development-branch / writing-plans /
    using-git-worktrees / resolving-merge-conflicts / writing-for-agents 五个
    流程类技能都因名字不含关键词而被归为 general，而 general 是"没猜出来"的
    兜底值，不是一类真实职责。

    用法：在 SKILL.md 的 frontmatter 里写 `x-category: verify` 即覆盖推断
    （用 x- 前缀是因为官方 Agent Skills 规范只允许白名单键 + metadata + x- 前缀）。
    """
    d = (declared or "").strip().lower()
    if d in VALID_CATEGORIES:
        return d
    name_lower = name.lower()
    if any(w in name_lower for w in ("test", "debug", "ci", "review", "security", "pentest", "playwright", "verif", "audit", "diagnos", "merge", "conflict")):
        return "verify"
    elif any(w in name_lower for w in ("find", "discover", "skillnet")):
        return "acquire"
    elif any(w in name_lower for w in ("ponytail", "cli", "jupyter", "tdd", "ppt", "slide", "incremental", "implement", "worktree")):
        return "implement"
    elif any(w in name_lower for w in ("brainstorm", "grill", "markdown", "writing", "plan")):
        return "design"
    elif any(w in name_lower for w in ("onboard", "codebase")):
        return "understand"
    elif any(w in name_lower for w in ("closeout", "handoff", "memory", "nm-", "finishing")):
        return "handoff"
    elif any(w in name_lower for w in ("girlfriend", "caveman", "echo")):
        return "persona"
    return "general"


# Windows 重解析标签：只有这两种才是「链接」。别的标签同样带
# FILE_ATTRIBUTE_REPARSE_POINT，但指向的是**真实可读内容**——APPEXECLINK（0x8000001b，
# 如 %LOCALAPPDATA%\Microsoft\WindowsApps\bash.exe）与 OneDrive Files On-Demand
# 的 CLOUD_*（0x9000xxxx）。只看属性位会把它们当链接误拒（agy 第 39 轮 E 实测）。
_IO_REPARSE_TAG_SYMLINK = 0xA000000C
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


def _is_link_like(p: Path) -> bool:
    """是否为符号链接 / junction（含悬空）。

    为什么不用 `Path.is_symlink()`：Windows 的 junction 在 Python 3.11 上是
    `is_symlink() == False`（3.12 才补 `os.path.isjunction`），于是「根内 junction
    指向另一个技能」会同时穿过 is_symlink 闸与越界闸，`rmtree(resolved)` 删掉的是
    被指向的那个技能本体，链接本身反倒留下（实测：keep_exists=False,
    junc_lexists=True）。symlink 与 junction 都会置 FILE_ATTRIBUTE_REPARSE_POINT。

    但**不能只看这一位**：非链接重解析点（APPEXECLINK、OneDrive 云端占位）也置该位，
    它们是真实可读内容，误判成链接会让正常的 add/remove 被拒。判据收敛到「重解析标签
    是不是 symlink / mount point」；拿不到标签（非 Windows 或无该字段）时按链接保守处理。
    """
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError:
        # 除「不存在」外的探测失败（EACCES 等）必须 fail-closed：本函数是
        # `rmtree(resolved)` 之前那道闸，返回 False 等于放行删除**被指向的技能本体**——
        # 实测 PermissionError 下存活目标被删、接口仍报 [OK]（agy 第 40 轮 E2）。
        return True
    return _link_stat(st)


def _link_stat(st) -> bool:
    if stat.S_ISLNK(getattr(st, "st_mode", 0) or 0):
        return True
    if not (getattr(st, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        return False
    tag = getattr(st, "st_reparse_tag", None)
    if not tag:
        return True          # 标签缺失或为 0：保守按链接处理（同 agent_memory 口径）
    return tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT)


_XCAT_RE = re.compile(r"^x-category\s*:", re.M)


def _set_x_category(skill_md: Path, category: str) -> bool:
    """把类别钉进 SKILL.md 的 frontmatter（infer_category 认的权威来源）。

    `--category` 唯一的持久落点：写 registry.json 的 category 会被下一次
    `--scan` 的 scan_dir 重建覆盖掉。写 x-category 才会每次重建台账时都被读到。

    三种合法写法都要能改对（都是实测踩过的）：
      · `x-category: >-` + 缩进续行（块标量）——只换首行会留下 `  verify`，
        YAML 读出来变成 `acquire verify`，不再属于任何合法类别；
      · `x-category : verify`（冒号前有空格）——只按 `^x-category:` 匹配会漏掉，
        末尾再追加一条就成重复键；
      · `--- `（首行破折号后带空格）——parse_skill_metadata 认它，这里也必须认，
        否则纳管放行、类别却静默丢失。
    """
    if category not in VALID_CATEGORIES:
        return False
    try:
        text = skill_md.read_text(encoding="utf-8")
    except Exception:
        return False
    m = re.match(r"^\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*$", text, re.DOTALL | re.MULTILINE)
    if not m:
        return False
    lines = m.group(1).splitlines()
    kept: List[str] = []
    i = 0
    while i < len(lines):
        # 只认**顶层** `x-category`：带前导缩进的同名键属于别的父键
        # （如 metadata.x-category），删掉它会把父键变成 None（实测）。
        if _XCAT_RE.match(lines[i]):
            i += 1
            # 跳过该键的块标量续行；块标量里可能有空行，所以空行也算续行，
            # 遇到下一个顶层键（非缩进、非空行）才停（实测 `x-category: |-\n\n  verify`）。
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                i += 1
            continue
        kept.append(lines[i])
        i += 1
    kept.append("x-category: %s" % category)
    new_text = text[:m.start(1)] + "\n".join(kept) + text[m.end(1):]
    skill_md.write_text(new_text, encoding="utf-8", newline="\n")
    return True


def _collect_registry(base_dir: Path, scope_name: str) -> Dict[str, Any]:
    """收集目录元数据。列表查询和显式刷新共用同一份分类规则。"""
    registry = {
        "version": "2.0.0",
        "scope": scope_name,
        "tools_count": 0,
        "tools": {}
    }

    # `is_dir()` 会跟随链接：custom_skills 里的 junction 指向外部技能目录时会被当成
    # 自己的技能登记进台账（随后 remove_tool 还可能顺着它删到外面，agy 第 42 轮实测）。
    subdirs = sorted(d for d in base_dir.iterdir()
                     if not d.name.startswith((".", "_")) and not _is_link_like(d) and d.is_dir())
    for d in subdirs:
        skill_md = d / "SKILL.md"
        if _is_link_like(skill_md):
            continue
        has_skill = skill_md.is_file()
        meta = parse_skill_metadata(skill_md) if has_skill else {"name": d.name, "description": f"目录 {d.name}"}
        cat = infer_category(d.name, meta.get("x-category", ""))

        registry["tools"][d.name] = {
            "name": meta.get("name", d.name),
            "description": meta.get("description", ""),
            "category": cat,
            "path": d.relative_to(SKILL_ROOT).as_posix() if SKILL_ROOT in d.parents else d.name,
            "has_skill_md": has_skill
        }

    registry["tools_count"] = len(registry["tools"])
    return registry


def _read_registry(path: Path) -> tuple[Optional[bytes], dict]:
    """在路径检查后读取，保留旧字节以便刷新失败时精确回滚。"""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    try:
        return raw, strict_tool_registry(raw)
    except ValueError:
        raise ScopeError("INVALID_CATALOG") from None


def _listed_tools(base_dir: Path, registry_file: Path, scope_name: str) -> Dict[str, Any]:
    """只读列举。台账缺失时只在内存扫描这一侧，保留另一侧的登记信息。"""
    _guard_scope(base_dir, registry_file)
    raw, registry = _read_registry(registry_file)
    if raw is None:
        if not base_dir.exists():
            return {}
        registry = _collect_registry(base_dir, scope_name)
    return registry.get("tools", {})


class _PrivateCatalog(NamedTuple):
    directory: Path
    registry: Path
    kind: str


# 嵌套的预览、拷贝和重扫使用同一个落点。下一轮调用仍要读取最新配置。
_CATALOG = ContextVar("tool_onboarder_catalog", default=None)


@contextmanager
def _catalog_call():
    if _CATALOG.get() is not None:
        yield
        return
    token = _CATALOG.set({})
    try:
        yield
    finally:
        _CATALOG.reset(token)


def _private_catalog() -> _PrivateCatalog:
    request = _CATALOG.get()
    if request is None:
        return _configured_catalog()
    if "private" not in request:
        request["private"] = _configured_catalog()
    return request["private"]


def _scopes():
    private = _private_catalog()
    return ((PUBLIC_TOOLS_DIR, PUBLIC_REGISTRY_FILE, "public_tools"),
            (private.directory, private.registry, "custom_skills"))


_SOURCE_HINT = "请回到源码目录运行 python scripts/wizard_setup.py --check-deploy。"
_SCOPE_HINTS = {
    "INVALID_SNAPSHOT": _SOURCE_HINT + "请检查 .dist/snapshot 和 .evolution 链接。",
    "DEPLOYED_COPY": _SOURCE_HINT + "独立使用时请先在副本自己的 .evolution/config.yaml 中确认 "
                     "is_configured: true，并使用副本内的默认私有技能目录。",
    "SOURCE_UNAVAILABLE": _SOURCE_HINT + "请检查 scripts/wizard_setup.py 是否完整。",
    "UNSAFE_COPY_STORAGE": _SOURCE_HINT + "请确认副本私有目录及本地 SQLite 配置，或关闭外部数据库。",
    "PUBLIC_SOURCE_REQUIRED": "公共工具只能在源码目录内更新。" + _SOURCE_HINT,
    "INVALID_CATALOG": "请先备份并修复 registry.json，检查重复字段、无效数值和 tools 结构，再执行 --status。",
    "UNSAFE_CATALOG": "请检查技能根、.evolution 和 registry.json 的链接、文件类型及访问权限。",
    "UNVERIFIED_CATALOG": "无法确认配置的私有技能目录，请检查 PyYAML 和 evolution_vault.custom_skills_dir。",
    "EXTERNAL_CATALOG": "配置的外部私有技能目录仅可查询。请在该目录的所属工具中维护，或在核对备份后显式改回默认目录。",
    "UNSAFE_PRIVATE_ROOT": "请使用 .evolution 的独立普通子目录存放技能，不得使用多层目录、其他功能目录或链接。",
    "CATALOG_CHANGED": "操作期间私有技能目录配置已改变，请重新核对 --list 和 --status 后再试。",
}


class ScopeError(OSError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(f"{code} {_SCOPE_HINTS[code]}")


def _scope_failure(exc: OSError) -> Dict[str, Any]:
    code = exc.code if isinstance(exc, ScopeError) else "UNSAFE_CATALOG"
    reason = {"INVALID_CATALOG": "invalid_registry", "EXTERNAL_CATALOG": "external_read_only",
              "CATALOG_CHANGED": "location_changed"}.get(code, "unsafe_or_unreadable")
    return {"status": "error", "reason": reason, "warning_code": code,
            "recovery_hint": _SCOPE_HINTS[code]}


def _guard_scope(base: Path, registry: Path) -> None:
    """只接受普通技能根和台账。分发快照可复用核实过的真源 .evolution。"""
    if base == CUSTOM_SKILLS_DIR or base.parent.name == ".evolution":
        try:
            validate_evolution_root(base.parent)
        except EvolutionRootError as exc:
            code = "INVALID_SNAPSHOT" if str(exc) == "invalid-snapshot" else "UNSAFE_CATALOG"
            raise ScopeError(code) from None
    elif _is_link_like(base.parent):
        raise OSError("技能根父目录是未经确认的链接")
    if _is_link_like(base) or _is_link_like(registry.parent):
        raise OSError("技能根或台账目录是链接")
    try:
        st = registry.lstat()
    except FileNotFoundError:
        return
    if _link_stat(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise OSError("台账必须是独立的普通文件")


def _verify_registries(scopes) -> None:
    """预先拒绝歧义台账，避免建立锁、改动目录或误报可以执行。"""
    for base, path, _ in scopes:
        _guard_scope(base, path)
        _read_registry(path)


_RESERVED_PRIVATE = frozenset({
    "knowledge", "memory", "registry", "secrets", "profile", "stats", "state", "journal",
    "obsidian_sync", "db_spool", "vector", "vectors", "vector_store", "config", "backups", "archive",
})


def _configured_catalog(*, refresh: bool = False) -> _PrivateCatalog:
    """读取与路由器一致的配置。嵌入方显式替换的目录仍按原接口处理。"""
    fallback = _PrivateCatalog(CUSTOM_SKILLS_DIR, CUSTOM_REGISTRY_FILE, "default")
    if (CUSTOM_SKILLS_DIR, CUSTOM_REGISTRY_FILE) != _DEFAULT_CUSTOM:
        return fallback
    try:
        config = _sibling("config_manager")
        if refresh:
            config.invalidate_config_cache()
        vault, issue = config.read_value_status("evolution_vault", {})
        if issue == "MISSING_PYYAML" and not any(os.path.lexists(p) for p in
                                                  (config.CONFIG_FILE, config.EVOLUTION_OVERRIDE)):
            return fallback
        if issue or not isinstance(vault, dict):
            raise ScopeError("UNVERIFIED_CATALOG")
        raw = vault.get("custom_skills_dir")
        if raw in (None, ""):
            return fallback
        if not isinstance(raw, str) or not raw.strip() or any(ord(c) < 32 for c in raw):
            raise ScopeError("UNSAFE_PRIVATE_ROOT")
        path, win = Path(raw), PureWindowsPath(raw)
        if (raw.startswith(("\\", "//", "/\\")) or (win.anchor and not path.is_absolute())
                or any(":" in p for p in (win.parts[1:] if win.anchor else win.parts))):
            raise ScopeError("UNSAFE_PRIVATE_ROOT")
        if not path.is_absolute():
            path = SKILL_ROOT / path
        if path == CUSTOM_SKILLS_DIR:
            return fallback
        # 受管副本不能借旧配置读取源机器上的自定义位置。
        source_issue = config.deployment_source_issue()
        if source_issue:
            raise ScopeError(source_issue)
        verified = validate_evolution_root(EVOLUTION_DIR)
        if ".." in win.parts:
            # 允许 ../other/skills 这样的外部登记表查询，不允许借此重新进入私有区写入。
            if any(_is_link_like(p) for p in reversed(path.parents)):
                raise ScopeError("UNSAFE_PRIVATE_ROOT")
            path = Path(os.path.abspath(path))
            if path.is_relative_to(EVOLUTION_DIR) or path.is_relative_to(verified):
                raise ScopeError("UNSAFE_PRIVATE_ROOT")
        if path.is_relative_to(PUBLIC_TOOLS_DIR):
            raise ScopeError("UNSAFE_PRIVATE_ROOT")
        for parent in (EVOLUTION_DIR, verified):
            if path == parent / "custom_skills":
                return fallback
            if path.is_relative_to(parent):
                if (path.parent != parent or path.name.casefold() in _RESERVED_PRIVATE
                        or not re.fullmatch(r"[^\W_][\w -]*", path.name) or _windows_alias(path.name)):
                    raise ScopeError("UNSAFE_PRIVATE_ROOT")
                local = EVOLUTION_DIR / path.name
                return _PrivateCatalog(local, local / "registry.json", "local")
        return _PrivateCatalog(path, path / "registry.json", "external")
    except ScopeError:
        raise
    except (Exception, SystemExit):
        raise ScopeError("UNVERIFIED_CATALOG") from None


def _check_dedicated_directory(private: _PrivateCatalog) -> None:
    """非默认目录不能有无关数据，防止把普通用户目录的子项当作工具替换。"""
    if private.kind != "local":
        return
    try:
        if _existing_directory(private.directory) is None:
            return
        for item in private.directory.iterdir():
            if item == private.registry:
                _, registry = _read_registry(item)
                if "tools" not in registry or registry.get("scope") not in (None, "custom_skills"):
                    raise ScopeError("UNSAFE_PRIVATE_ROOT")
                continue
            if item.name == ".registry.json.autoskills.guard":
                _guard_scope(item.parent, item)
                continue
            if item.name.lower().startswith((".onboard-", ".registry.json.")) and item.name.lower().endswith(".tmp"):
                continue  # 由 _pending 单独处理，不自动清理
            if not _valid_tool_name(item.name) or _existing_directory(item) is None:
                raise ScopeError("UNSAFE_PRIVATE_ROOT")
            entry = (item / "SKILL.md").lstat()
            if _link_stat(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                raise ScopeError("UNSAFE_PRIVATE_ROOT")
    except ScopeError:
        raise
    except OSError:
        raise ScopeError("UNSAFE_PRIVATE_ROOT") from None


def _list_private() -> dict:
    private = _private_catalog()
    if private.kind == "external":
        # 只读取明确登记的信息，不能枚举一个由配置指向的任意外部目录。
        if any(_is_link_like(p) for p in (*reversed(private.directory.parents), private.directory)):
            raise ScopeError("UNSAFE_PRIVATE_ROOT")
        _guard_scope(private.directory, private.registry)
        print_text("[INFO] 私有技能来自 evolution_vault.custom_skills_dir 指定的外部目录，"
                   "仅展示已登记的技能。", file=sys.stderr)
        return _read_registry(private.registry)[1].get("tools", {})
    if private.kind == "local":
        _guard_scope(private.directory, private.registry)
        _check_dedicated_directory(private)
        print_text(f"[INFO] 私有技能目录 .evolution/{private.directory.name}，仅在本地维护。", file=sys.stderr)
    return _listed_tools(private.directory, private.registry, "custom_skills")


def _write_mode(target: str = "custom") -> str:
    """合法快照只写共享私有区。独立副本须由本机确认且不触发外发。"""
    try:
        config = _sibling("config_manager")
        local_only, issue = config.deployment_write_scope()
    except (Exception, SystemExit):
        raise ScopeError("SOURCE_UNAVAILABLE") from None
    if issue:
        raise ScopeError(issue if issue in _SCOPE_HINTS else "SOURCE_UNAVAILABLE")
    if local_only:
        with config.read_only_config():
            if config.configured_path("evolution_vault.custom_skills_dir", SKILL_ROOT,
                                      CUSTOM_SKILLS_DIR) != CUSTOM_SKILLS_DIR:
                raise ScopeError("DEPLOYED_COPY")
        mode = "copy"
    else:
        mode = "shared" if os.path.normcase(SKILL_ROOT.parent.name) == ".dist" else "source"
    if mode != "source" and target == "public":
        raise ScopeError("PUBLIC_SOURCE_REQUIRED")
    private = _private_catalog()
    if private.kind == "external":
        if target != "public":
            raise ScopeError("EXTERNAL_CATALOG")
    else:
        _guard_scope(private.directory, private.registry)
        _check_dedicated_directory(private)
    return mode


def _writable_scopes(target: str = "custom"):
    mode = _write_mode(target)
    if target == "public" and _private_catalog().kind == "external":
        return _scopes()[:1]
    return _scopes() if mode == "source" else _scopes()[1:]


# 当前线程的发布流程会重入台账扫描。只能忽略自己实际创建的这一处暂存。
_ACTIVE_STAGE = ContextVar("onboarding_stage", default=None)
_RECOVERY_HINT = ("先确认没有纳管或扫描任务仍在运行，检查对应技能根下的 .onboard-*.tmp "
                  "和 .registry.json.*.tmp，核对 intent.json、old、incoming 与当前技能。"
                  "保留所需备份，手工移出已确认的临时项后再执行 --scan。")


class PendingOperation(OSError):
    """仍有进行中的操作或未完成的临时目录，调用方不能继续覆盖。"""


def _pending(scopes, active=None):
    """只看技能根的直接子项。路径形状只能说明需要检查，不能据此自动删除。"""
    for base, registry, scope in scopes:
        _guard_scope(base, registry)
        try:
            entries = list(base.iterdir())
        except FileNotFoundError:
            continue
        for path in sorted(entries):
            if path == active:
                continue
            name = path.name.lower()
            if name.endswith(".tmp"):
                if name.startswith(".onboard-"):
                    yield scope, "skill", path
                elif name.startswith(f".{registry.name.lower()}."):
                    yield scope, "registry", path


def _preview_pending(target: str) -> bool:
    scopes = _writable_scopes(target)
    _verify_registries(scopes if _private_catalog().kind == "external" else _scopes())
    return any(_pending(scopes))


def _intent(stage: Path) -> Dict[str, str]:
    """只读可信的短标记，损坏、链接及未知内容统一留待人工核对。"""
    try:
        if _existing_directory(stage) is None:
            return {}
        path = stage / "intent.json"
        st = path.lstat()
        if _link_stat(st) or st.st_nlink != 1 or not stat.S_ISREG(st.st_mode) or st.st_size > 2048:
            return {}
        with path.open("rb") as stream:
            if not os.path.samestat(st, os.fstat(stream.fileno())):
                return {}
            record = strict_json_load(stream.read(2049))
        if (isinstance(record, dict) and record.get("version") == 1
                and record.get("operation") in ("install", "replace", "remove")
                and isinstance(record.get("skill"), str) and _TOOL_NAME_RE.fullmatch(record["skill"])):
            return {"skill": record["skill"], "operation": record["operation"]}
    except (OSError, ValueError, RecursionError):
        pass
    return {}


@_catalog_call()
def maintenance_status(*, registries_checked: bool = False) -> Dict[str, Any]:
    """此查询不建目录和锁。观察到临时文件时也可能是正常操作尚在执行。"""
    try:
        _write_mode()
        items = [{"scope": scope, "kind": kind, **(_intent(path) if kind == "skill" else {})}
                 for scope, kind, path in _pending(_scopes())]
        if not items and not registries_checked:
            _verify_registries(_scopes())
    except OSError as exc:
        return _scope_failure(exc)
    result = {"status": "pending" if items else "clear", "pending_count": len(items), "pending": items}
    if items:
        result["recovery_hint"] = _RECOVERY_HINT
    return result


def _check_binding(*, refresh: bool = False) -> None:
    """等待写锁、复制和扫描期间配置可能被改动，不得继续覆盖旧位置。"""
    if _CATALOG.get() is None:
        return
    private = _private_catalog()
    if private != _configured_catalog(refresh=refresh):
        raise ScopeError("CATALOG_CHANGED")
    if private.kind == "local":
        _guard_scope(private.directory, private.registry)
        _check_dedicated_directory(private)


@contextmanager
def _locked_scopes(scopes):
    """始终按公共、私有的顺序加锁。安装或卸载期间的全量扫描可重入同一批锁。"""
    _check_binding(refresh=True)
    _verify_registries(scopes)
    with ExitStack() as locks:
        for base, registry, _ in scopes:
            base.mkdir(parents=True, exist_ok=True)
            locks.enter_context(file_lock(registry))
        _check_binding()
        # 取得全部锁之后才判断，避免把仍在执行的其他进程当成中断。
        if any(_pending(scopes, _ACTIVE_STAGE.get())):
            raise PendingOperation("发现未确认的临时项，已停止覆盖。请先执行 --status。")
        yield


def _write_registry(path: Path, data: Optional[bytes]) -> None:
    """锁内用同目录临时文件发布。None 表示回滚首次创建的台账。"""
    _guard_scope(path.parent, path)
    if data is None:
        path.unlink(missing_ok=True)
        return
    mode = path.lstat().st_mode if path.exists() else None
    if mode is not None and not mode & 0o222:
        raise PermissionError("台账是只读文件")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".tmp", delete=False) as out:
            tmp = Path(out.name)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if mode is not None and os.name != "nt":
            tmp.chmod(stat.S_IMODE(mode) & 0o777)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _preserve_keywords(base: Path, previous: dict, current: dict) -> None:
    """手填触发词优先精确匹配。只有两种拼写确实指向同一普通目录时才兼容大小写变化。"""
    aliases = {}
    for name in previous:
        key = name.casefold()
        aliases[key] = name if key not in aliases else None
    counts = Counter(map(str.casefold, current))
    for name, item in current.items():
        old = name
        if name not in previous:
            key = name.casefold()
            old = aliases.get(key)
            if counts[key] != 1 or not _valid_tool_name(old) or not _valid_tool_name(name):
                continue
            try:
                a, b = _existing_directory(base / old), _existing_directory(base / name)
            except OSError:
                continue
            if a is None or b is None or not a.st_ino or not os.path.samestat(a, b):
                continue
        prior = previous[old]
        if isinstance(prior, dict) and isinstance(prior.get("keywords"), (str, list)):
            item["keywords"] = prior["keywords"]


def _refresh_scopes(scopes) -> List[Dict[str, Any]]:
    """先构造所有新台账，再逐份替换。后一份失败时按原始字节恢复先前的文件。"""
    with _locked_scopes(scopes), ExitStack() as rollback:
        prepared = []
        for base, path, scope in scopes:
            old, previous = _read_registry(path)
            current = _collect_registry(base, scope)
            _preserve_keywords(base, previous.get("tools", {}), current["tools"])
            content = json.dumps(current, ensure_ascii=False, indent=2).encode("utf-8")
            prepared.append((path, old, content, current))
        _check_binding(refresh=True)
        for path, old, content, _ in prepared:
            if content != old:
                _write_registry(path, content)
                rollback.callback(_write_registry, path, old)
        rollback.pop_all()
        return [item[3] for item in prepared]


@_catalog_call()
def scan_dir(base_dir: Path, registry_file: Path, scope_name: str) -> Dict[str, Any]:
    private = _private_catalog()
    if base_dir == CUSTOM_SKILLS_DIR and base_dir != private.directory:
        raise ScopeError("CATALOG_CHANGED")
    if base_dir in (PUBLIC_TOOLS_DIR, private.directory):
        _write_mode("public" if base_dir == PUBLIC_TOOLS_DIR else "custom")
    return _refresh_scopes(((base_dir, registry_file, scope_name),))[0]


@_catalog_call()
def scan_and_refresh_all() -> Dict[str, Any]:
    """源码刷新双台账，已部署入口只刷新私有台账，公共区不加锁、不写入。"""
    scopes = _writable_scopes()
    if len(scopes) == 2:
        pub, priv = _refresh_scopes(scopes)
        label = "公共工具"
    else:
        tools = _listed_tools(PUBLIC_TOOLS_DIR, PUBLIC_REGISTRY_FILE, "public_tools")
        pub = {"version": "2.0.0", "scope": "public_tools", "tools_count": len(tools), "tools": tools}
        priv, = _refresh_scopes(scopes)
        label = "公共工具（只读）"
    # 输出管道已关闭时，不能把已成功发布的台账误当成失败而只回滚技能目录。
    try:
        print(f"[OK] 工具台账已刷新: {label} {pub['tools_count']} 个，私有技能 {priv['tools_count']} 个")
    except (OSError, ValueError):
        pass
    return {"public": pub, "custom": priv}


_IGNORE_COPY = {".git", "__pycache__", ".vscode", "node_modules"}


def _checked_child(path: Path) -> bool:
    """不跟随目录链接，拒绝重定向到树外的文件以及设备、管道等特殊条目。"""
    st = path.lstat()
    if _link_stat(st) or not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        raise OSError("技能中存在链接或特殊文件")
    return stat.S_ISDIR(st.st_mode)


def _check_tree(root: Path, *, copying: bool = False) -> int:
    """验证整棵树并计数。预览与安装使用相同的源目录检查。"""
    pending = [root]
    count = 0
    while pending:
        directory = pending.pop()
        if not _checked_child(directory):
            raise OSError("技能路径不是目录")
        for child in directory.iterdir():
            if copying and child.name in _IGNORE_COPY:
                continue
            if _checked_child(child):
                pending.append(child)
            else:
                count += 1
    return count


def _copy_filter(folder, names):
    """拷贝每一层前再检查一次。Windows 的 junction 不能只靠 copytree 的 symlinks 选项。"""
    if not _checked_child(Path(folder)):
        raise OSError("技能源目录已变化")
    ignored = _IGNORE_COPY.intersection(names)
    for name in names:
        if name not in ignored:
            _checked_child(Path(folder) / name)
    return ignored


def _existing_directory(path: Path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if _link_stat(st) or not stat.S_ISDIR(st.st_mode):
        raise OSError("目标必须是普通目录")
    return st


def _publish_skill(target: Path, expected, *, source: Optional[Path] = None,
                   category: str = "general", file_count: int = 0) -> None:
    """拷贝、校验、换目录、更新台账。仅在两份台账成功后清理原版本。"""
    scope = "public" if target.parent == PUBLIC_TOOLS_DIR else "custom"
    scopes = _writable_scopes(scope)
    with _locked_scopes(scopes):
        # 临时目录必须位于目标盘；源可以在其他驱动器，绝不移动源文件。
        stage = Path(tempfile.mkdtemp(dir=target.parent, prefix=".onboard-", suffix=".tmp"))
        incoming, old = stage / "incoming", stage / "old"
        committed = False
        try:
            operation = "remove" if source is None else ("replace" if expected else "install")
            with (stage / "intent.json").open("x", encoding="utf-8") as marker:
                json.dump({"version": 1, "skill": target.name, "operation": operation}, marker)
                marker.flush()
                os.fsync(marker.fileno())
            if source is not None:
                shutil.copytree(source, incoming, symlinks=True, ignore=_copy_filter)
                if _check_tree(incoming) != file_count:
                    raise OSError("复制前后文件数不一致")
                if category and category != "general":
                    if category not in VALID_CATEGORIES:
                        print(f"[!] 类别 {category!r} 不合法，沿用推断结果")
                    elif not _set_x_category(incoming / "SKILL.md", category):
                        raise OSError("无法写入技能类别")
                if any(level == GATE_BLOCK for level, _, _ in preflight_skill_dir(incoming)):
                    raise OSError("临时副本未通过复核")
            _check_binding(refresh=True)
            current = _existing_directory(target)
            if ((current is None) != (expected is None)
                    or current is not None and not os.path.samestat(current, expected)):
                raise OSError("等待期间技能目录已变化，请重试")
            with ExitStack() as rollback:
                if current is not None:
                    target.rename(old)
                    rollback.callback(old.rename, target)
                if source is not None:
                    incoming.rename(target)
                    rollback.callback(target.rename, incoming)
                token = _ACTIVE_STAGE.set(stage)
                try:
                    if scope == "public" and len(scopes) == 1:
                        _refresh_scopes(scopes)  # 外部私有目录只读，公共安装只更新公共台账
                    else:
                        scan_and_refresh_all()
                finally:
                    _ACTIVE_STAGE.reset(token)
                rollback.pop_all()
                committed = True
        finally:
            if not committed and os.path.lexists(old):
                # 回滚自身也失败时保留可恢复的旧目录，禁止无条件清除整个临时树。
                print(f"[ERROR] 未能恢复旧技能，已保留备份: {old}", file=sys.stderr)
            else:
                try:
                    shutil.rmtree(stage)
                except OSError:
                    print(f"[WARN] 临时目录未清理，请检查: {stage}", file=sys.stderr)


def _sync_custom_change(message: str) -> None:
    """本地修改已完成。自动收尾需遵守私库开关、隔离变量和远端检查。"""
    try:
        sync = _sibling("sync_evolution")
        sync.sync_private_evolution(message=message, notify=True, auto=True)
    except Exception as exc:
        print_text(f"[WARN] 本机技能已更新，私有库同步失败（{type(exc).__name__}）。"
                   "请运行 python scripts/auto_router.py sync-private --status 检查同步状态。", file=sys.stderr)


# 技能名只允许字母/数字/._-，且不以符号开头。这条正则同时是路径穿越的第一道闸：
# remove 会拼 base/name 再删目录，`../x`、`a/b` 这类值必须在拼接前就被拒。
_TOOL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _windows_alias(name: str) -> bool:
    """Win32 会忽略尾部点或空格。设备名即使带扩展名也不能当作普通目录。"""
    return (name not in (".", "..")
            and (name.endswith((".", " ")) or re.fullmatch(
                r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", name.partition(".")[0].rstrip(), re.I) is not None))


def _valid_tool_name(name: str) -> bool:
    return (isinstance(name, str) and _TOOL_NAME_RE.fullmatch(name) is not None
            and name.casefold() != "registry.json" and not (os.name == "nt" and _windows_alias(name)))


def _warn_builtin_name(name: str) -> None:
    """同名安装仍可保留，但路由会先查内置技能。精简安装可能没有成员模块。"""
    try:
        catalog = _sibling("skill_catalog")
        builtins = (m[0] for m in catalog.MEMBERS if m[0] not in catalog.OPTIONAL_MEMBERS)
        if any(key.casefold() == name.casefold() for key in builtins):
            print_text(f"[WARN] 私有技能【{name}】与内置成员同名，路由优先使用内置技能。"
                       "如需单独匹配，请用 --name 指定其他名称。", file=sys.stderr)
    except (ImportError, AttributeError):
        pass


@_catalog_call()
def add_external_tool(
    source_path: str,
    tool_name: Optional[str] = None,
    category: str = "general",
    target: str = "custom",
    auto_push_private: bool = True,
    dry_run: bool = False
) -> bool:
    """
    将外部工具或技能纳入对应目录，默认存入 .evolution/custom_skills/，同步取决于本机设置。
    """
    if (target not in ("public", "custom") or not isinstance(source_path, (str, os.PathLike))
            or not str(source_path).strip()):
        print("[ERROR] 请指定有效的源目录和归类目标。", file=sys.stderr)
        return False
    try:
        candidate = Path(source_path)
        if os.name == "nt" and any(_windows_alias(part) for part in candidate.parts):
            print("[ERROR] 源目录包含 Windows 保留名称或不明确的结尾。", file=sys.stderr)
            return False
        if _is_link_like(candidate):
            raise OSError("源目录是链接或不可访问")
        src = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        # 源自身是自环/循环链接时 resolve() 抛 RuntimeError，同属「拒绝纳管」而非崩溃
        # （agy 第 40 轮 A 补测：目标落点已挡住，入口源路径还在崩）。
        print(f"[ERROR] 源路径无法解析（疑似自环/循环链接），已拒绝: {source_path}（{exc}）")
        return False
    if not src.exists() or not src.is_dir():
        print(f"[ERROR] 目标路径不存在或不是目录: {source_path}")
        return False

    # 门禁必须在写盘之前：坏输入不该在磁盘上留下任何痕迹，更不该靠「先拷后删」回滚。
    gate = preflight_skill_dir(src)
    blocks = [g for g in gate if g[0] == GATE_BLOCK]
    warns = [g for g in gate if g[0] == GATE_WARN]
    for level, code, msg in gate:
        print("[%s] 纳管门禁 %s: %s" % ("ERROR" if level == GATE_BLOCK else "WARN", code, msg))
    if blocks:
        print("[ERROR] 纳管被门禁拒绝（%d 项阻断），磁盘未做任何改动: %s" % (len(blocks), src))
        return False
    if warns:
        print("[!] 门禁提示 %d 项（放行；具体影响见上面的每条提示）" % len(warns))

    name = src.name if tool_name is None else tool_name
    # 名字与落点必须在写盘前校验。`--name ../x` 会让 target_dir 越出技能根，
    # 而下面「目标已存在 → 先 rmtree 覆盖」就会删掉根外的真实目录再写入
    # （实测：能删掉 .evolution/escaped/important.txt 并写进该目录）。
    # remove_tool 早有这两道闸，add 必须同源——只堵出口不堵入口等于没堵。
    if not _valid_tool_name(name):
        print("[ERROR] 技能名不合法或属于保留名称。请用字母或数字开头，仅使用字母、数字、点、下划线或连字符。")
        return False
    try:
        mode = _write_mode(target)
    except OSError as exc:
        print(f"[ERROR] 无法确认技能台账位置：{exc}")
        return False
    base = PUBLIC_TOOLS_DIR if target == "public" else _private_catalog().directory
    # 自环/循环链接上 resolve() 会抛异常（3.11 是 `RuntimeError: Symlink loop from ...`，
    # 3.13 起改抛 OSError(ELOOP)），且发生在下面两道闸**之前**，于是「拒绝写入」变成了
    # 未捕获崩溃（agy 第 39 轮 A 实测 dry_run 与非 dry_run 均崩）。根自身与落点都要包住
    # ——根被换成循环链接时同样会崩（agy 第 40 轮补测）。
    try:
        _root = base.resolve()
        _dest = (base / name).resolve()
    except (OSError, RuntimeError) as exc:
        print(f"[ERROR] 目标落点无法解析（疑似自环/循环链接），已拒绝: {base / name}（{exc}）")
        return False
    if _dest == _root or _root not in _dest.parents:
        print(f"[ERROR] 目标落点越界，已拒绝: {_dest}")
        return False

    # 源与落点不得互相包含：`--add` 指到「目标自身」或「目标目录内部」时，下面
    # 「目标已存在 → 先 rmtree 覆盖」删掉的就是**源本身**，随后 copytree 只能失败，
    # 结果是原技能从磁盘消失、接口只报一句「拷贝失败」（codex 第 107 轮实测：
    # 同一路径自纳管 before=True → after=False）；目标落在源内部则等于把源拷进自己。
    # `src` 在上方已 resolve()（自环/循环链接已在那里被拒），这里直接比。
    if src == _dest or _dest in src.parents or src in _dest.parents:
        print(f"[ERROR] 源与目标互相包含，覆盖会删掉源本身，已拒绝: src={src} dest={_dest}")
        return False

    target_dir = base / name
    scope_desc = "公共工具区 (tools/)" if target == "public" else f"用户私有进化区 (.evolution/{base.name}/)"

    try:
        _guard_scope(base, PUBLIC_REGISTRY_FILE if target == "public" else _private_catalog().registry)
        expected = _existing_directory(target_dir)
        overwritten = expected is not None
        file_count = _check_tree(src, copying=True)
        if overwritten:
            _check_tree(target_dir)
        if target == "custom":
            _warn_builtin_name(name)
        if dry_run:
            if _preview_pending(target):
                raise OSError("请先执行 --status 检查未完成的纳管操作")
            print("[dry-run] 将通过门禁并纳管【%s】→ %s（%s）"
                  % (name, scope_desc, "覆盖已存在目录" if overwritten else "新建"))
            return True
        _publish_skill(target_dir, expected, source=src, category=category, file_count=file_count)
    except Exception as exc:
        print(f"[ERROR] 纳管未完成，已停止后续操作（{type(exc).__name__}）: {exc}")
        return False

    print_text(f"[OK] 技能【{name}】已成功归类并登记入库！")

    # 日志可随私有仓同步，只记录结构化结果，不写来源和本机绝对路径。
    try:
        _journal_record = _sibling("op_journal").record
        _journal_record(
            "skill.download",
            skill=name,
            target=("tools" if target == "public" else "custom_skills"),
            overwritten=overwritten,
        )
    except Exception:
        pass

    if target == "custom" and auto_push_private and mode != "copy" and _private_catalog().kind == "default":
        _sync_custom_change(f"feat: onboard custom skill [{name}]")

    return True


@_catalog_call()
def remove_tool(
    name: str,
    target: str = "custom",
    auto_push_private: bool = True,
    dry_run: bool = False
) -> bool:
    """卸载一个已纳管的技能/工具：删目录 → 重扫台账 → 记 journal。

    为什么必须有这个入口：纳管若是单向的，"装错了"只能手工删目录 + 手改
    registry.json；一旦两者脱节，_test_registry.py 第 11 节（台账 description
    与 SKILL.md 一致）与路由层都会跟着错，而错误现场看起来像"技能本身有问题"。
    回滚必须是可执行的工具，不是文档里的一句话。
    """
    if target not in ("public", "custom"):
        print("[ERROR] 归类目标必须为 public 或 custom。", file=sys.stderr)
        return False
    if not _valid_tool_name(name):
        print("[ERROR] 技能名不合法或属于保留名称。请用字母或数字开头，仅使用字母、数字、点、下划线或连字符。")
        return False

    try:
        mode = _write_mode(target)
    except OSError as exc:
        print(f"[ERROR] 无法确认技能台账位置：{exc}")
        return False
    base = PUBLIC_TOOLS_DIR if target == "public" else _private_catalog().directory
    entry = base / name
    try:
        root = base.resolve()
        resolved = entry.resolve()
    except Exception as e:
        print(f"[ERROR] 解析目标路径失败: {e}")
        return False
    # 两道闸，缺一不可：
    #  ① 只删真实目录，不跟随链接。根内若有 `alias -> 另一个技能`，删 alias 会把
    #     目标本体删掉、留下悬空链接；指向根自身的链接更糟：resolved == root，
    #     旧写法 `resolved != root and ...` 直接放行，rmtree 会把整个技能根删空。
    #  ② 解析后的真实路径必须在根**之内**（`resolved == root` 也算越界）。
    #     这一条是 ① 之外的防御性冗余：没有符号链接权限的机器上主要靠它。
    if _is_link_like(entry):
        print(f"[ERROR] {entry} 是符号链接/junction，卸载只删真实目录（先确认它指向哪里再手工处理）")
        return False
    if resolved == root or root not in resolved.parents:
        print(f"[ERROR] 目标越界，已拒绝: {resolved}")
        return False
    if not resolved.is_dir():
        print(f"[ERROR] 未找到已纳管的【{name}】: {base / name}")
        return False

    try:
        _guard_scope(base, PUBLIC_REGISTRY_FILE if target == "public" else _private_catalog().registry)
        expected = _existing_directory(entry)
        if expected is None:
            return False
        files = _check_tree(entry)
        if dry_run:
            if _preview_pending(target):
                raise OSError("请先执行 --status 检查未完成的纳管操作")
            print(f"[dry-run] 将删除 {resolved}（{files} 个文件）并重扫台账，未做任何改动")
            return True
        _publish_skill(entry, expected)
    except Exception as exc:
        print(f"[ERROR] 卸载未完成，已停止后续操作（{type(exc).__name__}）: {exc}")
        return False
    print_text(f"[OK] 已删除 {resolved}（{files} 个文件）")

    try:
        _journal_record = _sibling("op_journal").record
        _journal_record(
            "skill.remove",
            skill=name,
            target=("tools" if target == "public" else "custom_skills"),
            files=files,
        )
    except Exception:
        pass

    if target == "custom" and auto_push_private and mode != "copy" and _private_catalog().kind == "default":
        _sync_custom_change(f"chore: remove custom skill [{name}]")

    return True


class _SingleValue(argparse.Action):
    """拒绝空参数和前后冲突的重复选项，避免最后一个值悄悄改变操作目标。"""

    def __call__(self, parser, namespace, values, option_string=None):
        if not values.strip():
            parser.error(f"{option_string} 的参数不能为空")
        previous = getattr(namespace, self.dest, None)
        if previous is not None and previous != values:
            parser.error(f"{option_string} 重复且值不同，请只指定一个值")
        setattr(namespace, self.dest, values)


@_catalog_call()
def main():
    parser = argparse.ArgumentParser(description="auto-skills 新增工具纳管、双轨归类与私有 Git 自动同步引擎 (v3.0)")
    parser.add_argument("--scan", action="store_true", help="扫描公共 tools/ 与私有 custom_skills/ 重新生成台账")
    parser.add_argument("--add", action=_SingleValue, help="要收拢纳管的外部工具/技能路径")
    # 位置参数是 `auto_router.py install-skill <目录>` 这条文档路径的支撑：
    # 此前 install-skill 会把 <目录> 原样交给本模块，而本模块只认 --add，
    # 于是「照文档敲」得到 `error: unrecognized arguments`（退出码 2）。
    parser.add_argument("dir", nargs="?", help="（可选，等价于 --add）要纳管的技能目录")
    parser.add_argument("--name", action=_SingleValue, help="指定技能名称 (可选，缺省取目录名)")
    parser.add_argument("--category", action=_SingleValue, help="技能类别 (verify/implement/design/acquire 等)")
    parser.add_argument("--target", choices=["custom", "public"], action=_SingleValue, help="归类目标：custom=用户私有进化区(默认)，public=公共内置区")
    parser.add_argument("--no-push", action="store_true", help="私有技能纳管后不自动触发私有 Git 推送")
    parser.add_argument("--list", action="store_true", help="列出当前所有已登记工具与私有技能")
    parser.add_argument("--status", action="store_true", help="只读检查未完成的纳管操作，输出 JSON")
    parser.add_argument("--remove", action=_SingleValue, help="卸载已纳管的技能/工具（删目录 + 重扫台账 + 记 journal）")
    parser.add_argument("--dry-run", action="store_true", help="配合 --add/--remove：过门禁、报计划，但不写盘")

    args = parser.parse_args()

    # 先确认唯一操作，再检查目录、建立写锁或修改台账。位置参数和 --add 可指向同一目录。
    if args.dir is not None and not args.dir.strip():
        parser.error("位置参数中的技能目录不能为空")
    adding = args.add is not None or args.dir is not None
    removing = args.remove is not None
    if sum((adding, removing, args.list, args.status, args.scan)) > 1:
        parser.error("添加、移除、--scan、--list 和 --status 每次只能选择一项")
    if not adding and (args.name is not None or args.category is not None):
        parser.error("--name 和 --category 只适用于添加技能")
    if args.scan and args.target is not None:
        parser.error("--scan 扫描全部可写台账，不能指定 --target")
    if not (adding or removing or args.list or args.scan or args.status) and (args.target or args.no_push):
        parser.error("请先指定添加、移除或查询操作，刷新台账请使用 --scan")
    args.target = args.target or "custom"
    args.category = args.category or "general"

    if args.status:
        if sys.argv[1:] != ["--status"]:
            parser.error("--status 必须单独使用")
        result = maintenance_status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(0 if result["status"] == "clear" else 1)

    if args.dry_run and (args.scan or not (args.add or args.dir or args.remove or args.list)):
        parser.error("--dry-run 需指定要添加或移除的技能，不能执行 --scan")

    if args.dry_run and (args.remove or args.add or args.dir):
        try:
            if _preview_pending(args.target):
                print(json.dumps({"status": "pending", "recovery_hint": "请先执行 --status。" + _RECOVERY_HINT},
                                 ensure_ascii=False))
                sys.exit(1)
        except OSError as exc:
            print(json.dumps(_scope_failure(exc), ensure_ascii=False))
            sys.exit(1)

    if args.remove:
        success = remove_tool(
            name=args.remove,
            target=args.target,
            auto_push_private=not args.no_push,
            dry_run=args.dry_run,
        )
        sys.exit(0 if success else 1)

    # 位置参数与 --add 同时给出且指向不同目录时报错，而不是静默取其中一个：
    # 静默取哪个都会让「我以为纳管的是 B」变成纳管 A，事后只能靠台账猜。
    if args.add and args.dir:
        try:
            _same = Path(args.add).resolve() == Path(args.dir).resolve()
        except Exception:
            _same = False
        if not _same:
            print("[ERROR] --add 与位置参数指向不同目录（%s / %s），请只保留一个" % (args.add, args.dir))
            sys.exit(2)

    add_path = args.add or args.dir
    if add_path:
        success = add_external_tool(
            source_path=add_path,
            tool_name=args.name,
            category=args.category,
            target=args.target,
            auto_push_private=not args.no_push,
            dry_run=args.dry_run,
        )
        sys.exit(0 if success else 1)

    if args.list:
        try:
            combined = {
                "public_tools": _listed_tools(PUBLIC_TOOLS_DIR, PUBLIC_REGISTRY_FILE, "public_tools"),
                "custom_private_skills": _list_private(),
            }
        except ScopeError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(1)
        except (OSError, ValueError) as exc:
            print(f"[ERROR] 无法读取工具台账（{type(exc).__name__}），请检查目录及 JSON 格式。",
                  file=sys.stderr)
            sys.exit(1)
        status = maintenance_status(registries_checked=True)
        if status["status"] == "error":
            print(f"[WARN] {status['warning_code']} {status['recovery_hint']}", file=sys.stderr)
        elif status["status"] == "pending":
            print("[WARN] 可能存在正在执行或中断的操作，台账可能尚未更新，请查看 --status。", file=sys.stderr)
        print(json.dumps(combined, ensure_ascii=False, indent=2))
        sys.exit(0)

    # 显式 --scan 和无参数都执行全量扫描。
    try:
        scan_and_refresh_all()
    except (PendingOperation, ScopeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] 工具台账刷新失败（{type(exc).__name__}），请检查权限、链接和 JSON 格式。",
              file=sys.stderr)
        sys.exit(1)
    if args.scan:
        sys.exit(0)


if __name__ == "__main__":
    configure_cli_streams(json_output=any(a in ("--status", "--list", "--dry-run") for a in sys.argv[1:]))
    main()
