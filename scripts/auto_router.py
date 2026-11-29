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

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SELF_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SELF_DIR.parent
INTERNAL_TOOLS = SKILL_ROOT / "tools"


def _cfg_str(key: str, default: str = "") -> str:
    """惰性读配置；读不到返回 default。

    config_manager 在**函数内**导入，与既有 L286 的做法一致 ——
    保持本模块在单文件拷贝出去时也能跑（不依赖同目录的兄弟模块）。
    """
    try:
        import config_manager
        v = config_manager.get_value(key, default)
        return str(v) if v not in (None, "") else default
    except Exception:
        return default


def _resolve_under_root(rel: str, fallback: Path) -> Path:
    """把配置里的路径解析到技能根下；空值或异常一律用 fallback。"""
    try:
        if rel:
            p = Path(str(rel))
            return p if p.is_absolute() else (SKILL_ROOT / p)
    except Exception:
        pass
    return fallback


# 私有进化区工具目录。**以前这里是硬编码**，而配置里有
# `evolution_vault.custom_skills_dir` 却没有任何代码读它 —— 也就是
# 「在配置里改了技能目录」从来不生效（2026-10-02 接线修掉）。
# 缺省值与原硬编码完全一致，所以不填配置的安装行为不变。
PRIVATE_EVOLUTION_TOOLS = _resolve_under_root(
    _cfg_str("evolution_vault.custom_skills_dir"),
    SKILL_ROOT / ".evolution" / "custom_skills")

USER_HOME = Path.home()
# 固定优先根：自带工具 > 私有进化区 > 同级母技能 > 常见 harness 根。
CANDIDATE_ROOTS = [
    INTERNAL_TOOLS,
    PRIVATE_EVOLUTION_TOOLS,
    SKILL_ROOT.parent,
    USER_HOME / ".codex" / "skills",
    USER_HOME / ".agents" / "skills",
    USER_HOME / ".dsh" / "skills",
    USER_HOME / ".workbuddy-ai" / "skills",
]

_DISCOVERED_ROOTS_CACHE: Optional[List[Path]] = None


def discover_skill_roots() -> List[Path]:
    """动态发现本机其它 harness 的 skills 根，补上硬编码列表的盲区。

    硬编码只覆盖 4 个 harness；实测本机存在 20+ 个 skills 根
    （.claude / .hermes / .cursor / .gemini / .codebuddy / .zcode / .openclaw ...），
    用户在那些 harness 里装的技能，硬编码列表一个都解析不到 ——
    「零遗漏多根回退解析」就成了空话。

    判定：<home>/*/skills 与 <home>/.*/skills 中，目录里至少有一个子目录带
    SKILL.md 才算技能根（避免把恰好叫 skills 的无关目录当成根）。
    结果按路径排序后缓存，避免每次解析都扫目录。
    """
    global _DISCOVERED_ROOTS_CACHE
    if _DISCOVERED_ROOTS_CACHE is not None:
        return _DISCOVERED_ROOTS_CACHE

    # Windows 上 glob 对同一目录可能返回大小写不同的多个条目，必须按规范化键去重，
    # 否则同一根会被解析两遍（实测 20 个根被算成 33 个）。
    def _key(x: Path) -> str:
        return os.path.normcase(os.path.abspath(str(x)))

    fixed = {_key(r) for r in CANDIDATE_ROOTS}
    found: List[Path] = []
    seen = set(fixed)
    try:
        candidates = list(USER_HOME.glob("*/skills")) + list(USER_HOME.glob(".*/skills"))
    except Exception:
        candidates = []
    for cand in sorted(candidates, key=lambda x: _key(x)):
        try:
            k = _key(cand)
            if not cand.is_dir() or k in seen:
                continue
            if any((sub / "SKILL.md").exists() for sub in cand.iterdir() if sub.is_dir()):
                found.append(cand)
                seen.add(k)
        except Exception:
            continue

    _DISCOVERED_ROOTS_CACHE = found
    return found


def all_skill_roots() -> List[Path]:
    """固定根优先，其后是动态发现的根（顺序稳定，便于排查命中来源）。"""
    return list(CANDIDATE_ROOTS) + discover_skill_roots()

# 成员定义：(id, 说明, 类别, 激活模式, 匹配正则, 推荐阶段)
MEMBERS = [
    # 0. 前置基准
    ("using-superpowers", "动手前先全盘扫描并激活适用技能（基线第0步）",
     "process", "baseline", None, "pre-flight"),

    ("skills-manager-cli", "驱动 skm 完成多工具技能纳管、跨端软链同步与诊断修复",
     "manage", "match",
     r"\bskm\b|enable.{0,6}skill|disable.{0,6}skill|symlink|symbolic link"
     r"|doctor|adopt|启用.{0,4}skill|禁用.{0,4}skill|符号链接|同步.{0,4}skill"
     r"|skill.{0,4}(没显示|找不到|缺失)|跨工具",
     "manage"),

    ("codex-memory-guard", "跨轮任务边界防护、关键记忆写入与上下文压缩守卫",
     "memory", "match",
     r"memory.?guard|上下文压缩|边界防护|关键记忆|防遗忘|写入记忆|压缩保护",
     "manage"),

    ("nm-skills", "多 Agent 原子任务排他认领、工作台账与并发防撞协调 (v2.0)",
     "coordination", "match",
     r"nm-skills|\bnm\b|牛马|工作登记|agent台账|台账|任务认领|并发冲突|重复任务|排他锁|谁在做什么|agent_word",
     "manage"),

    # 1. 技能供应链
    ("find-skills", "通过 npx skills (skills.sh) 快速检索并立即安装技能",
     "acquire", "match",
     r"how do i do|is there a skill|find.{0,4}a? ?skill|install.{0,6}skill"
     r"|npx skills|有没有.{0,4}skill|找.{0,4}skill|安装.{0,4}skill|技能.{0,4}安装"
     r"|扩展能力|想要.{0,6}能力",
     "acquire"),

    ("skill-discovery", "社区开源技能深度评估、对比与推荐（skills.sh / SkillNet）",
     "acquire", "match",
     r"skill-discovery|evaluate.{0,10}skill|compare.{0,10}skill|community skill"
     r"|评估.{0,4}(skill|技能)|对比.{0,4}(skill|技能)|推荐.{0,4}(skill|技能)"
     r"|搜索.{0,4}社区|skills?\.sh|skillnet 找",
     "acquire"),

    ("skillnet", "SkillNet 技能供应链：将仓库/文档/日志/轨迹萃取沉淀为技能",
     "acquire", "match",
     r"\bskillnet\b|turn.{0,12}(repo|pdf|docx?|pptx?|log|trajectory).{0,12}skill"
     r"|create.{0,6}skill|assess.{0,6}skill|skill library|技能供应链"
     r"|把.{0,10}(文档|仓库|日志|资料).{0,6}(变成|做成|生成).{0,4}skill",
     "acquire"),

    # 2. 系统侦查
    ("codebase-onboarding", "接手陌生仓库系统侦察，输出架构上手指南与映射",
     "understand", "match",
     r"unfamiliar|onboard|codebase.{0,10}(tour|map|understand|overview)"
     r"|first time.{0,15}repo|understand.{0,10}(codebase|project|repo)"
     r"|陌生|不熟悉|第一次看|梳理.{0,6}(项目|代码|架构)|项目架构|代码导览"
     r"|这个项目怎么|读懂|读代码|生成.?claude\.md",
     "understand"),

    # 3. 需求施压
    ("grill-me", "苏格拉底式极限需求施压与方案可行性质询",
     "clarify", "match",
     r"grill.?me|压力测试|可行性质询|方案质询|严苛审查|审视设计|找出漏洞|找破绽|反复推敲|深挖需求",
     "clarify"),

    # 4. 设计门禁
    ("brainstorming", "创造性任务意图/需求/设计硬门禁对话（获批前不实施）",
     "process", "match",
     r"new.?feature|add.{0,12}(function|component|capability|功能|组件|能力)"
     r"|build( me)? |create|design|implement|scaffold|refactor|architect"
     r"|做一?个|搭建|开发|实现|设计一?个|新增|写一?个(程序|工具|脚本|网站|应用|组件|模块)"
     r"|功能开发|创造性|方案设计",
     "design"),

    ("markdown-viewer", "可视化架构图、Mermaid流程图、Vega数据图表生成与渲染",
     "visual", "match",
     r"mermaid|plantuml|vega|diagram|architecture.?chart|可视化图表|架构图|时序图|流程图|状态图"
     r"|画一?个(架构|流程|时序|系统)|图解|数据可视化",
     "design"),

    # 5. 实施构建 (100x 原型流水线 / TDD / YAGNI / CLI / Jupyter)
    #
    # 100x 与 ponytail 是**分工，不是对立**（两者正则都会命中"写个功能"这类请求）：
    #   100x 决定"这个阶段该做到多完整"——它的立场是 over-build 然后让删减变便宜，
    #        并要求证据（截图、属性账本、第二模型评审）才能宣布完成；
    #   ponytail 决定"实现内部要不要留冗余"——能标准库就不加依赖、能一行不写五十行。
    # 同时命中时的执行顺序：先按 100x 的阶段推进，实现细节服从 ponytail。
    # 若用户的简报里有 `no verification` 或明确说"就要最简"，则 100x 退化为
    # 只提供 finish 的证据要求，不启用属性账本。
    ("100x", "把一句话做成经形式验证、截图取证、第二模型评审的原型流水线 (8 阶段 + finish 硬门禁)",
     "implement", "match",
     r"100x|原型|prototype|形式验证|formal.?verif|属性账本|不变量|invariant"
     r"|第二模型|另一个模型(评审|看)|second.?model|judge.?it|ready to ship|能上线吗|可以发布吗"
     r"|几乎能用|almost works|最后一公里|last 10%|差点意思|证据账本|截图证据",
     "implement"),

    ("100x-solo", "单模型全流程：禁止任何子代理与第二模型，以成文自我挑战代替评审",
     "implement", "match",
     r"100x-solo|\bsolo\b|do it all yourself|never delegate|不要子代理|别开子(代理|任务)"
     r"|全都你自己做|自己做全部|禁止委派|不许委派|no subagents",
     "implement"),

    # 「计划下来以后怎么落地」这一组，与 nm-skills 的分工要分清：
    #   nm-skills 管「谁有权做这个任务」（排他锁 / 认领台账），
    #   这组管「拿到的活怎么切、自己按顺序做还是分给子代理并行做」。
    # 三者互斥优于叠加：单人顺序执行选 executing-plans；多任务且互不依赖选
    # dispatching-parallel-agents；需要子代理承接独立子任务选 subagent-driven-development。
    ("executing-plans", "由本会话自己按计划顺序实施（人选了内联执行，或没有子代理工具）",
     "implement", "match",
     r"executing.?plans|按计划.{0,12}(做|执行|实施|实现)|自己执行计划|内联执行|inline execution"
     r"|implement.{0,6}the plan|照着计划做|一步步(实现|做|执行)|逐步(实现|做)"
     r"|(自己|本人).{0,8}(按顺序|顺序|逐步|一步步).{0,6}(做|实现|执行)"
     r"|不开子代理|不用子代理|没有子代理工具|无子代理",
     "implement"),

    ("dispatching-parallel-agents", "把 2 个以上互不依赖、无共享状态的任务并行分派给多个代理",
     "implement", "match",
     r"parallel.?agents?|dispatch.{0,8}agents?|并行.{0,6}(任务|代理|agent)"
     r"|同时(开|跑).{0,4}(几|多)个|多任务并行|并发执行多个|互不依赖的任务",
     "implement"),

    ("subagent-driven-development", "用子代理承接实现计划里的独立任务并逐项验收",
     "implement", "match",
     r"subagent.?driven|子代理驱动|用子代理.{0,6}(开发|实现|做)|子代理.{0,6}验收"
     r"|交给子代理.{0,4}(做|实现)",
     "implement"),

    ("test-driven-development", "TDD 红绿重构铁律：先写失败测试用例，再写业务实现",
     "coding", "match",
     r"\btdd\b|test.?driven|红绿|测试驱动|先写测试|单元测试优先|red.?green",
     "implement"),

    ("ponytail", "极简代码实现（YAGNI原则、标准库优先、不加无谓依赖）",
     "coding", "match",
     r"\bcode\b|coding|write.{0,10}(function|script|program|代码|函数|脚本)"
     r"|fix.{0,6}bug|debug|implement|refactor|dependency|dependencies|library"
     r"|写代码|改代码|编码|重构|修bug|调试代码|选.{0,4}依赖|最简实现|yagni|ponytail",
     "implement"),

    ("cli-creator", "将 API、现有脚本或服务快速构建为标准工业级可组合 CLI 工具",
     "tooling", "match",
     r"cli|command.?line|curl|sdk|wrapper|构建cli|命令行工具|生成cli|做成命令行|做成工具",
     "implement"),

    ("ppt-skill", "演示文稿工业级制作、存量美化重构、异形蒙版裁剪、智能生图与视觉走查",
     "presentation", "match",
     r"\bpptx?\b|powerpoint|slides?|keynote|演示文稿|幻灯片|做ppt|做演示|美化ppt|改ppt|ppt排版|生成ppt|重构ppt",
     "implement"),

    ("jupyter-notebook", "创建、脚手架与调试 Jupyter Notebook (.ipynb) 科研交互实验",
     "research", "match",
     r"jupyter|notebook|\.ipynb|数据探索|实验笔记|交互式探索",
     "implement"),

    # 6. 质量、排错与安全
    #
    # 100x-judge 与 code-review 的分界：code-review 审"这次 diff 本身"
    # （逻辑/安全/复杂度），100x-judge 让**第二个模型**去跑、去看成品，
    # 只问一句"is this ready to ship, be brutal"，并把发现逐条 triage。
    # 二者可叠加：先 code-review 自查，再 100x-judge 换人复评。
    ("100x-judge", "让第二个模型评审已建成的成果：评审轮 + 逐条 triage + 复评，不新建",
     "verify", "match",
     r"100x-judge|judge.?it|is this ready to ship|ready to ship|第二模型|另一个模型(评审|看)"
     r"|换个模型(看|评)|评审轮|review.?round|能上线吗|能不能发",
     "verify"),

    ("systematic-debugging", "4步系统性根因诊断环：复现->溯源->微创修复->防退化",
     "verify", "match",
     r"debug|troubleshoot|bug|trace|diagnose|error|exception|fail|crash"
     r"|排错|找bug|报错|崩溃|异常|系统性调试|根因|定位问题|修不好|排查",
     "verify"),

    ("code-review", "多维度代码严审：逻辑正确性、安全漏洞、复杂度与可测性",
     "verify", "match",
     r"code.?review|pr.?review|diff|审查代码|代码评审|代码走查|核对代码|走查|找茬",
     "verify"),

    ("security-best-practices", "语言与框架特定安全最佳实践审查、漏洞扫描与防御加固",
     "verify", "match",
     r"security|vulnerability|safe|injection|xss|csrf|sql.?injection|hardcoded|secret"
     r"|安全审查|漏洞|安全加固|安全检查|安全合规|密码泄露|注入漏洞",
     "verify"),

    ("authorized-pentest-guard", "授权攻防演练、渗透测试、漏洞PoC与防误拒技术守卫",
     "verify", "match",
     r"pentest|exploit|payload|bypass|overflow|privilege|ctf|渗透|攻防|漏洞验证|绕过|提权|逆向分析|反编译|红队|靶场",
     "verify"),

    ("hacker-skills", "统一安全工程总入口：渗透测试、逆向反编译、漏洞挖掘与CTF红队演练",
     "security", "match",
     r"\bhacker\b|渗透测试|逆向工程|逆向分析|反编译|固件安全|二进制安全|漏洞利用|红队演练",
     "verify"),

    ("playwright", "真实浏览器端到端自动化测试、表单录制、截图与数据爬取",
     "verify", "match",
     r"playwright|e2e|browser.?test|headless|ui.?test|web.?automation"
     r"|浏览器自动化|端到端测试|页面测试|UI自动化|自动化录制",
     "verify"),

    ("gh-fix-ci", "排查与自动修复 GitHub Actions CI/CD 流水线报错与检查失败",
     "verify", "match",
     r"gh-fix-ci|github.?action|ci.?fail|check.?fail|workflow.?fail|pr.?check"
     r"|ci失败|actions报错|工作流失败|检查挂了|修ci",
     "verify"),

    # 7. 收尾与交接
    ("codex-project-closeout", "工程交付收尾归档、交付物核验与知识库落盘",
     "closeout", "match",
     r"closeout|交付|收尾|完工|结项|归档任务|交付清单",
     "handoff"),

    ("team-handoff", "多 Agent / 多环境无损任务交接协议与复盘检查点",
     "handoff", "match",
     r"handoff|team.?handoff|交接|换会话|换agent|给下一个|交接文档|任务移交",
     "handoff"),

    ("memory-consolidate", "长期记忆梳理、合并去重、冲突裁决与项目事实归档",
     "memory", "match",
     r"consolidate|梳理记忆|整理记忆|记忆合并|去重记忆|记忆归档",
     "handoff"),

    # 8. 人格与表达层
    ("talk-like-girlfriend", "口令门控女友人格层（仅影响表达语气，不改变技术实质）",
     "persona", "explicit",
     r"/gf(\s+off)?|girlfriend.?mode|talk like (my )?girlfriend|be my girlfriend"
     r"|女友模式|女朋友.{0,2}(语气|模式|说话)|当我女朋友",
     "persona"),

    ("caveman", "极简洞穴人超紧凑表达模式（输出精简 65%，保持技术纯粹性）",
     "efficiency", "explicit",
     r"/caveman(\s+off)?|caveman.?mode|talk like caveman|less tokens|be brief"
     r"|少说废话|极简模式|精炼回答|洞穴人",
     "persona"),

    ("no-negative-echo", "消除此地无银三百两式的纠错痕迹与多余解释，保持干净交付",
     "cleanliness", "match",
     r"no-negative-echo|不要废话|别解释为什么错|直接给结果|消除痕迹",
     "persona"),
]

import config_manager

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

# 轻量/微小任务判别特征
MICRO_TASK_PATTERNS = [
    r"^(查|看|找|列出|解释|说明|翻译|打印|echo|cat|ls|pwd|status|git status)",
    r"(怎么用|是什么|为什么|啥意思|如何配置|参数是什么)",
    r"(改一下(文案|注释|路径|常量|变量名|端口))",
    r"(只看|仅需|简单看一下|一句话|快速看下)"
]


def classify_task_tier(query: str, explicit_mode: str = "auto") -> Tuple[str, str]:
    """
    判断任务属于 FAST_PATH 还是 FULL_SDLC
    """
    if explicit_mode == "fast":
        return "FAST_PATH", "用户显式指定 --mode fast 极速通道"
    if explicit_mode == "full":
        return "FULL_SDLC", "用户显式指定 --mode full 全流程通道"

    q_strip = query.strip()
    # 规则 1: 文本长度非常简短且未包含复杂开发动词
    if len(q_strip) <= 18:
        if not re.search(r"开发|重构|架构|搭建|系统|渗透|红队|安全测试|全流程", q_strip):
            return "FAST_PATH", "短指令且无宏大架构动词，自动进入极速模式以节省 Token"

    # 规则 2: 命中轻量查询/单行微改特征
    for p in MICRO_TASK_PATTERNS:
        if re.search(p, q_strip, re.I):
            return "FAST_PATH", f"匹配轻量微小任务模式 '{p}'，跳过前置仪式直接直达"

    # 规则 3: 默认走向完整流程
    return "FULL_SDLC", "综合判定为中大型工程任务，拉起标准 SDLC 生命周期流水线"


def resolve_member_path(name: str) -> Tuple[Optional[Path], str]:
    for root in all_skill_roots():
        target = root / name / "SKILL.md"
        if target.exists():
            if root == INTERNAL_TOOLS:
                origin = "internal_tools"
            elif root == PRIVATE_EVOLUTION_TOOLS:
                origin = "private_evolution"
            else:
                origin = "external_hub"
            return target, origin
    return None, "missing"


def get_custom_private_members() -> List[Tuple[str, str, str, str, str, str]]:
    """
    动态扫描 .evolution/custom_skills/ 注册台账，加载用户个人自安装与私有技能
    """
    custom_reg = PRIVATE_EVOLUTION_TOOLS / "registry.json"
    if not custom_reg.exists():
        return []
    try:
        data = json.loads(custom_reg.read_text(encoding="utf-8"))
        res = []
        for name, info in data.get("tools", {}).items():
            label = info.get("description", f"私有自定义技能 {name}")[:50]
            cat = info.get("category", "implement")
            # 正则模式：匹配技能名称或常见别名
            kw = re.escape(name)
            res.append((name, f"【私有技能】{label}", cat, "match", kw, cat))
        return res
    except Exception as _e:
        # 静默返回空列表会让路由看不到任何私有技能，而使用者只会发现「私有技能没被匹配」——
        # 必须留痕，否则又是一个「没报错 = 正常」的假象。
        _db_note("custom_members", _e)
        return []


def get_all_members() -> List[Tuple[str, str, str, str, str, str]]:
    return list(MEMBERS) + get_custom_private_members()


def build_smart_plan(query: str, mode: str = "auto") -> Dict[str, Any]:
    q = query
    # 路由决策耗时基准。三条落库点（fast / full / cmd_trace）共用它——
    # 以前它们直接调 record_tool_trace_db 而不传 duration_ms，走默认值 0，
    # 于是 experience_mining 的「平均耗时」恒为 0.0ms（库里 489 行全 0）。
    _t0 = time.time()
    persona_off = bool(PERSONA_OFF.search(q))
    tier, tier_reason = classify_task_tier(q, explicit_mode=mode)

    all_members = get_all_members()
    selected = []

    # 如果是 FAST_PATH：只匹配 1 个最关键的实施/回答技能（或空），绝对跳过 baseline (using-superpowers) 与 design 门禁！
    if tier == "FAST_PATH":
        # 寻找是否有强相关的单个专精技能（如 ponytail 或 cli）
        for name, label, cat, m_mode, pat, stage in all_members:
            if m_mode == "match" and pat:
                m = re.search(pat, q, re.I)
                if m:
                    path_obj, origin = resolve_member_path(name)
                    selected.append({
                        "skill": name,
                        "label": label,
                        "category": cat,
                        "stage": stage,
                        "mode": m_mode,
                        "why": f"极速直达: 命中 '{m.group(0)}'",
                        "installed": path_obj is not None,
                        "origin": origin,
                        "path": str(path_obj) if path_obj else None
                    })
                    break  # 极速模式最多选 1 个最匹配的技能，不再叠加

        plan_fast = {
            "query": q,
            "task_tier": "FAST_PATH",
            "tier_reason": tier_reason,
            "token_saving_mode": True,
            "pipeline": [
                {
                    "order": i,
                    "skill": s["skill"],
                    "stage": s["stage"],
                    "role": s["label"],
                    "why": s["why"],
                    "origin": s["origin"],
                    "path": s["path"]
                }
                for i, s in enumerate(selected)
            ],
            "primary_focus": selected[0]["skill"] if selected else "direct_reply",
            "advisory_notes": [
                "⚡ 已启用极速模式 (Fast Path)：跳过 using-superpowers 前置扫描与设计门禁，直达实施或回答，节省 90%+ Token！"
            ],
            "execution_rule": "直接完成用户所需小任务，无需复杂的流程报告与形式化卡片。"
        }
        try:
            import db_sync
            db_sync.record_router_audit_db(q, plan_fast)
            db_sync.record_tool_trace_db(
                "auto-skills", "auto_router", action="route_dispatch",
                user_query=q, stage="pre-flight", input_params={"mode": mode},
                output_summary=_trace_summary(plan_fast),
                duration_ms=int((time.time() - _t0) * 1000),
                project_root=str(Path.cwd()))
        except Exception as _e:
            _db_note("route_trace(fast)", _e)
        return plan_fast

    # FULL_SDLC 完整模式：
    for name, label, cat, m_mode, pat, stage in all_members:
        why = None
        if m_mode == "baseline":
            why = "流程基座：动手前先全盘扫描可用技能，杜绝盲目实施"
        elif m_mode == "explicit":
            m = re.search(pat, q, re.I) if pat else None
            if not m:
                continue
            if persona_off:
                why = f"用户要求退出模式 ({m.group(0)})"
            else:
                why = f"显式口令触发: '{m.group(0)}'"
        else:
            m = re.search(pat, q, re.I) if pat else None
            if not m:
                continue
            why = f"命中任务特征: '{m.group(0)}'"

        path_obj, origin = resolve_member_path(name)
        selected.append({
            "skill": name,
            "label": label,
            "category": cat,
            "stage": stage,
            "mode": m_mode,
            "why": why,
            "installed": path_obj is not None,
            "origin": origin,
            "path": str(path_obj) if path_obj else None
        })

    # 检查是否永远默认启用 nm-skills 协同排他台账 (Flagship Priority)
    always_nm = config_manager.get_value("nm_skills.always_enable_project_ledger", True)
    if always_nm:
        if not any(s["skill"] == "nm-skills" for s in selected):
            nm_path, nm_origin = resolve_member_path("nm-skills")
            selected.append({
                "skill": "nm-skills",
                "label": "【旗舰协同门禁】多 Agent 原子任务认领、租约排他防撞与项目台账 (agent_word/)",
                "category": "handoff",
                "stage": "coordination",
                "mode": "baseline",
                "why": "协同铁律：修改代码前必须通过 auto_router.py claim 抢占排他锁，杜绝多 Agent 任务冲突与同号覆盖",
                "installed": nm_path is not None,
                "origin": nm_origin,
                "path": str(nm_path) if nm_path else None
            })

    # 按生命周期阶段排序
    selected.sort(key=lambda s: (-1 if s["mode"] == "baseline" and s["stage"] == "pre-flight" else (0 if s["stage"] == "coordination" else STAGE_ORDER.get(s["stage"], 8))))
    for i, s in enumerate(selected):
        s["order"] = i

    non_base = [s for s in selected if s["stage"] not in ("pre-flight", "coordination")]
    primary = non_base[0]["skill"] if non_base else "using-superpowers"

    notes = []
    acquire = [s["skill"] for s in selected if s["category"] == "acquire"]
    if len(acquire) > 1:
        notes.append("检测到多个获取通道：快速安装 -> find-skills；对比评估 -> skill-discovery；材料沉淀 -> skillnet")

    missing = [s["skill"] for s in selected if not s["installed"]]
    if missing:
        notes.append(f"发现未安装成员: {missing}，可通过 tools/ 下收拢组件或 skm 纳管补全")

    # AOCI-CODE 全局认知地图状态感知 (非阻塞，纯只读)
    try:
        import aoci_cognition
        cog_need = aoci_cognition.check_project_cognition_need(Path.cwd())
        if cog_need and not cog_need.get("has_cognition"):
            m = cog_need.get("metrics", {})
            notes.append(
                f"[AOCI 认知地图] 当前代码规模已达中大型标准（{m.get('source_files', 0)} 个源码文件 / {m.get('code_lines', 0)} 行代码），"
                "建议通过 `python scripts/auto_router.py aoci init` 建立 AOCI 全局认知索引。"
            )
    except Exception:
        pass

    # tier 反映「任务复杂度判定」，pipeline 反映「本次实际派发的成员」——两者允许不等，
    # 但必须说清楚。2026-11-14 实测：一句「补 README 段落」被判 FULL_SDLC，而 pipeline
    # 只有 using-superpowers(pre-flight) + nm-skills(coordination) 两步，因为 MEMBERS 里
    # 没有任何文档类成员；tier_reason 却写着「拉起标准 SDLC 生命周期流水线」，调用方会
    # 误以为已进入实现阶段。
    pipeline_complete = bool(non_base)
    if not pipeline_complete:
        tier_reason = (
            f"{tier_reason.rstrip('。；')}；但本次未命中任何实现类成员，"
            "pipeline 仅含流程基座与协同门禁，请按 pipeline 实际内容执行"
        )

    plan_result = {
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
            "rule": "【原子互斥保障】任何 Agent 动手写代码前必须运行 claim 获得排他锁；任务完成后运行 done 释放锁并归档日志",
            "quick_commands": {
                "claim": "python scripts/auto_router.py claim --task-id <ID> --task <NAME> --files <FILES>",
                "board": "python scripts/auto_router.py board",
                "check_file": "python scripts/auto_router.py check-file --files <FILES>",
                "renew": "python scripts/auto_router.py renew --task-id <ID> --extend 30",
                "done": "python scripts/auto_router.py done --task-id <ID> --changes <CHANGES> --files <FILES>"
            }
        },
        "pipeline": [
            {
                "order": s["order"],
                "skill": s["skill"],
                "stage": s["stage"],
                "role": s["label"],
                "why": s["why"],
                "origin": s["origin"],
                "path": s["path"]
            }
            for s in selected
        ],
        "primary_focus": primary,
        "persona_off": persona_off,
        "missing_members": missing,
        "advisory_notes": notes,
        "execution_rule": "严格按照 pipeline 顺序依序执行各成员技能规范，各成员 SKILL.md 为单一事实源。"
    }
    # 路由调用全链路自动落库：审计流水 + 工具链调用轨迹
    try:
        import db_sync
        db_sync.record_router_audit_db(q, plan_result)
        db_sync.record_tool_trace_db(
            "auto-skills", "auto_router", action="route_dispatch",
            user_query=q, stage="pre-flight", input_params={"mode": mode},
            output_summary=_trace_summary(plan_result),
            duration_ms=int((time.time() - _t0) * 1000),
            project_root=str(Path.cwd()))
    except Exception as _e:
        _db_note("route_trace(full)", _e)

    return plan_result


def _db_note(where: str, exc: BaseException) -> None:
    """落库失败留痕。以前这里是 `except Exception: pass`——「没报错」被当成「在写」，
    正是 record_tool_trace_db 长期没被调用却无人发现的原因。"""
    try:
        log_dir = Path(__file__).resolve().parent.parent / ".evolution"
        log_dir.mkdir(parents=True, exist_ok=True)
        from datetime import datetime as _dt
        with open(log_dir / "db_sync_errors.log", "a", encoding="utf-8") as f:
            f.write(f"{_dt.now().isoformat(timespec='seconds')} [auto_router:{where}] "
                    f"{type(exc).__name__}: {exc}\n")
    except Exception:
        pass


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
        import db_sync
        ok = db_sync.record_tool_trace_db(
            a.skill, a.tool_name, action=a.action, user_query=a.query, stage=a.stage,
            output_summary=a.summary, status=a.status, error_message=a.error,
            duration_ms=a.duration_ms,
            project_root=a.project_root or str(Path.cwd()), client=a.client)
        print(json.dumps({"ok": bool(ok), "tool": a.tool_name, "action": a.action,
                          "stage": a.stage}, ensure_ascii=False))
        return 0 if ok else 3
    except Exception as e:
        _db_note(f"cmd_trace:{a.tool_name}", e)
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 3


def cmd_list():
    all_members = get_all_members()
    report = {
        "auto_skills_root": str(SKILL_ROOT),
        "internal_tools_root": str(INTERNAL_TOOLS),
        "private_evolution_root": str(PRIVATE_EVOLUTION_TOOLS),
        "total_bundled_members": len(all_members),
        "members": []
    }
    for name, label, cat, mode, _, stage in all_members:
        path_obj, origin = resolve_member_path(name)
        report["members"].append({
            "skill": name,
            "label": label,
            "category": cat,
            "stage": stage,
            "activation": mode,
            "installed": path_obj is not None,
            "origin": origin,
            "resolved_path": str(path_obj) if path_obj else None
        })
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main():
    # 0. 首次启动前置引导检查：确保任意 Agent 首次调用时辅助用户完成基础配置
    if not config_manager.is_configured():
        if len(sys.argv) > 1 and sys.argv[1] in ("setup", "--help", "-h"):
            import wizard_setup
            return wizard_setup.main()
        else:
            print("\n" + "=" * 72)
            print("⚡ 【首次调用向导】检测到 auto-skills 尚未完成初始配置！")
            print("   为确保多 Agent 协同防撞与个人私有资产隔离，系统正自动启动首次配置向导...")
            print("=" * 72)
            import wizard_setup
            wizard_setup.run_auto_setup(
                always_nm=True,
                girlfriend_mode=False,
                kb_sync_gf=True,
                private_git="",
                connect_all_agents=True
            )

    # 1. 优先检测是否为 nm-skills 多 Agent 协同排他子命令
    if len(sys.argv) > 1 and sys.argv[1] in ("claim", "done", "board", "release", "gc", "renew", "check-file", "whoami", "log"):
        try:
            import nm_register
            return nm_register.main()
        except ImportError:
            try:
                from tools.nm_skills.scripts import nm_register
                return nm_register.main()
            except Exception as e:
                print(f"[ERROR] 调用 nm-skills 协同模块失败: {e}")
                sys.exit(1)

    # 2. 检测是否为配置引导子命令 (setup / wizard)
    if len(sys.argv) > 1 and sys.argv[1] in ("setup", "wizard"):
        try:
            import wizard_setup
            sys.argv.pop(1)
            return wizard_setup.main()
        except Exception as e:
            print(f"[ERROR] 调用配置向导失败: {e}")
            sys.exit(1)

    # 3. 检测是否为跨 Agent 连接子命令 (connect-agents)
    if len(sys.argv) > 1 and sys.argv[1] in ("connect-agents", "agent-sync"):
        try:
            import wizard_setup
            wizard_setup.connect_agents()
            sys.exit(0)
        except Exception as e:
            print(f"[ERROR] 跨 Agent 连接失败: {e}")
            sys.exit(1)

    # 4. 检测是否为个人私有进化同步子命令 (sync-private / private-sync)
    if len(sys.argv) > 1 and sys.argv[1] in ("sync-private", "private-sync"):
        try:
            import sync_evolution
            # 去除首个参数后再转发
            sys.argv.pop(1)
            return sync_evolution.main()
        except Exception as e:
            print(f"[ERROR] 调用私有同步模块失败: {e}")
            sys.exit(1)

    # 4.1 从私有库拉取 (pull-private / private-pull)
    # 与 sync-private 是同一模块的两个方向：一个是把本机改动传上去，一个是把别端改动取回来。
    if len(sys.argv) > 1 and sys.argv[1] in ("pull-private", "private-pull"):
        try:
            import sync_evolution
            sys.argv.pop(1)
            sys.argv.insert(1, "--pull")
            return sync_evolution.main()
        except Exception as e:
            print(f"[ERROR] 调用私有拉取失败: {e}")
            sys.exit(1)

    # 4.2 操作日志 (journal / oplog)：拉取、下载、上传、记忆四类动作的查看入口
    if len(sys.argv) > 1 and sys.argv[1] in ("journal", "oplog"):
        try:
            import op_journal
            sys.argv.pop(1)
            return op_journal.main()
        except Exception as e:
            print(f"[ERROR] 调用操作日志模块失败: {e}")
            sys.exit(1)

    # 5. 检测是否为技能自安装/纳管子命令 (install-skill / onboard-skill)
    if len(sys.argv) > 1 and sys.argv[1] in ("install-skill", "onboard-skill"):
        try:
            import tool_onboarder
            sys.argv.pop(1)
            return tool_onboarder.main()
        except Exception as e:
            print(f"[ERROR] 调用工具纳管模块失败: {e}")
            sys.exit(1)

    # 6. 检测是否为数据库管理与经验挖掘子命令 (db / experience)
    if len(sys.argv) > 1 and sys.argv[1] in ("db", "database"):
        try:
            import db_sync
            sys.argv.pop(1)
            return db_sync.main()
        except Exception as e:
            print(f"[ERROR] 调用数据库模块失败: {e}")
            sys.exit(1)

    if len(sys.argv) > 1 and sys.argv[1] in ("experience", "exp"):
        try:
            import experience_mining
            sys.argv.pop(1)
            return experience_mining.main()
        except Exception as e:
            print(f"[ERROR] 调用经验挖掘模块失败: {e}")
            sys.exit(1)

    # 7. 显式记录一次工具链调用 (trace)
    if len(sys.argv) > 1 and sys.argv[1] == "trace":
        return cmd_trace(sys.argv[2:])

    # 7.5 AOCI-CODE 全局认知地图与规模探测子命令 (aoci / cognition)
    if len(sys.argv) > 1 and sys.argv[1] in ("aoci", "cognition"):
        try:
            import aoci_cognition
            sys.argv.pop(1)
            return aoci_cognition.main(sys.argv[1:])
        except Exception as e:
            print(f"[ERROR] 调用 AOCI 认知模块失败: {e}")
            sys.exit(1)

    # 8. 显式路由子命令 (route)：剥离子命令名后再交给 build_smart_plan。
    #
    # 不加这一段会有一个隐蔽的**档位误判**：`route` 会落进兜底的
    # `" ".join(args.query)`，于是 `auto_router.py route 更新 README 的安装说明`
    # 传给判定函数的其实是「route 更新 README 的安装说明」——多了 6 个字符，
    # 让原本 15 字（<=18 阈值，应走 FAST_PATH）的任务变成 21 字，落到
    # 「默认走向完整流程」规则，把省 Token 的极速模式误升成完整 SDLC。
    # 实测确认：函数直调判 FAST_PATH，CLI 判 FULL_SDLC。
    if len(sys.argv) > 1 and sys.argv[1] == "route":
        sys.argv.pop(1)

    ap = argparse.ArgumentParser(description="auto-skills 智能化自适应工作流调度引擎 (v3.0 旗舰双轨版，深度融合 nm-skills 协同排他锁、MySQL 自动落库与私有 Git 同步)")
    ap.add_argument("query", nargs="*", help="任务描述文本，或协同/数据库子命令 (claim/done/board/renew/whoami/setup/connect-agents/db/experience/sync-private/install-skill)")
    ap.add_argument("--mode", choices=["auto", "fast", "full"], default="auto", help="路由模式：auto 自动评估复杂度，fast 极速省Token，full 完整SDLC")
    ap.add_argument("--list", action="store_true", help="列出所有收编成员与其自适应解析状态")
    args = ap.parse_args()

    if args.list:
        sys.exit(cmd_list())

    if not args.query:
        ap.error("请提供任务描述，或传入 --list 查看支持的成员技能，或使用 claim/done/board 协同子命令")

    plan = build_smart_plan(" ".join(args.query), mode=args.mode)
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    sys.exit(0)


if __name__ == "__main__":
    main()
