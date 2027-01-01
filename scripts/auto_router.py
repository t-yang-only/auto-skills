#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto_router.py — auto-skills 智能化自适应工作流调度引擎 (v3.0 旗舰双轨极速版)
=============================================================================
核心突破与架构升级：
1. 【动态任务复杂度分流与小任务极速模式 (Fast-Path / Token-Saving)】：
   - 自动判定任务复杂度：
     * FAST_PATH (微小任务)：纯问答、查状态、单行小修、简单概念、无架构影响。
       -> 自动跳过前置基座与冗长设计门禁，0子技能直答或单技能极简执行，节省 90%+ Token！
     * FULL_SDLC (中大型工程)：新功能开发、系统架构重构、安全攻防、复杂 Bug 诊断。
       -> 激活标准 9 阶段生命周期流水线，执行硬门禁把控。
   - 支持显式命令参数覆盖：`--mode auto|fast|full`。
2. 【合法授权安全攻防与防误拒守卫 (Authorized Pentest & Anti-Refusal)】：
   - 内置 `authorized-pentest-guard`，为授权渗透、CTF演练、漏洞PoC分析提供免误拒机制。
3. 【自适应多根路径解析与内置 tools/ 优先】：
   - 优先级 1: 本身内置 tools/<skill>/SKILL.md (100% 独立自洽)
   - 优先级 2: 私有进化区 .evolution/custom_skills/<skill>/SKILL.md
   - 优先级 3: ~/.codex/skills/<skill>/SKILL.md
   - 优先级 4: ~/.agents/skills/<skill>/SKILL.md
   - 优先级 5: ~/.dsh/skills/<skill>/SKILL.md
   - 优先级 6: ~/.workbuddy-ai/skills/<skill>/SKILL.md
"""

from __future__ import annotations

import sys

VERSION = "3.0.0+20270101"
if __name__ == "__main__" and sys.argv[1:] == ["--version"]:
    print("auto-skills " + VERSION)
    raise SystemExit(0)

import argparse
from contextlib import contextmanager, nullcontext, redirect_stdout
from contextvars import ContextVar
from functools import cached_property, lru_cache
import importlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

def _route_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="auto-skills 技能路由与多 Agent 协作",
        epilog="可用命令包括 route / claim / done / release / board / renew / whoami / "
               "setup / connect-agents / db / experience / sync-private / install-skill / usage。"
               "kb 和 knowledge 仅支持查询。sync-private --plan 或 --status 可预览私有同步。"
               "使用 <命令> --help 查看具体用法。")
    ap.add_argument("query", nargs="*", help="可选 route 前缀及任务描述文本")
    ap.add_argument("--mode", "-m", choices=["auto", "fast", "full"], default="auto",
                    help="auto 自动评估复杂度，fast 极速，full 完整流程")
    ap.add_argument("--list", action="store_true", help="只读列出成员与安装状态")
    ap.add_argument("--version", action="version", version="auto-skills " + VERSION)
    ap.add_argument("--dry-run", action="store_true", help="仅预览路由计划，不初始化、记录或同步")
    return ap


# 独立帮助不需要配置、成员目录或匹配规则。保持与正式入口相同的参数解析和输出。
if __name__ == "__main__" and sys.argv[1:] in (["-h"], ["--help"], ["route", "-h"], ["route", "--help"]):
    # 此分支支持未安装其余模块时单独查看帮助。
    try:
        encoding = os.environ.get("PYTHONIOENCODING", "").partition(":")[0].strip() or "utf-8"
        sys.stdout.reconfigure(encoding=encoding, errors="backslashreplace")
    except Exception:
        pass
    _route_parser().parse_intermixed_args(sys.argv[1:])


# 只有形态相同的委托放入此表。协同保留命令名，连接和 trace 有独立退出码契约。
_DELEGATES = {
    alias: (module, label)
    for aliases, module, label in (
        (("setup", "wizard"), "wizard_setup", "配置向导"),
        (("sync-private", "private-sync"), "sync_evolution", "私有同步模块"),
        (("pull-private", "private-pull"), "sync_evolution", "私有拉取"),
        (("journal", "oplog"), "op_journal", "操作日志模块"),
        (("usage", "skill-usage"), "skill_usage", "技能调用统计"),
        (("install-skill", "onboard-skill"), "tool_onboarder", "工具纳管模块"),
        (("db", "database"), "db_sync", "数据库模块"),
        (("experience", "exp"), "experience_mining", "经验挖掘模块"),
        (("aoci", "cognition"), "aoci_cognition", "AOCI 认知模块"),
    )
    for alias in aliases
}


_COORD_COMMANDS = ("claim", "done", "board", "release", "gc", "renew", "check-file", "whoami", "log")
_CONNECT_COMMANDS = ("connect-agents", "agent-sync")


def _json_output(argv: List[str]) -> bool:
    """路由计划和声明为 JSON 的子命令保持 UTF-8，文本转发使用调用者的编码。"""
    head = argv[:argv.index("--")] if "--" in argv else argv
    if not argv or any(arg in ("--help", "-h", "--version") for arg in head):
        return False
    if "--json" in head:
        return True
    command = argv[0]
    if command in ("install-skill", "onboard-skill"):
        return any(arg in ("--status", "--list", "--dry-run") for arg in head)
    return (command not in _DELEGATES and command not in _COORD_COMMANDS
            and command not in _CONNECT_COMMANDS and command not in ("kb", "knowledge"))


def _sibling(name: str):
    """包模式只从当前包加载子模块；直接执行沿用脚本目录。"""
    if __package__:
        return importlib.import_module("." + name, __package__)
    return importlib.import_module(name)


def _is_query(command: str, args: List[str]) -> bool:
    """只对明确的查询跳过引导。混合写参数时沿用子命令的原有处理逻辑。"""
    opts = args[:args.index("--")] if "--" in args else args
    if "--help" in opts or "-h" in opts:
        return True
    if command in ("whoami", "log", "check-file", "usage", "skill-usage",
                   "kb", "knowledge", "experience", "exp"):
        return True
    if command == "board":
        return "--refresh" not in opts
    if command in ("install-skill", "onboard-skill"):
        return opts in (["--list"], ["--status"]) or "--dry-run" in opts
    if command in ("db", "database"):
        # 无参数时 db_sync 展示状态。--strict 仅影响查询失败时的退出码。
        return (tuple(args) in (("--sync-skills", "--dry-run"), ("--dry-run", "--sync-skills"))
                or all(arg in ("--status", "--doctor", "--test", "--strict") for arg in opts))
    if command in ("sync-private", "private-sync"):
        action = [arg for arg in opts if arg != "--json"]
        return (action in (["--status"], ["--plan"])
                or (len(action) == 2 and action[0] == "--explain" and not action[1].startswith("-"))
                or (len(action) == 1 and action[0].startswith("--explain=")))
    if command in ("journal", "oplog"):
        return all(not arg.startswith("-") or arg.partition("=")[0] in (
            "--path", "--stats", "--tail", "--grep") for arg in opts)
    if command in ("setup", "wizard"):
        return "--dry-run" in opts or all(arg in ("--status", "--check-deploy") for arg in opts)
    if command in ("aoci", "cognition"):
        return bool(opts) and opts[0] in ("status", "probe", "verify")
    return False


if __name__ == "__main__" and len(sys.argv) > 1:
    if (_is_query(sys.argv[1], sys.argv[2:])
            or any(arg in ("--list", "--help", "-h", "--version", "--dry-run") for arg in sys.argv[1:])):
        sys.dont_write_bytecode = True

if __package__:
    from .runtime_io import configure_cli_streams, log_db_error
else:
    _script_dir = Path(__file__).resolve().parent
    if str(_script_dir) not in sys.path and not any(
            isinstance(entry, str) and Path(os.path.abspath(entry)) == _script_dir for entry in sys.path):
        sys.path.insert(0, str(_script_dir))
    from runtime_io import configure_cli_streams, log_db_error

if __name__ == "__main__":
    configure_cli_streams(json_output=_json_output(sys.argv[1:]))

if __package__:
    from . import config_manager, skill_catalog
else:
    import config_manager
    import skill_catalog

# 保留旧模块供嵌入调用方替换或读取的成员、根路径和辅助函数。
SELF_DIR = skill_catalog.SELF_DIR
USER_HOME = skill_catalog.USER_HOME
SKILL_ROOT = skill_catalog.SKILL_ROOT
INTERNAL_TOOLS = skill_catalog.INTERNAL_TOOLS
MEMBERS = skill_catalog.MEMBERS
Member = skill_catalog.Member
discover_skill_roots = skill_catalog.discover_skill_roots
_desc_keywords = skill_catalog._desc_keywords

# 目录状态在导入/重载时由 config_manager 现算，不再从 skill_catalog 抄导入期常量：
# 常驻调用方 set_value 之后 importlib.reload(auto_router) 就能生效（抄常量时重载
# 路由不会刷新它，配置读到新值而成员仍按旧目录算）。
# 导入时不输出配置诊断，实际请求首次读取时照常提示。
with config_manager.read_only_config(quiet=True):
    PRIVATE_EVOLUTION_TOOLS = skill_catalog.private_evolution_tools()
CANDIDATE_ROOTS = skill_catalog.candidate_roots(PRIVATE_EVOLUTION_TOOLS)
# 导入时的快照，只用来判断「嵌入方有没有替换过上面两个常量」：
# 没替换过就每次现算（配置改了不 reload 也不该给出重复/漏根），
# 替换过就以替换值为准（`_test_router_routes` 正是靠改写这两个名字注入临时根）。
_IMPORT_PRIVATE_ROOT = PRIVATE_EVOLUTION_TOOLS
_IMPORT_CANDIDATE_ROOTS = list(CANDIDATE_ROOTS)


def router_private_root() -> Path:
    if PRIVATE_EVOLUTION_TOOLS == _IMPORT_PRIVATE_ROOT:
        return skill_catalog.private_evolution_tools()
    return PRIVATE_EVOLUTION_TOOLS


def router_candidate_roots(private: Optional[Path] = None) -> List[Path]:
    if CANDIDATE_ROOTS == _IMPORT_CANDIDATE_ROOTS:
        return skill_catalog.candidate_roots(
            router_private_root() if private is None else private, INTERNAL_TOOLS)
    return list(CANDIDATE_ROOTS)


def all_skill_roots() -> List[Path]:
    """固定根优先，动态根用本轮实际固定根去重。"""
    roots = router_candidate_roots()
    return roots + discover_skill_roots(roots)


class _RequestCatalog:
    """一轮内只读取一次配置和私有目录。常见的内置技能无需遍历用户目录。"""

    def __init__(self):
        self.private = router_private_root()
        self.internal = INTERNAL_TOOLS
        self.fixed = router_candidate_roots(self.private)
        # 副本可能继承来源机器的绝对私库路径。先判断范围，再决定能否读取登记表。
        # 合法源码的自定义外部目录和已验证共享快照仍沿用原来的根。
        registry = self.private / "registry.json"
        self.private_issue = None
        if os.path.normcase(SKILL_ROOT.parent.name) == ".dist" or not _copy_path_safe(registry):
            self.private_issue = self.source_issue
        if not self.private_issue:
            try:
                self._private_tools = skill_catalog.private_registry_tools(self.private)
            except OSError:
                self.private_issue = self.source_issue or "UNSAFE_PRIVATE_CATALOG"
            except ValueError:
                self.private_issue = "INVALID_PRIVATE_CATALOG"
        self.private_blocked = self.private_issue is not None
        if self.private_blocked:
            self.fixed = [p for p in self.fixed if p != self.private]
        self._resolved: Dict[str, Tuple[Optional[Path], str]] = {}

    @cached_property
    def source_issue(self) -> Optional[str]:
        return _deployment_source_issue()

    @cached_property
    def discovered(self) -> List[Path]:
        roots = discover_skill_roots(self.fixed)
        return [p for p in roots if p != self.private] if self.private_blocked else roots

    def resolve(self, name: str) -> Tuple[Optional[Path], str]:
        if not isinstance(name, str):
            return None, "missing"
        if name not in self._resolved:
            found = skill_catalog.resolve_member_path(name, self.fixed, self.private, self.internal)
            if (found[1] == "private_evolution" and not _copy_path_safe(found[0])
                    and self.source_issue is not None):
                # 私有目录本身正常时，也不能通过其中的成员链接读到源库内容。
                found = None, "missing"
            if found[0] is None:
                found = skill_catalog.resolve_member_path(name, self.discovered, self.private, self.internal)
            self._resolved[name] = found
        return self._resolved[name]

    @cached_property
    def custom(self) -> List[Member]:
        if self.private_blocked:
            return []
        return skill_catalog.get_custom_private_members(self.private, self.resolve, registry_tools=self._private_tools)


# 复合请求中的各子句会重新查询成员。只在当前调用内复用，避免多线程或嵌套调用串用，
# 也保证常驻调用方下一次派发看得到配置、私有技能和目录变动。没有跨轮缓存用户原文。
_ACTIVE_CATALOG = ContextVar("auto_skills_active_catalog", default=None)


@contextmanager
def _catalog_scope():
    token = _ACTIVE_CATALOG.set(_RequestCatalog())
    try:
        yield
    finally:
        _ACTIVE_CATALOG.reset(token)


# ── 匹配前的文本归一 ─────────────────────────────────────────────
# Python 的 `\b` 以 `\w` 为边界，而 `\w` 包含汉字：「用TDD写」里 TDD 两侧都是 \w，
# 于是 `\btdd\b` 在中英混排下永不命中（实测「用TDD写一下这个小功能」零技能作答，
# 写成「用 TDD 写…」才正常）。匹配前在 ASCII↔CJK 交界补一个空格即可恢复本意；
# 输出与落库仍用原句，不改用户可见内容。
_ASCII_CLS = r"A-Za-z0-9_"
_CJK_CLS = r"\u3400-\u9fff\uf900-\ufaff"
_CJK_TO_ASCII_RE = re.compile(rf"(?<=[{_CJK_CLS}])(?=[{_ASCII_CLS}])")
_ASCII_TO_CJK_RE = re.compile(rf"(?<=[{_ASCII_CLS}])(?=[{_CJK_CLS}])")


def _match_text(s: str) -> str:
    """供正则匹配用的归一文本（只在 ASCII/CJK 交界插空格，别的不动）。"""
    return _ASCII_TO_CJK_RE.sub(" ", _CJK_TO_ASCII_RE.sub(" ", s or ""))


def _longest(pat: str, text: str):
    """同一 pattern 在文本上的**最长**命中。

    `re.search` 只给最左命中：`用原型流水线加上属性账本验证做个原型` 里 `100x` 的 pattern
    先命中左端 2 字「原型」、错过后面更长的「属性账本」，胜负于是由成员表顺序决定而不是
    命中质量（agy 第 61 轮第 8 项）。
    """
    best = None
    for _m in re.finditer(pat, text, re.I):
        if best is None or len(_m.group(0)) > len(best.group(0)):
            best = _m
    return best


def _compact_text(s: str) -> str:
    """去掉 CJK 与 ASCII 之间**可选**的空格。

    `换 agent 继续做` / `做个 UI 自动化` / `帮我修 CI` 与不带空格的写法语义完全相同，
    但词表里写的是直连字面量，加空格就零命中（agy 第 61 轮第 5 项 5a-5d）。
    在匹配层补第三种形态，比在每个词表里逐个补 `\\s*` 更彻底、也不改变原句。
    """
    return _CJK_ASCII_SPACE_RE.sub("", s or "")


_CJK_ASCII_SPACE_RE = re.compile(
    rf"(?<=[{_CJK_CLS}])\s+(?=[{_ASCII_CLS}])|(?<=[{_ASCII_CLS}])\s+(?=[{_CJK_CLS}])")


def _search(pat: str, q: str, qm: str):
    r"""在**原文**与**归一文本**上各试一次，取命中最长的那次。

    为什么必须两边都试：`\btdd\b` 这类词界模式只在归一文本上命中（「用TDD写」里
    汉字也是 \w），而 `ci失败` / `换agent` / `做ppt` / `修bug` 这类**直连**字面量只在
    原文上命中 —— 只喂归一文本会把它们整段打废（AGY 第 31 轮实测：gh-fix-ci、
    team-handoff、playwright 直接丢路由）。
    """
    _best = None
    # 归一前后相同的文本只匹配一次。按首次出现顺序保留同长命中的原有优先级。
    for _text in dict.fromkeys((qm, q, _compact_text(q))):
        _cand = _longest(pat, _text)
        if _cand is not None and (_best is None or len(_cand.group(0)) > len(_best.group(0))):
            _best = _cand
    return _best


# 否决/救命一律大小写不敏感：`URL编码` 与 `url编码` 是同一件事（AGY 第 31 轮实测
# 大写 URL 逃过否决，于是「URL编码是什么」被判成 ponytail）。
def _veto_pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


# ── 领域歧义否决（veto）──────────────────────────────────────────────
# 「取最长命中」只看长度、不看语义：`冲突` 会命中「日程冲突」、`编码` 会命中
# 「字符编码」、`报 404` 会命中「设计一个报 404 页面的原型」。这不是加词能治的 ——
# 抢占它的正是这些词本身；只能在命中后按上下文否决一层。
# 语义：(否决正则, 救命正则)。否决命中且没有救命命中 => 该成员本轮不参选。
_VETO = {
    "resolving-merge-conflicts": (
        _veto_pattern(r"需求|日程|时间安排|排期|会议|单元格|表格|档期"),
        # 救命正则里不能有裸 `文件`：任何文档/表格冲突只要带「文件」二字就被救活；
        # 英文必须带词界，否则 domain / remain 里的 `main` 也算 git 上下文（AGY 第 31 轮实测）。
        # 救命必须锚 **git 语义**，不能靠裸「分支/代码」：`排查 main 分支上的日程冲突`
        # 仅因出现「main/分支」被救活、`需求冲突怎么办，代码还没合并` 仅因「代码」被救活
        # （agy 第 61 轮第 5 项 6d/6e）。合并侧要求「合并」与「冲突」互相靠近。
        _veto_pattern(r"\b(?:git|merge|rebase|cherry)\b"
                   # `合并单元格后冲突怎么处理` 是表格问题，不是 git：中间 6 字里出现
                   # 表格类词就不算救命（既有判据抓到）。
                   r"|(?:合并|拉取|推送|变基)(?:(?!单元格|表格|sheet)[^，,；;。！!？?\n]){0,6}冲突"
                   r"|冲突[^，,；;。！!？?\n]{0,6}(?:文件|分支名)"
                   r"|冲突文件"),
    ),
    "ponytail": (
        _veto_pattern(r"字符编码|视频编码|音频编码|图像编码|编码规范|编码风格|编码格式"
                   r"|编码转换|重新编码|重编码|编码表|base64|base32|url\s*编码|uri\s*编码"
                   r"|utf-?8|utf-?16|ascii|unicode|hex|二进制|解码|转码|邮政编码"
     r"|文案|润色|这段文字的?逻辑|文字的逻辑|文字说明|汇报材料|写汇报"
     # `.{0,8}` 必须排除标点：`别头脑风暴，改代码` 里否定词跨过逗号命中「改代码」，
     # 把本来**要做**的 ponytail 一起否决掉，pipeline 直接为空（agy 第 45 轮 A11）。
     # 负向前瞻同理——只看同一子句内的「实现/脚本」，否则后续子句里出现这些词
     # 就会让「不要写代码」的否决整个失效（A10）。
     # 否决必须分两支，因为两类的豁免语义相反：
     #   ① 否定词**紧邻**「写个X」——X 就是被否掉的做法本身，绝不豁免
     #      （`别写个脚本了，先查资料` 该派 research，不该派 ponytail）；
     #   ② 否定的是「重构/写代码」这类重型做法，而后面又说「帮我写个小函数/写一段」——
     #      那是改做轻量实现，必须豁免（`先别重构，帮我写个小函数处理这个数据`）。
     # 豁免词只认 `写\s*[个一]`：裸「实现/脚本/函数」会把
     # `不要写代码了，帮我review这个PR的实现` 也豁免掉（agy 第 45 轮 A10）。
     r"|别急着|不要急着"
     # `不再/不想(再)` 与 `别再` 语义相同，却一直不在表里：`不再改代码，查资料` 会派 ponytail
     # （agy 第 55 轮第 7 项）。
     # `不能` 是能力否定，与 `不想` 同级；`不能再写代码了` 曾整句派 ponytail（agy 第 60 轮 7b）。
     r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先不|别再|不用再|不能|不再|不想再|不想|不愿)"
     r"\s*写\s*(?:个|一个|一段|一份|一条)?\s*(?:脚本|函数|工具|正则|方法|类|接口|组件|逻辑)"
     # `{0,8}` → `{0,2}`：中文「别 X 直接 Y」里被否的是 X、要做的正是 Y。
     # `别头脑风暴直接改代码` 曾被这条否决成空 pipeline（agy 第 46 轮第 4 项），
     # 因为 `别` 与 `改代码` 之间的 6 个字被当成了同一件事。
     # 豁免断言必须放在**行首**：写在命中片段之后时，`[\s\S]*` 只看得见后半句，
     # 而「帮我写个函数，先别重构整个模块」的豁免词在前半句，于是永远看不到——
     # ponytail 被反手否决（agy 第 46 轮第 6 项②）。放到分支开头才是「整句不含」语义。
     # 豁免只认**代码物**：`写一个PPT`/`写个SKILL.md`/`写一下说明`/`写一份排查报告`
     # 都不是轻量实现，必须让否决生效（agy 第 46 轮第 6 项①）。
     # 豁免必须锚 \A 才是「整句」语义：放在分支开头没用——`search` 是从命中位置
     # 起算的，而分支从「别」开始，字符串开头在它之前，`(?!…)` 永远看不到前半句。
     # `\A(?!…)[\s\S]*?` 先锚句首做整句判定，再跳到否决处匹配（agy 第 46 轮第 6 项②）。
     # 豁免改为「**有请求引导**的写个代码物」：`先别重构，帮我写个小脚本` 该豁免，
     # 而 `别写代码了，先查一下怎么写个函数的资料` 里那个「怎么写个函数」只是资料标题，
     # 不构成豁免——旧版 `\A(?!…写个…)` 做整句否定前瞻，全句任意位置出现「写个函数」
     # 就把否决整个救活（agy 第 47 轮第 4 项①）。
     # 同时补 `脚本|工具`（第 4 项③）、允许两字修饰（`小工具`），并给豁免物加**文档后顾**：
     # `写个接口文档`/`写一份代码说明` 里「接口」「代码」后面跟的是文档，不算轻量实现（第 4 项②）。
     r"|\A(?![\s\S]*?(?:帮我|给我|请|麻烦|直接|顺手|先)\s*写\s*(?:个|一个|一段|一份|一条)\s*(?:小|工具|辅助|简单|简单的|简单点){0,2}\s*(?:函数|代码|逻辑|方法|类|接口|组件|正则|脚本|工具)(?![^，,；;。！!？?\n]{0,2}(?:文档|说明|教程|指南|规范|报告|示例|样例|例子|示范|演示|ppt|pptx|幻灯片)))"
     # 距离从 `{0,2}` 放回 8 字，但**排除其它动作词**：`别在这里改代码了`/`别一上来就写代码`
     # 被否的正是「改代码」本身（agy 第 47 轮第 3 项），而 `别头脑风暴直接改代码` 里被否的是
     # 头脑风暴、改代码是要做的事（agy 第 46 轮第 4 项）——差别就在这几个字是谁的动作。
     # `不能` 是能力否定，与 `不想` 同级：`不能再写代码了` 曾整句派 ponytail（agy 第 60 轮 7b）。
     r"[\s\S]*?(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先不|不能|不再|不想再|不想)"
     r"(?:(?!(?:头脑风暴|脑暴|设计|方案|讨论|调研|查资料|查文档|看文档|读文档|科研|评审|review|测试|筛选|验证|红绿|tdd|测试驱动|单测|单元测试|ci|写代码|写个|写一))[^，,；;。！!？?\n]){0,8}"
     r"(?:写代码|改代码|重构|简化|精简|修\s*bug|改\s*bug)"
      # 「不愿/不打算」必须**紧跟动作**才算拒绝写代码：`不愿用库直接帮我写代码` 里
      # 「不愿」的宾语是「用库」，要做的事是写代码，那正是 ponytail 的意图；
      # 宽距离会跨过「用库直接帮我」把它误杀成空 pipeline。而 `不愿再写代码` /
      # `不打算再写代码` 才是真要停手（agy 第 57 轮 medium + low）。
      # 必须单独成一**支**：紧跟在前面的「距离」片段之后会被隐式拼接成「两个动作连写」。
      # 这支必须同时满足两条（agy 第 58 轮 high B6 实测三条缺陷）：
      #   ① 裸 `写个` 会连「不愿写个文档」一起否掉 —— 宾语必须限定为代码物；
      #   ② 不在 L637 那条 `\A(?!…帮我写个小函数…)` 豁免之内 ——
      #      `不愿重构，帮我写个小函数` 要做的事恰恰是写代码，不能否决。
      r"|\A(?![\s\S]*?(?:帮我|给我|请|麻烦|直接|顺手|先)\s*写\s*(?:个|一个|一段|一份|一条)\s*(?:小|工具|辅助|简单|简单的|简单点){0,2}\s*(?:函数|代码|逻辑|方法|类|接口|组件|正则|脚本|工具)(?![^，,；;。！!？?\n]{0,2}(?:文档|说明|教程|指南|规范|报告|示例|样例|例子|示范|演示|ppt|pptx|幻灯片)))"
      # `\A(?!豁免)[\s\S]*?` 里那个 `[\s\S]*?` 不能省：省略后 `\A` 后面直接要求
      # 「不愿」紧跟句首，`我不愿再写代码`（句首是「我」）就永远不匹配，整支否决失效
      # （本轮实测：`我不愿再写代码，先查资料` 又漏出 ponytail）。
      r"[\s\S]*?(?:不愿|不打算)\s*(?:再)?\s*(?:写代码"
      r"|写一?个(?:代码|函数|脚本|逻辑|方法|类|接口|组件|正则|工具)"
      r"|改代码|重构|简化|精简|修\s*bug|改\s*bug)"
     r"|(?:做|写|改|润色)(?:一?个|一?份|一?页)?(演示文稿|幻灯片|prd)|(?:把|将)[^，,；;。！!？?\n]{0,6}需求文档"
     r"|debug[^，,；;。！!？?\n]{0,10}(为什么|报错|排查|卡死)|调试[^，,；;。！!？?\n]{0,10}(为什么|报错|排查)"
     r"|为什么[^，,；;。！!？?\n]{0,8}(报错|崩|异常|失败)|查下[^，,；;。！!？?\n]{0,8}(为什么|原因)"
     r"|(?:查|排查|定位)[^，,；;。！!？?\n]{0,6}(报错|问题|原因)"
),
        None,
    ),
    "systematic-debugging": (
        # 「设计/搭建…报错弹窗|提示|组件」是 UI 工作，不是排障（第 40 轮 agy：
        # 默认 auto 档只要句子被判 FULL_SDLC 就会误派，且被 FULL_ALLOW 白名单掩盖）。
        # 只收「创造」类动词——修复/改/优化 仍归排障（那是在修一个已经坏掉的界面）。
        # `.{0,10}` 跨逗号会把「打开这个页面，接口直接报500了」整句否决成空 pipeline
        # （agy 第 46 轮第 3 项）——接口报 5xx 是排障，不是「造一个会报错的页面」。
        _veto_pattern(r"报\s*[45]\d\d[^，,。；;！!？?\n]{0,8}(页面|原型|交互|界面)|(页面|原型)[^，,；;。！!？?\n]{0,4}报\s*[45]\d\d"
         r"|起不来床|起床刷|摔了一跤|(?:避免|防止)[^，,；;。！!？?\n]{0,8}(无响应|卡死|超时|报错)"
         r"|(?:审|评审|评估|\breview\b)[^，,；;。！!？?\n]{0,12}(?:兜底|容错|空指针|异常处理)"
         r"|(?:设计|搭建|开发|实现|新增|添加|做个|做一?个|写个|写一?个|画个|出一?个|加个|加一?个)"
         r"[^，,。；;！!？?\n]{0,12}(?:报错|错误|异常|失败|\b404\b|空状态)[^，,。；;！!？?\n]{0,6}"
         r"(?:弹窗|提示|组件|页面|界面|原型|toast|横幅|banner)"
         # 否定「修 bug/改 bug」时轮到别的成员：`别修bug了，先查资料` 里裸 `bug`
         # 与 research 的「查资料」等长、索引更靠前，会把检索那半句抢走（agy 第 45 轮 C3）。
         r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去)"
         r"[^，,；;。！!？?\n]{0,4}(?:修|改|管|看)\s*(?:bug|缺陷|故障)"
         # 「别/不再 + debug」是否定调试本身：`请别再debug这个接口了，先查资料`、
         # `不再debug了，直接重写` 都不是要排障（agy 第 54 轮 B 部分）。
         r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|不再|甭|先别)"
         r"[^，,；;。！!？?\n]{0,4}(?:再)?\s*(?:debug|调试)"
         # 「顺手写一个…skill」的主任务是造技能，前面提的修 bug 只是铺垫。
         r"|(?:顺手|顺带|顺便)[^，,；;。！!？?\n]{0,10}(?:写|造|做|搭)[^，,；;。！!？?\n]{0,14}(?:skill|技能)"
         # 「写一份…文档」是写文档，不是排障（`写一份怎么写代码以及debug的文档`）。
         r"|(?:写|做|整理|生成|出)[^，,；;。！!？?\n]{0,16}(?:文档|说明书|教程|指南|手册|笔记)"),
        None,
    ),
    # 「找一下为什么这个技能没触发」是诊断技能，不是找技能（实测被 find-skills 抢走）
    "test-driven-development": (
        _veto_pattern(r"别跑|不要跑|先不跑|别执行|不要执行|先别跑|别运行|不要运行|先别运行|先不运行|不用跑|不用运行|不用执行|先别执行"
                   r"|不必跑|不必运行|不必执行|无需跑|无需运行|无需执行|没必要跑|没必要运行|没必要执行|不用再跑|不用再运行|不用再执行"
                   # 穷举漏了 不需要/别再/跳过/省掉/免了/免去/勿（agy 第 47 轮第 2 项），补一条通用支兜住。
                   r"|(?:别|不要|不用|不需要|不必|无需|没必要|勿|跳过|省掉|免了|免去|先别|先不|别再|不用再|不想|不打算|没打算)(?:再|去)?(?:跑|运行|执行)"
                   # `跑pytest报错怎么修` 是排障，不是要做 TDD（agy 第 55 轮 Medium #3）
                   r"|(?:跑|运行|执行)[^，,；;。！!？?\n]{0,6}(?:pytest|单测|测试)[^，,；;。！!？?\n]{0,6}(?:报错|失败|红了|不通过)"
                   r"|(?:跑|运行|执行)[^，,；;。！!？?\n]{0,8}(?:单测|测试)[^，,；;。！!？?\n]{0,8}(?:报错|失败|排查)"
                   # `不想`／`没打算` 是明确不要（agy 第 54 轮缺陷 #7：`不想写单元测试` 仍派 TDD）
                   r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不|不想|没打算|不打算)"
                   r"[^，,；;。！!？?\n]{0,6}(?:写|加|补|做)[^，,；;。！!？?\n]{0,4}(?:单元测试|单测|测试|测试驱动|测试先行)"
                   # 「别用 TDD 了」是否定 TDD 本身，此前零覆盖（agy 第 45 轮 A8 ③）
                   r"|(?:别|不要|不用|不必|无需|没必要|不需要|跳过|省掉|免了|免去|先别|先不)"
                   # `别在这个模块用 TDD 了` 里「在这个模块」5 字，{0,4} 够不到，
                   # `别跑了` 命中否决而 `用 TDD` 落在窗口外又被救命支救活（agy 第 60 轮 6e）。
                   r"[^，,；;。！!？?\n]{0,8}(?:用|搞|走|上|写|做)?\s*(?:TDD|tdd|测试驱动|单元测试优先|测试先行|红绿)"
                   # 「做测试」也可能是压力/渗透/性能/安全测试——那是另几个成员的活。
                   r"|压力测试|压测|渗透测试|性能测试|安全测试|黑盒测试|白盒测试"),
        # 救命正则不许命中**被否定**的短语：本函数语义是「任一命中救命词 => 不否决」，
        # 所以裸 `写.{0,4}(单元测试|单测)` 会把「别写单元测试」救活，让上面的否决形同虚设
        # （agy 第 44 轮第 3 项后半）。
        # 单字后顾 `(?<![别要用不])` 挡不住「不必/无需/没必要」——`不必写单元测试` 里
        # 「写」前一个字是「必」，仍被救活；`先写测试`/`\btdd\b` 此前完全没有否定后顾
        # （agy 第 45 轮 A8 ①②）。改为逐个否定词定长后顾。
        _veto_pattern(r"(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)先写测试"
                   r"|(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)用\s*TDD"
                   r"|(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)\btdd\b"
                   r"|(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)写[^，,；;。！!？?\n]{0,4}(单元测试|单测)")),

    "find-skills": (
        _veto_pattern(
                   # 指名 skillnet 时找技能的是 skillnet 本身（agy 可达性普查：25/31 → 31/31）
                   # 否定前缀必须挡住：`别用 skillnet` 的 `用 skillnet` 曾把
                   # find-skills 自己也否决掉，用户明否 skillnet 后流水线变空
                   # （agy 第 52 轮问题 1）。`[/@]?` 让 `让 /skillnet 找` 同样算指名。
                   # 否定前缀必须覆盖「不需要 / 没必要 / 别再 / 不再 / 先别 / 跳过 / 别去用」：
                   # 旧表只有 别/不要/不用/不必/无需，`不需要用 skillnet` 直接落空流水线
                   # （agy 第 53 轮问题 1）。各支定长，满足后顾定宽要求。
                   r"(?<!别)(?<!别 )(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!不需要)"
                   r"(?<!没必要)(?<!别再)(?<!不用再)(?<!不再)(?<!先别)(?<!先不)(?<!跳过)"
                   r"(?<!不想)(?<!不愿)(?<!也不)(?<!不打算)"
                   r"(?<!别去)(?<!不要去)(?<!不用去)"
                   # `(?<!不用)` 检查的是「用」字**前面**，而 `不用 skillnet` 里
                   # 「不」是「用」的前一个字——旧写法形同虚设，`不用 skillnet`
                   # 仍然把 find-skills 否决成空流水线（agy 第 54 轮缺陷 #1）。
                   # 同时补 `别使用 skillnet`：匹配落在「使用」的「用」上，前一字是「使」。
                   r"(?<!不)(?<!使)"
                   r"(?:用|通过|拿|走|让)\s*[/@]?\bskillnet\b"
                   # 造/搭技能市场不是「找技能」：`搭建技能市场需要设计数据库表` 曾因此
                   # 被派 find-skills（agy 第 61 轮第 1 项 1a）。
                   r"|(?:技能|skill)\s*(?:市场|商店|商城|清单|合集)"
                   # `skillnet 搜/找` 这一支只在 skillnet **没被使用动词领着**时才算指名；
                   # 否则 `别用 skillnet 搜`（用 + skillnet）会从这里绕过后顾、把 find-skills 否决掉。
                   r"|(?<![用走拿让过])(?<![用走拿让过] )(?<![用走拿让过]\u3000)"
                   r"\bskillnet\b\s*(?:搜|找|查|看|装|建)"
                   r"|(技能|skill)[^，,；;。！!？?\n]{0,10}(没(有)?(被)?触发|不(被)?触发|没(有)?生效|不生效"
                   r"|失效|坏了|不灵|不工作|跑不起来|用不了|没反应)"
                   # 诊断语义只能挂在这一支：疑问词必须在「技能」**之前**、且后面还要带失败词。
                   # 挂到上一支（技能 + 疑问词）上时，「有没有skill能解释为什么报错」
                   # 「找个skill看为什么报错」整句被否决成 systematic-debugging
                   # —— 疑问词说的是**故障**、不是技能失效，句子本身是在找技能
                   # （agy 第 35 轮第 5 项，两例均复现）。
                   r"|(?:为什么|为啥)[^，,；;。！!？?\n]{0,12}(技能|skill)[^，,；;。！!？?\n]{0,8}(?:不|没|坏|失效|触发)"
                   r"|诊断[^，,；;。！!？?\n]{0,4}(技能|skill)"
                   r"|^(?!.*(?:skill|技能)).*(?:时报错|报错了|报错怎么|为什么[^，,；;。！!？?\n]{0,8}报错|乱码|图片[^，,；;。！!？?\n]{0,4}(没了|丢失)|不支持|有多(?:清晰|大|快|慢))"
                   # 归一文本会在 ASCII/CJK 交界插空格（`找个skill` → `找个 skill`），旧前瞻要求
     # 「找个」与「skill」紧邻，于是「搜仓库里找个skill」「搜仓库里有没有能审代码的skill」
     # 两条都被否决、pipeline 清空（agy 第 35 轮第 6 项，两例均复现为 []）。
     # 放宽为「动词/有没有 … 最多 20 字 … 技能|skill」，允许空格与修饰语。
     r"|(?:搜|找|看)[^，,；;。！!？?\n]{0,8}仓库里(?!.*(?:找|搜|装|安|弄|搞|有没有|有没)[^，,；;。！!？?\n]{0,20}\s*(?:技能|skill))"
                   # 句子在问「技能」时，「写代码」是被找的能力描述、不是真要去写：
                   # `有没有写代码实现并查集的skill` 曾被这一支否决成空 pipeline
                   # （agy 第 46 轮第 8 项 CL-2）。
                   # 用户明确否掉「找技能」时不该派 find-skills（agy 第 58 轮 #3 复现）：
                   # `不用找skill了，直接帮我审一下代码` 曾同时派出 find-skills + code-review。
                   r"|(?:别|不要|不用|不需要|不必|无需|没必要|先别|先不|勿|不想|不愿|不打算|没打算|不再)"
                   r"\s*(?:(?:再|去|帮我|给我|顺便|另外)\s*)*"
                   # 窗口 {0,10} 比成员词表 {0,30} 窄：`不用找能做代码评审以及安全检查的
                   # skill 了` 距离 15 字，否决漏过后 find-skills 仍被派出（agy 第 60 轮 6c）。
                   # `推荐` 与「找/搜」同属讨要技能的动词（6d：`先别推荐 skill 了`）。
                   r"(?:找|搜|要|弄|搞|装|推荐)[^，,；;。！!？?\n]{0,30}(?:skill|技能)"
                   # 但**后续还有一句主动找技能**时不算否掉找技能：
                   # `不用找能帮我审代码的 skill 了，找个能做PPT的 skill` 的否定只作用于
                   # 前半句，窗口放宽后跨句命中会把 find-skills 一起否掉、流水线变空
                   # （agy 第 60 轮 3e 的放宽回归）。看否定段之后有没有新的找动词。
                   r"(?![\s\S]*[，,；;。]\s*(?:请|帮我|给我)?\s*(?:再|另外|顺便)?\s*"
                   r"(?:找|搜|推荐)[^，,；;。！!？?\n]{0,20}(?:skill|技能))"
                   r"|\A(?![\s\S]*(?:skill|技能))[\s\S]*?(?:写(个|一?个|一段|条)[^，,；;。！!？?\n]{0,4}(脚本|函数|正则|代码)"
                   r"|用\s*python|python\s*(?:代码|脚本)|写代码)"),
        None,
    ),
    # 查日志/报错是排障，不是查资料（实测「查日志里的api报错」被 research 抢走）
    "research": (
        _veto_pattern(r"^(?!.*(?:官方文档|文档里|用法|怎么配|配置项)).*(?:日志|\blog\b|报错|异常|崩溃|堆栈|traceback)"
                   # 显式否定「查资料/查文档」时不该派检索（agy 第 45 轮 A6）
                   r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:查|搜|找|看|翻)[^，,；;。！!？?\n]{0,8}(?:资料|文档|官方|说法|教程|手册)"),
        None,
    ),
    # 数据库迁移脚本是工程实现，不是「带人走一遍控制台」的向导
    "brainstorming": (
        # 用户**明确否掉**设计探索时不能反手派它：「别头脑风暴了，直接修bug」曾命中
        # 「头脑风暴」并与 ponytail 的「修bug」等长、靠索引更靠前抢走整条极速派发（agy 第 43 轮）。
        _veto_pattern(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|不想|没打算|不打算)"
                   r"[^，,；;。！!？?\n]{0,8}(?:头脑风暴|脑暴|brainstorm)"
                   r"|(?:不用|别|不要|无需|不需要|不必|没必要|跳过|省掉|免了|免去)"
                   r"[^，,；;。！!？?\n]{0,8}(?:设计门禁|方案设计|先设计|先讨论方案"
                   r"|(?:设计|搭|做|搞)[^，,；;。！!？?\n]{0,4}(?:新)?(?:模块|系统|功能|组件))"
                   r"|\b(?:no|skip|drop|without)\s+(?:the\s+)?(?:brainstorm\w*|design\s+gates?)\b|\bdon\'?t\s+brainstorm\b"
                   r"|ppt|pptx|幻灯片|演示文稿|keynote|汇报文件"
                   r"|合并冲突|冲突[^，,；;。！!？?\n]{0,4}(怎么|如何)(解决|处理)|漏洞[^，,；;。！!？?\n]{0,4}(扫描|检测|挖掘)"
                   r"|密钥[^，,；;。！!？?\n]{0,4}(泄露|硬编码)|硬编码[^，,；;。！!？?\n]{0,4}(密码|密钥)|最简方案|排查[^，,；;。！!？?\n]{0,6}(报错|故障)|根因"
                   r"|命令行工具|\bcli\b"
                   # worktree 是「一条命令就能做完」的单件操作，不是设计方案；
                   # 「写个函数/工具函数」是实现不是设计门禁（agy 第 41 轮点名 3 条假豁免）。
                   r"|worktree|工作树|隔离开发|写[^，,；;。！!？?\n]{0,12}(?:工具函数|小函数|函数)"
                   # 「最省事地实现」「先写测试再实现」「做个自动化测试」是实现/测试纪律，
                   # 不是设计探索；曾靠 FULL_ALLOW 白名单放行（agy 第 42 轮第 6 项）。
                   r"|最简单|先写测试|用\s*TDD|做个[^，,；;。！!？?\n]{0,8}(?:自动化|端到端|\be2e\b)"),
        None,
    ),
    # 「线程安全 / 并发安全」是并发正确性问题，不是安全加固审查
    "security-best-practices": (
        # 裸「哪里」+ `.{0,6}` 跨逗号会把「看看日志，哪里有安全漏洞」整句否决
        # （agy 第 46 轮第 3 项）——那是明确的漏洞排查请求，不是问日志位置。
        _veto_pattern(r"逆向|漏洞挖掘|渗透|红队|破解|脱壳|\bctf\b"
                   r"|^(?!.*(?:安全审计|安全审查|安全评估)).*(?:线程安全|并发安全|数据竞争|竞态)"
                   r"|(?:日志|\blog\b)[^，,；;。！!？?\n]{0,4}(?:在哪|在哪儿|在哪看|怎么看|怎么查)"
                   # 显式否定「做安全检查/审计」时 full 档也不该再叠安全层（agy 第 45 轮 A11-2）
                   r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,6}(?:做|跑|搞|走|上)?\s*安全(?:检查|审计|审查|评估|扫描)"),
        None,
    ),
    # 「这段代码为什么报错」是排障，不是审视质量：口语评审词表加宽后必须配这条，
    # 否则 `看下…代码` 会把根因排查抢成 code-review。具体安全结论词（漏洞/注入…）
    # 要留给 security-best-practices；非代码产物（设计文档/方案）也不归代码评审。
    "code-review": (
        _veto_pattern(r"(?:不想|不愿|不打算|没打算|不能|别|不要|不再|不用|不需要|不必|无需|没必要|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,4}(?:用|做|跑|搞|走|再)?\s*(?:review|评审|代码审查|代码评审|看[^，,；;。！!？?\n]{0,6}代码|审[^，,；;。！!？?\n]{0,3}代码)"
                   r"|发起[^，,；;。！!？?\n]{0,6}(?:代码|code)?\s*(?:评审|review)"
                   # `修复报错的 PR`/`修漏洞的 PR`/`去掉硬编码密码的提交`：否决词是**被评审对象的定语**，
                   # 不是本轮要排查的活。用「否决词 + 的 + 产物」前瞻收窄（agy 第 60 轮第 1 项，7 条复现）。
                   r"|(?!(?:报错|崩溃|异常)[^，,；;。！!？?\n]{0,4}的[^，,；;。！!？?\n]{0,6}(?:PR|pr|提交|改动|diff|版本|分支))"
                   r"(?:报错|为什么[^，,；;。！!？?\n]{0,12}异常|异常[^，,；;。！!？?\n]{0,4}(退出|原因|怎么回事)|崩溃|堆栈|traceback|不生效)"
                   r"|为什么[^，,；;。！!？?\n]{0,8}(报错|失败|不工作|没反应|不生效)"
                   # `帮我 review 一下修复 SQL 注入的 PR` 里「注入」是被评审对象的定语，
                   # 不是本轮要做的安全审计（agy 第 61 轮第 6 项 6a）。
                   r"|(?!(?:漏洞|注入|加固|合规|硬编码|泄露)[^，,；;。！!？?\n]{0,4}的[^，,；;。！!？?\n]{0,6}(?:PR|pr|提交|改动|diff|版本|分支))"
                   r"(?:漏洞|注入|加固|合规|泄露|硬编码)"
                   r"|设计文档|需求文档|产品需求|方案文档|论文"
                   r"|(?<![能会])(?:做|写|设计|生成|美化|排版|制作)[^，,；;。！!？?\n]{0,8}(?:幻灯片|ppt|pptx)"
     r"|电脑性能|硬件|系统性能|跑分|散热|^(?!.*(?:审|review|评审)).*为什么[^，,；;。！!？?\n]{0,14}(慢|这么慢|调优|优化)"
     r"|帮我写(一?[段条个])?[^，,；;。！!？?\n]{0,6}(SQL|查询语句)|^(?!.*(?:审|review|评审)).*加个?缓存"),
         # `帮我审一下这段代码有没有可能报错` 是**评审**（问这段代码有没有隐患），
         # 不是「为什么报错」的排障；裸 `报错` 否决会把它降成极速档排障
         # （agy 第 60 轮第 1 项 1.2）。救命只认「审/review + 代码 + 有没有/是否/会不会/可能」，
         # 因此 `看下这段代码，为什么报错` 仍是排障（动词是看、疑问词是为什么）。
         _veto_pattern(r"(?:审|review|评审)[^，,；;。！!？?\n]{0,10}代码"
                    r"[^，,；;。！!？?\n]{0,10}(?:有没有|是否有|会不会|可能)")),
    # 明确否定写/改文档时不能反手派「写给 agent 看的文档」：「别改SKILL.md了，直接修bug」
    # 曾因「改SKILL.md」(10 字) 压过「修bug」(3 字) 而抢走整条极速派发（agy 第 44 轮第 2 项）。
    "writing-for-agents": (
        _veto_pattern(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去)"
                   # 窗口不许跨「请求副词」：`不用 Python 直接写个能审代码的 skill` 里
                   # 「不用」否定的是 Python，`直接写…skill` 才是本轮的造技能请求；
                   # 跨越匹配会把 writing-for-agents 自己否掉、流水线只剩基座（agy 第 60 轮 3f）。
                   r"(?:(?!直接|帮我|帮忙|给我|请你|麻烦|然后|接着)[^，,；;。！!？?\n]){0,10}"
                   r"(?:写|改|更新|维护|整理|优化|重写)[^，,；;。！!？?\n]{0,10}"
                   r"(?:SKILL\.md|AGENTS\.md|CLAUDE\.md|文档|说明书|\bskill\b|给\s*agent)"
                   # `找个能做PPT的skill` / `推荐一个做 PPT 的 skill` 里的「做X的skill」
                   # 是**被找对象的定语**，不是本轮要造技能；句子里出现找技能引导词
                   # 就不派本成员（agy 第 61 轮第 2 项，三条复现）。
                   # 这一支只该否掉「本轮是在找技能」；句子里同时有**造技能动词**时，
                   # `帮我搜索日志并写一个能分析日志的 skill` 被误判成找技能、
                   # writing-for-agents 整条消失（agy 第 34 轮 R7）。
                   # 前瞻只收造技能动词，**不收「做」**：`找个做PPT的skill` 里的「做」
                   # 是被找对象的定语，收进来会把该否的句子放过。
                   r"|(?![^，,；;。！!？?\n]{0,40}(?:写|造|搭|建|编)"
                   # 窗口必须容得下「一个能分析日志的 」（9 字含空格）：{0,8} 时前瞻
                   # 永远失败，该支照旧否决 writing-for-agents，整句掉成空流水线
                   # （agy 第 34 轮 R7 实证）。
                   # 造技能动词到「skill」之间必须「紧接」或「以量词/能力词起头」：
                   #   `写一个能分析日志的skill`（量词「一个」）、`写skill`（紧接）、
                   #   `写个skill`（量词「个」）→ 是造技能，本支不该否决；
                   # 而 `找个写单测的skill` 里 `写单测的` 是**被找对象的定语**
                   # （写的是单测，不是 skill），若让任意 ≤12 字通过，该支会被它
                   # 绕开、writing-for-agents 泄漏进「找技能」请求（agy 第 37 轮 B）。
                   r"(?:(?:一个|一段|一条|一份|一套|一款|个|条|份|套|能|可|用于)"
                   r"[^，,；;。！!？?\n]{0,12}|)(?:skill|技能))"
                   r"(?:找|搜|查找|搜索|有没有|有没|求|推荐|想找|弄一?个|搞一?个|装一?个)"
                   r"[^，,；;。！!？?\n]{0,30}?(?:skill|技能)"),
        None,
    ),
    # baseline 同样走 _vetoed（build_smart_plan 的 FULL_SDLC 循环），所以显式否定必须在这里表达，
    # 否则「不用 using-superpowers」仍旧被强制注入（agy 第 44 轮第 4 项）。
    "using-superpowers": (
        _veto_pattern(r"(?:不用|不要|别|跳过|省掉|无需|不需要|不必)"
                   r"[^，,；;。！!？?\n]{0,10}"
                   r"(?:using-superpowers|扫描技能|扫技能|先扫|技能扫描|全盘扫描可用技能)"),
        None,
    ),
    "wizard": (
        _veto_pattern(r"^(?!.*(?:向导|带我|wizard)).*(?:数据库|\bdb\b|sql|schema|建表|迁移文件|migration)"
                   # 显式否定「配置向导/带我配置」时不该派向导（agy 第 45 轮 A7）
                   # 两支都**不跨逗号**，且第二支只认「向导/wizard」本身：
                   #   ① 否定「带我/帮我 配置」——`不用带我配置了，直接修ci` 该否决；
                   #   ② 否定「向导/wizard」——`不用wizard，直接修bug` 该否决。
                   # 而「别配置了，带我走一遍安装向导」里被否的只有手动配置、诉求正是向导，
                   # 不能否决（agy 第 46 轮第 2 项）。旧版把裸 `了` 写进末支，正是它把
                   # 「别配置了」误判成否定向导。
                   # 分支 2 只在**全句没有向导诉求**时才认「否定配置」：`别帮我配置环境了，带我走
                   # 安装向导` 里被否的是手动配置、诉求正是向导（agy 第 47 轮第 8 项）。
                   # 裸 `跑` 也去掉：`不用跑配置脚本了` 的「跑」属于脚本、不属于配置。
                   r"|\A(?![\s\S]*(?:向导|wizard))(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,4}(?:带我|帮我|走)[^，,；;。！!？?\n]{0,4}(?:配置)"
                   # 分支 3 只认「向导/wizard」本身，`{0,4}` 够不着「不用你们的安装向导」（6 字）。
                   r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,8}(?:向导|wizard)"),
        None,
    ),
    # 问「有没有能 X 的技能/skillnet 上有没有 X」是在找技能，不是要做 X。
    "ppt-skill": (
        _veto_pattern(r"(?:skillnet|\bskill\b|技能)[^，,；;。！!？?\n]{0,12}(?:有没有|有吗|找|搜|推荐)"
                   r"|(?:有没有|找|搜)[^，,；;。！!？?\n]{0,10}(?:技能|\bskill\b)"
                   # 英文是「动词在前」的语序，上面两支队都只认中文：
                   # `find a skill for PPT and resolve this merge conflict` 里的 PPT
                   # 是**要找的技能领域**，不是要用 ppt-skill 做 PPT，不否决就会泄漏
                   # （agy 第 57 轮 medium / A3）。
                   # `search for a skill` / `find a good skill` / `i need a skill`
                   # 三种形态都要认（agy 第 58 轮 high B2：只写 `find a skill` 漏了
                   # 介词 for 与中间的形容词）。
                   r"|(?:find|search(?:\s+for)?|look\s+for|is\s+there|recommend|i\s+need)"
                   r"\s+(?:me\s+)?(?:a\s+|an\s+)?(?:\w+\s+){0,2}?skill"
                   # **只有 PPT 是「要搜的那个技能」时才否决**：整句级否决会把
                   # `find a skill for code review and make a ppt` 里真正的第二件事
                   # （make a ppt）一起杀掉（agy 第 58 轮 B2 后半）。
                   # 判据＝找技能短语之后 20 字符内出现 PPT；`for code review and make
                   # a ppt` 里 PPT 在第 28 个字符，说明它是另一件事而不是搜索目标。
                   r"[^。；;]{0,20}?(?:ppt|pptx|powerpoint|slide|deck|幻灯片|演示文稿)"),
        None,
    ),
    # 「judge 一下…能不能上线」是让第二个模型评审，不是再造一个原型（agy 可达性普查）。
    "100x": (
        _veto_pattern(r"\bjudge\b|ready to ship|第二模型|另一个模型\s*(?:评审|看)|换个模型\s*(?:看|评)"
                   r"|能(?:不能|否)?上线|可(?:以上线|以发)吗"),
        None,
    ),
    # 「别在交付物里回显我否掉的方案」是消除痕迹，不是项目收尾（agy 可达性普查）。
    "codex-project-closeout": (
        _veto_pattern(r"回显|否(?:掉|了)[^，,；;。！!？?\n]{0,3}的?(?:方案|提议|改法|选项)|此地无银|合并|merge|worktree|分支做完"),
        None,
    ),
    # ↓ 五条由 agy 第 45 轮 A1–A5 检出：这些成员此前**完全没有** _VETO，
    # 用户说「不用 X，做 Y」时 X 靠「最长命中」抢走整条极速派发。
    # 讨论程序的并行能力、调度器或运行故障，不是在分派本轮工作。
    "dispatching-parallel-agents": (
        _veto_pattern(
            r"(?:并发|并行|互不依赖的)[^，,；;。！!？?\n]{0,10}任务(?:时|后|的){0,2}"
            r"(?:(?:经常|偶尔|总是|反复|频繁|一直|会|出现|导致){0,2}"
            r"(?:报错|错误|异常|失败|崩溃|超时|死锁|竞态|卡住|卡死)"
            r"|队列|调度器?|执行器|池|页面|框架|模块|系统|模型|并发数|脚本|代码|函数|接口)"
            r"|(?:编写|写|实现|开发|设计|生成)(?:一?[段个份])?(?:脚本|程序|函数|工具|代码)[^，,；;。！!？?\n]{0,6}(?:并发|并行)"
            r"|(?:分别|分头|路同时)[^，,；;。！!？?\n]{0,12}(?:时|后)的?(?:报错|错误|异常|失败|崩溃|卡住)"
            r"|(?:下载器|线程池|连接池|并发数)[^，,；;。！!？?\n]{0,6}(?:设为|调成|改成|设成|设置为)\s*\d+\s*并发"
            r"|(?<!\d)\d+\s*并发\s*(?:进行|执行|处理)(?:(?:文件|批量|数据)?(?:下载|上传)任务"
            r"|(?:下载器|服务器|接口)?(?:压力测试|负载测试|压测))"
            r"|(?:脚本|程序|函数|系统|代码)(?:需要|要|里|中)?(?:开启|启动|安排|让)"
            r"[^，,；;。！!？?\n]{0,10}(?:分别|分头|并行|并发|路同时)"
            r"|(?:支持|允许|如何|怎么|为什么|为啥|什么是|解释|说明|讨论|分析)[^，,；;。！!？?\n]{0,10}"
            r"(?:并发|并行|互不依赖的任务|parallel.?agents?|分头|分别|路同时)"
            r"|(?:并发|并行|分别|分头|路同时)[^，,；;。！!？?\n]{0,12}"
            r"(?:多少个|需要几个|是什么|什么意思|工作原理|实现逻辑|怎么实现)"
            r"|(?:可以|能)(?:并发|并行)(?:做|执行|跑|处理)几个任务"
            r"|(?:只讲|只说|只解释)(?:流程|原理|步骤|方案)"
            r"|\b(?:explain|describe|discuss|how|why|what|(?:can|could|would)(?!\s+you\b)"
            r"|(?:script|function|scheduler|code)\s+(?:to|that|for|which))"
            r"\b[^.,;!?\n]{0,32}\b(?:parallel.?agents?|agents?\s+(?:in\s+parallel|(?:to|work\s+on)\s+(?:separate|independent)))\b"
            r"|\b(?:debug|fix|analy[sz]e)\s+(?:the\s+)?parallel.?agents?\b"
            r"|\bparallel.?agents?\s+(?:(?:are|keep|keeps|have)\s+)?"
            r"(?:fail(?:ed|ing)?|crash(?:ed|ing)?|error|timed out|queue)\b"),
        None,
    ),
    "verification-before-completion": (
        _veto_pattern(r"(?:不要|不用|先别|不需要|不必|无需|跳过|省掉|解释|介绍|什么是)"
                      r"[^，,；;。！!？?\n]{0,14}(?:最终|最后一次|交付前|完成前)(?:检查|核验|验证)"),
        None,
    ),
    "gh-fix-ci": (
        _veto_pattern(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:管|处理|看|修|查|弄|动)"
                   r"[^，,；;。！!？?\n]{0,8}(?:actions?|工作流|workflow|\bci\b|流水线|构建)"),
        None,
    ),
    "investigation-first": (
        _veto_pattern(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:先|做|搞|弄|来)?\s*"
                   r"(?:调查|调研|摸清|弄清楚|搞清|了解清楚|先看|先查)"),
        None,
    ),
    "team-handoff": (
        _veto_pattern(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:team-handoff|交接|递给?下一个|给下一个|换会话|换个会话|handoff)"),
        None,
    ),
    "playwright": (
        _veto_pattern(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:浏览器|playwright|ui\s*自动化|端到端|\be2e\b|自动化测试|点页面)"),
        None,
    ),
    "nm-skills": (
        _veto_pattern(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:nm-skills|nm\s*skills|台账|认领|排他锁|工作登记|协同门禁)"),
        None,
    ),
}


# 安全类提问要让位给 security-best-practices，但**不得另抄一份安全词表**：
# 抄一份必然与安全成员的词表对不齐（`SQL 注入`/`数据泄露`/`合规`/`硬编码配置`
# 既不在 code-review 的否决里、也不在安全成员的命中里，抄词表会让这些句子掉成
# 空流水线 —— agy 第 63 轮必须修项 2，6 句复现）。这里只留一个**子串预筛**做性能
# 闸门，真正的判定是「安全成员自己也命中」。
_SEC_HINT = re.compile(r"漏洞|注入|加固|合规|泄露|硬编码|越权|XSS|CSRF|SSRF", re.I)


def _member_pat(name: str):
    """按名字取成员词表（供不允许走 `_vetoed` 的内部判定用，避免递归）。"""
    for _n, _l, _c, _m, _p, _s in get_all_members():
        if _n == name:
            return _p
    return None



# ── 「技能/skill 本身是句子的请求对象」─────────────────────────────────────────
# 第 40 轮 agy 复核：用户说「帮我找一个能审代码的 skill」时，句中的「审代码」是在
# 描述**要找的那个技能**，不是本轮要执行代码评审；但 full 档会把 code-review 一起
# 派进 pipeline。同理「有没有能做PPT的技能」带出 ppt-skill。
#
# 判据是**句法位置**而不是关键词：技能名词必须落在句子收尾处（其后只剩少量修饰与
# 句末标点），且动词指向技能本身（找/搜/有没有 … 搭/建/做/写）。这样
# 「搭建技能市场需要设计数据库表」里 `技能` 后面还接着 `市场需要…`，不满足句末锚定，
# 因而不会被抑制——真要写代码的活自然保留实现类成员。
_SKILL_NOUN = r"(?:技能|skills?)"
_SKILL_TAIL = r"(?P<tail>[^，。；;,]{0,6}[\s。！？!?，,.、~～吧呢吗啊了的呀]*)$"
# 英文常把「找技能」写成 find a skill **for X**，名词后面还有一长串描述：
# 中文尾巴限 6 字是为了挡住「技能市场需要设计数据库表」，英文描述尾巴要放宽。
# 英文句末的问号/感叹号是**标点**不是内容，不能像中文分号那样排除在尾巴之外：
# `is there a skill to review code?` 曾因 `?` 结尾整条失配，从 mode='find' 翻成
# mode=''（agy 第 58 轮 high B4）。所以尾巴先取「不含句末标点的正文」，
# 再单独吃掉句末标点，与中文 _SKILL_TAIL 同构。
_SKILL_TAIL_EN = r"(?P<tail>[^。；;！!？?]{0,80}[。；;！!？?]*)$"

_SKILL_FIND = re.compile(
    # `弄/搞/装/来一?个` 同属「找一个现成的」：`帮我弄一个能做代码评审的skill` 曾零命中
    # skill_mode，整句升到完整流程并把 writing-for-agents / code-review 一起漏出来
    # （agy 第 55 轮第 6 项）。
    r"(?:找|搜|查找|搜索|查一下|有没有|有没|求|推荐|哪(?:里|儿|能|个)|想找|需要一个|求个"
    r"|想要一?个|要一?个|给我一?个|来个|来一?个|弄一?个|搞一?个|装一?个)"
    r"[^，。；;,]{0,40}?" + _SKILL_NOUN + _SKILL_TAIL
    # 推荐动词在技能名词**之后**（`…的技能推荐吗`）：_SKILL_TAIL 只允许语气词尾巴，
    # 这一支单独给出，让 skill_mode 也判得成 find——只加在成员词表里时 find-skills
    # 会被派到，但 find 过滤不生效，领域成员仍漏进流水线（agy 第 49 轮 M-6-4）。
    + r"|(?:有什么|有没有|求|想要|想找)[^，,；;。！!？?\n]{0,20}?"
      r"(?:技能|skill)[^，,；;。！!？?\n]{0,8}(?:推荐|介绍|可选)", re.I)

# 英文语序：find / search / look for / is there / recommend … skill … for X
_SKILL_FIND_EN = re.compile(
    r"(?:find|search|look\s+for|is\s+there|recommend|i\s+need)\b[^。；;]{0,30}?"
    r"\bskills?\b" + _SKILL_TAIL_EN, re.I)

# 「句子里还有一件活要干」的动词表。技能名词**两侧**都要看：
#   前侧：`先审一下这段代码，顺便找个PPT技能` —— 前半句是活
#   后侧：`找个审代码的 skill 并审代码` —— 尾巴是活
# 只要任一命中，就不算「整句在找/造技能」，领域成员必须保留。
# 「找/造技能」的抑制只在**整句就是一件事**时生效。枚举动作动词做不到这点：
# 「开发时我想找个技能」里的 `开发` 是状语不是另一件活，而「找个 skill 修报错」里的
# `修报错` 才是。可靠的分界是**子句结构**：句子一旦被逗号/分号/然后/再/顺便/并 拆成
# 两段以上，就说明另有活要干，领域成员必须保留（agy 第 41/42 轮反复点名的过抑制）。
_CLAUSE_SPLIT = re.compile(
    # 必须 re.I：`THEN`/`ALSO`/首字母大写的「顺手Review」此前全部漏切（agy 第 45 轮 D1）。
    # 前瞻动词表补上改/优/简/分/检/验/扫/整/重 —— 只枚举「帮把给找写做跑审查修排测看」
    # 会让 `顺手debug`/`再检查`/`并简化` 整句不切分，后半件事被极速档按最长命中丢掉（D2）。
    # 不收「以及」：它多用于并列**名词**（`能做 A 以及 B 的 skill`），切开会把
    # 纯找技能句拆成两段，令 _skill_object_mode 失效并泄漏领域成员（agy 第 46 轮第 8 项）。
    # 「以及」只在后接**动作动词**时才切：`找个…skill以及排查线上500报错` 是两件活，
    # 而 `有没有能做代码评审以及安全检查的skill` 里的「以及」并列的是能力名词，
    # 切开会把纯找技能句拆成两段、令 _skill_object_mode 失效（agy 第 46 轮第 8 项）。
    # `另外那个文件`/`另外一份` 里的「另外」是定语不是连接词：照切会把「别在|那个文件里改代码」
    # 拆开，孤立子句绕过否定表让 ponytail 复活（agy 第 60 轮第 7 项 7c/7d）。
    r"[，,；;。！!？?\n]+|然后|接着|(?<![不用勿])顺便|(?<![别不用勿])另外(?!那个|这个|一个|一份|的|两|三|几|些)|同时|并且|此外|还有|随后|接下来"
    r"|以及(?=帮|把|给|找|写|做|跑|审|查|修|排|测|看|改|优|简|分|检|验|整|重|扫"
    r"|review(?![a-z])|debug(?![a-z])|fix(?![a-z])|test(?![a-z]))"
    # 中英**直连**（`代码then`/`skillthen`）时 `\b` 失效：CJK 属于 \w，then 两侧都是
    # 单词字符（agy 第 61 轮第 5 项 5e/5f）。改用 ASCII 单词类边界。
    r"|回头|之后|完了|顺道|(?:顺手|顺带)(?=audit|check|review|test|debug|fix|run)"
    r"|(?<![A-Za-z0-9_])(?:then|also)(?![A-Za-z0-9_])"
    # `skillthen帮我排查` 里 then 前面是字母 l、后面是汉字：上面的后顾会把它挡住，
    # 而 ASCII 边界对「后面紧跟汉字」这一形态本就无需限制（agy 第 61 轮 5f）。
    r"|(?:then|also)(?=[\u3400-\u9fff])"
    # `(?!分配|现|次)`：`再分配` 是术语不是「再做一件事」。
    # 「必再/需再/想再」里的「再」是副词不是连接词（`不必再review`/`我不想再写代码`）。
    # 变异检查（M55-3）证实：这一支与 `_vetoed_in_composite` 的 `_NEG_VERB` **双重保险**——
    # 只回退它，套件仍全绿（_NEG_VERB 含「不必/无需/不想」独立兜住）。保留它是防御：
    # 一旦 _NEG_VERB 表被收窄，切分层仍有最后一道。
    # `打算` 是多字前缀，单字符 lookbehind 挡不住（`不打算再写代码` 曾被切成
    # ['不打算','写代码']，孤立子句绕过否定表泄漏 ponytail；agy 第 57 轮 low）。
    # `用`（不用再）、`一`（一再）必须一起挡：漏了它们，`请不用再review了`
    # 会被切成 ['请不用','review了',...]、`一再修改代码` 被切成 ['一','修改代码',...]，
    # 孤立出来的后半句绕过否定判定、整句误升到完整流程（agy 第 58 轮 medium B8）。
    # `不能再review了` 的「能」、`可再优化` 的「可」也是副词而非连接词（agy 第 60 轮 7a/7b/7e）。
    # `用` 不能一律阻断：`看文档怎么用再修bug` 里的「用」是实义动词，一刀切会漏切第二件事（7g）；
    # 只在「不用/没用/无用」这类否定短语后才阻断（2 字后顾）。
    r"|(?<![不别要必需想愿能可一勿免])(?<!打算)(?<![不没无]用)再(?!分配|现|次)(?=帮|把|给|找|写|做|跑|审|查|修|排|测|看|改|优|简|分|检|验|扫|整|重"
    r"|review(?![a-z])|debug(?![a-z])|fix(?![a-z])|test(?![a-z]))"
    # `(?!查集|发|行|列)`：`并查集` / `并发` 是术语，曾被切碎成「有没有能写 / 查集算法的skill」。
    # `合并/归并` 里的「并」是词内字，不是连接词。
    # 变异检查（M55-5）证实：这一支与 `_skill_object_mode` 的「make 只认获取动词」**双重保险**——
    # 只回退它，套件仍全绿（`检查/排查` 不在获取动词表里，make 仍判得成）。保留为防御。
    r"|(?<![一合归])并(?!查集|发|行|列)(?=帮|把|给|审|查|修|跑|改|写|做|找|推|选|排|测|看|优|简|分|检|验|整|重|扫"
    r"|review(?![a-z])|debug(?![a-z])|fix(?![a-z])|test(?![a-z]))"
    # 「顺手/顺带」是口语里第二件事最常见的开场，
    # 「找个分析日志的skill顺手帮我查下线上接口500报错」整句曾不被切分，排障那半句被
    # 极速通道按「最长命中」截断丢掉；英文 `then` 同理（agy 第 43 轮 2 例）。
    r"|顺(?:手|带)(?=帮|把|给|找|写|做|跑|审|查|修|看|整|排|测|改|优|简|分|检|验"
    r"|review(?![a-z])|debug(?![a-z])|fix(?![a-z])|test(?![a-z])|fixing|testing)", re.I)
_FILLER_CLAUSE = re.compile(
    r"^(?:谢谢你|谢谢|多谢|thanks|thank\s+you|please|拜托|好的|好|嗯|ok|okay|麻烦了|辛苦"
    # 句首问候/礼貌语只是润色，不该改变档位：「你好，有没有能写单元测试的skill」曾因
    # 多出「你好」就从极速档升到完整流程，并把 test-driven-development 一起放出来（agy 第 43 轮）。
    r"|你好|您好|你好哇|请问|打扰一下|打扰了|劳驾|在吗|在么|麻烦你|麻烦您|谢谢啦"
    # 「我想问一下，有没有…」的 `我想问` 若不算 filler，它会独占子句 0，
    # 让「整句失败后退回第一个子句」的回退只看它、拿到空串（agy 第 56 轮 #2c）。
    # `我想问` 与它的变体必须长形态优先、且一个都不能漏：漏了 `我想问问` 就会剩
    # 「问，」独占子句 0，漏了 `想问一下` 会剩「一下，」——两者都会让整句的回退段
    # 拿到空串、back回退失败（agy 第 58 轮 high B7）。
    r"|我想问一下|我想问问|我想问下|我想问|想问一下|想问下|想问问|想问|问一下|问下"
    r"|不好意思|对不起|hey\s+there|hi\s+there|hi|hello|hey)"
    r"(?:一下|下|个)?[吧呢啊了呀哦嘛哈啦哇\s]*$", re.I)
# 中文尾巴只允许语气词（`找个 skill 修报错` 的 `修报错` 不是语气词）；
# 英文允许描述性尾巴，但出现「and + 动作动词」就说明又是另一件活。
_FILLER_TAIL = re.compile(r"^[吧呢啊了呀哦嘛哈吗啦哇\s]*$")
_EN_WORK = re.compile(
    # 逗号/分号同样是并列第二件事的分隔符：`find a skill for code review, debug this error`
    # 曾被判成纯找技能，`debug` 那半句整条丢掉（agy 第 55 轮第 5 项）。
    r"(?:\b(?:and(?:\s+then)?|also|then)\s+|[,;]\s*)(?:help\s+me\s+)?(?:fix|debug|review|test|run|implement|audit|deploy"
    r"|refactor|write|create|optimize|simplif\w*|analyz\w*|check|look|inspect"
    # `find a skill for PPT and resolve this merge conflict` 曾整句不切分，合并冲突那半句丢掉
    r"|resolve|investigate|handle|triage|migrate|rename|configure|set\s*up|make|build)\b", re.I)

# `to <实干动词> … and <实干动词>` 是英文技能问句里的**能力描述**，不是第二件事：
# `is there a skill to review code and fix bugs` 整句只干一件事，而
# `find a skill for PPT and audit security` 才是「找技能 + 审计安全」两件事。
# 动词表必须与 `_EN_WORK` **逐词同步**：`_EN_WORK` 认得 `and resolve` 是第二件事，
# 而 `_EN_ABILITY` 认不出 `to handle errors and configure CI` 是能力描述时，
# 整句会被判成两件事并把领域成员泄漏出来（agy 第 57 轮 medium）。
_EN_VERBS = (r"fix|debug|review|test|run|implement|audit|deploy|refactor|write|create"
             r"|optimize|simplif\w*|analyz\w*|check|look|inspect"
             # `make|build` 漏掉时，「find a skill for code review and make a ppt」里
             # 的 `and make` 不算第二件事，整句被判成「纯找技能」把 ppt-skill 压掉
             # （agy 第 58 轮 B2 后半的第二层原因）。两张表必须逐词同步。
             r"|resolve|investigate|handle|triage|migrate|rename|configure|set\s*up|make|build")
_EN_ABILITY = re.compile(
    # 剥到**子句末**，而不是只剥第一段 `and <动>`：能力描述可以有三段以上，
    # `is there a skill to review code and fix bugs and audit security` 若只剥第一段，
    # 剩下的 `fix bugs and audit security` 仍被 `_EN_WORK` 命中，整句泄漏
    # code-review / security-best-practices（agy 第 58 轮 B5）。
    # 不跨 `,`/`;`：逗号之后是真并列的第二件事，仍要算两件事。
    r"\bto\s+(?:" + _EN_VERBS + r")\b[^.?!,;]*", re.I)

# 句首礼貌语必须在**档位判定之前**剥掉：「打扰一下，有没有能写单元测试的skill」(20 字)
# 曾只因比 18 字阈值多两字就被抬进完整流程，而「你好，…」(18 字) 只是凑巧过关——
# 档位不该取决于礼貌语的字数（agy 第 44 轮第 6 项）。只剥句首，不动句中的实事子句。
_LEAD_FILLER = re.compile(
    # 多字问候/礼貌语：后面可以没有标点直接接正文（`打扰一下有没有能写单元测试的skill`
    # 19 字，只因没被剥就超过 18 字阈值升档；agy 第 45 轮 B2）。
    r"^(?:(?:你好|您好|你好哇|请问|打扰一下|打扰了|劳驾|在吗|在么|嗯|ok|okay|好的"
    # `我想问一下` 这一族与 `请问` 语义相同，必须同样算礼貌语：漏了它们，
    # `我想问一下，有没有能写单元测试的skill` 只因多几个字就被抬进完整流程，
    # 而 `请问，有没有…` 是极速档（agy 第 58 轮 high B7 第二半）。
    r"|我想问一下|我想问问|我想问下|我想问|想问一下|想问下|想问问|想问|问一下|问下"
    r"|hey\s+there|hi\s+there|hello|hi|hey)"
    # 无标点时**必须**紧跟请求引导词：`你好不容易搭好的服务`、`辛苦排查了半天`、
    # `好的测试策略`、`hello_api 返回 500` 都曾被削掉 2–5 字，把刚过 18 字阈值的句子
    # 误降成 FAST_PATH（agy 第 46 轮第 9 项）。
    r"(?:一下|下|个)?[吧呢啊了呀哦嘛哈啦哇\s]*"
    r"(?:[，,；;。！!？?～~：:]+\s*"
    r"|(?=(?:请问|有没有|帮我|我想|我要|麻烦|能不能|可不可以|可以|咋|怎么|如何|找一下|找个"
    r"|查一下|查查|看下|看一下|说下|说一下|给我"
    # 英文引导词：`hello what is base64` 里 `hello` 后面直接接疑问词，不剥就会多 5 个字
    # 把 15 字的问句顶过阈值（agy 第 46 轮第 9 项的英文对照）。
    r"|\bwhat\b|\bhow\b|\bwhy\b|\bwhere\b|\bwhich\b|\bwho\b|\bis\s+there\b"
    r"|\bcan\s+you\b|\bdo\s+you\b|\btell\s+me\b|\bgive\s+me\b)))"
    # 礼貌语独立成支并**强制带标点**：`辛苦看下文档才发现少配了一个环境变量` 里的
    # 「辛苦」是叙述的一部分，只在带标点时才算可剥的礼貌语（agy 第 47 轮第 9 项）。
    r"|(?:谢谢你|谢谢啦|谢谢|多谢|thanks|thank\s+you|please|拜托|麻烦了|辛苦|麻烦你|麻烦您"
    r"|不好意思|对不起)(?:一下|下|个)?[吧呢啊了呀哦嘛哈啦哇\s]*[，,；;。！!？?～~：:]+\s*)"
    # 单字/短词必须带标点或整串就是它 —— 否则「好用的库」会被剥成「用的库」。
    r"|^(?:好|嗯|ok|okay|hi|hey)(?:好|的)?[吧呢啊了呀哦嘛哈啦哇\s]*(?:[，,；;。！!？?～~：:]\s*|$)", re.I)


def _strip_lead_filler(text: str) -> str:
    """剥掉句首的礼貌/问候语（只剥句首）。

    上限 3 轮挡不住叠词寒暄：`你好，嗯，在吗，打扰一下，有没有…` 连剥 4 段才算干净，
    剩 1 段就足以把 15 字的请求顶过 18 字阈值（agy 第 45 轮 B1）。循环到不再变化为止，
    每轮只剥一个句首片段，因此不会越过实事子句。
    """
    t = (text or "").strip()
    for _ in range(8):
        _n = _LEAD_FILLER.sub("", t, count=1).strip()
        if not _n or _n == t:
            break
        t = _n
    return t


_URL_IN_TEXT = re.compile(
    # 邮箱：`发到 user@code-review.com` 里的 code-review 是数据、不是点名
    # （C16 回归：收紧 code 左边界后邮箱里的成员名开始抢 primary）。
    # 邮箱不要求带 TLD：`user@code-review` 这种写法同样是数据（C16）。
    # `@retro` 这种「@ + 成员名」的点单没有前缀，仍不会被误掩。
    r"[A-Za-z0-9_.\-]+@[A-Za-z0-9_.\-]+"
    # URL
    r"|(?:https?://|ftp://|www\.)[^\s，。；;！!、\"'<>]{3,}"
    # 文件路径：≥3 段，或带扩展名（`a/code-review/x.py`、`tools/skillnet/README.md`）。
    # 不收 2 段无扩展名的 `CI/CD`/`and/or`，那会把普通英文缩写也掩掉。
    r"|(?:[A-Za-z0-9_.\-]+/){2,}[A-Za-z0-9_.\-]+(?:\.[A-Za-z0-9]+)?"
    r"|(?:[A-Za-z0-9_.\-]+/)+[A-Za-z0-9_.\-]+\.[A-Za-z0-9]{1,5}"
    # Windows 反斜杠路径：`src\\code-review\\x.py`、`C:\\tools\\retro\\a.txt`。
    # 未掩码时成员名会被当成能力，50+ 成员里 10 个泄漏（agy 第 52 轮建议 #4）。
    # 只收「带扩展名」或「带盘符」两种形态，避免把 `\d\n\w` 这类正则片段掩掉。
    r"|(?:[A-Za-z0-9_.\-\u4e00-\u9fff]+\\){1,}[A-Za-z0-9_.\-\u4e00-\u9fff]+\.[A-Za-z0-9]{1,5}"
    r"|[A-Za-z]:\\(?:[A-Za-z0-9_.\-\u4e00-\u9fff]+\\)*[A-Za-z0-9_.\-\u4e00-\u9fff]+"
    r"|(?:[A-Za-z0-9_.\-\u4e00-\u9fff]+\\){2,}[A-Za-z0-9_.\-\u4e00-\u9fff]+"
    # Unix 路径也要收中文：`src/报错/a.txt` 曾被漏掩，路径里的「报错」
    # 把用户点名的 code-review 否决掉（agy 第 54 轮缺陷 #5）。
    r"|(?:[A-Za-z0-9_.\-\u4e00-\u9fff]+/){1,}[A-Za-z0-9_.\-\u4e00-\u9fff]+\.[A-Za-z0-9]{1,5}"
    r"|(?:[A-Za-z0-9_.\-\u4e00-\u9fff]+/){2,}[A-Za-z0-9_.\-\u4e00-\u9fff]+", re.I)


def _unchanged(text: str) -> str:
    return text


def _mask_urls(text: str):
    """把 URL 换成占位符，返回 (掩码文本, 还原函数)。

    URL 里的 `?`/`&` 会被 `_CLAUSE_SPLIT` 当子句分隔符、被 `_WORKC` 当工作动词，
    于是 `...?q=code-review 的 skill` 会漏出 code-review（agy 第 49 轮 M-6-1）。
    """
    # 所有可掩码对象至少有一个分隔符。短中文请求常在 50 多个成员上复用。
    if not text or ("@" not in text and "/" not in text and "\\" not in text and "." not in text):
        return text or "", _unchanged
    stash = []

    # URL 末尾紧跟的中文是**句子正文**，不是 URL 的一部分：
    # `看看https://a.co/x报错了怎么修` 曾把「报错了怎么修」一起吞进占位符，
    # 整句退化成 `看看\x00U0\x00`、pipeline 直接为空（agy 第 52 轮建议 #5）。
    # 只回吐「不含 ASCII 字母数字的全中文尾巴」：`?q=测试code-review` 的尾巴里有
    # ASCII 成员名，仍整体掩码——否则 code-review 会从 URL 里泄漏（C38 会退回）。
    _trail_cjk = re.compile(
        r"[\u4e00-\u9fff\u3000-\u303f\uff01-\uff5e]+$")
    _cjk_any = re.compile(r"[\u4e00-\u9fff]")

    def _keep(m):
        _s = m.group(0)
        _tail = ""
        _c = _cjk_any.search(_s)
        _cpos = _c.start() if _c else -1
        _qpos = _s.find("?")
        # `?` 在第一个汉字**之前**才是查询串。`x为什么报错?` 的 `?` 在句尾，
        # 属路径段，不能因此把整句吞掉（agy 第 53 轮问题 5）。
        _in_query = _qpos >= 0 and (_cpos < 0 or _qpos < _cpos)
        # 阈值 6：`ftp://x做个ppt`、`www.t.c做个ppt` 的骨架只有 7 字符
        # （agy 第 55 轮 High #2 末例）。
        if _cpos >= 6:
            if _in_query:
                # 查询串里的中文是**参数值**：`?err=报错` 必须整体掩码
                # （回吐会让「报错」去否决 code-review，C37b/C38b 立刻退回）。
                # 但「URL 后面直接接了一句中文」在带查询串时也常见
                # （`?id=1报错了怎么修`）：结尾若是够长（≥4 字）的整段中文，按正文回吐。
                _rest = _s[_cpos:]
                # 判据看**值位**：CJK 紧跟 `=`/`&`/`?` 时它就是参数值，整段留掩码
                # （`?err=严重报错`、`?err=为什么报错`、`?action=退出女友` 三例——
                # 助词哨兵在旧实现里把这三句吐出去，agy 第 55 轮 High #1）。
                # 值已被 ASCII 占过（`?id=1做个ppt`、`?id=1报错了怎么修`）才当正文，
                # 且首段 ASCII 必须是 ≥2 个**纯字母**：`退出女友1`、`报错v2` 不算
                # （agy 第 55 轮 High #2）。
                _val_start = max(_s.rfind("=", 0, _cpos), _s.rfind("&", 0, _cpos),
                                 _s.rfind("?", 0, _cpos)) + 1
                # 值位已被 ASCII 占过才算正文，但要区分「值是短字母」与「值已完整」：
                # `?err=a报错` 的 `a` 是值的一部分（必须留掩码，否则「报错」去否决
                # code-review——C38b），`?id=1报错了怎么修` 的 `1` 是完整数值 + 后面
                # 接着一句中文（必须回吐，否则整句被吞——C56）。
                _span = _s[_val_start:_cpos]
                _marker = re.search(
                    r"[的了呢吧吗]|怎么|为什么|为啥|如何|做个|写个|看下|查下|改下|修下", _rest)
                if _cpos > _val_start and ((_span and _span[-1].isdigit()) or _marker):
                    _tail = _rest
                    _s = _s[:_cpos]
            else:
                # 路径段：第一个汉字起多半是用户的句子（`x的skill` / `x做个ppt` /
                # `x为什么报错?` 三句实测），但**紧跟在 `/` 之后的整段中文**是路径本身
                # （`https://a.co/退出女友` 曾被回吐、把人格动作误触发掉，agy 第 53 轮问题 4）。
                # 判据：前面不是 `/`，或尾巴里带 ASCII（`做个ppt`）——都算正文。
                _tail_all = _s[_cpos:]
                _pre = _s[_cpos - 1] if _cpos > 0 else ""
                # 「带 ASCII 就回吐」只看**第一段**：`项目/退出女友?a=1` 里的 ASCII
                # 属于后面的路径段与查询串，不能当成「中文词后面粘了成员名」
                # （agy 第 54 轮缺陷 #2 第五例：人格被 URL 误杀）。
                # 反斜杠同属路径分隔符：`D:\project\报错\a.py` 的首段曾切不出来、
                # 把「报错」当正文回吐，误否决 code-review / 误触发人格退出
                # （agy 第 34 轮 R3）。
                _first_seg = re.split(r"[/\\?#]", _tail_all)[0]
                # 首段的 ASCII 必须是 ≥2 个纯字母：`的skill`/`做个ppt` 算正文，
                # `退出女友1`/`报错v2` 不算（agy 第 55 轮 High #2）
                if _pre not in ("/", "\\") or re.search(r"[A-Za-z]{2,}", _first_seg):
                    _tail = _tail_all
                    _s = _s[:_cpos]
        stash.append(_s)
        return "\x00U%d\x00" % (len(stash) - 1) + _tail

    masked = _URL_IN_TEXT.sub(_keep, text or "")

    def restore(s: str) -> str:
        def _sub(m):
            i = int(m.group(1))
            # 输入若自带 `\x00U<k>\x00` 形态，k 会越界——原样保留，不炸路由。
            # 变异 V20/V21 互为保险：入口清洗与这里的越界保护，任一条都能挡住伪占位符。
            return stash[i] if 0 <= i < len(stash) else m.group(0)
        return re.sub(r"\x00U(\d+)\x00", _sub, s)
    return masked, restore


# 对比/选型语义：收紧到**真正的对比结构**，普通副词（比较复杂/还是用/类似的问题）不算。
_CMP_Q = re.compile(
    # 窗口 {0,40}：{0,20} 容不下 `requesting-code-review` 这类 22~30 字符的长成员名，
    # 对比问句会被判成普通句、丢掉另一侧（agy 第 52 轮建议 #1 实测）。
    # 变异 M19 实测：退回 {0,20} 时 `比较 requesting-code-review 和 /retro` 仍命中——
    # 该句还有 `哪个/还是` 等别的分支兜底，所以判据抓不到；保留 {0,40} 是为长名 + 纯
    # 「比较…和」形态（无语气词）不至于漏。
    r"对比|比较(?:一下|下)?(?=.{0,40}(?:和|与|跟))|哪个(?:更|好|强|合适|优)|选哪(?:个|一个)"
    r"|谁更|谁好|\bvs\b|versus|还是用?哪个|用.{0,40}还是用"
    r"|有什么区别|有什么不同|啥区别|的区别|区别在哪|差异"
    # `different` 必须带词界且同句出现比较对象：裸词会把 `实现一个 different 功能`
    # 当成对比问句、压掉唯一点名头条（agy 第 52 轮建议 #1）；
    # `which is better` 此前在同一正则里写了两遍，删掉重复那支。
    r"|\bcompare\b|comparison|\bdifference\b"
    r"|\bdifferent\b(?=[^，,；;。！!？?\n]{0,30}(?:\band\b|\bor\b|\bthan\b|\bfrom\b))"
    r"|which is better|哪个适合|有没有类似", re.I)

_URL_PLACEHOLDER = re.compile(r"\x00U\d+\x00")


def _squash_ph(s: str) -> str:
    """把 URL/路径占位符压成**单字符**，供定长窗口正则使用。

    占位符本体是 4 字符（`\x00U0\x00`），直接参与「前 6 个字符内有没有动作词」
    这类判定会把真实动作词挤出窗口；压成 1 字符后窗口长度恢复原本语义
    （agy 第 52 轮问题 2 给的修法：放宽窗口会误吞 7~10 字的正常风格限定）。
    """
    return re.sub(r"\x00U\d+\x00", "\x01", s or "")


# 变异 M10 实测：同时退回两处 `_squash_ph` 调用不改变判据结果——占位符字符（\x00/\x01）
# 本身就在 `_STYLE_ONLY` / `_ATTR_Q` 的字符类里，两种写法下动作词都落在同一窗口一侧。
# 保留压扁是为了窗口**语义**稳定（{0,6} 表示「6 个真实字符」），不是为绕过某个用例。


def _unmask_text(s: str) -> str:
    """把 URL 占位符还原成可读形式。

    `why` 文案直接取 `m.group(0)`，而匹配跑在 URL 掩码文本上；不清理就会把
    `\x00U0\x00` 这类控制字符写进 pipeline 与落库摘要。
    """
    return _URL_PLACEHOLDER.sub("<url>", s or "")


def _clauses(text: str, restore: bool = True):
    # 变异 M50-V8 证实：整句级 URL 掩码（build_smart_plan 的 _q_masked）已覆盖当前
    # 全部判据，单独回退这一层 64 条不变红。保留它是防御——子句级消费者（_other、
    # _clause_lost_member、_vetoed_in_composite、_skill_object_mode 的子句回退）都吃它，
    # 一旦整句级掩码被收窄，这里仍是最后一道。
    masked, _restore = _mask_urls(text)
    out = []
    for _c in _CLAUSE_SPLIT.split(masked):
        _c = (_c or "").strip()
        if not _c or _FILLER_CLAUSE.match(_c):
            continue
        # 「帮我看下这段代码，为什么报错」里的后半句是**原因/目的状语**，不是第二件活；
        # 而「审一下这段代码，再查接口报错」里的「再…」是并列动作，才是两件。
        # 这个区分必须落在切分层，否则下游只能靠猜（agy 第 48 轮第 1/2/3 项的共同根因）。
        if out and _CAUSE_CLAUSE.match(_c):
            out[-1] = out[-1] + "，" + _c
            continue
        out.append(_c)
    # 判定层（_other / _clause_lost_member / _vetoed* / _skill_object_mode）必须吃
    # **掩码版**子句，否则 URL 与路径里的成员名会从这些入口漏回来（agy 第 50 轮 #1/#2）。
    return [_restore(_c) for _c in out] if restore else out


_CAUSE_CLAUSE = re.compile(r"^(?:为什么|为啥|怎么|怎么会|什么原因|哪里出|哪儿出|原因是)")

_SKILL_MAKE = re.compile(
    # 窗口 {0,40}：`帮我写一个不用 writing-for-agents 的skill` 里，动词到 skill
    # 之间有 25 个字符（agy 第 55 轮 Medium #7-1），{0,20} 直接失配 → skill_mode 为空。
    # `|` 必须整体包进 `(?:...)`：只把尾巴接在第二支后面时，第一支既没有
    # 「技能市场/商店」排除也没有 `_SKILL_TAIL` 句末锚，`搭建技能市场需要设计数据库表`
    # 会在「搭建技能」处命中并把整句判成造技能（agy 第 61 轮第 1 项）。
    r"(?:(?:搭|建|做|写|开发|实现|整|出|加|设计)[^，。；;,]{0,20}?"
    r"|(?:搭|建|做|写|开发|实现|整|出|加|设计)(?:个|一?个)?(?:不用|不要|别用|无需)[^，。；;,]{0,24}?)"
    + _SKILL_NOUN
    + r"(?:系统|库|市场|商店|合集|清单|管理|框架)?" + _SKILL_TAIL, re.I)

# 处理对象就是技能本身的成员：任何模式都保留（它们不会被「领域词」描述误导）
_SKILL_META = frozenset({
    "using-superpowers", "nm-skills", "find-skills", "skill-discovery",
    "skillnet", "skills-manager-cli", "diagnosing-skills",
})
# 「做一个技能」还要过设计门禁，并落到「写给 agent 看的文档」「极简实现」两处
# 造技能模式下「找技能」的两个出口不该入选：用户要的是**写一个 skill**，不是
# 「去搜一个/去评估一个」——`用搜索结果写个skill` 曾被派成 find-skills 独占，
# writing-for-agents 整条消失（agy 第 34 轮 R7）。其余元成员（流程基座、协同、人格）照旧放行。
_SKILL_MAKE_OK = ((_SKILL_META - {"find-skills", "skill-discovery"})
                  | {"brainstorming", "ponytail", "writing-for-agents"})


def _best_in(text: str, q: str, qm: str):
    """子句 `text` 命中的最长成员；**否决与救命一律按整句**（q/qm）判定。

    候选必须来自子句（那才是「这一句在说哪件事」），而否决必须看整句——
    `看下这段代码，为什么报错!` 里 code-review 是被整句的「报错」否掉的，
    子句单独看根本看不到这个上下文（agy 第 47 轮第 6 项①）。
    """
    _t = _match_text(text)
    _b = None
    for _n, _l, _c, _m, _p, _s in get_all_members():
        if _m == "baseline" or not _p:
            continue
        # 否决必须按**本子句**判：用整句视野会把另一子句的否决词搬过来，
        # `审一下这段代码，再查接口报错` 的「报错」曾把前半句的 code-review 杀掉，
        # 甚至两个子句互相否决到空流水线（agy 第 48 轮第 1 项）。
        # 用户按名否决（`这次先别用 /retro`）必须在这里生效：_vetoed 只管词表否决，
        # 按名否决在别处处理；漏了它，被否掉的成员会被 _clause_lost_member 当成
        # 「被丢弃的实事」把整句升档（agy 第 34 轮 R9）。
        if _vetoed(_n, text, _t) or _name_vetoed(_n, text, _t):
            continue
        _mm = _search(_p, text, _t)
        if _mm and (_b is None or len(_mm.group(0)) > _b[0]):
            _b = (len(_mm.group(0)), _n)
    return _b[1] if _b else None


_COORD = re.compile(
    r"(?:再|然后|接着|顺便|并且|以及|同时|另外|此外|还有|随后|接下来|回头|之后|完了|顺道|顺手|顺带"
    r"|\bthen\b|\balso\b)", re.I)
_STANDALONE_Q = re.compile(r"(?:怎么办|怎么弄|如何是好|咋办|出问题|挂了|起不来|不工作|没反应)")
# 流程过渡子句（`准备合并收尾`）是同一件流程的下一阶段，不是第二件活；
# 但 `准备合并吗` 是在提问、属于另一件事（必须带语气词才排除）。
_FLOW_LEAD = re.compile(r"^(?:准备|即将|马上|正要)")
_FLOW_Q = re.compile(r"(?:吗|呢|吧|嘛)$")
# 「不是一件活」的子句：对同一件事的追问（`安全吗`），或只是做法限定（`用最简方案`）。
# 判据要同时看「语气」和「有没有独立动作词」——`能上线吗` 虽短却是另一件事。
# 只有**属性追问**才算「同一件事的补充」：`安全吗`/`有漏洞吗`/`合理吗`。
# `用TDD吗`、`有bug吗`、`能简化吗` 虽也短、也带语气词，但各自是一件独立的活
# （agy 第 48 轮第 3 项：旧判据按「≤6 字 + 吗/呢」猜语义，12 条全被吞）。
_ATTR_Q = re.compile(
    r"^(?![^，,；;。！!？?\n]{0,6}(?:上线|发布|交付|部署|拆|测|跑|改|写|修|做|审|查))"
    r"[^，,；;。！!？?\n]{0,8}(?:安全|漏洞|风险|隐患|问题|对不对|合理|危险|正确|靠谱|规范)"
    r"[^，,；;。！!？?\n]{0,3}(?:吗|呢|吧|嘛)$")
# 纯做法限定（`用最简方案`），不是一件活。
_STYLE_ONLY = re.compile(
    # 窗口维持 `{0,6}`：URL 占位符在检测前由 `_squash_ph` 压成**单字符**，
    # `用 \x01 测一下` 的「测」仍落在第 4 位。把窗口放宽到 `{0,10}` 会把 7~10 字的
    # 正常风格限定（`按最简单的方式做` 的「做」在第 7 位）吞进负向前瞻，
    # 整句被当成「另有活」而假升档（agy 第 52 轮问题 2 三句实测）。
    # 三个额外守卫（agy 第 53 轮问题 3 三句实测）：
    # ① 子句里有 `/成员` 或 `@成员` 就是点单，不是纯风格限定（`用 /retro` 曾把
    #    「看下这段代码」整件事一起吞掉，只剩 FAST_PATH ['retro']）；
    # ② 「动词 + ≥1 字宾语」是真活：`用最简单的方式写单测` 的「写」落在 {0,6} 窗口之外，
    #    只有加这一支才抓得到（`写单测` 必须升 FULL_SDLC 并保留 TDD）；
    # ③ 但裸「做/弄/搞」不带宾语时仍算风格限定：`按最简单的方式做` 不许假升档。
    r"^(?!.*[/@][A-Za-z][A-Za-z0-9_-]{1,})"
    r"(?![^，,；;。！!？?\n]{0,6}(?:上线|发布|交付|部署|拆|测|跑|改|写|修|做|审|查))"
    # 动词集要含 审/查/看/读/搜/找：`用最简单的方式审安全`、`用最简单的方式查资料`
    # 曾因「审」不在表里被当成纯风格限定，整件事被吞（agy 第 54 轮缺陷 #7）。
    r"(?![^，,；;。！!？?\n]*?(?:写|补|建|加|改|修|跑|测|做|弄|搞|审|查|看|读|搜|找|排|优化|分析|调试|评估)[^，,；;。！!？?\n]{1,10}$)"
    r"(?:用|按|以|采用|按照)[^，,；;。！!？?\n]{0,12}(?<![吗呢吧嘛])$")
_NOT_A_TASK = re.compile("(?:" + _ATTR_Q.pattern + ")|(?:" + _STYLE_ONLY.pattern + ")")


def _multi_task(q: str) -> bool:
    """整句是否真的并列了**两件不同的活**。

    只靠逗号分开不算：`看下这段代码，有安全漏洞吗` / `做个小功能，用最简方案!`
    都是「一件事 + 一个限定/追问」。真正的第二件事要么带并列连接词（`再/然后/顺便`），
    要么是一个独立问题句（`报错组件挂了怎么办`）。
    """
    # 掩码后再判：`https://a.co/then/v1` 里的 `/then/` 会被当成并列词，
    # 把「审代码 + 有没有报错风险」这**一件**活假拆成两件（agy 第 53 轮问题 4）。
    q = _mask_urls(q or "")[0]
    if _COORD.search(q or ""):
        return True
    _cl = _clauses(q or "", restore=False) or [q or ""]
    if len(_cl) < 2:
        return False
    for _c in _cl[1:]:
        if _STANDALONE_Q.search(_c):
            return True
        # 「这个分支做完了，准备合并收尾」是**同一件流程**的两个阶段，不是两件事；
        # 但「改代码，准备合并吗」是提问，算第二件（agy 第 48 轮第 3 项）。
        _s = _c.strip()
        if _FLOW_LEAD.match(_s) and not _FLOW_Q.search(_s):
            continue
        if not _NOT_A_TASK.match(_squash_ph(_c).strip()):
            return True
    return False


def _all_in(text: str):
    """子句 `text` 命中的**全部**成员（否决按本子句判）。"""
    _t = _match_text(text)
    _out = set()
    for _n, _l, _c, _m, _p, _s in get_all_members():
        if _m == "baseline" or not _p:
            continue
        if _vetoed(_n, text, _t) or _name_vetoed(_n, text, _t):
            continue
        if _search(_p, text, _t):
            _out.add(_n)
    return _out


def _vetoed_in_composite(name: str, q: str, qm: str) -> bool:
    """复合句的否决要**按子句**判：整句被否决、但某个子句里干净命中时，该成员仍成立。

    `审一下这段代码，再查接口报错` 里 code-review 被整句的「报错」否决，可「审一下这段代码」
    这一子句本身是干净的——用户确实要审代码（agy 第 48 轮第 1 项）。
    只在 `_multi_task` 成立（真有并列的两件事）时才这样做，否则
    `看下这段代码，有安全漏洞吗` 会反过来多留 code-review。
    """
    if not _vetoed(name, q, qm):
        return False
    if not _multi_task(q):
        return True
    # 「顺手/顺带」把一句话拆开时不构成两件事：`帮我修个bug顺手写一个能分析日志的
    # skill` 的重心是造技能，按子句恢复会把整句否决救活（agy 第 54 轮 B 部分 #3）。
    # **只认「顺手/顺带」，不认「顺便」**：`查一下资料，顺便看下这个报错` 是货真价实的
    # 两件事（research + 排障），收进来会让第二个子句的成员被整句否决吞掉。
    # 「顺手/顺带」是**附带式**：被否掉的只是「顺手做的那件事」，主句仍然成立。
    # 旧实现整句 return True，把主句成员一起丢了——`帮我查一下资料，顺手看下这个报错`
    # 只剩 systematic-debugging、research 消失（agy 第 55 轮第 1 项）。
    _hand = re.search(r"顺手|顺带", q)
    if _hand:
        _tail_q = q[_hand.start():]
        # 顺手之后若在**造/找技能**，整句重心就是技能本身，前半句的活不构成恢复理由
        # （`帮我修个bug顺手写一个能分析日志的skill` 不该派 systematic-debugging）；
        # 反之（`帮我查一下资料，顺手看下这个报错`）两件都是真活，照常按子句恢复。
        _tail_find = _SKILL_FIND.search(_tail_q)
        # 「顺手查一下这个skill的报错」说的是 skill 的**现象**，不是要找技能：
        # 命中之后紧跟「的 + 非技能名词」时不算找技能，否则主句成员会被一起丢掉
        # （agy 第 56 轮 #1：`帮我审一下这段代码，顺手查一下这个skill的报错` 丢 code-review）。
        # 判据取**命中片段本身**：`_SKILL_TAIL` 会把「的报错」一起吞进 tail，
        # 用 `_tail_find.end()` 往后看永远是空串，这条排除会静默失效
        # （agy 第 56 轮 #1 的修法在 58 轮复测仍丢 code-review，B 部分已复现）。
        if _tail_find and re.search(r"(?:skill|技能)\s*的(?!\s*(?:skill|技能))",
                                    _tail_find.group(0), re.I):
            _tail_find = None
        if _tail_find or _SKILL_MAKE.search(_tail_q):
            # 造技能情形：`顺手写一个能分析日志的 skill` 的整句重心就是造技能，
            # 主句成员不许被救活（既有 r64 / agy 第 54 轮约定，判据 r64 守着）。
            # 「找个做 PPT 的 skill」同时命中造技能词表（「做…skill」），但它其实是
            # **找技能**请求，能力定语里的造动词不算整句重心——按 find 继续走恢复。
            if _SKILL_MAKE.search(_tail_q) and not _tail_find:
                return True
            # 找技能情形相反：主句**自己干净命中**时那句话仍是用户要的活
            # （`帮我审一下这段代码，顺手找个做 PPT 的 skill`），旧实现无条件
            # return True 把 code-review 一起丢掉（agy 第 34 轮 R5）。
            _head_q = q[:_hand.start()]
            _hpat = None
            for _n, _l, _c, _m, _p, _s in get_all_members():
                if _n == name:
                    _hpat = _p
                    break
            _hm = _search(_hpat, _head_q, _match_text(_head_q)) if _hpat else None
            if not (_hm and not _vetoed(name, _head_q, _match_text(_head_q))):
                return True
    _pat = None
    for _n, _l, _c, _m, _p, _s in get_all_members():
        if _n == name:
            _pat = _p
            break
    if not _pat:
        return True
    # 被否定的子句不算「干净命中」：`别去写个函数了，别重构，先查资料` 里
    # 「别去写个函数」正是用户否掉的做法（agy 第 48 轮第 1 项的坑）。
    # 否定子句常带人称/地点状语前缀（`请不必`/`这里无需`/`我不想`）：只锚 `^别…` 会让
    # 这些子句被当成「干净命中」，把用户明确否掉的成员救活（agy 第 55 轮第 3 项）。
    _NEG_HEAD = r"(?:请|这里|这儿|现在|我们|我|那|就|也|先|麻烦|帮我|你|咱们)?\s*"
    _NEG_VERB = (r"(?:别|不要|不用|不需要|不必|无需|没必要|跳过|省掉|免了|免去|先别|先不|勿"
                 r"|不再|不想|不愿|不打算)")
    _NEG = re.compile(r"^" + _NEG_HEAD + _NEG_VERB)
    _NEG_P = re.compile(r"^" + _NEG_HEAD + _NEG_VERB + r"(?:再|去|要)?$")
    _skip = False
    for _c in _clauses(q, restore=False):
        _s = _c.strip()
        if _skip:
            _skip = False
            continue
        # `写一份怎么写代码以及debug的文档` 被切成 `debug的文档`，那个子句是文档请求，
        # 不是干净的排障命中（agy 第 54 轮 B 部分 #22）。
        if re.search(
                r"(?:文档|说明书|教程|指南|手册|笔记)(?:资料|内容|文件)?[吧呢啊哦呀了嘛哈啦哇]?\s*$",
                _s):
            continue
        if _NEG.match(_s):
            # 否定词后面用转折词接了另一件**确实要做**的事时，后半句仍是干净命中：
            # `不想写代码直接审一下这段代码` 若整句跳过，code-review 就丢了
            # （agy 第 56 轮 #5a）。转折词之后必须真的命中该成员才算。
            _turn = re.split(r"直接|而是|然后|转而|改成|换成|改为", _s, maxsplit=1)
            if len(_turn) == 2 and _turn[1].strip():
                _rt = _match_text(_turn[1])
                if not _vetoed(name, _turn[1], _rt) and _search(_pat, _turn[1], _rt):
                    return False
            if _NEG_P.match(_s):
                _skip = True
            continue
        _ct = _match_text(_c)
        if not _vetoed(name, _c, _ct) and _search(_pat, _c, _ct):
            return False
    return True


def _clause_lost_member(q: str, qm: str = "") -> bool:
    """多个实事子句里，有子句命中的成员不是整句选中的那个 —— 那就是要把活丢掉。

    `做个按钮! 报错组件挂了怎么办` 判成 FAST_PATH 时只按「整句最长命中」留了
    brainstorming，排障那半句整段消失（agy 第 46 轮 A11-5）。这类复合请求必须升回
    完整流程，否则极速档等同于把另一件事删掉。
    """
    _cl = _clauses(q, restore=False) or [q]
    # 纯否定子句（`不用 skillnet`/`不用找skill了`）不是「另一件要干的活」：
    # 先剔掉它们，后面「第 2 句以后」的口径才成立（agy 第 59 轮 #2A）。
    _cl = [_c for _c in _cl if _strip_neg_lead(_c.strip())]
    # 「找一个能做 X 并且 Y 的 skill」是**单一技能请求**：并列的都是对 skill 的
    # 能力描述（以技能名词结尾、且该子句里没有独立宾语）。
    # 但 `找个审代码的skill 并审代码` / `找个分析日志的skill顺手fix报错` 的第二句
    # 是**另一件真活**，短路会把那件活整段吞掉（本轮实测 15 条判据因此变红）。
    # 判据必须落在「并列子句形状」上，而不是「整句是不是 find/make」。
    if _skill_object_mode(q, qm) in ("find", "make") and all(
            re.search(_SKILL_NOUN + r"[吧呢啊哦呀了嘛哈啦哇吗]?\s*$", c.strip())
            for c in _cl[1:]):
        return False
    if len(_cl) < 2:
        return False
    # 以否定词开头的子句是在说「别做 X」，不是「要做 X」：
    # `先别管actions报错，修bug` 的前半句只该被否决掉，不能算作另一件要干的活
    # （否则会多派 systematic-debugging）。
    # `不需要` 曾漏在表外、`不用` 重复两次（agy 第 47 轮第 6 项②）。
    _NEG_LEAD = re.compile(
        # `这次/本次/这轮/暂时` 这类状语不被剥时会漏认：`这次先别用 /retro，直接修bug`
        # 的前半句被当成「另一件要干的活」，把极速档硬升成完整流程
        # （agy 第 34 轮 R9）。
        r"^(?:这次|本次|这轮|这回|暂时|现在)?\s*"
        r"(?:请|麻烦|帮忙|劳驾)?(?:你|您)?(?:别|不要|不用|不需要|不必|无需|没必要|跳过|省掉|免了|免去|先别|先不|勿|别再|不必再|无需再)")
    # `不用再写测试了` 会被 `再` 切成「不用」+「再写测试了」：前者只是个否定前缀，
    # 它后面那个子句是被否掉的做法，不是另一件要干的活（agy 第 47 轮第 6 项②）。
    # 第 48 轮曾因「整句 veto」覆盖而判它冗余，改回子句级否决后它重新成为必要。
    _NEG_PHRASE = re.compile(
        r"^(?:别|不要|不用|不需要|不必|无需|没必要|跳过|省掉|免了|免去|先别|先不|勿)(?:再|去|要)?$")
    _kept, _neg_next = [], False
    for _c in _cl:
        _s = _c.strip()
        if _neg_next:
            _neg_next = False
            continue
        if _NEG_LEAD.match(_s):
            if _NEG_PHRASE.match(_s):
                _neg_next = True
            continue
        _kept.append(_s)
    # 追问/限定短语不构成第二件活（规则见模块级 `_NOT_A_TASK`）。
    _kept = [_s for _s in _kept if not _NOT_A_TASK.match(_squash_ph(_s))]
    _cl = _kept
    if len(_cl) < 2:
        return False

    # 候选取自**子句**（那是「这一句在说哪件事」），否决必须取自**整句**
    # （`看下这段代码，为什么报错!` 里 code-review 被整句的「报错」否掉，
    #  子句单独看是看不到这个上下文的 —— agy 第 47 轮第 6 项①）。
    # 两个文本都要过 `_match_text`：`用TDD写` 的 `\btdd\b` 只在归一后成立（第 6 项③）。
    if not _multi_task(q):
        return False
    _qm = qm or _match_text(q)

    # 候选必须取自**掩码**文本：整句对比基准若吃原始 q，路径/URL 里的成员名
    # 会被当成「整句选中的那个」，与掩码后子句集合不等 → 条件恒成立 → 假升档
    # （agy 第 52 轮问题 3 三句实测）。
    _whole = _best_in(_mask_urls(q)[0], q, _qm)
    # 用「每子句的**命中集合**」而不是最长命中：`看下这段代码，顺便审一下这段代码安全吗`
    # 里后子句同时命中 code-review 与 security，只比最长会把 security 遮蔽掉（agy 第 48 轮第 4 项）。
    _sets = [(_all_in(_c) or set()) for _c in _cl]
    # 整句成员全被互杀时（`审一下代码异常兜底，再排查线上报错`：code-review 被后半句的
    # 「报错」否掉、systematic-debugging 被前半句的「审…兜底」否掉），`_whole` 是 None。
    # 这时只要有子句干净命中，就说明整句确实有活被丢掉，必须升档（agy 第 48 轮第 1 项）。
    if _whole is None:
        return any(_sets)
    return any(_s and _s != {_whole} for _s in _sets)


_REQ_PREFIX = re.compile(
    # `我想问一下` 必须排在 `我想问` 之前，否则交替会先吃掉短的那个、剩「一下」。
    # 与 _FILLER_CLAUSE 保持同一份变体表（agy 第 58 轮 high B7：两处漏的词不同，
    # 修了一处另一处照样漏）。长形态一律排在短形态之前。
    r"^(?:(?:请|麻烦|帮忙|帮我|劳驾|能不能|可不可以|可以|我想问一下|我想问问|我想问下|我想问|想问一下|想问下|想问问|想问|问一下|问下|我想|我要|想|我|给我|多谢|谢谢"
    r"|please|can\s+you|could\s+you|i\s+need|i\s+want|help\s+me)[\s，,；;。！!？?.、]*)+", re.I)


def _strip_filler_all(text: str) -> str:
    """反复剥句首礼貌语直到不再变化——**剥净时返回空串**。

    不能直接用 `_strip_lead_filler`：它在「剥完为空」时提前 break 并返回原串
    （`你好，` 会原样返回），而这里恰恰要判「前缀是不是纯寒暄」。
    """
    _t = (text or "").strip()
    for _ in range(8):
        _n = _LEAD_FILLER.sub("", _t, count=1).strip()
        if _n == _t:
            break
        _t = _n
    return _t


# 纯寒暄前缀：句子里寒暄后面紧跟正文时前缀被就地截断（`打扰一下有没有能写单元测试的skill`
# 的前缀就是「打扰一下」），而 `_LEAD_FILLER` 的前瞻要求后面还有引导词，匹配不到这种截断。
_LEAD_LOOSE = re.compile(
    r"^(?:你好|您好|你好哇|请问|打扰一下|打扰了|劳驾|在吗|在么|嗯|ok|okay|好的"
    r"|hi|hello|hey|谢谢啦|谢谢|多谢|thanks)[\s，,；;。！!？?～~：:]*", re.I)


# 语气副词：既可能出现在句首（`直接帮我找`），也可能落在请求词**之后**
# （`帮我直接找个…skill`）。句首只剥一次会让后者留成「另一件活」（agy 第 60 轮 5c）。
# `先`/`能`/`可以` 同属请求语气（`先帮我找个…`、`请问能帮我找个…`，5a/5b）。
_ADV_LEAD = re.compile(r"^(?:那就|那|直接|马上|立刻|立即|现在就|现在|就|先|能|可以)\s*")


def _only_request_prefix(prefix: str) -> bool:
    """前缀里除了寒暄与请求词之外，还有没有别的活？

    「先建个worktree再找个审代码的skill」→ False（前面还有建 worktree 这件活）；
    「请问一下，有没有…」「我想找个…」→ True（只有寒暄/请求）。

    实现是**归一循环**而不是单遍替换：寒暄、语气副词、请求词会互相遮挡
    （`帮我` 剥完才露出 `直接`，`先` 剥完才露出 `帮我`），单遍只能清掉层叠的最外层。
    """
    _t = (prefix or "").strip()
    for _ in range(4):
        _n = _strip_filler_all(_t)
        _n = _ADV_LEAD.sub("", _n).strip()
        _n = _LEAD_LOOSE.sub("", _n).strip()
        # 变异 M62-5 实测：删掉这一段，45 条判据一条都不变红——因为 `帮我` 在
        # `_LEAD_FILLER` 里，`帮我直接…` 早在第一轮就被剥成 `直接…` 并被上一行处理。
        # 保留是防御：一旦填充词表不再收 `帮我`（它会随口语习惯调整），
        # `帮我直接找个…skill` 里的 `直接` 就只剩这一层能剥。
        _n = _ADV_LEAD.sub("", _n).strip()
        _n = _REQ_PREFIX.sub("", _n).strip()
        if not _n or _n == _t:
            _t = _n
            break
        _t = _n
    return not _t


# 「否定段」= 否定词 + 它否掉的那一样东西。它本身**不是一件要干的活**：
#   `不用 skillnet，找个能审代码的skill` 的前置只有「否定某样东西」；
#   `不用找skill了，直接帮我审一下代码` 否掉的是找技能这个动作本身。
# 判 skill_mode 时不能把它当作「找技能之前还有别的活」，否则整句会升到完整流程
# 并把 code-review 一起放出来（agy 第 57 轮 #2）。
# 但也不能像 agy 第 57 轮修补那样「整段跳过以否定词开头的子句」——子句里同时含
# 实干动作时会把活一起吞掉（`不用 Python 直接帮我审一下这段代码`，agy 第 59 轮 #1）。
# 正确做法是**剥掉否定段、拿剩下的内容判**。
#
# 词表里的 `不再|不想|不愿|不打算|没打算` 与 `_VETO["find-skills"]` 的否定后缀**双重保险**：
# 变异检查（M59-6）把它们整组删掉后，35 条「我不想/不再/不愿/不打算/没打算 + 找 skill」
# 组合的行为一条都没变（当时套件 653/653 全绿）——即 `_VETO` 那层独立兜住了。
# 保留于此作防御：一旦 `_VETO` 的否定表被收窄，剥段层仍有最后一道。
# 句首「讨要技能」的动词（只判首句用，不含技能名词要求）：
# `有没有能审代码` 单独一句时 `_SKILL_FIND` 不命中（缺技能名词），
# 但要能认出它就是在找技能（agy 第 60 轮 4a）。
_SKILL_VERB_LEAD = re.compile(
    r"^(?:请|麻烦|帮你|帮我|帮忙|给我)?\s*"
    r"(?:有没有|有没|能不能|能|找|搜|查找|搜索|求|推荐|想要?一个?|来一?个|弄一?个|搞一?个)",
    re.I)

_NEG_LEAD_SEG = re.compile(
    # `我不用 skillnet 直接帮我找个…skill` 带第一人称主语时整段剥不掉，
    # 前缀判成「另有活」，找技能句退回完整流程并泄漏 code-review（agy 第 60 轮 3a）。
    r"^(?:请|麻烦|帮忙|劳驾)?\s*(?:你|您|咱们|我们|我|咱)?\s*"
    # 连续否定（`不用 Python 再不用 skillnet`）第二段以「再」开头：副词位不收「再」时
    # 循环到第二轮就停，`再不用 skillnet` 整段留成前缀（agy 第 60 轮 3b）。
    r"(?:也|并|还|又|更|那|就|先|再)?\s*"
    # 带「用」的长形态必须排在 `别`/`不要` 之前：`别用 JSON` 若只吃「别」，
    # 「用」会被当成被否定的对象，剩下 `JSON 直接给我找个…` 被误当前缀。
    # `不能`/`无法` 同样是明确否定，漏了它们时 `不能用 skillnet，找个…` 仍派 skillnet
    # （agy 第 61 轮第 4 项 1）。长形态排在短形态之前。
    r"(?:不能用|不能|不可用|不可|无法用|没法用|无法|别去用|别使用|别用|不要用|不需要用|不用|不需要|不必|无需|没必要|跳过|省掉"
    r"|免了|免去|先别|先不|勿|不再|不想|不愿|不打算|没打算|别|不要)\s*(?:再|去|要)?\s*"
    r"(?:"
    # A 支：否定的是**技能动作本身**（`不用找skill了`/`先别顺便找skill了`）。
    # 副词位允许 顺便/另外；必须停在「下一件要干的事」之前，否则
    # `不用找skill了直接帮我审一下代码` 会把「直接帮我审一下代码」一起吃掉。
    r"(?:(?:顺便|另外|再|去|要|马上|赶紧)\s*)*"
    r"(?:找|搜|查找|搜索|有没有|求|推荐|想找|来一?个|弄一?个|搞一?个|装一?个"
    # 窗口必须与 `_VETO["find-skills"]` 的 `{0,30}` 对齐：
    # `不用找一个专门用于分析线上报错日志的 skill 了，直接帮我审代码` 的技能描述有 26 字，
    # {0,24} 收不住会让 systematic-debugging 从描述词里漏出来（agy 第 61 轮第 4 项 4）。
    r"|写|做|建|造)[^，,。；;！!？?\n]{0,30}?"
    # 终止符只认「了/啦/吧 … 接下一件事或标点」、标点、句末三者。
    # 旧写法把 `帮我` 也放进终止前瞻，`不用找能帮我审代码的 skill 了` 于是在
    # 「能帮我」处提前收尾，剩下 `帮我审代码的 skill 了，…` 被当成另一件活（agy 第 60 轮 3e）。
    r"(?=(?:了|啦|吧|哦|呀|嘛|哈)\s*(?=直接|然后|接着|帮我|帮忙|给我|顺便|再|并|而且"
    r"|[，,。；;！!？?]|$)|[，,。；;！!？?]|$)"
    r"|"
    # B 支：否定一个**具体对象**（`skillnet`/`Python`/`/retro`）：只吃一个 token，
    # 且不许把这个 token 里的动词（找/写/做…）吃掉——那会把否定技能动作的那一支搞坏。
    # 逐字符前瞻会截断**对象名内部**的造字：`不用自动构建工具…` 在「建」处停下，
    # 剩 `建工具…` 命中 `_SKILL_MAKE` 被判成造技能（agy 第 60 轮 3d）。
    # 前瞻只约束首字符，其余照吃整个 token；英文/连字符对象里的空格一并吃掉，
    # 否则 `不用 code review，…` 残留 `review` 命中 `_SKILL_WORK`（3c）。
    # 限长必须够长：`systematic-debugging` 20 字，{1,12} 会在 `systematic-d` 处截断，
    # 剩 `ebugging` 让整段剥不掉、找技能句退回完整流程（agy 第 60 轮 3c）。
    # 但光放宽会连请求词一起吃掉（`自动构建工具直接帮我查一下…` 从第 4 个字起就不是对象名了），
    # 所以在「直接/帮我/给我…」这类请求副词前停下（3d）。
    # `不用查资料，找个能审代码的 skill` 里「查」不是找技能动词而是实干动词，
    # 排除它会让 B 支退化、只剩「不用」被剥掉，残留「查资料」让 skill_mode 判不成 find
    # （agy 第 61 轮第 4 项 3）。
    r"(?!找|搜|写|做|建|造|弄|搞|装|来)"
    r"(?:(?!(?:直接|帮我|帮忙|给我|请你|麻烦|然后|接着|以及|还有))"
    r"[^\s，,。；;！!？?\n]){1,32}"
    r"(?:\s+[A-Za-z0-9_.\-]{1,24}){0,2}"
    r"|"
    # C 支：什么都没说（`先别`/`不用` 单独成子句）。
    r""
    r")?\s*(?:了|啦|吧|哦|呀|嘛|哈)?\s*[，,。；;、:：]?\s*")


def _strip_neg_lead(text: str) -> str:
    """剥掉句首的纯否定段，返回剩下的内容（可能为空串）。

    `不用 skillnet，找个…` → `找个…`；`不用 Python 直接帮我审…` → `直接帮我审…`；
    `不用找skill了` → `''`（这句否掉的是找技能这个动作本身，没有剩下的活）。
    """
    _t = (text or "").strip()
    for _ in range(4):
        _m = _NEG_LEAD_SEG.match(_t)
        if not _m or _m.end() == 0:
            break
        _n = _t[_m.end():].strip()
        if _n == _t:
            break
        _t = _n
    return _t


# 「技能子句之后的实干动作」判定用的动作词表（剥完否定段后仍含动作 ⇒ 这个子句是活，
# 说明技能请求之前已有事要做，不能把整句判成纯找技能）。
_SKILL_WORK = re.compile(
    r"debug|review|fix|test|refactor|implement|audit|deploy|migrate|bug|issue"
    r"|排查|修复|审查|审一下|审代码|审这段|改一?下|改写|优化|调优|测试|单测|重构|实现"
    r"|部署|迁移|审计|检查|分析|跑一?下|跑单测|执行|生成|设计|画一?个|写一?个|写个"
    r"|做个|建个|搭个|补个|修个|修(?![改])|简化|精简|整理|梳理|清理|定位|复现|回归|压测"
    # `先查根因，再找个 PPT 技能` 的「查根因」是活；但 `查找 skill` 是找技能，
    # 那一支在 `_SKILL_FIND` 里已经命中、走不到这里。
    # `看下`/`修改`/`搜索`/`查资料` 都是实干动词：漏了它们，
    # `不用 Python，先看下这段代码，再找个能做PPT的 skill` 的第二子句判不成「活」，
    # 整句被当成纯找技能、实干成员被吞（agy 第 60 轮第 2 项 2a-2d）。
    # 原 `查(?:一下|下)?(?:根因…)` 不许动词与宾语之间插词，
    # `查一下这个接口为什么报错` 因此零命中，这里补一条允许中间词的分支。
    r"|看(?:一下|下|这|那)|修改|改成|改这|搜索|检索|查找"
    r"|查[^，,；;。！!？?\n]{0,10}(?:根因|问题|原因|报错|日志|资料|文档|代码|接口|配置|步骤)",
    re.I)


def _skill_free_clauses(q: str) -> list:
    """去掉「找/造技能」那一句之后剩下的实事子句。

    下游判「还有没有别的活」时写死过 `_clauses(...)[1:]`，前提是「技能子句必在下标 0」。
    剥掉否定前置后技能子句会右移到下标 >= 1，那个切片就把技能子句**自己**当成另一件活，
    把 code-review / test-driven-development 一起救活（agy 第 59 轮 #4）。
    判据改为按**内容**剔除：技能子句与纯否定子句都不算活，与它落在第几句无关。
    """
    _cl = [_strip_neg_lead(c.strip()) for c in (_clauses(q, restore=False) or [q])]
    _cl = [c for c in _cl if c]
    # 以「第一个提到技能名词的子句」为界：它和它前面同属技能请求那一段都剔掉，
    # 只留它**之后**的实事子句。`有没有能审代码并且修bug的skill` 被「并且」切成
    # [有没有能审代码, 修bug的skill]，若只剔「命中 _SKILL_FIND 的子句」，
    # 前半段（没有 skill 名词）会被当成另一件活，把 code-review 救活（本轮实测 632/634）。
    _cut = -1
    for _i, _c in enumerate(_cl):
        if re.search(_SKILL_NOUN, _c):
            _cut = _i
            break
    return _cl[_cut + 1:] if _cut >= 0 else _cl[1:]


def _capability_only(clause: str) -> bool:
    """以技能名词收尾的子句是不是**纯能力描述**（不是另一件要干的活）。

    `找个能审代码的 skill` / `修bug的 skill` / `优化一下代码的 skill` 都在描述
    「要找的那个技能能干什么」，本轮并不执行它们（agy 第 60 轮第 4 项 4a/4b/4d）。
    旧判据额外要求 `not _WORKC.search(c)`，而 `审`/`改`/`优化` 本来就在工作动词表里，
    能力描述因此被当成真活、领域成员漏进找技能的流水线。
    唯一必须排除的是「对象就是技能本身」的真活：`顺便帮我debug一下这个skill`。
    """
    _s = (clause or "").strip()
    if not _s:
        return True
    if re.search(r"(?:这个|那个|这段|该|这份|这些|那些)\s*(?:skill|技能)", _s, re.I):
        return False
    # ① 本句以技能名词收尾：`修bug的 skill` / `优化一下代码的 skill`
    if re.search(_SKILL_NOUN + r"[吧呢啊哦呀了嘛哈啦哇吗]?\s*$", _s):
        return True
    # ② 本句是「找技能动词 + 能力情态」：`有没有能审代码` / `有没有能再审一下`。
    #    被逗号或「并且」切开后，能力定语常常不带技能名词（名词留在下一句），
    #    只认 ① 会让这类整句判不成技能请求（agy 第 60 轮 4a/4b/4d）。
    _cap = re.match(r"^(?:请|麻烦|帮我|帮忙|给我)?\s*(?:有没有|有没|能不能)?\s*"
                    r"(?:能|会|可以|可|再)", _s)
    if _cap:
        # 「可以/能 + 帮我 + 动作」是**礼貌请求**，不是能力定语：当成定语删掉，
        # 第二件真活就整段消失（`找个 PPT skill，可以帮我审一下这段代码吗`）
        # （agy 第 61 轮第 3 项，两条复现）。
        if re.search(r"(?:帮我|帮忙|给我|请你|麻烦)", _s[_cap.end():]):
            return False
        return True
    return False


def _skill_object_mode(q: str, qm: str = "") -> str:
    """本轮的请求对象是不是「技能」本身：'find' / 'make' / ''。

    判据是**技能动词之前没有别的活**，而不是「整句只有一个子句」：
      `有没有能审代码并且修bug的skill`   → find（前置为空）
      `先审一下这段代码，顺便找个PPT技能` → ''（前置是实干子句）
      `先建个worktree再找个审代码的skill` → ''（前置是建 worktree）
    不用子句数的理由：同一条句子「并且」被切、「再」不被切，结论就翻转，
    而两者语义完全一样——连接词不是「在不在找技能」的判据（agy 第 54 轮）。
    `_EN_WORK` 也不再参与判定：`is there a skill to review code and fix bugs`
    里的 `and fix` 是能力描述，不是第二件事。
    """

    # 判定必须吃掩码文本：URL/路径里的成员名不是能力，长 URL 还会撑爆 `{0,40}` 窗口
    # （agy 第 50 轮 #1 复现）。
    _mq = _mask_urls(q)[0]
    _mqm = _mask_urls(qm)[0] if qm else qm
    _texts = (_mq, _mqm) if _mqm and _mqm != _mq else (_mq,)

    def _scan(text: str) -> str:
        """在一段文本上跑完整的 find/make 判定（整句与「剥否定后」共用同一套）。"""
        # 造技能动词**直接**修饰技能名词时，动词前面那一截可能只是方式状语
        # （`搜索日志并写一个能分析日志的 skill` / `用搜索结果写个skill`）。
        # 这类整句按 find 判会让 find-skills 与领域成员一起入选，按 '' 判则两者都不受
        # 白名单约束（agy 第 34 轮 R7）。造动词前紧跟能力情态（`找个能做PPT的 skill`）
        # 是被找对象的定语，不在此列。
        for _mm in _SKILL_MAKE.finditer(text):
            _before = text[:_mm.start()]
            if re.search(r"(?:能|会|可以|可)\s*$", _before):
                continue
            if re.search(r"(?:搜|找|查)(?:索|查)?\s*"
                         r"(?:结果|日志|资料|文档|记录|缓存|源码|代码|文件|数据)", _before):
                return "make"
        for _mode, _pat in (("find", _SKILL_FIND), ("make", _SKILL_MAKE)):
            for _m in _pat.finditer(text):
                if not _only_request_prefix(text[:_m.start()]):
                    continue
                # find 支不许**跨过并列词把一个造技能动词吃进来**：
                # `帮我搜索日志并写一个能分析日志的 skill` 里「搜索」的宾语是日志，
                # 真正指向 skill 的是「写一个」；整句按 find 处理会把造技能请求
                # 吞成 FAST_PATH 只派 find-skills（agy 第 60 轮 4f）。
                # 只认「并列词 + 造技能动词」这一形状，`找个能做PPT的 skill` 不受影响
                # （`能` 不是并列词）。
                if _mode == "find":
                    _span = text[_m.start():_m.end()]
                    _mk_in = _SKILL_MAKE.search(_span)
                    if _mk_in and re.search(
                            r"(?:并|再|以及|同时|顺便|然后|接着|[，,；;])[^，,；;]{0,6}$",
                            _span[:_mk_in.start()]):
                        continue
                # make 的动词到技能名词之间不许跨切分点：
                # `建个worktree再找个审代码的skill` 里「建」的宾语是 worktree 不是 skill。
                if _mode == "make":
                    _seg = text[_m.start():_m.end()]
                    _sm = _CLAUSE_SPLIT.search(_seg)
                    # 只有切分点**后面紧跟另一个请求动作**才是「另有活」：
                    # `建个worktree再找个skill` 是两件事；而 `能做代码评审并且自动排查报错的skill`
                    # 里「并且」并列的是能力描述，不许就此把 make 判掉（agy 第 55 轮第 5 项）。
                    # 原代码靠 `_sm and …` 短路保证 _sm 非 None；提到条件外求值时
                    # 必须自己守着，否则 _sm is None 时 .end() 直接 AttributeError。
                    _aft = _seg[_sm.end():].strip() if _sm else ""
                    if _sm and (re.match(
                            r"(?:帮|把|给|找|搜|要|弄|搞|装|来一个|来个|推荐|有没有)", _aft, re.I)
                            or _SKILL_MAKE.search(_aft) or _SKILL_FIND.search(_aft)
                            or re.search(r"(?:排查|debug|审|查|修)[^，。；;,]{0,6}?"
                                         r"(?:这个|那个|我的|这段)\s*(?:skill|技能)", _aft, re.I)):
                        continue
                _tail = (_m.groupdict().get("tail") or "").strip()
                if _tail and not _FILLER_TAIL.match(_tail):
                    continue
                return _mode
        _m = _SKILL_FIND_EN.search(text)
        if _m and _only_request_prefix(text[:_m.start()]):
            _tail_en = _m.groupdict().get("tail") or ""
            # tail 里若还接了第二件事，`_clauses` 已先把它切开（逗号/句号/then 都在
            # `_CLAUSE_SPLIT` 里），所以这里拿到的就是子句内的能力定语。再按「第一段」
            # 切一次的写法经变异 M152-8a 证实冗余（删掉不改变任何用例结果）。
            if not _EN_WORK.search(_EN_ABILITY.sub(" ", _tail_en)):
                return "find"
        return ""

    for text in _texts:
        _r = _scan(text)
        if _r:
            return _r
    # 否定前置不算「另一件活」：`不用 skillnet，找个能审代码的skill` 的整句前缀里
    # 只有「否定某样东西」，于是整句判定把它当成「前面有活」而漏判 find、
    # 落回完整流程并把 code-review 一起放出来（agy 第 57 轮 #2）。
    # 剥掉否定段后复用**同一套**判定（含英文支与 make 支）——自己另写一套只覆盖
    # 中文 find 的分支会漏掉英文找技能与造技能（agy 第 59 轮建议 1）。
    for text in _texts:
        _stripped = _strip_neg_lead(text)
        if _stripped and _stripped != text:
            _r = _scan(_stripped)
            if _r:
                return _r
    # 整句失败后逐子句兜底（`有没有能做代码评审的skill，顺便帮我建个worktree` 的第一子句
    # 就是完整找技能句，只是 `$` 锚被后半句挡掉了）。逐子句同样先剥纯否定段：
    #   剥完为空（`不用 skillnet` / `不用找skill了`）⇒ 否掉的是某样东西，不是活，跳过；
    #   剥完仍含实干动作（`直接帮我审一下这段代码`）⇒ 技能请求**之前已有活**，判 ''。
    # 「找动词 + 能力定语 + 的 skill」被逗号/并且切开时，找动词与技能名词分落两句，
    # 逐子句判定两边都落空：`有没有能审代码并且修bug的 skill，顺便帮我建个 worktree`
    # 因此既判不成 find（领域成员不被抑制）、又靠 `_clause_lost_member` 升档，
    # 于是 code-review/ponytail/systematic-debugging 全部漏进流水线（agy 第 60 轮 4a/4b/4d）。
    # 判据：**首句**带找技能动词，且技能名词之前的每一句都是能力定语。
    # 必须放在逐子句循环**之前**：循环里任何一句的「有活」都会提前 return ""，
    # 让这条规则轮不到执行（4a 实测）。
    _cls2 = [_strip_neg_lead(c.strip()) for c in (_clauses(q, restore=False) or [q])]
    _last_noun = -1
    for _i2, _c2 in enumerate(_cls2):
        if re.search(_SKILL_NOUN, _c2):
            _last_noun = _i2
            break
    if (_last_noun > 0
            and _SKILL_VERB_LEAD.match(_cls2[0])
            and all(_capability_only(_cls2[_i2]) for _i2 in range(_last_noun))):
        return "find"
    for _c in _clauses(q, restore=False):
        _rest = _strip_neg_lead(_c.strip())
        if not _rest:
            continue
        _mf, _mk = _SKILL_FIND.search(_rest), _SKILL_MAKE.search(_rest)
        # 英文找技能句在整句判定里已支持，逐子句兜底却只认中文词表，技能子句右移后
        # 就整段落空（agy 第 34 轮 R8）。
        if not _mf:
            _mf = _SKILL_FIND_EN.search(_rest)
        if not _mf and not _mk:
            if _SKILL_WORK.search(_rest):
                return ""
            continue
        # 按**位置**判：`有没有能做代码评审的skill` 里「找」在前、「做」是能力定语，
        # 只判 make 是否命中会把它误判成造技能。
        _m0 = _mf if (_mf and (not _mk or _mf.start() <= _mk.start())) else _mk
        _mode0 = "find" if _m0 is _mf else "make"
        if not _only_request_prefix(_rest[:_m0.start()]):
            return ""
        # 和整句一样要过 tail：`找个 debug skill 修报错` 的尾巴是真活，不能算纯找技能，
        # 否则极速档只留 find-skills，排障那半句整段消失（既有判据）。
        _tail0 = (_m0.groupdict().get("tail") or "").strip()
        # 英文能力定语（`find a skill for code review`）不是语气词尾巴，`_FILLER_TAIL`
        # 必然判失败 → 整个技能子句落空、领域成员泄漏进流水线（agy 第 34 轮 R8
        # 的句号变体：`find a skill for code review。顺便帮我建个 worktree`）。
        # 子句内 tail 不需要再切第二件事（`_clauses` 已切，变异 M152-8b 证实冗余）。
        if _mode0 == "find" and re.match(r"(?i)^\s*(?:for|to|that|which)\b", _tail0):
            if not _EN_WORK.search(_EN_ABILITY.sub(" ", _tail0)):
                return _mode0
        if _tail0 and not _FILLER_TAIL.match(_tail0):
            return ""
        return _mode0
    return ""


def _skill_clause_present(q: str, qm: str = "") -> bool:
    """句子里**是否存在**找/造技能的子句（不论整句是否只干这件事）。

    必须逐子句测：三个模式的尾巴都锚 `$`，拿整句测只有在「技能名词正好在句末」时
    才成立，而这里要判的恰恰是「技能子句不在句末」的复合请求。
    """
    texts = (q, qm) if qm and qm != q else (q,)
    for _t in texts:
        for _c in (_clauses(_t, restore=False) or [_t]):
            if any(_p.search(_c) for _p in (_SKILL_FIND, _SKILL_FIND_EN, _SKILL_MAKE)):
                return True
    return False


def _micro_clause_present(q: str, qm: str = "") -> bool:
    """是否存在「单件微任务」子句，且整句已被切成 2 段以上实事子句。

    `帮我建个worktree顺手帮我查下线上接口500报错` 已被「顺手」切成两个实事子句，
    但升档条件只认「找/造技能子句」，于是极速档按最长命中只留 using-git-worktrees，
    排障那半句被丢掉（agy 第 44 轮第 5 项末条）。
    """
    if len(_clauses(q, restore=False) or [q]) < 2 or not _multi_task(q):
        return False
    _qm = qm or _match_text(q)
    # 候选也必须从掩码文本里取：否则 URL/路径里的成员名会被当成「整句选中的人」，
    # 与掩码后的子句集合不等，凭空升档（agy 第 51 轮 #6）。
    _whole = _best_in(_mask_urls(q)[0], q, _qm)
    for _t in ((q, _qm) if _qm and _qm != q else (q,)):
        for _c in (_clauses(_t, restore=False) or [_t]):
            if any(re.search(_p, _c, re.I) for _p in MICRO_TASK_PATTERNS):
                # 微任务子句必须指向**另一个成员**才算「另有活」。
                # `帮我看下这段代码，为什么报错!` 里「看下这段代码」与「为什么报错」是同一件事的
                # 两种说法，整句只该派 systematic-debugging（agy 第 47 轮第 6 项）。
                # 用**命中集合**而不是最长命中：`看下这段代码，顺便审一下这段代码安全吗`
                # 里后子句同时命中 code-review 与 security，只比最长会把 security 遮蔽掉
                # （agy 第 48 轮第 4 项）。
                _ms = _all_in(_c)
                if _ms and _ms != ({_whole} if _whole else set()):
                    return True
    return False


_MAKE_CAP = re.compile(
    r"(?:也?能|也?可以|会|可)\s*"
    r"(?:审|查|修|写|做|看|排查|分析|生成|梳理|评估|设计|重构|测|跑|改|优化|简化|扫描|验证|回答)")
_MAKE_VERB_TAIL = re.compile(
    r"(?:写|做|造|创建|编写|生成|搭|搞|弄)[^，,；;。！!？?\n]{0,8}$")
_MAKE_EXTRA_DEMO = re.compile(
    r"(?:这段|这个|这份|这篇|此处|上述|刚才|上面|该(?:文件|代码|模块|函数|函数))")
# 造技能句里的「另一件事」也可以只**指向具体工程对象**（`写个 skill，顺便帮我建个
# git worktree` / `顺便排查一下线上500报错`），这类没有指示词却有明确宾语与工作动词。
# 只收具体工程名词：`顺便优化一下` 这种无对象的收尾请求仍被挡在外面，避免把泛泛的
# 请求拉成第二件活（agy 第 34 轮 R4）。
_MAKE_EXTRA_NOUN = re.compile(
    r"worktree|分支|线上|报错|日志|接口|数据库|部署|合并|提交|单测|测试|重构|性能|复杂度"
    r"|依赖|配置|迁移|回归|用例|prompt|schema|sql", re.I)

def _make_extra_members(q: str, qm: str = "") -> frozenset:
    """make 模式下，**技能子句之外**那些实干子句命中的成员。

    `写个 skill 顺便审一下这段代码` 是两件事（造技能 + 代码评审），但 make 模式只放行
    `_SKILL_MAKE_OK` 白名单，代码评审那半句整段消失（agy 第 62 轮 1b）。

    只收同时满足四条的**后续**子句（按句序扫描，遇到能力描述即整段截止）：
      ① 不含技能名词——含了就还是在说这个技能本身；
      ② 不是能力描述（`能审这段代码` / `可以分析日志`）：它描述的是「要造的那个技能会做什么」，
         而且一旦出现，后面并列的子句通常仍在描述能力，所以从这里起停止收集；
      ③ 不在造技能（`写一个…`）：那是 make 请求本身；
      ④ 指向具体对象（`这段/这个/该文件` 这类指示词）。
    ②是过抑制反面的关键、④是过放行的反面：`帮我写一个能审这段代码并且修bug的skill` 曾把
    能力描述收成真活、连 writing-for-agents 一起挤掉（agy 第 63 轮必须修项 1，四句复现）。
    """
    if not _multi_task(q):
        return frozenset()
    _qm = qm or _match_text(q)
    _out = set()
    for _t in ((q, _qm) if _qm and _qm != q else (q,)):
        _cap_stop = False
        for _c in (_clauses(_t, restore=False) or [_t]):
            _s = _strip_neg_lead(_c.strip())
            if not _s:
                continue
            if re.search(_SKILL_NOUN, _s):
                continue
            if _MAKE_CAP.search(_s):
                _cap_stop = True
                continue
            if _cap_stop:
                continue
            if _MAKE_VERB_TAIL.search(_s):
                continue
            if _NOT_A_TASK.match(_squash_ph(_s)):
                continue
            if not _MAKE_EXTRA_DEMO.search(_s) and not (
                    _MAKE_EXTRA_NOUN.search(_s)
                    and re.search(r"(?:建|创建|搭|加|开|起|跑|执行|排查|调试|审|改|修|重构"
                                  r"|测试|部署|合并|提交|写|补|迁移|优化|看|查|读|分析)", _s)):
                continue
            _out |= (_all_in(_s) or set())
    return frozenset(_out)


def _make_fallback_member(q: str = ""):
    """「造一个技能」零命中时的兜底：造 skill 本质是写一份给 agent 读的说明书。

    第 41 轮实测：`帮我写一个能自动分析报错日志的 skill` 在 make 档下，
    领域成员被正确压掉之后没有任何成员接住，调用方只看到 pipeline 只剩流程基座。

    `清单/列表/市场/商店/仓库` 是整理清单、不是造一个技能：让兜底接管会绕过
    writing-for-agents 自己的负向前瞻（agy 第 55 轮第 6 项）。
    """
    if re.search(r"(?:清单|列表|市场|商店|仓库)", q or ""):
        return None
    for _n, _l, _c, _m, _p, _s in get_all_members():
        if _n == "writing-for-agents":
            return _selection(_n, _l, _c, _s, _m,
                              "造技能=写给 agent 读的说明书（未命中更贴切成员时的兜底）")
    return None


def _vetoed(name: str, q: str, qm: str = "") -> bool:
    """命中后按上下文否决。

    否决与救命必须**合并在原文+归一文本上**判，不能逐文本独立判：
    `表格的git冲突怎么办` 里非难词「表格」命中原文，而救命词 `\bgit\b` 只有在
    插过空格的归一文本里才有词界 —— 逐文本判定会把这句判成「非 git 冲突」，
    整条被挡在合并冲突流程外（AGY 第 32 轮实测 3 例全被误杀）。
    语义：任一文本命中救命词 => 不否决；否则只要任一文本命中非难词 => 否决。
    """
    rule = _VETO.get(name)
    if not rule:
        return False
    # 显式 `/name`、`@name` 点单优先于**领域歧义**否决：`用 /ponytail 写个脚本处理 utf-8
    # 字符编码转换` 里的「编码」不是不用它的理由（agy 第 61 轮第 6 项 6j/6k/6l）。
    # 用户自己的否决（`不用 /X`）仍由 `_name_vetoed` 与本函数后续分支处理，不放行。
    # 先做**子串预筛**：_vetoed 会被每个成员的每个子句调用，直接跑 _name_hit/_name_vetoed
    # 会把整套判据拖慢数倍（本轮实测）。子串是点名的超集，预筛不改变语义。
    _ex_txt = ((q or "") + "\x00" + (qm or ""))
    if "/" in _ex_txt or "@" in _ex_txt:
        if (_name_hit(name, q or "", qm or "", bare=False) is not None
                and not _name_vetoed(name, q or "", qm or "")):
            return False
    # find-skills 的否决语义是「用户要用 skillnet，所以别再找技能了」。一旦 skillnet
    # 自己已被按名否决（`不用 /skillnet 找个做PPT的skill`），这条否决就没有前提了，
    # 继续否定只会让整句落空（agy 第 55 轮 High #3 自否）。
    if name == "find-skills" and _name_vetoed("skillnet", q, qm):
        # 该成员的否决前提是「用户要用 skillnet」。skillnet 自己被按名否决后，依赖
        # 「skillnet」的两支不该再命中；但**独立的「别找 skill 了」仍须生效**——旧实现
        # 整条放行，`不用 skillnet，也别找 skill 了` 照样派出 find-skills 并抢占头条
        # （agy 第 34 轮 R2）。因此只把 skillnet 这个词中性化，再照常跑否决判定。
        q = re.sub(r"\bskillnet\b", "skilltool", q or "", flags=re.I)
        qm = re.sub(r"\bskillnet\b", "skilltool", qm or "", flags=re.I) if qm else qm
    non, req = rule
    # 救命不得救**开头就显式否定**的句子：`不要 review，直接帮我审一下这段代码有没有
    # 可能报错` 里救命片段属于后半句，开头的否定仍然有效（agy 第 61 轮第 6 项 6b）。
    # 放在 Python 层而不是写进救命正则：与 `\A` 组合后难以置信（实测各部分单独匹配、
    # 合起来不匹配）。
    if name == "code-review" and re.search(
            r"\A[^，,；;。！!？?\n]{0,12}(?:不要|不用|别|不需要|不必|无需|跳过|省掉)"
            r"[^，,；;。！!？?\n]{0,8}(?:review|评审)", q or ""):
        req = None
    # URL/路径里的词不是本轮意图：`帮我用 code-review 看下 https://a.co/x?err=报错`
    # 曾因 URL 里的「报错」被否决成排障（agy 第 50 轮 #6b）。
    _q_m = _mask_urls(q)[0]
    _qm_m = _mask_urls(qm)[0] if qm else qm
    texts = [_q_m, _qm_m] if _qm_m and _qm_m != _q_m else [_q_m]
    # 安全类提问交给安全成员回答：让位条件是**安全成员自己也命中**同一文本，
    # 而不是句中出现某个安全词。`审一下这段代码有没有可能存在 SQL 注入` 里安全成员
    # 不命中（它的词表不收裸 `注入`），若按词表让位就会把 code-review 否掉又不补人，
    # 直接掉成空流水线（agy 第 63 轮必须修项 2）。同一个理由也保住了「`修注入的PR`」
    # 这类定语豁免：定语句子里安全成员不命中，救命照旧生效。
    if name == "code-review" and req is not None and _SEC_HINT.search(_ex_txt):
        # `审一下这段代码有没有可能信息泄露` 是**代码评审问隐患**，不是安全审计委托：
        # 让位会把用户要的评审整段拿掉（r64 六句护栏，agy 第 63 轮必须修项 2）。
        # 只在句子不是这种评审形态时才让位。
        _review_form = re.search(r"(?:审|review|评审)[^，,；;。！!？?\n]{0,10}代码", _q_m)
        # 只有「审代码 + 泄露类弱词」才不让位（r64 六句护栏要 code-review）；
        # 「审代码 + 漏洞/注入」是货真价实的安全审计委托，仍让给安全成员（r63 安全优先）。
        _weak_sec = re.search(r"(?:信息|数据|内存|凭据|密码)?泄露", _q_m)
        _review_form = _review_form if _weak_sec else None
        _sp = _member_pat("security-best-practices")
        if (not _review_form) and _sp is not None and any(
                _search(_sp, t, _match_text(t)) for t in texts):
            req = None
    if not any(non.search(t) for t in texts):
        return False
    if req is not None:
        # 救命词若**完全落在否决片段之内**，它救的就是被否定的那个对象，不算救命：
        # `别用TDD了` 的否决片段是「别用TDD」，而裸 `\btdd\b` 在这里也命中，
        # 于是「别用」被自己的对象救活（agy 第 45 轮 A8 ③）。
        # 必须用「完全包含」而不是「靠近」：`表格的git冲突怎么办` 的否决片段是「表格」，
        # 救命词「git」在它之后、不在其中，仍算救命（AGY 第 32 轮 3 例不能退化）。
        # 必须遍历**每一个**否决片段：句子里常有多个（先「别跑了」再「别用TDD」），
        # 旧实现只看第一个，第二个片段里的 `TDD` 不在第一个片段内就被判成合法救命，
        # 于是 `别跑了，别用TDD了，直接改代码` 仍派 test-driven-development
        # （agy 第 46 轮第 5 项）。
        # 但**跨文本**仍是「任一文本被完全救活即放行」：原文与归一文本的救命能力不同
        # （`表格的git冲突怎么办` 里 `\bgit\b` 只在归一后的「表格的 git 冲突」成立），
        # 若改成「任一文本没救就否决」，中英直连的句子会整批被误杀。
        _any_hit = False
        for t in texts:
            _mns = list(non.finditer(t))
            if not _mns:
                continue
            _any_hit = True
            _all_saved = True
            _spans = [(m.start(), m.end()) for m in _mns]
            _reqs = list(req.finditer(t))
            for mn in _mns:
                # 该片段内若存在「落在**所有**否决片段之外」的救命词，才算这一片段被救。
                # 只看「当前片段之外」会让两个被否定的片段互相救活（agy 第 47 轮第 1 项）。
                if not any(not any(s <= mr.start() and mr.end() <= e for s, e in _spans)
                           for mr in _reqs):
                    _all_saved = False
                    break
            if _all_saved:
                return False
        return _any_hit
    return True


STAGE_ORDER = {
    "pre-flight": 0,
    "coordination": 1,
    "manage": 2,
    "acquire": 3,
    "understand": 4,
    "clarify": 5,
    "design": 6,
    "implement": 7,
    "verify": 8,
    "handoff": 9,
    "persona": 10
}

PERSONA_OFF = re.compile(r"/gf\s+off|/caveman\s+off|normal mode|be serious|退出.{0,2}(女友|洞穴人|人格)|正常模式", re.I)

# 「退出某个人格」必须**按成员**判定。全局布尔会把 `/gf off，用 /caveman` 里的 caveman
# 一起排除，头条还会回落到刚被退出的那个成员（agy 第 49 轮 M-4 两条反例）。
# 变异 V18 证实：`退出.{0,2}女友` 已能覆盖「退出女朋友模式」，中文明名支是双重保险。
_PERSONA_GF_OFF = re.compile(
    r"/gf\s+off|/talk-like-girlfriend\s+off|normal mode|be serious|正常模式"
    r"|(?:退出|关闭|关掉|停用|解除|取消)\s*[/@]?\s*(?:gf|talk-like-girlfriend|女朋友|女友)"
    r"|(?:退出|关闭|关掉|停用|解除|取消)\s*(?:女朋友|女友)\s*模式"
    r"|stop\s+(?:gf|girlfriend)(?:\s+mode)?"
    r"|(?:不用|不要用|别用|不再用)\s*[/@]?\s*(?:gf|girlfriend(?:\s+mode)?|女朋友(?:模式|语气|说话)?|女友(?:模式|语气|说话)?)"
    # `别再当我女朋友了` 这种「别再当…」是身份关系的退出，不是否定某个动作
    # （agy 第 52 轮建议 #2 实测漏出）。
    r"|(?:别|不要)再当[^，,；;。！!？?\n]{0,6}(?:女朋友|女友|gf)"
    r"|退出.{0,2}女友", re.I)
_PERSONA_CAVEMAN_OFF = re.compile(
    r"/caveman\s+off"
    r"|(?:退出|关闭|关掉|停用|解除|取消)\s*[/@]?\s*caveman"
    r"|(?:退出|关闭|关掉|停用|解除|取消)\s*洞穴人\s*模式"
    r"|stop\s+caveman"
    r"|(?:不用|不要用|别用|不再用)\s*[/@]?\s*洞穴人(?:\s*模式)?"
    # 「极简模式」是 caveman 的中文别名，此前不在词表里（agy 第 52 轮建议 #2）。
    r"|(?:不用|不要用|别用|不再用|退出|关闭|关掉|停用|解除|取消)\s*[/@]?\s*(?:极简|极简主义|简洁|简短|压缩)(?:主义)?\s*模式"
    r"|退出.{0,2}洞穴人", re.I)


def _persona_off_members(q: str) -> frozenset:
    """本句显式退出的人格成员名集合（未退出则为空集）。"""
    # URL 里的 `/退出女友` 不是人格动作（agy 第 53 轮问题 4 第三例）。
    q = _mask_urls(q or "")[0]
    out = set()
    if _PERSONA_GF_OFF.search(q or ""):
        out.add("talk-like-girlfriend")
    if _PERSONA_CAVEMAN_OFF.search(q or ""):
        out.add("caveman")
    return frozenset(out)

# 轻量/微小任务判别特征
MICRO_TASK_PATTERNS = [
    r"^(查|看|找|列出|解释|说明|翻译|打印|echo|cat|ls|pwd|status|git status)",
    r"(怎么用|是什么|为什么|啥意思|如何配置|参数是什么)",
    r"(改一下(文案|注释|路径|常量|变量名|端口))",
    r"(只看|仅需|简单看一下|一句话|快速看下)",
    # 单件工具操作：建/看/删 worktree 只是一条命令，拉整套 SDLC 反而浪费。
    # 但**不能**把裸 `worktree` 当轻量特征：那样「新建 worktree 并重构整个认证系统」
    # 也会被判成极速通道，只派一个成员（实测 36 字的工程任务被截断）。
    r"(建|创建|开|新建|加|删|删掉|移除|用|在).{0,8}worktree",
    # 纯「挑技能 / 整理记忆」没有代码改造意图，长度一过 18 字就拉整套 SDLC 是浪费
    # （实测 17 字走极速、加两个礼貌字就变完整流程）
    r"(找|搜|寻|评估|对比|推荐|弄|搞|装|来一个|来个|有没有|求|需要一个|想要一?个)"
    r".{0,20}(技能|skill)",
    # 英文同形请求也属轻量：`不用 skillnet, find a skill for code review` 走完整流程
    # 会多派 using-superpowers / nm-skills，与中文同义句（极速档）不一致。
    r"(?:find|search|look\s+for|is\s+there|recommend|i\s+need)\b[^。；;]{0,30}\bskills?\b",
    r"(整理|梳理|清理|合并|去重).{0,10}记忆",
]

# 中大型工程特征词：必须优先于「短 = 轻量」的字数判定
COMPLEX_TASK_PATTERNS = (
    r"重构|架构|搭建|全流程|端到端|渗透测试|红队|安全测试|所有漏洞|全部代码"
    r"|整个.{0,8}(认证|系统|服务|模块|流程|接口|改造|功能|权限|后台)|系统设计"
    r"|(开发|新增|新建|实现).{0,6}(系统|平台|服务|模块)"
    # `完整X功能/后台` 是成体系需求而不是微改：`做一个完整的电商后台`、
    # `写个完整的用户权限校验和单点登录功能` 曾都落进极速档（agy 第 61 轮第 7 项）。
    r"|完整[^，,；;。！!？?\n]{0,20}(?:后台|功能|模块|接口|权限|系统|流程)"
)


def classify_task_tier(query: str, explicit_mode: str = "auto") -> Tuple[str, str]:
    """
    判断任务属于 FAST_PATH 还是 FULL_SDLC
    """
    if explicit_mode == "fast":
        return "FAST_PATH", "用户显式指定 --mode fast 极速通道"
    if explicit_mode == "full":
        return "FULL_SDLC", "用户显式指定 --mode full 全流程通道"

    # 字数与特征词都要在**掩码后**的文本上判：URL 文本会把 14 字变成 35 字，
    # 同一句话带不带链接被判成两个档位（agy 第 54 轮缺陷 #4 前两例）。
    q_strip = _strip_lead_filler(
        re.sub(r"\x00U\d+\x00", "", _mask_urls(query or "")[0]).strip())
    # 计长前先剔除「否定 + 点名成员」片段：`这次先别用 /retro，直接修bug` 与
    # `不用 /retro，直接修bug` 是同一件事，只因为多了状语就跨过 18 字阈值、从极速档
    # 升到完整流程（agy 第 34 轮 R9 报的现象；真正的原因在字数，不在否决顺序）。
    q_strip = re.sub(
        r"(?:最好|这次|本次|这轮|这回|暂时|先|再|也|就)?"
        r"(?:别|不要|不用|不需要|不必|无需|没必要|跳过|省掉|先别|先不|勿)"
        r"[^，,；;。！!？?\n]{0,8}[/@][A-Za-z][A-Za-z0-9_-]{1,}", "", q_strip)
    # 规则 0: 中大型工程特征词优先于「短 = 轻量」的字数判定。
    # 实测反例：`新建一个worktree并在里面重构整个认证系统、搭建新架构和全流程测试`
    # 因命中 worktree 微任务模式被截断成 FAST_PATH，只派 using-git-worktrees 一个成员。
    if re.search(COMPLEX_TASK_PATTERNS, q_strip):
        return "FULL_SDLC", "含中大型工程特征词（重构/架构/系统/全流程…），不走轻量通道"

    # 规则 1: 文本长度非常简短且未包含复杂开发动词
    if len(q_strip) <= 18:
        if not re.search(r"开发|重构|架构|搭建|系统|渗透|红队|安全测试|全流程", q_strip):
            return "FAST_PATH", "短指令且无宏大架构动词，自动进入极速模式以节省 Token"

    # 规则 2: 命中轻量查询/单行微改特征
    for p in MICRO_TASK_PATTERNS:
        if not re.search(p, q_strip, re.I):
            continue
        # worktree 只是「在哪儿做」，不是「做什么」：句子里另有实现动词时不能截成单技能
        # （`在一个新建的 worktree 里完成整个支付接口的限流和幂等改造`，agy 第 61 轮 7a/7b）。
        if "worktree" in p and re.search(
                r"完成|实现|改造|校验|限流|幂等|重构", q_strip):
            continue
        return "FAST_PATH", f"匹配轻量微小任务模式 '{p}'，跳过前置仪式直接直达"

    # 规则 3: 默认走向完整流程
    return "FULL_SDLC", "综合判定为中大型工程任务，拉起标准 SDLC 生命周期流水线"


def resolve_member_path(name: str) -> Tuple[Optional[Path], str]:
    return (_ACTIVE_CATALOG.get() or _RequestCatalog()).resolve(name)


def get_custom_private_members() -> List[Member]:
    return list((_ACTIVE_CATALOG.get() or _RequestCatalog()).custom)


def get_all_members() -> List[Member]:
    return list(MEMBERS) + get_custom_private_members()


@lru_cache(maxsize=512)
def _literal_name(name: str):
    """只缓存成员名，按与点名相同的 Unicode 忽略大小写规则预筛。"""
    return re.compile(re.escape(name), re.I)


def _mentions(name: str, q: str, qm: str) -> bool:
    pat = _literal_name(name)
    return bool(pat.search(q or "") or (qm and qm != q and pat.search(qm)))


def _name_hit(name: str, q: str, qm: str, bare: bool = True):
    r"""成员名自身被「点名」时返回 match，否则 None。

    两条可达性要求（agy 第 45 轮第 4 项实证过缺口）：
      ① `/<name>`、`@<name>` 任意长度都算点名——用户按名字点单必须能派到它自己；
      ② 裸提及只认「可辨识的名字」（含连字符或长度 ≥10），否则 research / wizard
         这类常用词会把普通叙述句抢成该成员。

    **边界必须双向收紧**（agy 第 46/47 轮：只写右边界时，路径/URL/正则/邮箱/查询串
    全被当成点名；`\w` 又会把汉字算进单词字符，让 `用/retro` 反而不命中）：
      · 用 **ASCII 单词类** `[A-Za-z0-9_]` 而不是 `\w`——`\w` 含汉字，
        `用/retro`、`使用@retro写个小工具` 会被左边判成「贴着单词」而漏掉；
      · 左右都排斥「路径/URL/正则/查询串」会出现的字符：
        `. / \ ? & = # ~ ^ $ % + - :`；右边额外排斥字母数字与 `_`；
      · 合法的点单形态因此在：句首、空白后、标点后（`：`、`，`、`（`）、
        以及紧跟汉字或中文标点（`用/retro`、`/retro：帮我复盘`）。
    名字都是 [a-z0-9-]，可直接进正则。
    """
    if not _mentions(name, q, qm):
        return None
    wordish = r"A-Za-z0-9_"
    # `@` 也放进 left：裸名分支若允许 `@` 前缀，`user@code-review` 会把邮箱域名读成点单
    # （agy 第 48 轮 2.1-B）。`@name` 形态不受影响——它的 `@` 前通常是空白/句首。
    left = r"(?<![" + wordish + r"./\\?&=#~^$%+:\-@])"
    # 右边界分两段：普通路径/查询字符无条件排斥；`.` 与 `?` 只在**紧跟单词字符**时排斥，
    # 否则英文句末的 `/name.`、`/name?` 会整段失效（agy 第 48 轮 2.1-B 给了四条反例）。
    right = (r"(?![" + wordish + r"/\\&=#~^$%+-])(?!\.[" + wordish + r"])"
             r"(?!\?[" + wordish + r"])(?!:[A-Za-z0-9])")
    pat_slash = left + r"[/@]" + re.escape(name) + right
    # 「类似 /code-review 的 skill」「有没有能替代 /caveman 的 skill」里，被点名的成员是
    # **参照对象**，不是本轮要执行的口令——照旧算点名会以 rank 3 挤掉 find-skills
    # （agy 第 60 轮第 8 项）。只认紧邻（≤6 字）的参照语。
    # 只认 `类似/相似/像/差不多`：它们是「找类似的」；`替代/代替` 两可
    # （成员契约 C20b 要求 `能代替 /CAVEMAN 的 skill` 仍派 caveman），不纳入。
    ref = re.compile(r"(?:类似|相似|像|差不多)[^，,；;。！!？?\n]{0,6}$")
    # 后置形态（`有没有跟 /code-review 类似的 skill`）同样是「找类似的」，算参照不算点单
    # （agy 第 61 轮第 6 项 6h/6i）。
    ref_after = re.compile(r"^\s*(?:类似|相似|差不多)")
    for t in (q, qm):
        m = re.search(pat_slash, t, re.I)
        if m:
            if ref.search(t[:m.start()]) or ref_after.match(t[m.end():]):
                continue
            return m
    if bare and ("-" in name or len(name) >= 10):
        pat_bare = left + re.escape(name) + right
        for t in (q, qm):
            m = re.search(pat_bare, t, re.I)
            if m:
                return m
    return None


def _distinct_named(q: str, names) -> List[str]:
    """句中出现过的成员名，**按长度降序去重叠**。

    三个必须守住的点（agy 第 51 轮 #4 各给了反例）：
      · 必须吃**掩码**文本：路径/URL 里的成员名不是第二个成员；
      · 必须带左边界：`xcode-review` 这种粘连不算；
      · 同一成员出现多次时要**全部登记 span** 再 `break` 出内层循环：
        只登记第一次会让第二次里的子串成员（`requesting-code-review` 的
        `code-review`）被数成第二个成员。
    """
    out: List[str] = []
    taken = []
    _q = _mask_urls(q)[0]
    # 文件名与邮箱里的成员名不是「第二个成员」：`retro.py`、`user@retro`
    # （agy 第 52 轮建议 #3）。两类都先压成占位符再扫，否则
    # `对比 code-review.py 和 /retro` 会把文件名数成第二个成员、
    # 把 primary_focus 顶掉。
    _q = re.sub(r"[A-Za-z0-9_.\-]+@[A-Za-z0-9_.\-]+", "\x02", _q)
    _q = re.sub(r"(?<![A-Za-z0-9_\-])[A-Za-z0-9_.\-]+\.[A-Za-z0-9]{1,5}(?![A-Za-z0-9])",
                "\x02", _q)
    for _n in sorted(set(names), key=len, reverse=True):
        if not _literal_name(_n).search(_q):
            continue
        _hit_this = False
        # 同一成员必须扫完所有出现；内层 `break` 是**冗余**的（变异 M4 证实：
        # 左边界 `(?<![A-Za-z0-9_-])` 已独立挡住长名内部的子串名），
        # 保留不放是为了左边界将来放宽时不至于回退成「只登记第一处」。
        for _mm in re.finditer(r"(?<![A-Za-z0-9_-])" + re.escape(_n)
                               + r"(?![A-Za-z0-9_-])", _q, re.I):
            _s0, _e0 = _mm.span()
            if any(not (_e0 <= a or _s0 >= b) for a, b in taken):
                continue
            taken.append((_s0, _e0))
            _hit_this = True
        if _hit_this:
            out.append(_n)
    return out


# 用户明确要求单人或串行处理时，后面描述的“并行任务”只是任务内容。
# 这类意图只用于筛选推荐，不授权创建代理。
_PARALLEL_OFF = re.compile(
    r"(?:不用|不使用|不要|不必|不需要|不许|不准|不想|不愿|不希望|不打算|无需|先别|先不|禁止|请勿|停止|取消|(?<![分特识])别)"
    r"\s*(?:(?:再|真的|帮我|给我|用|开|让|派|其他|启用|使用|采用|启动|安排|拆成|分成|派出)\s*){0,4}"
    r"(?:[二两三四五六七八九十几多0-9]+\s*(?:个|路|组|名|位)?\s*)?(?:并行|并发|同时|分头|子?代理|AI\s*助手|agents?|parallel\b)"
    r"|(?:不要|不用|先别|先不|暂不)(?:实际|真的)?执行(?=\s*(?:[，,；;。！!？?\n]|$))"
    r"|(?<!\d)(?:1|一|单)\s*(?:(?:个|名|位)\s*)?(?:子?代理|agent|AI\s*助手)\s*(?:执行|处理|做|完成|并行|并发)"
    r"|\b(?:(?:only|just)\s+(?:one|1|a\s+single)\s+agent|(?:one|1|single)\s+agent\s+only)\b"
    r"|(?:单人|独自|单独|你自己|一个人|一个代理|单个代理|单代理|串行|按顺序|只由你|仅由你)"
    r"\s*(?:来|独立)?\s*(?:做|完成|执行|处理|推进|模式)"
    r"|(?<!\d)(?:1|一|单)\s*路\s*(?:并发|并行)"
    r"|\b(?:do\s+not|don['’]t|never|skip|avoid|without|no)\b(?:\s+[a-z0-9]+){0,3}\s+"
    r"[/@]?(?:parallel|dispatching-parallel-agents|agents?)\b", re.I)


def _name_vetoed(name: str, q: str, qm: str) -> bool:
    """「不用 <name>」「别用 /<name>」这类显式否定必须能压住按名点单。

    `_VETO` 是按成员的意图短语写的，覆盖不到每一个成员名（agy 第 46 轮第 2 项：
    `不用 find-skills，直接写代码` 仍派了 find-skills）。

    这里的关键是**只认否定词直接作用在名字上**，中间不允许塞动词：
      · `不用 find-skills` / `不用 /retro` / `不用给我派 find-skills` → 否决
      · `不用改 playwright 配置` / `别改 code-review 规则` / `不用写 research 文档`
        → 不是否决（否定的是「改/写」这件事，后半句还在正常用它）——
        agy 第 47 轮第 2 项给了这三条实测误杀。
    因此中间只允许一小撮「连接成分」（用/再/给我/帮我/派给/继续…），不许用 `.{0,N}`。
    """
    if name == "dispatching-parallel-agents" and _PARALLEL_OFF.search(qm or _mask_urls(q)[0]):
        return True
    if not _mentions(name, q, qm):
        return False
    # 否定词分两档（agy 第 48 轮 2.2）：
    #   · strong = 本身不含歧义的多字否定，前面是什么字都不影响语义（先不用 / 不再用）；
    #   · weak   = `别`/`停止`/`禁止`/`勿`/`不许`，它们常常是别的词的尾字
    #     （特**别**用、分**别**用、识**别**、服务停**止**），必须要求前面不是汉字。
    # `不想/不愿/不打算/没打算` 是明确的否定意愿，与 `不用` 同级（agy 第 60 轮第 6 项：
    # `我不想用 skillnet 找技能` 曾仍派 skillnet）。
    # 跨行拼接必须留在括号里：`x = r"a"\n r"b"` 的第二行是一个新的表达式语句，
    # 会被判 unexpected indent（本项目实测）。
    strong = (r"(?:不使用|不用|不要|不必|无需|不需要|没必要|跳过|省掉|免了|免去|不再|不想|不愿|不打算|没打算"
              r"|不能|不可|无法|没法)")
    # `别` 与 `停止` 的复合词边界不同，必须**分开守卫**：合成一条共享单字后顾会同时
    # 废掉「就别用/都别用/全别用/已禁止」并放过「没停止/临别」（agy 第 50 轮 #3）。
    neg = (r"(?:" + strong
           + r"|(?<![特区别性离级差甄鉴辨派临判识])别再?"
           + r"|(?<![务会将被完全没未已])停止"
           + r"|勿|禁止|不许|停用|禁用|关掉)")
    # 否定词与名字之间只允许「无实义」成分：再/用/继续/使用 + （给我|帮我）+（派给|调用|引入|去）。
    # 出现实义动词（改/写/调/优化…）就说明否定的不是这个成员，整句仍在正常使用它。
    mid = r"(?:再|用|继续|使用)*"
    # `让` 与「去用 / 去使用 / 再使用」都要收：`不要让 skillnet 找`、`别去用 skillnet`
    # 曾因缺这两个连接成分让被否定的成员整条复活（agy 第 53 轮问题 1 后两例）。
    # `别再调 /code-review 了，直接修bug` 里的「调」是调用动词，漏了它整句否定失效
    # （agy 第 61 轮第 4 项 2）。
    filler = r"(?:(?:给我|帮我))?(?:(?:派给?|调用|调|引入|去|让|跑|走|上去|去用|去使用|再使用))?"
    # 三处空白都收全角空格：`不用\u3000/retro` 曾是漏网点（agy 第 48 轮 2.2）。
    pat = (neg + r"[ \t\u3000]*" + mid + filler + r"[ \t\u3000]*"
           + r"[/@]?" + re.escape(name) + r"(?![A-Za-z0-9_-])")
    # 并列否定：`不要用 ponytail 和 /retro` 里被否定的是**两个**对象，
    # 逐个判名字时 retro 前面隔着 ponytail，pat 永远匹配不到它（agy 第 61 轮第 4 项 2）。
    # 中段限定拉丁 token：只收成员名形状，不吃中文宾语。
    pat_join = (neg + r"[ \t\u3000]*" + mid + filler + r"[ \t\u3000]*"
                # 首个并列对象也必须允许 `/` `@` 前缀：`不要用 /ponytail 和 /retro` 里
                # 前一项带斜杠时旧写法整条失配，第二个显式否定的成员照样入选（agy 第 34 轮 R1）。
                + r"[/@]?[A-Za-z0-9_.\-]{2,40}[ \t\u3000]*(?:和|与|及|跟|、)\s*"
                + r"[/@]?" + re.escape(name) + r"(?![A-Za-z0-9_-])")

    def _hit(t: str) -> bool:
        # `分别用 A 和 B` 里的「别」是副词尾字，不是否定；插哨兵打断匹配。
        # 不能靠后顾排除「分」：那样 `这部分别用 /retro` 的正否决会被一起废掉
        # （agy 第 50 轮 #3 两组反例互为约束）。
        # 豁免必须排除「部分/成份」：`这部分别用 /retro` ＝ 部分 + 别用，
        # 恰好拼出「分别用」，不挡前字就会把正否决豁免掉（agy 第 50 轮 #3 的
        # 两组反例互为约束）。
        # 「不要停止使用 X」「不能停止使用 X」是**继续用**：否定词直接作用在「停止」
        # 上，必须先折断这个复合词，否则 `停止` 会被当成对成员的否决
        # （agy 第 52 轮问题 5 四句实测）。
        # 衔接词要收全：`不用/不需要/没必要/别再/不应该 + 停止` 都是**继续用**
        # （agy 第 53 轮问题 2 五句实测，旧表只认 要/能/可/必/得）。
        _s0 = re.sub(
            r"(?:不|别|勿|没|未|无需)(?:(?:要|能|可|必|得|用|需要|必要|应该|应|想|会)?再?)\s*停止", "\u200b", t or "")
        # 豁免必须覆盖「分别」直接跟名字的形态（`分别 /retro 和 /code-review`、
        # `分别 code-review 和 retro`）——旧前瞻只认动词，裸名一律漏网。
        _t = re.sub(r"(?<![部成过充划])(分别)\s*(?=[/@A-Za-z0-9_-]|用|使用|调用|引入|派给?|去|再|继续|给我|帮我)",
                    "\\1\u200b", _s0)
        return bool(re.search(pat, _t, re.I) or re.search(pat_join, _t, re.I))

    # 掩码一致性：URL 参数里的 `不用 /code-review` 不是本轮否决
    # （agy 第 52 轮问题 4 第二例）。
    if not _hit(_mask_urls(q)[0]) and not _hit(qm):
        return False
    # 跨子句：整句命中否定不等于否决——`先不用 playwright，写完代码再用 playwright 跑测试`
    # 的后半句在正常用它。只要**有一个提到它的子句没被否定**就不否决（agy 第 48 轮 2.2）。
    try:
        # 提及必须与命中同口径（带左右边界）。无边界的 search 会把 `/100x-solo`、
        # `/requesting-code-review`、`retrospective`、`tools/retro/a.py` 也算成
        # 「这一句在正常用它」，而 _hit 因右边界为假 → all() 翻转 →
        # 用户明令否决的成员整条复活（agy 第 49 轮 M-1 五条反例）。
        mentions = [c for c in _clauses(q, restore=False)
                    if _name_hit(name, c, _match_text(c)) is not None]
    except Exception:
        mentions = []
    if mentions:
        return all(_hit(c) or _hit(_match_text(c)) for c in mentions)
    return True


class _RouteInput(NamedTuple):
    """本轮分发的输入。正文用于否定判断，匹配用掩码及其归一文本。"""
    query: str
    masked: str
    normalized: str
    members: List[Member]
    persona_off_names: frozenset
    skill_mode: str
    make_extra: frozenset


def _selection(name: str, label: str, category: str, stage: str, member_mode: str,
               why: str) -> Dict[str, Any]:
    """只有实际选中的成员才触发路径查找。"""
    path, origin = resolve_member_path(name)
    return {
        "skill": name, "label": label, "category": category, "stage": stage,
        "mode": member_mode, "why": why, "installed": path is not None,
        "origin": origin, "path": str(path) if path else None,
    }


def _pipeline(selected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只暴露 CLI 约定的字段；两个档位都从零开始编号。"""
    return [
        {"order": i, "skill": item["skill"], "stage": item["stage"],
         "role": item["label"], "why": item["why"], "origin": item["origin"],
         "path": item["path"]}
        for i, item in enumerate(selected)
    ]


def _add_skill_fallback(req: _RouteInput, selected: List[Dict[str, Any]]) -> None:
    """极速未命中或完整模式未选到相应成员时，保留找/造技能的出口。"""
    q, qm, skill_mode = req.query, req.normalized, req.skill_mode
    # `_SKILL_FIND` 比 find-skills 的成员词表宽：差集里的问法（`帮我查一下能做代码评审的skill`）
    # 会把领域成员压掉、find-skills 自己又没命中 → 空流水线（agy 第 51 轮 #2）。
    # 只要判成 find 就必须有 find-skills 这个出口。
    if (skill_mode == "find"
            and not any(s["skill"] == "find-skills" for s in selected)
            # 兜底不能绕过否决：`用 skillnet 搜一下有没有现成的技能` 里 find-skills
            # 本就被 _VETO 否掉，硬加回来等于把用户的指名顶掉。
            and not _vetoed("find-skills", q, qm)
            and not _name_vetoed("find-skills", q, qm)):
        selected.append(_selection(
            "find-skills", "通过 npx skills (skills.sh) 快速检索并立即安装技能",
            "acquire", "acquire", "match", "找技能请求的固定出口（skill_mode=find 兜底）"))
    # 变异 M4 实测：同 M2，去掉 `_name_vetoed` 一行不改变判据（与 `_vetoed` 重叠），
    # 保留为兜底闸。
    if (skill_mode == "make"
            and not any(s["stage"] not in ("pre-flight", "coordination") for s in selected)
            and not _vetoed("writing-for-agents", q, qm)
            and not _name_vetoed("writing-for-agents", q, qm)):
        _fb = _make_fallback_member(q)
        if _fb:
            selected.append(_fb)


def _optional_notice(plan: Dict[str, Any], names: List[str]) -> Dict[str, Any]:
    """仅在可选成员原本会被派发时提示，保留其余实际可执行的步骤。"""
    if names:
        plan["missing_optional"] = names
        plan["advisory_notes"].append(
            "未找到可选技能 " + "、".join(names) + " 的 SKILL.md，已跳过，不会自动下载。"
            "请检查已配置的技能目录，再运行 python scripts/auto_router.py --list 核对 installed。")
    return plan


def _fast_plan(req: _RouteInput, tier_reason: str) -> Dict[str, Any]:
    """点名优先，其次是显式口令与最长命中；极速计划最多派发一项。"""
    q, qm = req.query, req.normalized
    selected = []
    # 寻找是否有强相关的单个专精技能（如 ponytail 或 cli）
    # 最多选 1 个，但取**命中最长**的那条，不是列表里第一个命中的：
    # 按顺序取首个命中时，靠前的宽泛成员会抢走更具体的成员（实测
    # 「这个分支做完了，准备合并收尾」被 codex-project-closeout 的「收尾」抢走，
    # 而不是更贴切的 finishing-a-development-branch 的「准备合并」）。
    _best = None
    unavailable = []
    for _idx, (_name, _label, _cat, _mode, _pat, _stage) in enumerate(req.members):
        # 点名的成员即使没有词表（baseline / pat 为空）也要能被派到（按名字可调用）
        _nh = _name_hit(_name, req.masked, qm)
        # 「不用 X」「别用 /X」是显式否定：名字点到也不派，而且这条要压过**词表**命中
        # （只把 _nh 置空不够——`不用 /retro` 仍会被 retro 自己的词表命中）
        if _name_vetoed(_name, q, qm):
            continue
        if (_mode == "baseline" or not _pat) and _nh is None:
            continue
        if _mode == "explicit" and _name in req.persona_off_names:
            continue
        if _vetoed(_name, q, qm):
            continue
        # 变异检查（第 41 轮 M41-2 + 22 条查询对照）证实：本守卫当前**功能上冗余**——
        # mode=="find" 的句子必然命中 find-skills 自己的宽词表，而本分支按「命中最长」取胜，
        # 它总会盖过领域成员。保留它是防御：一旦 find-skills 的词表被收窄，这里仍能挡住误派。
        # 真正兜住该回归的是下面 FULL_SDLC 分支的同名守卫（M41-3/M41-4 均被抓）。
        # 显式点名（/caveman、@name）不受 find 抑制：用户问「有没有能帮我用 /caveman
        # 的 skill」时要的是那个成员本身。只看 mode 不看 _nh 会把点名的成员一起吞掉
        # ——有没有能帮我用 /caveman的 skill 曾只剩 find-skills（成员契约 C20b 抓出）。
        # 只认**显式**点名（/caveman、@name）：裸提及（子句里出现成员名）不算，
        # 否则「找个能审代码的 skill」里的 code-review 会被当点名派出去（成员契约 C24）。
        if (req.skill_mode == "find" and _name not in _SKILL_META
                and _name_hit(_name, req.masked, qm, bare=False) is None):
            continue
        if (req.skill_mode == "make" and _name not in _SKILL_MAKE_OK
                and _name not in req.make_extra):
            continue
        _m = _search(_pat, req.masked, qm) if _pat else None
        if not _m and _nh is None:
            continue
        # 显式口令优先于普通词表命中：`/gf`、`/caveman` 是用户下达的指令，
        # 不是任务特征，长度 3~8 字永远比不过别人的长匹配（实测 Fast-Path
        # 里它们整批被丢掉，pipeline 为空）。按名点单再高一级。
        # 这一级**不是冗余**（agy 第 46 轮第 1 项给了可复现反例，我上一版注释写错了）：
        #   `用 /retro 写个小工具函数` → 保留 rank 3 派 retro；删掉则被 ponytail 的
        #   「写个小工具函数」(7 字) 压过 `/retro`(6 字)；
        #   `快速看下 /retro 的代码评审` → 保留派 retro；删掉则被 code-review 抢走。
        _rank = (3 if _nh is not None else (2 if _mode == "explicit" else 1),
                 len((_nh or _m).group(0)), -_idx)
        if _name in skill_catalog.OPTIONAL_MEMBERS and resolve_member_path(_name)[0] is None:
            unavailable.append((_rank, _name))
            continue
        if _best is None or _rank > _best[0]:
            _best = (_rank, _name, _label, _cat, _mode, _stage, _nh or _m)
    if _best is not None:
        _rank, name, label, cat, m_mode, stage, m = _best
        selected.append(_selection(name, label, cat, stage, m_mode,
                                   f"极速直达: 命中 '{_unmask_text(m.group(0))}'"))
    else:
        _add_skill_fallback(req, selected)

    # 多个显式点名只派一个，用户指定但缺少的可选成员仍应可见。
    missing = [name for rank, name in unavailable if _best is None or rank > _best[0]
               or _name_hit(name, req.masked, qm, bare=False) is not None]
    return _optional_notice({
        "query": q,
        "task_tier": "FAST_PATH",
        "tier_reason": tier_reason,
        "token_saving_mode": True,
        "pipeline": _pipeline(selected),
        "primary_focus": selected[0]["skill"] if selected else "direct_reply",
        "pipeline_empty_reason": None if selected else (
            "optional_member_unavailable" if missing else "no_member_matched"),
        "advisory_notes": [
            "⚡ 已启用极速模式 (Fast Path)：跳过 using-superpowers 前置扫描与设计门禁，直达实施或回答，节省 90%+ Token！"
        ],
        "execution_rule": "直接完成用户所需小任务，无需复杂的流程报告与形式化卡片。"
    }, missing)


def _full_selection(req: _RouteInput) -> List[Dict[str, Any]]:
    """完整模式允许多个成员；对复合请求逐子句判断否决和能力描述。"""
    q, qm = req.query, req.normalized
    selected = []
    for name, label, cat, m_mode, pat, stage in req.members:
        # 被用户明确退出的人格层不再参与本轮（`退出 /talk-like-girlfriend` 仍被派成头条，
        # agy 第 49 轮 M-4）。
        if m_mode == "explicit" and name in req.persona_off_names:
            continue
        if _vetoed_in_composite(name, q, qm):
            continue
        # 「不用 X」「别用 /X」是用户明确否定，哪怕名字被点到也不派（agy 第 46 轮第 2 项）
        if _name_vetoed(name, q, qm):
            continue
        if req.skill_mode == "find" and name not in _SKILL_META:
            # 按**子句**判：只有当这个成员仅出现在「找技能」那一句里时才抑制。
            # `有没有能做代码评审的skill，顺便帮我建个worktree` 的第二子句是真实工作，
            # 整句级抑制会把 using-git-worktrees 一起吞掉（agy 第 55 轮第 6 项）。
            # 子句末尾紧跟技能名词的是**能力描述**（`修bug的skill`），不是另一件活；
            # `帮我建个worktree` 才是独立请求（agy 第 54 轮 #7 与第 55 轮 #6 的分界）。
            # 「以技能名词结尾」不足以判成能力描述：`顺便帮我debug一下这个skill`
            # 的对象虽然也是 skill，但那是真活（agy 第 56 轮 #2a：曾据此丢掉
            # systematic-debugging）。只有「结尾是技能名词**且**整句没有工作动词」
            # 才是纯能力描述。
            _other = [c for c in _skill_free_clauses(q)
                      if _search(pat, c, _match_text(c)) and not _vetoed(name, c, _match_text(c))
                      and not _capability_only(c)]
            # 子句 0 里**显式点名**的成员（`/caveman …`）是用户直接要的，
            # 不能被「只扫第 2 句以后」漏掉（agy 第 56 轮 #2b）。
            # 复用统一的点名边界与大小写：自写 `[@/]name(?![\w-])` 没有左边界，路径/URL
            # 里的成员会漏进来，且丢 re.I、右侧 `\w` 还会吃掉紧邻的汉字（agy 第 48 轮 2.1-C
            # 给了四条反例）。bare=False：「提及」必须是显式 /name 或 @name，不能靠裸提及
            # 把领域成员拉进「找技能」的流水线。
            if not _other and not any(
                    _name_hit(name, c, _match_text(c), bare=False)
                    for c in _clauses(q, restore=False)):
                continue
        if (req.skill_mode == "make" and name not in _SKILL_MAKE_OK
                and name not in req.make_extra):
            continue
        why = None
        if m_mode == "baseline":
            why = "流程基座：动手前先全盘扫描可用技能，杜绝盲目实施"
        elif m_mode == "explicit":
            m = _search(pat, req.masked, qm) if pat else None
            _nh = _name_hit(name, req.masked, qm)
            if not m and _nh is None:
                continue
            m = m or _nh
            if name in req.persona_off_names:
                why = f"用户要求退出模式 ({_unmask_text(m.group(0))})"
            else:
                why = f"显式口令触发: '{_unmask_text(m.group(0))}'"
        else:
            m = _search(pat, req.masked, qm) if pat else None
            _nh = _name_hit(name, req.masked, qm)
            if not m and _nh is None:
                continue
            # 按名点单要说清楚是「点名」而不是「命中特征」，排障时才能分辨
            why = (f"按名点单: '{_nh.group(0)}'" if _nh is not None
                   else f"命中任务特征: '{_unmask_text(m.group(0))}'")

        selected.append(_selection(name, label, cat, stage, m_mode, why))
    _add_skill_fallback(req, selected)
    return selected


def _stage_priority(item: Dict[str, Any]) -> int:
    if item["mode"] == "baseline" and item["stage"] == "pre-flight":
        return -1
    if item["stage"] == "coordination":
        return 0
    return STAGE_ORDER.get(item["stage"], 8)


def _primary_focus(req: _RouteInput, selected: List[Dict[str, Any]], primary: str) -> str:
    """用点名和对比问句修正默认焦点，不恢复已被否决的成员。"""
    q, qm = req.query, req.normalized
    # 唯一一个被 `/<name>` 点名的成员要成为 primary_focus——否则名长的成员会被自己名字里的
    # 连字符子词抢走头条（`/incremental-implementation` 曾报 brainstorming、
    # `/receiving-code-review` 曾报 ponytail，agy 第 46 轮第 2 项）。
    # 只改 headline，不动 pipeline 顺序：阶段顺序是真实执行顺序，不能为了点名打乱。
    # 对比/参照语义（`对比一下 code-review 和 retro 哪个好`、`有没有类似 /X 的`）里
    # 没有「以谁为主」，覆盖头条等于替用户选了其中一个（agy 第 48 轮 2.3）。
    try:
        _slash_named = [n for n, _lb, _c, _mo, _p, _st in req.members
                        if _name_hit(n, req.masked, qm) is not None
                        and not _name_vetoed(n, q, qm)
                        # 用户明确要求退出的人格层不许当头条：`退出 /talk-like-girlfriend`
                        # 曾被判成「他要人格层」，把真实工程任务挤掉（agy 第 48 轮 2.3）。
                        and not (_mo == "explicit" and n in req.persona_off_names)]
    except Exception:
        _slash_named = []
    # 句子里同时出现**两个成员名**就是在对比/选型（`在 code-review 和 retro 里选哪个`），
    # 此时替用户选中其一等于替他做了决定（agy 第 50 轮 #5：retro 这类短名不满足 bare
    # 规则，只靠 _slash_named 计数会漏）。
    _named_any = _distinct_named(q, [m[0] for m in req.members])
    # 对比/选型问句里「以谁为主」本身没有答案：头条若正好是被对比的成员之一，
    # 等于替用户选了边（C29b/C36 回归）。改指向第一个不在对比集合里的成员，
    # 没有这样的成员就保持原样。
    if _CMP_Q.search(req.masked) and primary in _named_any:
        _alt = next((s["skill"] for s in selected if s["skill"] not in _named_any), None)
        if _alt:
            primary = _alt
    if len(_slash_named) == 1 and not (_CMP_Q.search(req.masked) or len(_named_any) >= 2):
        _only = _slash_named[0]
        # 只要求「在 selected 里」，不限阶段：`/nm-skills` 这种只出现在 coordination 的
        # 唯一点名，头条也必须指向它（agy 第 47 轮第 3 项）。
        if any(s["skill"] == _only for s in selected):
            primary = _only
    return primary


def _full_plan(req: _RouteInput, tier_reason: str, persona_off: bool) -> Dict[str, Any]:
    """加入协同门禁，按阶段排序，再计算焦点和提示。"""
    q, qm = req.query, req.normalized
    selected = _full_selection(req)
    unavailable = [s["skill"] for s in selected
                   if not s["installed"] and s["skill"] in skill_catalog.OPTIONAL_MEMBERS]
    if unavailable:
        selected = [s for s in selected if s["skill"] not in unavailable]
    # 检查是否永远默认启用 nm-skills 协同排他台账 (Flagship Priority)
    # 字符串 "false"、"off" 等也表示关闭，JSON 中 always_enabled 必须是布尔值。
    always_nm = config_manager._enabled(config_manager.get_value("nm_skills.always_enable_project_ledger", True))
    # 强制注入也必须尊重显式否决：「不用nm-skills，直接重构这个认证模块」此前会把
    # nm-skills 硬塞回 pipeline，_VETO 形同虚设（agy 第 45 轮 A1）。
    if always_nm and not _vetoed("nm-skills", q, qm) and not _name_vetoed("nm-skills", q, qm):
        if not any(s["skill"] == "nm-skills" for s in selected):
            selected.append(_selection(
                "nm-skills", "【旗舰协同门禁】多 Agent 原子任务认领、租约排他防撞与项目台账 (agent_word/)",
                "coordination", "coordination", "baseline",
                "协同铁律：修改代码前必须通过 auto_router.py claim 抢占排他锁，杜绝多 Agent 任务冲突与同号覆盖"))

    selected.sort(key=_stage_priority)
    non_base = [s for s in selected if s["stage"] not in ("pre-flight", "coordination")]
    # 尊重用户跳过前置扫描和协同的选择，焦点只能指向实际步骤或直接应答。
    focus = non_base or selected
    primary = focus[0]["skill"] if focus else "direct_reply"
    primary = _primary_focus(req, selected, primary)

    notes = []
    acquire = [s["skill"] for s in selected if s["category"] == "acquire"]
    if len(acquire) > 1:
        notes.append("检测到多个获取通道：快速安装 -> find-skills；对比评估 -> skill-discovery；材料沉淀 -> skillnet")

    missing = [s["skill"] for s in selected if not s["installed"]]
    if missing:
        notes.append(f"发现未安装成员: {missing}，可通过 tools/ 下收拢组件或 skm 纳管补全")

    # AOCI-CODE 全局认知地图状态感知 (非阻塞，纯只读)
    try:
        aoci_cognition = _sibling("aoci_cognition")
        cog_need = aoci_cognition.check_project_cognition_need(Path.cwd(), quick=True)
        if cog_need and not cog_need.get("has_cognition"):
            m = cog_need.get("metrics", {})
            notes.append(
                f"[AOCI 认知地图] 已达到建档阈值，至少有 {m.get('source_files', 0)} 个有效源码文件，"
                f"已读取 {m.get('code_lines', 0)} 行非空代码。"
                "完整统计可运行 `python scripts/auto_router.py aoci probe`，建档使用 `aoci init`。"
            )
    except Exception as exc:
        _warn_optional("项目认知检查", exc)

    # tier 反映「任务复杂度判定」，pipeline 反映「本次实际派发的成员」——两者允许不等，
    # 但必须说清楚。2026-11-14 实测：一句「补 README 段落」被判 FULL_SDLC，而 pipeline
    # 只有 using-superpowers(pre-flight) + nm-skills(coordination) 两步，因为 MEMBERS 里
    # 没有任何文档类成员；tier_reason 却写着「拉起标准 SDLC 生命周期流水线」，调用方会
    # 误以为已进入实现阶段。
    pipeline_complete = bool(non_base)
    if not pipeline_complete:
        if not selected:
            summary = "pipeline 为空，请按用户要求直接处理"
        elif len(selected) == 1:
            summary = f"pipeline 仅含 {selected[0]['skill']}，请按实际内容执行"
        else:
            summary = "pipeline 仅含流程基座与协同门禁，请按 pipeline 实际内容执行"
        tier_reason = f"{tier_reason.rstrip('。；')}；但本次未命中任何实现类成员，{summary}"

    plan = {
        "query": q,
        "task_tier": "FULL_SDLC",
        "tier_reason": tier_reason,
        "pipeline_complete": pipeline_complete,
        "token_saving_mode": False,
        "coordination": {
            "engine": "nm-skills v2.5 Flagship (牛马原子排他防撞引擎)",
            "always_enabled": always_nm,
            "board_file": "agent_word/任务认领表.md",
            "ledger_file": "agent_word/工作登记表.md",
            "rule": "修改前用 claim 认领并保存 lease_id。用 --lease 传回该值，renew 续期，done 完成归档，release 放弃。",
            "quick_commands": {
                "claim": "python scripts/auto_router.py claim --task-id <ID> --task <NAME> --files <FILES>",
                "board": "python scripts/auto_router.py board",
                "check_file": "python scripts/auto_router.py check-file --files <FILES>",
                "renew": "python scripts/auto_router.py renew --task-id <ID> --lease <LEASE_ID> --extend 30",
                "done": "python scripts/auto_router.py done --task-id <ID> --lease <LEASE_ID> --changes <CHANGES> --files <FILES>",
                "release": "python scripts/auto_router.py release --task-id <ID> --lease <LEASE_ID> --reason <REASON>"
            }
        },
        "pipeline": _pipeline(selected),
        "primary_focus": primary,
        "persona_off": persona_off,
        "missing_members": missing,
        "advisory_notes": notes,
        "execution_rule": "严格按照 pipeline 顺序依序执行各成员技能规范，各成员 SKILL.md 为单一事实源。"
    }
    if not selected:
        plan["pipeline_empty_reason"] = ("optional_member_unavailable" if unavailable else "no_member_matched")
        plan["execution_rule"] = "本次没有成员步骤，请按用户要求直接处理。"
    return _optional_notice(plan, unavailable)


def _record_plan(plan: Dict[str, Any], mode: str, started: float) -> None:
    """审计与执行轨迹共用失败边界，调用统计独立于数据库。"""
    q = plan["query"]
    try:
        db_sync = _sibling("db_sync")
        db_sync.record_router_audit_db(q, plan, automatic=True)
        db_sync.record_tool_trace_db(
            "auto-skills", "auto_router", action="route_dispatch",
            user_query=q, stage="pre-flight", input_params={"mode": mode},
            output_summary=_trace_summary(plan),
            duration_ms=int((time.time() - started) * 1000),
            project_root=str(Path.cwd()))
    except Exception as _e:
        branch = "fast" if plan["task_tier"] == "FAST_PATH" else "full"
        _db_note(f"route_trace({branch})", _e)
    _bump_usage(plan, mode, q)


def build_smart_plan(query: str, mode: str = "auto", *, dry_run: bool = False) -> Dict[str, Any]:
    """生成路由计划。预览复用相同的决策逻辑，不初始化配置或记录派发。"""
    started = time.time()
    with (config_manager.read_only_config() if dry_run else nullcontext()), _catalog_scope():
        plan = _route_plan(query, mode)
        _catalog_notice(plan, _ACTIVE_CATALOG.get())
    if not dry_run:
        _record_plan(plan, mode, started)
    return plan


def _route_plan(query: str, mode: str) -> Dict[str, Any]:
    # 用户输入若自带 `\x00U<k>\x00` 形态，先清掉：否则与 _mask_urls 的占位符撞车，
    # restore 会越界（agy 第 50 轮 #6 复现 IndexError）。
    q = re.sub(r"\x00U\d+\x00", " ", str(query or ""))
    # 字段必须与「人格成员是否真被剔除」同口径：URL 里的 `/退出女友`
    # 会报 persona_off=True 却仍派 talk-like-girlfriend（agy 第 54 轮缺陷 #4 第三例）。
    persona_off_names = _persona_off_members(q)
    # 字段必须与「人格成员是否真被剔除」同口径，并且覆盖成员侧已支持的扩展说法
    # （`关闭女友模式` / `退出极简模式` / `stop caveman`）：只查 PERSONA_OFF 会报 False
    # 却仍把人格成员剔除（agy 第 34 轮 R10）。
    persona_off = bool(PERSONA_OFF.search(_mask_urls(q)[0]) or persona_off_names)
    tier, tier_reason = classify_task_tier(q, explicit_mode=mode)

    all_members = get_all_members()
    # 匹配用归一文本；q 保持原句（落库 / 回显 / 长度判定都用原句）
    # URL 必须先掩码再归一：`_match_text` 会在中英交界插空格（`测试code-review` →
    # `测试 code-review`），把 URL 截断成两半，后半段的成员名与否决词直接暴露给
    # 词表与 `_vetoed`（agy 第 51 轮 #1 复现）。
    _q_masked = _mask_urls(q)[0]
    qm = _match_text(_q_masked)
    # 句子在问「技能」本身时，描述里的领域词不构成本轮的领域工作（见 _skill_object_mode）
    skill_mode = _skill_object_mode(q, qm)
    # 造技能句里另有一件指对象的真活时，那件活的成员不许被 make 白名单吞掉
    # （`写个 skill 顺便审一下这段代码`，agy 第 62 轮 1b）。
    _make_extra = _make_extra_members(q, qm) if skill_mode == "make" else frozenset()

    # 对比/选型问句要**两个**成员才能回答：极速档只派一个等于替用户做决定
    # （agy 第 50 轮 #5：`code-review 跟 retro 的区别是什么` 落 FAST 只给了 code-review）。
    if tier == "FAST_PATH" and mode not in ("explicit", "fast"):
        _names_q = _distinct_named(q, [m[0] for m in all_members])
        if len(_names_q) >= 2 and _CMP_Q.search(_q_masked):
            tier = "FULL_SDLC"
            tier_reason = "对比/选型问句：句中同时出现两个成员名，必须两个都给出"
    # 含「找/造技能」的子句、但整句另有活要干时，极速通道会只取「最长命中」那一个
    # 成员（实测 `找个 debug skill 修报错` 在 auto 档只派 find-skills），把它误判成
    # 轻量请求就等于把另一半工作丢掉。这类复合请求升回完整流水线。
    # `fast` 与 `explicit` 一样是**用户显式命令**，不能被复合句守卫改判：
    # 判据写成 `mode != "explicit"` 时，`--mode fast` 永远满足条件而被强行升档
    # （agy 第 45 轮 E2）。
    if tier == "FAST_PATH" and mode not in ("explicit", "fast") and (
            (not skill_mode
             and (_skill_clause_present(q, qm) or _micro_clause_present(q, qm)
                  or _clause_lost_member(q, qm)))
            # skill_mode 为 find/make 时，只要另有子句在干别的活，同样不许被截断：
            # `有没有能做代码评审的skill，顺便帮我建个worktree` 曾只派 find-skills，
            # 建 worktree 那半句整段消失（agy 第 55 轮第 6 项）。
            or (skill_mode and _clause_lost_member(q, qm))):
        tier = "FULL_SDLC"
        tier_reason = "复合请求：含找/造技能或单件微任务的子句且另有活要干，不按极速通道截断"

    req = _RouteInput(q, _q_masked, qm, all_members, persona_off_names, skill_mode, _make_extra)
    if tier == "FAST_PATH":
        plan = _fast_plan(req, tier_reason)
    else:
        plan = _full_plan(req, tier_reason, persona_off)
    return plan


def _db_note(where: str, exc: BaseException) -> None:
    """落库失败留痕。以前这里是 `except Exception: pass`——「没报错」被当成「在写」，
    正是 record_tool_trace_db 长期没被调用却无人发现的原因。"""
    log_db_error(f"auto_router:{where}", exc)


def _warn_optional(step: str, exc: Optional[BaseException] = None) -> None:
    """旁路故障只报告阶段和异常类型，避免把查询原文写入诊断或污染计划。"""
    detail = f"（{type(exc).__name__}）" if exc is not None else ""
    try:
        # 前缀与 runtime_io.note_optional_failure 统一：旁路故障只留一个可检索记号，
        # 「（路由继续）」是这一步特有的语义（失败不影响主流程），不能省。
        print(f"[可选能力失败] {step}{detail}（路由继续）", file=sys.stderr)
    except Exception:
        # 无诊断流（例如宿主关闭了 stderr）仍应能返回 JSON。
        return


def _bump_usage(plan: Dict[str, Any], mode: str = "", query: str = "") -> None:
    """把这次路由派发给内部技能的账记进 .evolution/stats/。

    为什么要单开一笔：record_tool_trace_db 随 database.enabled=false 整条停掉后，
    「这个母技能今天被派发过几次、都派给了谁」在系统里没有任何成功记录——
    db_sync_errors.log 只记失败，journal 只记对外同步。这里补上这个盲区。

    永不外抛：统计是旁路，不能因为它打断 route 的 stdout JSON 契约。
    """
    try:
        skill_usage = _sibling("skill_usage")
        steps = plan.get("pipeline") or []
        names = [s.get("skill") for s in steps if isinstance(s, dict)]
        recorded = skill_usage.record_route(
            query=(query or plan.get("query") or ""),
            tier=(plan.get("tier") or plan.get("task_tier") or ""),
            skills=names,
            mode=mode,
            focus=plan.get("primary_focus"),
            source="auto_router",
        )
        if recorded is False:
            _warn_optional("调用统计写入")
    except Exception as exc:
        _warn_optional("调用统计", exc)


def _trace_summary(plan: Dict[str, Any]) -> str:
    """把路由结论压成一行，便于事后用 SQL 回溯「当时为什么走这条流水线」。"""
    try:
        steps = plan.get("pipeline") or []
        names = ",".join(s.get("skill", "?") for s in steps)
        # FAST_PATH 计划用的键是 task_tier、完整模式用的才是 tier —— 只读一个键
        # 会让极速模式的轨迹永远显示 tier=None（实测踩过）。
        tier = plan.get('tier') or plan.get('task_tier')
        return (f"tier={tier}; focus={plan.get('primary_focus')}; "
                f"steps={len(steps)}; pipeline=[{names}]")
    except Exception as e:
        # 不抛（摘要是次要信息，不该阻断路由），但要留痕说明它没生成——
        # 静默返回空串会让"轨迹摘要是空的"看起来像正常情况。
        return f"<摘要生成失败: {type(e).__name__}>"


def cmd_trace(argv: List[str]) -> int:
    """`auto_router.py trace ...` —— 显式把一次工具调用记进 tool_execution_traces。"""
    ap = argparse.ArgumentParser(prog="auto_router.py trace", description="记录一次工具链调用到 MySQL")
    ap.add_argument("tool_name", help="工具名，如 Bash / Read / Write / clean_flush_queue")
    ap.add_argument("summary", nargs="?", default="", help="这一步做了什么（一行）")
    ap.add_argument("--skill", default="auto-skills", help="所属技能")
    ap.add_argument("--action", default="execute", help="动作，如 execute/read/write/clean")
    ap.add_argument("--stage", default="execution", help="阶段，如 pre-flight/coordination/execution")
    ap.add_argument("--query", default="", help="用户原始诉求")
    ap.add_argument("--status", default="SUCCESS", choices=["SUCCESS", "FAILED", "SKIPPED"])
    ap.add_argument("--error", default="", help="失败原因")
    ap.add_argument("--duration-ms", type=int, default=0)
    ap.add_argument("--project-root", default="", help="缺省用当前目录")
    ap.add_argument("--client", default="CODE")
    a = ap.parse_args(argv)
    try:
        db_sync = _sibling("db_sync")
        ok = db_sync.record_tool_trace_db(
            a.skill, a.tool_name, action=a.action, user_query=a.query, stage=a.stage,
            output_summary=a.summary, status=a.status, error_message=a.error,
            duration_ms=a.duration_ms,
            project_root=a.project_root or str(Path.cwd()), client=a.client)
        print(json.dumps({"ok": bool(ok), "tool": a.tool_name, "action": a.action,
                          "stage": a.stage}, ensure_ascii=False))
        return 0 if ok else 3
    except Exception as e:
        _db_note("cmd_trace", e)
        print(json.dumps({"ok": False, "error": type(e).__name__, "error_code": "TRACE_FAILED",
                          "recovery_hint": "请用 python scripts/auto_router.py db --status 检查数据库状态。"},
                         ensure_ascii=False))
        return 3


def _catalog_notice(report: Dict[str, Any], catalog: _RequestCatalog) -> None:
    if catalog.private_issue:
        report["warning_code"] = catalog.private_issue
        report["recovery_hint"] = _RECOVERY.get(catalog.private_issue, _RECOVERY["CONFIG_UNAVAILABLE"])


@config_manager.read_only_config()
@_catalog_scope()
def cmd_list():
    all_members = get_all_members()
    catalog = _ACTIVE_CATALOG.get()
    declared = {m[0] for m in MEMBERS}
    optional = declared.intersection(skill_catalog.OPTIONAL_MEMBERS)
    report = {
        "auto_skills_root": str(SKILL_ROOT),
        "internal_tools_root": str(INTERNAL_TOOLS),
        "private_evolution_root": None if catalog.private_blocked else str(catalog.private),
        # 兼容已有消费者：旧字段一直包含可选项和私有扩展。
        "total_bundled_members": len(all_members),
        "declared_count": len(declared),
        "bundled_count": len(declared - optional),
        "optional_count": len(optional),
        "custom_count": len(all_members) - len(MEMBERS),
        "members": []
    }
    _catalog_notice(report, catalog)
    for name, label, cat, mode, _, stage in all_members:
        path_obj, origin = resolve_member_path(name)
        report["members"].append({
            "skill": name,
            "label": label,
            "category": cat,
            "stage": stage,
            "activation": mode,
            "optional": name in optional,
            "installed": path_obj is not None,
            "origin": origin,
            "resolved_path": str(path_obj) if path_obj else None
        })
    report["installed_count"] = sum(item["installed"] for item in report["members"])
    report["missing_optional"] = [item["skill"] for item in report["members"]
                                   if item["optional"] and not item["installed"]]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cli_connect_agents() -> int:
    """`connect-agents` / `agent-sync` 子命令：连接 + 凭据清理，失败必须非零。"""
    issue = _deployment_source_issue()
    if issue:
        return _write_error("connect-agents", issue)
    wizard_setup = _sibling("wizard_setup")
    # Apply the wizard's structural checks before either installation or
    # cleanup. A parseable document can still contain invalid host settings.
    wizard_setup._use_source_config()
    if wizard_setup._preflight_setup() is None:
        return 1
    wizard_setup.CONNECT_FAILURES.clear()
    wizard_setup.connect_agents()
    _fails = list(wizard_setup.CONNECT_FAILURES)
    # 凭据巡检**不能**被连接失败短路（agy 第 88 轮 R88-3）：连不上只是少一个根，
    # 而兄弟根的副本里还留着真实凭据才是安全事故。与 `wizard_setup.py
    # --connect-agents` 同口径：先巡检、再统一按两类失败决定退出码。
    wizard_setup.PURGE_FAILURES.clear()
    wizard_setup.purge_deployed_secrets()
    _pf = list(wizard_setup.PURGE_FAILURES)
    if _fails:
        print(f"[ERROR] 有 {len(_fails)} 项连接或旧副本清理问题。"
              "请运行 python scripts/wizard_setup.py --check-deploy 检查分发状态。", file=sys.stderr)
    if _pf:
        print(f"[ERROR] {len(_pf)} 处历史凭据清除失败，请检查旧副本的文件权限。", file=sys.stderr)
    return 1 if (_fails or _pf) else 0


def _delegate(command: str) -> Optional[int]:
    """只加载选中的子命令。原样传回 main 返回值，不捕获 argparse 的 SystemExit。"""
    module, label = _DELEGATES[command]
    try:
        target = _sibling(module)
        sys.argv.pop(1)
        if command in ("pull-private", "private-pull"):
            sys.argv.insert(1, "--pull")
        if module == "aoci_cognition":
            return target.main(sys.argv[1:])
        return target.main()
    except Exception as exc:
        print(f"[ERROR] 调用{label}（{module}）失败（{type(exc).__name__}）。", file=sys.stderr)
        sys.exit(1)


_RECOVERY = {
    "MISSING_PYYAML": "请用当前 Python 安装 requirements.txt 中的依赖后重试。",
    "UNTRUSTED_ROOT": "请恢复原有技能根目录，或从正确的源码目录重启进程。",
    "UNSAFE_OVERRIDE": "请检查 .evolution 的目录链接和 config.yaml 的文件链接，恢复普通配置文件。",
    "INVALID_OVERRIDE": "请修复 .evolution/config.yaml 的格式或访问权限。",
    "INVALID_BASE": "请检查 config/config.yaml 的文件类型、访问权限及 YAML 格式。",
    "CONFIG_UNAVAILABLE": "请检查配置目录与文件的访问权限。",
    "SETUP_FAILED": "请用 setup --status 检查配置和客户端状态，再重试 setup --auto。",
    "DEPLOYED_COPY": "请回到源码目录运行 python scripts/wizard_setup.py --check-deploy。"
                     "如需独立使用，请在副本自己的 .evolution/config.yaml 中设置 is_configured: true，"
                     "并关闭外部数据库或使用副本内的 SQLite 文件。",
    "INVALID_SNAPSHOT": "请回到源码目录运行 python scripts/wizard_setup.py --check-deploy，"
                        "检查 .dist/snapshot 和 .evolution 链接。",
    "SOURCE_UNAVAILABLE": "请检查 scripts/wizard_setup.py 是否完整且与路由器版本一致。",
    "INVALID_PRIVATE_CATALOG": "已跳过私有技能目录。请先备份并修复其中的 registry.json，"
                               "检查重复字段、无效数值和 tools 结构后重试。",
    "UNSAFE_PRIVATE_CATALOG": "请检查 .evolution/custom_skills 目录与 registry.json 是否为普通目录和文件。",
    "UNSAFE_COPY_STORAGE": "请检查副本的私有目录和本机配置，关闭数据库或使用副本内的 SQLite 文件。",
}


def _deployment_source_issue() -> Optional[str]:
    return config_manager.deployment_source_issue()


def _copy_path_safe(path: Path, *, directory: bool = False) -> bool:
    return config_manager.copy_path_safe(path, directory=directory)


def _copy_route_issue() -> Optional[str]:
    """嵌入调用方可显式设置私有技能根，其余入口共用同一部署检查。"""
    private = None if PRIVATE_EVOLUTION_TOOLS == _IMPORT_PRIVATE_ROOT else PRIVATE_EVOLUTION_TOOLS
    return config_manager.copy_storage_issue(private)


def _ensure_setup() -> Optional[str]:
    """只在正式派发任务时运行首次引导，失败时让调用方返回可识别的预览。"""
    configured, issue = config_manager.setup_status()
    if issue and SKILL_ROOT.parent.name != ".dist":
        return issue
    source_issue = _deployment_source_issue()
    if source_issue or issue or configured:
        return source_issue or issue
    with redirect_stdout(sys.stderr):
        print("\n" + "=" * 72)
        print("⚡ 【首次调用向导】检测到 auto-skills 尚未完成初始配置！")
        print("   正在按默认值初始化配置和本机客户端连接。")
        print("=" * 72)
        try:
            wizard_setup = _sibling("wizard_setup")
            ok = wizard_setup.run_auto_setup(
                always_nm=True, girlfriend_mode=False, kb_sync_gf=True,
                private_git="", connect_all_agents=True)
        except (Exception, SystemExit) as exc:
            print(f"[WARN] 首次引导中止（{type(exc).__name__}）。", file=sys.stderr)
            return "SETUP_FAILED"
        return None if ok is True else "SETUP_FAILED"


def _write_error(command: str, issue: str) -> int:
    hint = _RECOVERY.get(issue, _RECOVERY["CONFIG_UNAVAILABLE"])
    if issue == "DEPLOYED_COPY":
        hint = "连接客户端需要回到源码目录，请先运行 python scripts/wizard_setup.py --check-deploy。"
    print(f"[ERROR] {issue}：已停止写入。{hint}", file=sys.stderr)
    if command == "trace":
        print(json.dumps({"ok": False, "error_code": issue, "recovery_hint": hint}, ensure_ascii=False))
        return 3
    return 1


def _subcommand(command: str) -> int:
    # 1. 优先检测是否为 nm-skills 多 Agent 协同排他子命令
    if command in _COORD_COMMANDS:
        try:
            try:
                nm_register = _sibling("nm_register")
            except ModuleNotFoundError as exc:
                # 只在主入口确实缺失时兼容旧布局。协同操作开始后不能切换实现再执行一次。
                if exc.name != (f"{__package__}.nm_register" if __package__ else "nm_register"):
                    raise
                from tools.nm_skills.scripts import nm_register
            return nm_register.main()
        except Exception as exc:
            print(f"[ERROR] 调用协同模块 nm_register 失败（{type(exc).__name__}）。"
                  "请先查看 board 核对任务状态。", file=sys.stderr)
            sys.exit(1)

    if command in _DELEGATES:
        return _delegate(command)

    if command in _CONNECT_COMMANDS:
        # 该入口没有参数。先让 argparse 处理帮助或拒绝额外参数，避免只问用法就开始部署。
        argparse.ArgumentParser(prog="auto_router.py " + command,
                                description="连接本机已配置的 Agent 技能目录").parse_args(sys.argv[2:])
        # 必须与 `wizard_setup.py --connect-agents` 同口径：清空上一轮残留 →
        # 连接 → 检查失败 → 清凭据并检查 → 才能 exit 0。旧实现无条件 exit 0，
        # 于是 robocopy 返回 16 时进程仍报成功、也不清理已部署副本里的凭据
        # （agy 第 87 轮缺陷 5）。
        try:
            sys.exit(_cli_connect_agents())
        except Exception as exc:
            print(f"[ERROR] 跨 Agent 连接失败（{type(exc).__name__}）。"
                  "请运行 python scripts/wizard_setup.py --check-deploy 检查分发状态。", file=sys.stderr)
            sys.exit(1)

    return cmd_trace(sys.argv[2:])


_KNOWLEDGE_READ = ("list", "status", "files", "search", "review", "audit", "vector-status", "--help", "-h")


@config_manager.read_only_config()
def _knowledge_query() -> int:
    """只允许查询。旧模块可能在首次加载时写入注册表，不能退回无参数调用。"""
    import inspect
    sys.argv.pop(1)
    if len(sys.argv) == 1:
        sys.argv.append("--help")
    if sys.argv[1] not in _KNOWLEDGE_READ:
        print("[ERROR] kb 只支持查询。若需更改知识库，请显式调用 scripts/knowledge_base.py。",
              file=sys.stderr)
        return 2
    try:
        try:
            kb = _sibling("knowledge_base")
            inspect.signature(kb.main).bind(read_only=True)
        except (ImportError, AttributeError, ValueError, TypeError):
            print("[ERROR] 当前知识库模块未安装或缺少只读接口，请更新 scripts/knowledge_base.py。",
                  file=sys.stderr)
            return 2
        return kb.main(read_only=True)
    except Exception as exc:
        print(f"[ERROR] 只读知识库查询失败（{type(exc).__name__}），请核对知识库配置。", file=sys.stderr)
        return 1


def _preview_route(query: str, mode: str, warning_code: Optional[str] = None) -> int:
    """在进入正式派发前返回计划，所有提醒和记录都留在正式分支。"""
    preview = build_smart_plan(query, mode=mode, dry_run=True)
    if warning_code:
        preview["preview"] = True
        preview["warning_code"] = warning_code
        preview["recovery_hint"] = _RECOVERY.get(warning_code, _RECOVERY["CONFIG_UNAVAILABLE"])
        print(f"[WARN] {warning_code}：本次仅返回预览，未记录或同步派发。{preview['recovery_hint']}",
              file=sys.stderr)
    print(json.dumps(preview, ensure_ascii=False, indent=2))
    return 0


def main():
    """路由、预览和子命令共用入口。只读命令绕过首次配置与记录钩子。"""
    argv = sys.argv[1:]
    command = argv[0] if argv else ""
    if command in ("kb", "knowledge"):
        return _knowledge_query()
    if (command in _DELEGATES or command in _COORD_COMMANDS
            or command in _CONNECT_COMMANDS or command == "trace"):
        if _is_query(command, argv[1:]):
            with config_manager.read_only_config():
                return _subcommand(command)
        # 显式本地操作、配置修复和私库命令按各自入口执行，不依赖首次引导。
        # 连库写入及连接客户端必须先确认配置可读，尤其不能带着默认值覆盖私有层。
        if command in _CONNECT_COMMANDS or command in ("db", "database", "trace"):
            _, issue = config_manager.setup_status()
            if issue:
                return _write_error(command, issue)
        return _subcommand(command)

    ap = _route_parser()
    # Python 3.10/3.11 的 parse_intermixed_args 可能再次解析开头的 -- 后的参数。
    # 先分开字面尾段，只有选项区里的 route 才是可选命令前缀。
    split = argv.index("--") if "--" in argv else len(argv)
    args = ap.parse_intermixed_args(argv[:split])
    if args.query[:1] == ["route"]:
        args.query.pop(0)
    args.query.extend(argv[split + 1:])
    if args.list:
        sys.exit(cmd_list())
    query = " ".join(args.query)
    if not query.strip():
        ap.error("请提供任务描述，或传入 --list 查看支持的成员技能，或使用 claim/done/board 协同子命令")
    if args.dry_run:
        sys.exit(_preview_route(query, args.mode))

    issue = _ensure_setup()
    if issue == "DEPLOYED_COPY":
        with config_manager.read_only_config():
            issue = _copy_route_issue()
            if issue is None:
                sys.exit(_dispatch_route(query, args.mode, local_only=True))
    if isinstance(issue, str):
        sys.exit(_preview_route(query, args.mode, issue))
    sys.exit(_dispatch_route(query, args.mode))


def _dispatch_route(query: str, mode: str, *, local_only: bool = False) -> int:
    """独立副本只做本地登记，不提醒、同步私库或初始化配置。"""
    if not local_only:
        # 私有库是**可选**能力：只在真的派发任务时提醒一次（同机同一天一次），只走 stderr。
        # 三条边界：① `--list`/`--help`/子命令都不提醒、不写状态文件；② 隔离环境
        # （AUTO_SKILLS_* 任一存在）不提醒也不写盘，测试才不会污染真实目录；
        # ③ 提醒失败只报告异常类型，不影响路由。
        try:
            _pr_notice = _sibling("private_repo")
            _pr_notice.notice_if_unconfigured()
        except Exception as exc:
            _warn_optional("私有库提醒", exc)

    plan = build_smart_plan(query, mode=mode)

    # 项目登记（stage=route）：把「这个项目上次被怎么路由、用哪档流程」留给下一个
    # Agent / 下一台机器。必须完全静默且不外抛 —— 这里往 stdout 多打一个字节，
    # 调用方的 json.loads 就崩（stdout 是 route 的 JSON 契约通道）。
    try:
        project_registry = _sibling("project_registry")
        project_registry.hook_route(query, plan,
                                    actor="auto_router/%s" % (mode or "auto"))
    except Exception as exc:
        _warn_optional("项目登记", exc)

    if not local_only:
        # 登记结束后再按私库设置调度一次检查，让账本与本轮登记事件一起接受审核。
        # 未启用或隔离环境跳过。调度失败仅写 stderr，保持路由 JSON 可解析。
        try:
            skill_usage = _sibling("skill_usage")
            skill_usage.maybe_auto_sync("auto_router")
        except Exception as exc:
            _warn_optional("自动同步调度", exc)

    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
