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
4. 【自动沉淀与私有 Git 联动推送 (Private Git Sync)】：
   - 纳入私有技能后，自动调用 `sync_evolution.py` 执行 Git commit；
   - 若用户配置了私有远端 Git 仓库，自动 push 到私有云端库，实现多机协同进化。

用法示例：
    # 1. 纳管一个自安装或动态生成的技能至个人私有库，并自动触发私有 Git 提交推送
    python scripts/tool_onboarder.py --add "C:/path/to/my-agent-skill"

    # 2. 扫描所有工具并刷新台账 (同时刷新公共与私有)
    python scripts/tool_onboarder.py --scan

    # 3. 查看当前已登记的工具与私有技能清单
    python scripts/tool_onboarder.py --list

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
import stat
import shutil
import argparse
import re
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PUBLIC_TOOLS_DIR = SKILL_ROOT / "tools"
PUBLIC_REGISTRY_FILE = PUBLIC_TOOLS_DIR / "registry.json"

EVOLUTION_DIR = SKILL_ROOT / ".evolution"
CUSTOM_SKILLS_DIR = EVOLUTION_DIR / "custom_skills"
CUSTOM_REGISTRY_FILE = CUSTOM_SKILLS_DIR / "registry.json"

# description 契约词表的唯一来源在 skill_contract.py：判据（_test_registry.py）
# 与纳管入口（本文件）共用一份。此前这套词表只活在判据里、入口不查，于是
# `--add` 能把占位 description 或没有触发条件的技能写进台账，判据随后才变红。
sys.path.insert(0, str(SCRIPT_DIR))
from skill_contract import (  # noqa: E402 —— 必须落在 SCRIPT_DIR 定义之后
    MIN_DESC_LEN,
    PLACEHOLDER_DESC_RE,
    TRIGGER_RE,
    WEAK_RE,
)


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
        import untrusted_text as _ut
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


VALID_CATEGORIES = ("verify", "acquire", "implement", "design", "understand", "handoff", "persona", "general")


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
        if p.is_symlink():
            return True
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError:
        # 除「不存在」外的探测失败（EACCES 等）必须 fail-closed：本函数是
        # `rmtree(resolved)` 之前那道闸，返回 False 等于放行删除**被指向的技能本体**——
        # 实测 PermissionError 下存活目标被删、接口仍报 [OK]（agy 第 40 轮 E2）。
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


def scan_dir(base_dir: Path, registry_file: Path, scope_name: str) -> Dict[str, Any]:
    base_dir.mkdir(parents=True, exist_ok=True)
    registry = {
        "version": "2.0.0",
        "scope": scope_name,
        "tools_count": 0,
        "tools": {}
    }

    # `is_dir()` 会跟随链接：custom_skills 里的 junction 指向外部技能目录时会被当成
    # 自己的技能登记进台账（随后 remove_tool 还可能顺着它删到外面，agy 第 42 轮实测）。
    subdirs = sorted([d for d in base_dir.iterdir()
                      if d.is_dir() and not _is_link_like(d) and not d.name.startswith((".", "_"))])
    for d in subdirs:
        skill_md = d / "SKILL.md"
        meta = parse_skill_metadata(skill_md) if skill_md.exists() else {"name": d.name, "description": f"目录 {d.name}"}
        cat = infer_category(d.name, meta.get("x-category", ""))

        registry["tools"][d.name] = {
            "name": meta.get("name", d.name),
            "description": meta.get("description", ""),
            "category": cat,
            "path": d.relative_to(SKILL_ROOT).as_posix() if SKILL_ROOT in d.parents else d.name,
            "has_skill_md": skill_md.exists()
        }

    registry["tools_count"] = len(registry["tools"])
    registry_file.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    return registry


def scan_and_refresh_all() -> Dict[str, Any]:
    """全量刷新公共工具与私有技能台账"""
    pub = scan_dir(PUBLIC_TOOLS_DIR, PUBLIC_REGISTRY_FILE, "public_tools")
    priv = scan_dir(CUSTOM_SKILLS_DIR, CUSTOM_REGISTRY_FILE, "custom_skills")
    print(f"[OK] 工具台账已刷新: 公共工具 {pub['tools_count']} 个，私有技能 {priv['tools_count']} 个")
    return {"public": pub, "custom": priv}


def _refresh_registry(target_dir: Path) -> bool:
    """刷新台账；失败只报告不抛栈。

    技能此时**已经落盘**，把 traceback 抛给调用方会让 CLI 崩栈、而磁盘状态与打印
    内容对不上（codex 第 107 轮实测：monkeypatch 让 scan 抛 OSError 时整条命令崩）。
    返回 False 表示台账未刷新——调用方据此返回失败，但要说清「技能已在盘上」。
    """
    try:
        scan_and_refresh_all()
        return True
    except Exception as exc:                                     # noqa: BLE001
        print(f"[ERROR] 技能已落盘，但台账刷新失败（{exc}）；"
              f"请稍后手动执行 --scan 补齐台账: {target_dir}")
        return False


def add_external_tool(
    source_path: str,
    tool_name: Optional[str] = None,
    category: str = "general",
    target: str = "custom",
    auto_push_private: bool = True,
    dry_run: bool = False
) -> bool:
    """
    将外部工具/自安装技能拷贝收拢到对应文件夹 (默认 custom 存入 .evolution/custom_skills/) 并自动同步私有 Git
    """
    try:
        src = Path(source_path).resolve()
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

    name = tool_name or src.name
    # 名字与落点必须在写盘前校验。`--name ../x` 会让 target_dir 越出技能根，
    # 而下面「目标已存在 → 先 rmtree 覆盖」就会删掉根外的真实目录再写入
    # （实测：能删掉 .evolution/escaped/important.txt 并写进该目录）。
    # remove_tool 早有这两道闸，add 必须同源——只堵出口不堵入口等于没堵。
    if not name or not _TOOL_NAME_RE.fullmatch(name):
        print(f"[ERROR] 技能名不合法: {name!r}（只允许字母/数字/._-，且不以符号开头）")
        return False
    base = PUBLIC_TOOLS_DIR if target == "public" else CUSTOM_SKILLS_DIR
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
    scope_desc = "公共工具区 (tools/)" if target == "public" else "用户私有进化区 (.evolution/custom_skills/)"

    # 用 lexists 而不是 exists：exists 会跟随链接，**悬空** junction/symlink 会返回 False，
    # 于是下面的链接闸被绕过、copytree 抛未捕获的 FileExistsError（实测 WinError 183）。
    overwritten = os.path.lexists(target_dir)
    if overwritten and _is_link_like(target_dir):
        print(f"[ERROR] 目标 {target_dir} 是符号链接/junction，覆盖会删到被指向的目录，已拒绝")
        return False

    if dry_run:
        print("[dry-run] 将通过门禁并纳管【%s】→ %s（%s）"
              % (name, scope_desc, "覆盖已存在目录" if overwritten else "新建"))
        return True

    if target != "public":
        CUSTOM_SKILLS_DIR.mkdir(parents=True, exist_ok=True)

    if overwritten:
        print(f"[!] 目标已存在，正在覆盖更新: {target_dir}")
        shutil.rmtree(target_dir, ignore_errors=True)

    print(f"[*] 正在将【{name}】收拢至 {scope_desc}: {target_dir} ...")
    try:
        shutil.copytree(src, target_dir, ignore=shutil.ignore_patterns(".git", "__pycache__", ".vscode", "node_modules"))
    except (OSError, shutil.Error) as exc:
        # 拷贝失败必须收敛成「拒绝纳管」而不是把 traceback 抛给调用方：`rmtree(ignore_errors=True)`
        # 会把删不掉的情况吞掉（junction / 被占用 / 权限不足），紧接着 copytree 就抛
        # FileExistsError（WinError 183），调用方只会看到崩溃、拿不到 False（agy 第 41 轮实测）。
        print(f"[ERROR] 收拢拷贝失败，已放弃: {target_dir}（{exc}）")
        # 只清理自己写出的残留：目标是链接时**绝不能** rmtree，否则删的是被指向的目录本体。
        try:
            if os.path.lexists(target_dir) and not _is_link_like(target_dir):
                shutil.rmtree(target_dir, ignore_errors=True)
        except (OSError, RuntimeError):
            pass
        return False

    # 门禁已在写盘前保证 SKILL.md 存在且 description 可解析；这里只做一次落盘后
    # 复核，防止 ignore 规则或并发改动让它在拷贝途中消失（宁可回滚也不留半成品）。
    if not (target_dir / "SKILL.md").exists():
        print(f"[ERROR] 拷贝后 SKILL.md 不见了，正在回滚: {target_dir}")
        shutil.rmtree(target_dir, ignore_errors=True)
        return False

    # 刷新台账：失败要如实报成「已落盘但台账未刷新」，既不能抛栈，也不能静默算成功。
    if not _refresh_registry(target_dir):
        return False

    # 显式 --category 必须落成持久事实：台账每次 `--scan` 都会被 scan_dir 重建，
    # 只改 registry.json 的 category 下一次扫描就退回 infer_category 的结果——
    # 「我明明传了 --category acquire」会变成一次性的假象。持久的那一层是
    # SKILL.md frontmatter 的 x-category（infer_category 自己也以它为权威来源）。
    if category and category != "general":
        if _set_x_category(target_dir / "SKILL.md", category):
            if not _refresh_registry(target_dir):
                return False
            print(f"[OK] 类别已钉为 {category}（写入 SKILL.md 的 x-category）")
        else:
            print(f"[!] 类别 {category!r} 不合法或 frontmatter 不可写，沿用推断结果")

    print(f"[OK] 技能【{name}】已成功归类并登记入库！")

    # 操作日志：记「下载/纳管了什么、从哪来、到哪去」——这一条是「技能从哪来」的唯一记录，
    # 台账 registry.json 只记最终态，看不出是本地写的还是从外部收拢来的。
    try:
        from op_journal import record as _journal_record
        _journal_record(
            "skill.download",
            skill=name,
            source=str(src),
            target=("tools" if target == "public" else "custom_skills"),
            path=str(target_dir),
            overwritten=overwritten,
        )
    except Exception:
        pass

    # 若为用户私有技能，自动触发个人私有 Git 仓库提交与推送！
    if target == "custom" and auto_push_private:
        print("[*] 正在触发用户个人私有进化仓库自动同步与推送...")
        try:
            from sync_evolution import sync_private_evolution
            sync_private_evolution(message=f"feat: onboard custom skill [{name}]", notify=True)
        except Exception as e:
            print(f"[!] 私有 Git 同步提示: {e}")

    return True


# 技能名只允许字母/数字/._-，且不以符号开头。这条正则同时是路径穿越的第一道闸：
# remove 会拼 base/name 再删目录，`../x`、`a/b` 这类值必须在拼接前就被拒。
_TOOL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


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
    if not name or not _TOOL_NAME_RE.fullmatch(name):
        print(f"[ERROR] 技能名不合法: {name!r}（只允许字母/数字/._-，且不以符号开头）")
        return False

    base = PUBLIC_TOOLS_DIR if target == "public" else CUSTOM_SKILLS_DIR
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

    files = sum(1 for p in resolved.rglob("*") if p.is_file())
    if dry_run:
        print(f"[dry-run] 将删除 {resolved}（{files} 个文件）并重扫台账，未做任何改动")
        return True

    shutil.rmtree(resolved)
    print(f"[OK] 已删除 {resolved}（{files} 个文件）")
    scan_and_refresh_all()

    try:
        from op_journal import record as _journal_record
        _journal_record(
            "skill.remove",
            skill=name,
            target=("tools" if target == "public" else "custom_skills"),
            path=str(resolved),
            files=files,
        )
    except Exception:
        pass

    if target == "custom" and auto_push_private:
        print("[*] 正在触发用户个人私有进化仓库自动同步与推送...")
        try:
            from sync_evolution import sync_private_evolution
            sync_private_evolution(message=f"chore: remove custom skill [{name}]", notify=True)
        except Exception as e:
            print(f"[!] 私有 Git 同步提示: {e}")

    return True


def main():
    parser = argparse.ArgumentParser(description="auto-skills 新增工具纳管、双轨归类与私有 Git 自动同步引擎 (v3.0)")
    parser.add_argument("--scan", action="store_true", help="扫描公共 tools/ 与私有 custom_skills/ 重新生成台账")
    parser.add_argument("--add", help="要收拢纳管的外部工具/技能路径")
    # 位置参数是 `auto_router.py install-skill <目录>` 这条文档路径的支撑：
    # 此前 install-skill 会把 <目录> 原样交给本模块，而本模块只认 --add，
    # 于是「照文档敲」得到 `error: unrecognized arguments`（退出码 2）。
    parser.add_argument("dir", nargs="?", help="（可选，等价于 --add）要纳管的技能目录")
    parser.add_argument("--name", help="指定技能名称 (可选，缺省取目录名)")
    parser.add_argument("--category", default="general", help="技能类别 (verify/implement/design/acquire 等)")
    parser.add_argument("--target", choices=["custom", "public"], default="custom", help="归类目标：custom=用户私有进化区(默认)，public=公共内置区")
    parser.add_argument("--no-push", action="store_true", help="私有技能纳管后不自动触发私有 Git 推送")
    parser.add_argument("--list", action="store_true", help="列出当前所有已登记工具与私有技能")
    parser.add_argument("--remove", help="卸载已纳管的技能/工具（删目录 + 重扫台账 + 记 journal）")
    parser.add_argument("--dry-run", action="store_true", help="配合 --add/--remove：过门禁、报计划，但不写盘")

    args = parser.parse_args()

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
        if not PUBLIC_REGISTRY_FILE.exists() or not CUSTOM_REGISTRY_FILE.exists():
            scan_and_refresh_all()
        pub_data = json.loads(PUBLIC_REGISTRY_FILE.read_text(encoding="utf-8")) if PUBLIC_REGISTRY_FILE.exists() else {}
        priv_data = json.loads(CUSTOM_REGISTRY_FILE.read_text(encoding="utf-8")) if CUSTOM_REGISTRY_FILE.exists() else {}
        combined = {
            "public_tools": pub_data.get("tools", {}),
            "custom_private_skills": priv_data.get("tools", {})
        }
        print(json.dumps(combined, ensure_ascii=False, indent=2))
        sys.exit(0)

    if args.scan:
        scan_and_refresh_all()
        sys.exit(0)

    # 缺省（不带任何参数）同样执行 scan。
    # 显式写出 --scan 分支是因为：此前它从不被检查，仅因「缺省也走 scan」
    # 而**偶然**表现正确 —— 一旦有人在这个位置之前插入别的默认动作，
    # --scan 就会静默改行为。显式化之后它不再依赖这种巧合。
    scan_and_refresh_all()


if __name__ == "__main__":
    main()
