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

# 两个 reconfigure 必须**各自** try：stdout 若是 io.StringIO（测试里常见），
# 它没有 .reconfigure，同一个 try 会让后面的 stderr.reconfigure 被整段跳过
# （agy 第 58 轮 low B9：STDERR_RECONF_CALLED=False）。
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
# stderr 同样要钉：向导整段重定向到 stderr 后 wizard_setup 会再 reconfigure 一次，
# 中间那段若还是 Windows 默认 gbk，就会写出乱码（agy 第 57 轮 low）。
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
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
     r"\bskm\b|skills.?manager(-cli)?|enable.{0,6}skill|disable.{0,6}skill|symlink|symbolic link"
     r"|doctor|adopt|启用.{0,4}skill|禁用.{0,4}skill|符号链接|同步.{0,4}skill"
     r"|skill.{0,4}(没显示|找不到|缺失)|跨工具",
     "manage"),

    ("codex-memory-guard", "跨轮任务边界防护、关键记忆写入与上下文压缩守卫",
     "memory", "match",
     r"memory.?guard|上下文压缩|边界防护|关键记忆|防遗忘|写入记忆|压缩保护"
     # 「把当前进度写进 HANDOFF.md」是它的典型说法：裸 HANDOFF 只有 7 字符，
     # 会被 team-handoff 抢走；带扩展名的 HANDOFF.md 才是 checkpoint 语义。
     r"|HANDOFF\.md|(?:当前|任务)?进度.{0,4}(?:写|记|存|落)(?:进|到|入|下)"
     r"|(?:写|记|存|落)(?:进|到|入).{0,4}(?:HANDOFF|记忆|checkpoint)",
     "manage"),

    ("nm-skills", "多 Agent 原子任务排他认领、工作台账与并发防撞协调 (v2.0)",
     "coordination", "match",
     r"nm-skills|\bnm\b|牛马|工作登记|agent台账|台账|任务认领|并发冲突|重复任务|排他锁|谁在做什么|agent_word",
      "coordination"),

    # 1. 技能供应链
    ("find-skills", "通过 npx skills (skills.sh) 快速检索并立即安装技能",
     "acquire", "match",
     r"how do i do|is there a skill|(find|search).{0,12}a? ?skill|install.{0,6}skill"
     # `{0,12}` 够不着「有没有能做代码评审以及安全检查的skill」(中间 14 字)，
     # 纯找技能句因此零命中、只剩流程基座（agy 第 46 轮第 8 项 CL-3/CL-4）。
     r"|npx skills|有没有[^，。；;]{0,40}(skill|技能)|(找|搜|寻).{0,30}(skill|技能)|安装.{0,12}(skill|技能)"
      # 「装/弄/搞一个能做图的技能」是找现成的装，不是自己造；
      # 不在词表里就会零命中、被造技能兜底抢走（第 54 轮实测）。
      r"|(?:装一?个?|弄一?个|搞一?个|来一?个|安一?个).{0,12}(skill|技能)"
      # 英文语序：`look for a skill` / `recommend me a skill` / `i need a skill`
      # 不被上一行 `(find|search).{0,12}a? ?skill` 覆盖（agy 第 58 轮 B3）。
      # **只能加在成员词表这里**——加进 `_VETO["find-skills"]` 会变成
      # 「只要在找技能就否决 find-skills」，把这三句全判成不该派（B3 已实测踩过）。
      r"|(?:look\s+for|recommend(?:\s+me)?|i\s+need)\s+(?:me\s+)?(?:a\s+|an\s+)?(?:\w+\s+){0,2}?skills?\b"
      r"|skills?\s*市场|技能市场|技能商店|技能仓库"
     r"|(?:pdf|word|docx?|xlsx|excel|markdown|md|csv|html|txt)[^。；;]{0,8}(?:转|转换|导出)[^。；;]{0,8}(?:pdf|word|docx?|xlsx|excel|markdown|md|csv|html|txt|图片)"
     r"|扩展能力|想要.{0,6}能力"
     # 「有什么现成的技能能干这个」是最常见的问法之一，旧词表只认 找/搜/有没有（可达性普查）
     r"|有什么[^，,；;。！!？?\n]{0,10}(?:技能|skill)|(?<!没)现成的?(?:技能|skill)"
     r"|(?:想要|要|给我|来)一?个[^。；;]{0,20}(?:skill|技能)"
     # `_SKILL_FIND` 认 求/哪(里|儿|能|个)/推荐，成员词表也必须认：否则 skill_mode 判成
     # find 把领域成员压掉，而 find-skills 自己又没命中，整句变 []（agy 第 50 轮 #2）。
     r"|求(?:一?个)?[^，。；;]{0,20}(?:skill|技能)"
     r"|哪(?:里|儿|能|个)[^，。；;]{0,20}(?:skill|技能)"
     r"|推荐[^，。；;]{0,20}(?:skill|技能)"
     # 「有什么比较好的能做代码评审的技能推荐吗」：推荐动词在技能名词**之后**，
     # tail 锚不允许尾巴里塞「推荐」，单列一支（agy 第 49 轮 M-6-4）。
     r"|(?:有什么|有没有|求|想要|想找)[^，,；;。！!？?\n]{0,20}?"
     r"(?:技能|skill)[^，,；;。！!？?\n]{0,8}(?:推荐|介绍|可选)",
     "acquire"),

    ("skill-discovery", "社区开源技能深度评估、对比与推荐（skills.sh / SkillNet）",
     "acquire", "match",
     r"skill-discovery|evaluate.{0,10}skill|compare.{0,10}skill|community skill"
     r"|评估.{0,10}(skill|技能)|对比.{0,10}(skill|技能)|推荐.{0,10}(skill|技能)"
     r"|评估.{0,4}(skill|技能)|对比.{0,4}(skill|技能)|推荐.{0,4}(skill|技能)"
     # 不能收 `skillnet 找`：那是 skillnet 成员自己的活。它 10 字压过 `\bskillnet\b`
     # 的 8 字，实测「用skillnet找一个做PPT的技能」在 FAST_PATH 被派成 skill-discovery
     # （agy 第 35 轮第 7 项）。原来这两行还与上面两行逐字重复，一并去掉。
     r"|搜索.{0,4}社区|skills?\.sh"
     # `这几个技能哪个更好` 是选型比较，没写「对比」也不该零命中（可达性普查）
     r"|(?:几个|这些|那些|多个)?(?:技能|skill)[^，,；;。！!？?\n]{0,8}(?:哪个|哪些|谁)\s*(?:更)?(?:好|强|靠谱|合适|值得)"
     # 「这个技能靠不靠谱，值不值得装」是判断某技能值不值得用，句子里常常**没有**
     # 评估/对比/推荐 这类动词，也没有「哪个/谁」结构 —— 上面那条覆盖不到，探针实测
     # 零命中（落 direct_reply）。按「技能 ↔ 质量谓词」共现、距离 10 字内补两支，
     # 前后序各一支（谓词前置时「值不值得装这个技能」也要能命中）。
     r"|(?:技能|skill)[^，,；;。！!？?\n]{0,10}(?:靠不靠谱|靠谱吗|靠得住吗|值不值得|值得装|值得用)"
     r"|(?:靠不靠谱|靠谱吗|靠得住吗|值不值得|值得装|值得用)[^，,；;。！!？?\n]{0,10}(?:技能|skill)"
     # 更口语的一批：`哪些开源的 skill 比较靠谱`、`好不好用、安全不安全`、
     # `找一个好用的代码评审 skill`、`推荐几个优质的做 PPT 的 skill`——
     # 它们原先零命中或只派 find-skills（agy 第 61 轮第 8 项 8a-8d）。
     r"|(?:技能|skill)[^，,；;。！!？?\n]{0,12}(?:比较靠谱|靠谱|好用|优质|质量|安全不安全|好不好用)"
     r"|(?:好用|优质|靠谱)[^，,；;。！!？?\n]{0,12}(?:技能|skill)"
     r"|推荐[^，,；;。！!？?\n]{0,16}(?:技能|skill)",
     "acquire"),

    ("skillnet", "SkillNet 技能供应链：将仓库/文档/日志/轨迹萃取沉淀为技能",
     "acquire", "match",
     # 不需要 `\s*(?:搜|找|查|看|装|建)?` 那层：抢跑的对手（skill-discovery 词表里的
     # `skillnet 找`）已经删掉，裸 `\bskillnet\b` 就是唯一命中。变异 M38-3b 实测：
     # 把扩展去掉仍 626/626 全绿 ⇒ 属冗余，不留。真正要守的是「对手不许再收 skillnet」。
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
     r"|这个项目怎么|读懂|读代码|生成.?claude\.md"
     # 真实说法是「我刚接手这个仓库，帮我摸清代码结构」，此前零命中（pipeline 为空）。
     r"|接手.{0,8}(仓库|项目|代码|工程)|摸清.{0,6}(代码|结构|项目|架构)"
     r"|熟悉.{0,6}(代码|项目|仓库)|代码.{0,4}(结构|地图).{0,4}(怎么|在哪|梳理)",
     "understand"),

    # 3. 需求施压
    ("grill-me", "苏格拉底式极限需求施压与方案可行性质询",
     "clarify", "match",
     r"grill.?me|压力测试|可行性质询|方案质询|严苛审查|审视设计|找出漏洞|找破绽|反复推敲|深挖需求"
     # 「把这个方案反复拷问一遍」此前零命中（pipeline 为空）。
     r"|拷问|盘问|追问.{0,6}(方案|设计|需求)|挑战.{0,4}(方案|设计|假设)|压力.{0,4}测试",
     "clarify"),

    # 4. 设计门禁
    ("brainstorming", "创造性任务意图/需求/设计硬门禁对话（获批前不实施）",
     "process", "match",
     r"new.?feature|add.{0,12}(function|component|capability|功能|组件|能力)"
     r"|build( me)? |create|design|implement|scaffold|refactor|architect"
     r"|做一?个|搭建|开发|实现|设计一?个|新增|写一?个.{0,10}(程序|工具|网站|应用|组件|模块|系统)|写一?个(?:不用|不要|别用|无需)[^，。；;]{0,24}(skill|技能|程序|工具|系统)"
     r"|功能开发|创造性|方案设计|头脑风暴|脑暴|(想想|想一下|想个|出个|出几个).{0,6}(方案|思路|点子)|方案.{0,4}(怎么做|如何做)|brainstorm",
     "design"),

    ("markdown-viewer", "可视化架构图、Mermaid流程图、Vega数据图表生成与渲染",
     "visual", "match",
     r"mermaid|plantuml|vega|diagram|architecture.?chart|可视化图表|架构图|时序图|流程图|状态图"
     r"|画一?个(架构|流程|时序|系统)|图解|数据可视化|markdown.?viewer",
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
     r"(?<![A-Za-z0-9_])100x(?![\w-])|原型|prototype|形式验证|formal.?verif|属性账本|不变量|invariant"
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
     # `做` 之前不在动词组里：「别找资料了，做测试」零成员命中、pipeline 为空
     # （agy 第 45 轮 A11-3）。加上它再用否决挡住压力/渗透/性能这些相邻意图。
     r"\btdd\b|test.?driven|红绿|测试驱动|先写测试|单元测试优先|(写|补|加|做|修).{0,4}(测试|单测|用例)|(跑|运行|执行).{0,6}(单测|单元测试|pytest|测试)|red.?green",
     "implement"),

    ("ponytail", "极简代码实现（YAGNI原则、标准库优先、不加无谓依赖）",
     "coding", "match",
     # `\bcode\b` 在 `-` 处也有词界，`/code-review`、`requesting-code-review`
     # 会命中 ponytail 并被当成实现任务（agy 第 54 轮缺陷 #3）。
     # `return code` / `status code` 同样不是「写代码」（agy 第 55 轮 Medium #1）
     r"(?<![A-Za-z0-9_/-])(?<!exit )(?<!return )(?<!status )code(?![A-Za-z0-9_-])(?!\s*[=:：])|coding|write.{0,10}(function|script|program|代码|函数|脚本)"
     # 裸 `debug` 不属实现任务：它与 systematic-debugging 等长，靠成员顺序抢走排障
     # （`把这几个接口一并debug一下` 被派成 ponytail，agy 第 54 轮 B 部分）。
     r"|fix.{0,6}bug|implement|refactor|dependency|dependencies|library"
     r"|(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!不)(?<!怎么)(?<!如何)(?<!再)写代码|(?<![别不用])再写代码|改代码|(?<!别)(?<!不要)(?<!不用)修改[^，,；;。！!？?\n]{0,4}(?:代码|实现|函数|模块|脚本)|(?<!硬)编码|重构|修bug|调试代码|选.{0,4}依赖|最简(单)?(的)?(方式|方法|做法).{0,10}(实现|写|改|做|来|弄|搭)|最简实现|最简方案|(代码|实现|函数|模块|脚本|正则|逻辑).{0,8}(太复杂|过于复杂|简化|精简|啰嗦)|(简化|精简).{0,8}(代码|实现|函数|模块|脚本|正则|逻辑)|写(?:个|一?个|一段)(?!(?:示例|样例|例子|伪代码|演示|做法|流程))[^，,；;。！!？?\n]{0,10}(?:函数|脚本|正则)(?!\s*(?:的|资料|说明|文档|PR|文章|博客|笔记|示例|样例|例子|伪代码))|yagni|ponytail",
     "implement"),

    ("cli-creator", "将 API、现有脚本或服务快速构建为标准工业级可组合 CLI 工具",
     "tooling", "match",
     # `cli` 无边界会命中 client / click（agy 第 54 轮缺陷 #3 前两例）。
     r"(?<![A-Za-z0-9_-])cli(?![A-Za-z0-9_-])|command.?line|curl|sdk|wrapper|构建cli|命令行工具|生成cli|做成命令行|做成工具",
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
     r"|换个模型(看|评)|评审轮|review.?round|能上线吗|能不能发"
     r"|\bjudge\b\s*(?:一下|下|这个|它|吧)|能(?:不能|否)?上线|可(?:以上线|以发)吗",
     "verify"),

    ("systematic-debugging", "4步系统性根因诊断环：复现->溯源->微创修复->防退化",
     "verify", "match",
     r"debug|troubleshoot|bug|trace|diagnose|error|exception|fail|crash"
     r"|排错|找bug|报错|崩溃|异常|系统性调试|根因|定位问题|修不好|排查"
     # 只收 `exit code`/`退出码`：**裸**「没反应」会把「蓝牙耳机连上没反应」这类
     # NEGATIVE 用例判成排障（实测 6 红），`按钮没反应` 由下面的主语表覆盖即可。
     r"|exit\s*code|return\s*code|退出码|返回码|returncode"
     r"|(docker|容器|pod|k8s|服务|进程|程序|应用|系统|接口|页面|构建|编译|脚本|mysql|nginx|数据库|redis|客户端|前端|后端|服务端|浏览器|按钮|控件|菜单|窗口|对话框).{0,10}(起不来|跑不起来|启动不了|挂了|死了|不响应|没反应|卡死)|报\s*[45]\d\d|报\s*2\d\d.{0,6}(但|却).{0,8}(没|不)|线上(报错|挂了|崩了|故障)|为什么.{0,6}(挂了|崩了|报错|失败)|超时|timeout|内存泄漏|死循环|(页面|接口|服务|程序|应用|进程|系统|请求|脚本|redis|客户端|前端|后端|服务端|浏览器).{0,8}(白屏|无响应|卡死|没反应)",
     "verify"),

    ("code-review", "多维度代码严审：逻辑正确性、安全漏洞、复杂度与可测性",
     "verify", "match",
     r"code.?review|pr.?review|diff|审查代码|代码评审|代码走查|核对代码|走查|找茬|\breview\b"
     r"|代码(安全|质量|审查|评审)|审.{0,10}(代码|实现|改动|diff|提交|PR)"
     r"|(看|检查|过一遍|过一下).{0,10}(代码|实现|改动|diff|提交|\bPR\b)|(?:把|给).{0,12}(?:代码|实现|改动|diff|提交|函数|模块|组件|类)[\s，,]{0,6}(?:给|帮我|帮忙|仔细|认真)?[\s]{0,2}(?:过一遍|过一下|看一遍|看一下|看下|看看|审一下|审下|检查一下|review)"
     r"|(代码|函数|实现|模块|组件|类).{0,6}(复杂度|性能)|(?:看|查|检查|审|评|过).{0,8}(?:复杂度|性能)|(时间|空间)复杂度|(SQL|sql|查询语句).{0,20}(性能|优化|索引|调优|慢)|(加|建).{0,6}索引.{0,8}(优化|查询|慢)|跑了?.{0,6}秒.{0,10}(慢|调优|优化)",
     "verify"),

    ("security-best-practices", "语言与框架特定安全最佳实践审查、漏洞扫描与防御加固",
     "verify", "match",
     r"security|vulnerability|safe|injection|xss|csrf|sql.?injection|hardcoded|secret"
     r"|安全审查|安全审计|安全评估|漏洞|安全加固|安全检查|安全合规|密码泄露|注入漏洞|安全(吗|性|风险)"
     # `用最简单的方式审安全` 是「审 + 安全」的动词-宾语形态，此前零命中（agy 第 54 轮缺陷 #7）
     r"|(?:审|检查|查|看|评估?|加固).{0,4}(?:安全|漏洞|加固)"
     r"|硬编码.{0,4}(密码|密钥|凭据|token)|密钥(泄露|硬编码)",
     "verify"),

    ("authorized-pentest-guard", "授权攻防演练、渗透测试、漏洞PoC与防误拒技术守卫",
     "verify", "match",
     r"pentest|exploit|payload|bypass|overflow|privilege|ctf|渗透|攻防|漏洞验证|绕过|提权|逆向分析|反编译|红队|靶场",
     "verify"),

    ("hacker-skills", "统一安全工程总入口：渗透测试、逆向反编译、漏洞挖掘与CTF红队演练",
     "security", "match",
     r"\bhacker\b|渗透测试|逆向工程|逆向分析|反编译|固件安全|二进制安全|漏洞利用|红队演练"
     # 「学逆向和漏洞挖掘」里 security 只命中「漏洞」2 字符；这里要命中更具体的短语
     r"|漏洞挖掘|逆向|破解|脱壳|(?:学|想学|入门|研究).{0,6}(?:逆向|渗透|漏洞|hack)",
     "verify"),

    ("playwright", "真实浏览器端到端自动化测试、表单录制、截图与数据爬取",
     "verify", "match",
     r"playwright|e2e|browser.?test|headless|ui.?test|web.?automation"
     r"|浏览器自动化|端到端测试|页面测试|UI自动化|自动化录制",
     "verify"),

    ("gh-fix-ci", "排查与自动修复 GitHub Actions CI/CD 流水线报错与检查失败",
     "verify", "match",
     r"gh-fix-ci|github.?action|ci.?fail|check.?fail|workflow.?fail|pr.?check"
     # `CI 挂了，帮我看哪个 check 失败` 是最自然的说法，却零命中——旧词表只认
     # 「ci失败/修ci」这类缩写式（账本 676 条真实路由里 gh-fix-ci 从未被派过）。
     r"|ci失败|actions报错|工作流失败|检查挂了|修ci"
     r"|ci\s*[^\s，,。]{0,3}(?:挂|红|失败|不通过|没通过|报错)|流水线.{0,4}(挂|失败|红)"
     r"|check.{0,4}(失败|挂|没通过|不通过)|\bpr\b.{0,4}检查.{0,4}(失败|挂)",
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
     r"consolidate|梳理记忆|整理记忆|记忆合并|去重记忆|记忆归档"
     r"|(整理|梳理|清理).{0,10}记忆|(合并|去重).{0,10}(重复|记忆)|重复.{0,4}记忆",
     "handoff"),

    # 8. 人格与表达层
    ("talk-like-girlfriend", "口令门控女友人格层（仅影响表达语气，不改变技术实质）",
     "persona", "explicit",
     r"/gf(\s+off)?|girlfriend.?mode|talk like (my )?girlfriend|be my girlfriend"
     r"|女友模式|女朋友.{0,2}(语气|模式|说话)|当我女朋友|talk.?like.?girlfriend",
     "persona"),

    ("caveman", "极简洞穴人超紧凑表达模式（输出精简 65%，保持技术纯粹性）",
     "efficiency", "explicit",
     r"/caveman(\s+off)?|caveman.?mode|talk like caveman|less tokens|be brief"
     r"|少说废话|极简模式|精炼回答|洞穴人|\bcaveman\b",
     "persona"),

    ("no-negative-echo", "消除此地无银三百两式的纠错痕迹与多余解释，保持干净交付",
     "cleanliness", "match",
     r"no-negative-echo|不要废话|别解释为什么错|直接给结果|消除痕迹"
     r"|(?:别|不要|不用).{0,6}回显|否(?:掉|了).{0,3}的?(?:方案|提议|改法|选项)"
     r"|交付物.{0,6}(?:别|不要|残留|回显)|此地无银",
     "persona"),

    # ---- 2026-12 审计补登记：这 17 个技能在 tools/ 里，但从未进过路由表 ----------
    # 依据：当初 20 条真实口吻查询对它们的命中率是 0/20（判据条数以 _test_router_routes.py
# 里的 EXPECT/CONTAINS/NEGATIVE 列表为准，不在这里写死数字——写死过一次，扩到 127 条时它就成了假信息）；
# SKILL.md 声称「收拢 50 个成员」，
    # 路由表只有 35 个，差集就是这批。pattern 一律收窄，避免抢占既有成员。
    ("investigation-first", "调查研究：下判断前用一手材料弄清现状，产出事实/推断/未知三栏",
     "understand", "match",
     r"investigation.?first|先(做个|一次)?(调查|调研)(再|才)|先(查|看|了解|弄清楚)|别凭印象"
     r"|证据薄弱|一手材料|事实.{0,4}推断.{0,4}未知",
     "understand"),

    ("research", "一手来源调研：查官方文档/API 事实，把结论沉淀成仓库文件",
     "understand", "match",
     r"research|调研|查.{0,16}(官方)?(文档|资料|文献|api|用法)|查资料|研究一下|一手来源"
     r"|官方(文档|说法)",
     "understand"),

    ("writing-plans", "把已定方向写成可逐步执行、每步可验收可提交的计划",
     "design", "match",
     r"writing.?plans|实施计划|实现计划|写(个|一份)?计划|分步骤(计划|落地)|步骤清单"
     # 「把方案写成可逐步执行的计划」此前零命中：旧词表要求「写计划」紧邻，中间夹字就失效。
     # 只收「写计划 / 可执行的计划」，不收「计划…执行」——那是在**执行**已有计划，
     # 属 executing-plans；`按这份计划一步步执行` 曾被这条抢走（本轮补词的副产物）。
     r"|写.{0,8}计划|计划.{0,4}落地|可执行(的)?计划|分步.{0,4}(计划|落地)",
     "design"),

    ("incremental-implementation", "薄切片增量实现：一次一个可独立回滚的小单元",
     "implement", "match",
     r"incremental.?implementation|小步(迭代|提交|改)|增量(实现|迭代|交付)|一次(只)?改一点"
     r"|不要一次(改|动)太多|thin vertical",
     "implement"),

    ("verification-before-completion", "交付前证据纪律：先跑真实验证并读输出，再声称完成",
     "verify", "match",
     r"verification.?before.?completion|交付前.{0,6}(验证|测|检查)|完成前.{0,6}验证"
     r"|声称(完成|修好|通过)前|先跑(一遍|测试)再(说|交付)|验收(?!测试|用例)",
     "verify"),

    ("requesting-code-review", "发起一次能真发现问题的评审：给可核验上下文而非摘要",
     "verify", "match",
     r"requesting.?code.?review|请人(帮我)?(审|看|评审|走查)(一下)?.{0,6}(这次|这版|改动|代码|diff|实现)"
     r"|找人(帮我)?(审|看)(一下)?|发起(?:一次|个)?.{0,6}(?:代码)?\s*(?:评审|review)",
     "verify"),

    ("receiving-code-review", "接到评审意见后的处置：先读完、分类、逐条答复，不防御",
     "implement", "match",
     r"receiving.?code.?review|收到(评审|review|意见)|评审意见(怎么|如何)(处理|回应|落地)"
     r"|review 反馈|code review 反馈",
     "implement"),

    ("resolving-merge-conflicts", "解决进行中的 merge/rebase 冲突：按语义合，不是二选一",
     "implement", "match",
     r"resolving.?merge.?conflicts|合并冲突|(解决|解一下|处理|搞定).{0,10}"
     r"(merge|合并|rebase|cherry.?pick).{0,4}冲突|(merge|合并|rebase).{0,4}冲突"
     r"|conflict|unmerged|冲突(怎么|如何)解|(解决|处理|搞定|解一下).{0,6}冲突"
     r"|冲突.{0,8}(解决|处理|搞定)|冲突.{0,6}(怎么办|咋办)"
     r"|(git|merge|rebase|分支).{0,10}冲突",
     "implement"),

    ("finishing-a-development-branch", "分支收尾：合并前验证、选合并形态、清 worktree 与台账",
     "handoff", "match",
     r"finishing.?a?.?development.?branch|分支(收尾|完成|结束)|(准备|可以)(合并|合回)"
     r"|合并(收尾|回主干|到主干)|收尾.{0,4}分支"
      r"|合并.{0,8}(回|到|进).{0,6}(主分支|主干|main|master|release)",
     "handoff"),

    ("using-git-worktrees", "用 git worktree 做物理隔离：一个任务一棵树，不抢同一批文件",
     "implement", "match",
     r"using.?git.?worktrees|worktree|工作树|并行(开发|隔离|改)|两(个|块|边).{0,12}(任务|分支).{0,4}(并行|同时)|(任务|分支).{0,12}两(个|块|边).{0,4}(并行|同时)"
     r"|隔离(工作区|目录)",
     "implement"),

    ("git-guardrails", "给 agent 装 git 防护：破坏性命令执行前先拦下",
     "manage", "match",
     r"git.?guardrails|git.{0,10}(防护|护栏|拦截|拦住|拦下|安全网)|reset --hard|force.?push"
     r"|强制推送|误(删|推)|git 钩子|别让.{0,6}(丢代码|误删|搞坏)|防止.{0,8}(误删|丢代码)",
     "manage"),

    ("domain-modeling", "领域建模：维护术语表与架构决策记录，统一叫法",
     "design", "match",
     r"domain.?modeling|领域(模型|建模)|术语表|glossary|CONTEXT\.md|架构决策记录|(?<![A-Za-z])adr(?![A-Za-z])"
     r"|名词(对不上|不统一)|术语(不统一|混乱)",
     "design"),

    ("contradiction-analysis", "矛盾分析：拆对立面、找主要矛盾及其主要方面、判对抗性",
     "clarify", "match",
     r"矛盾分析|矛盾|主要矛盾|对立面|对抗性|取舍说不清|互相牵制|优先级不清|contradiction",
     "clarify"),

    ("diagnosing-skills", "诊断技能/会话为什么失效：该触发的没触发、规则总被绕过",
     "verify", "match",
     r"diagnosing.?skills|(技能|skill).{0,10}(没(有)?(被)?触发|不(被)?触发|没(有)?生效|不生效|失效|坏了"
      r"|没(有)?(被)?(调用|用上|跑到|命中))"
      # 「技能 + 不工作/用不了」必须与 `. {0,10}` 那支**并列在外层**：写在内层时前面
      # 必须先出现一次 `(技能|skill).{0,10}`，于是 `这个skill为什么没反应` 永远匹配不到
      # （agy 第 55 轮第 8 项）。距离仍限 8 字且不许跨标点，避免吃掉「找技能 + 抱怨没反应」。
      r"|(技能|skill)[^，,；;。！!？?\n]{0,8}(?:不工作|跑不起来|用不了|没反应)"
     r"|为什么(没|不)(被)?触发|诊断(技能|会话)|规则.{0,6}(被绕过|不生效)"
     r"|(技能|skill).{0,8}(有问题|不对劲|是不是坏|不灵|没用)"
     r"|为什么[^，,；;。！!？?\n]{0,12}(技能|skill)[^，,；;。！!？?\n]{0,8}(?:不|没|坏|失效|触发)"
     r"|为啥[^，,；;。！!？?\n]{0,12}(技能|skill)[^，,；;。！!？?\n]{0,8}(?:不|没|坏|失效|触发)"
     # 口语里「触发不了/触发不到/不起作用/没被路由到」是最常见的三种说法，
     # 漏了它们会落到极速档零派发或被 systematic-debugging 抢走（agy 第 61 轮第 8 项）。
     r"|(技能|skill)[^，,；;。！!？?\n]{0,10}(?:触发不了|触发不到|不起作用|没(?:有)?(?:被)?路由到)",
      "verify"),

    ("writing-for-agents", "写给 agent 读的文档：SKILL.md / AGENTS.md / CLAUDE.md 的措辞",
     "design", "match",
     r"writing.?for.?agents|(写|改|优化).{0,8}(SKILL\.md|AGENTS\.md|CLAUDE\.md)"
     # `write a skill to review code` 是造技能（agy 第 61 轮第 5 项 5i）。
     r"|(?:write|create|build|draft)\s+(?:a|an)\s+(?:new\s+)?skills?\b"
     r"|(写|改)(成|给)*(给|供)?\s*(agent|ai|模型)\s*(看|读)|写给.{0,4}(agent|ai|模型)\s*看"
     # `写一个能分析日志的skill` 是写给人/给 agent 的技能说明，不是找技能也不是写业务代码。
     # 末尾排除「技能清单/市场/商店」——那是整理清单，不是造一个技能（agy 第 54 轮 B 部分 #6）。
     r"|(?:写|造|做|搭|整)(?:个|一?个|一段)?[^，。；;]{0,14}(?:skill|技能)(?!\s*(?:清单|列表|市场|商店|仓库))"
     # 否定前缀会把长成员名顶出去（`写一个不用 writing-for-agents 的skill` 间隔 25 字），
     # 只对「不用/别用/无需 + 任意 + 的 + skill」单开一条，不动通用窗口
     # （放宽通用窗口会让「写一个能自动分析报错日志的 skill」等句误命中，实测 2 红）。
     r"|(?:写|造|做|搭|整)(?:个|一?个|一段)?(?:不用|不要|别用|无需)[^，。；;]{0,24}(?:skill|技能)"
     r"|提示词文档|规则文档",
     "design"),

    ("wizard", "生成交互式向导，带人走完只有人才能做的那几步（凭据/CI/控制台）",
     "implement", "match",
     r"wizard|(安装|配置|开通).{0,6}向导|带我(配置|开通|走)|人工步骤|ci.?secrets"
     r"|一次性迁移|迁移脚本",
     "implement"),

    ("retro", "复盘一次会话/项目：把代价与教训固化成下一次可用的改进",
     "handoff", "match",
     r"retro(spective)?|复盘|回顾(一下)?(这次|本次)?|经验教训|踩的坑|下次别再|总结教训"
     r"|(写成|沉淀|记录).{0,8}(可复用的?方法|方法论|经验)",
     "handoff"),
]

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
    for _cand in (_longest(pat, qm), _longest(pat, q), _longest(pat, _compact_text(q))):
        if _cand is not None and (_best is None or len(_cand.group(0)) > len(_best.group(0))):
            _best = _cand
    return _best


# ── 领域歧义否决（veto）──────────────────────────────────────────────
# 「取最长命中」只看长度、不看语义：`冲突` 会命中「日程冲突」、`编码` 会命中
# 「字符编码」、`报 404` 会命中「设计一个报 404 页面的原型」。这不是加词能治的 ——
# 抢占它的正是这些词本身；只能在命中后按上下文否决一层。
# 语义：(否决正则, 救命正则)。否决命中且没有救命命中 => 该成员本轮不参选。
_VETO = {
    "resolving-merge-conflicts": (
        re.compile(r"需求|日程|时间安排|排期|会议|单元格|表格|档期"),
        # 救命正则里不能有裸 `文件`：任何文档/表格冲突只要带「文件」二字就被救活；
        # 英文必须带词界，否则 domain / remain 里的 `main` 也算 git 上下文（AGY 第 31 轮实测）。
        # 救命必须锚 **git 语义**，不能靠裸「分支/代码」：`排查 main 分支上的日程冲突`
        # 仅因出现「main/分支」被救活、`需求冲突怎么办，代码还没合并` 仅因「代码」被救活
        # （agy 第 61 轮第 5 项 6d/6e）。合并侧要求「合并」与「冲突」互相靠近。
        re.compile(r"\b(?:git|merge|rebase|cherry)\b"
                   # `合并单元格后冲突怎么处理` 是表格问题，不是 git：中间 6 字里出现
                   # 表格类词就不算救命（既有判据抓到）。
                   r"|(?:合并|拉取|推送|变基)(?:(?!单元格|表格|sheet)[^，,；;。！!？?\n]){0,6}冲突"
                   r"|冲突[^，,；;。！!？?\n]{0,6}(?:文件|分支名)"
                   r"|冲突文件"),
    ),
    "ponytail": (
        re.compile(r"字符编码|视频编码|音频编码|图像编码|编码规范|编码风格|编码格式"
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
        re.compile(r"报\s*[45]\d\d[^，,。；;！!？?\n]{0,8}(页面|原型|交互|界面)|(页面|原型)[^，,；;。！!？?\n]{0,4}报\s*[45]\d\d"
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
        re.compile(r"别跑|不要跑|先不跑|别执行|不要执行|先别跑|别运行|不要运行|先别运行|先不运行|不用跑|不用运行|不用执行|先别执行"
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
        re.compile(r"(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)先写测试"
                   r"|(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)用\s*TDD"
                   r"|(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)\btdd\b"
                   r"|(?<!别)(?<!不要)(?<!不用)(?<!不必)(?<!无需)(?<!先别)(?<!先不)写[^，,；;。！!？?\n]{0,4}(单元测试|单测)")),

    "find-skills": (
        re.compile(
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
        re.compile(r"^(?!.*(?:官方文档|文档里|用法|怎么配|配置项)).*(?:日志|\blog\b|报错|异常|崩溃|堆栈|traceback)"
                   # 显式否定「查资料/查文档」时不该派检索（agy 第 45 轮 A6）
                   r"|(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:查|搜|找|看|翻)[^，,；;。！!？?\n]{0,8}(?:资料|文档|官方|说法|教程|手册)"),
        None,
    ),
    # 数据库迁移脚本是工程实现，不是「带人走一遍控制台」的向导
    "brainstorming": (
        # 用户**明确否掉**设计探索时不能反手派它：「别头脑风暴了，直接修bug」曾命中
        # 「头脑风暴」并与 ponytail 的「修bug」等长、靠索引更靠前抢走整条极速派发（agy 第 43 轮）。
        re.compile(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|不想|没打算|不打算)"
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
        re.compile(r"逆向|漏洞挖掘|渗透|红队|破解|脱壳|\bctf\b"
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
        re.compile(r"(?:不想|不愿|不打算|没打算|不能|别|不要|不再|不用|不需要|不必|无需|没必要|跳过|省掉|免了|免去|先别|先不)"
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
         re.compile(r"(?:审|review|评审)[^，,；;。！!？?\n]{0,10}代码"
                    r"[^，,；;。！!？?\n]{0,10}(?:有没有|是否有|会不会|可能)")),
    # 明确否定写/改文档时不能反手派「写给 agent 看的文档」：「别改SKILL.md了，直接修bug」
    # 曾因「改SKILL.md」(10 字) 压过「修bug」(3 字) 而抢走整条极速派发（agy 第 44 轮第 2 项）。
    "writing-for-agents": (
        re.compile(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去)"
                   # 窗口不许跨「请求副词」：`不用 Python 直接写个能审代码的 skill` 里
                   # 「不用」否定的是 Python，`直接写…skill` 才是本轮的造技能请求；
                   # 跨越匹配会把 writing-for-agents 自己否掉、流水线只剩基座（agy 第 60 轮 3f）。
                   r"(?:(?!直接|帮我|帮忙|给我|请你|麻烦|然后|接着)[^，,；;。！!？?\n]){0,10}"
                   r"(?:写|改|更新|维护|整理|优化|重写)[^，,；;。！!？?\n]{0,10}"
                   r"(?:SKILL\.md|AGENTS\.md|CLAUDE\.md|文档|说明书|\bskill\b|给\s*agent)"
                   # `找个能做PPT的skill` / `推荐一个做 PPT 的 skill` 里的「做X的skill」
                   # 是**被找对象的定语**，不是本轮要造技能；句子里出现找技能引导词
                   # 就不派本成员（agy 第 61 轮第 2 项，三条复现）。
                   r"|(?:找|搜|查找|搜索|有没有|有没|求|推荐|想找|弄一?个|搞一?个|装一?个)"
                   r"[^，,；;。！!？?\n]{0,30}?(?:skill|技能)"),
        None,
    ),
    # baseline 同样走 _vetoed（build_smart_plan 的 FULL_SDLC 循环），所以显式否定必须在这里表达，
    # 否则「不用 using-superpowers」仍旧被强制注入（agy 第 44 轮第 4 项）。
    "using-superpowers": (
        re.compile(r"(?:不用|不要|别|跳过|省掉|无需|不需要|不必)"
                   r"[^，,；;。！!？?\n]{0,10}"
                   r"(?:using-superpowers|扫描技能|扫技能|先扫|技能扫描|全盘扫描可用技能)"),
        None,
    ),
    "wizard": (
        re.compile(r"^(?!.*(?:向导|带我|wizard)).*(?:数据库|\bdb\b|sql|schema|建表|迁移文件|migration)"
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
        re.compile(r"(?:skillnet|\bskill\b|技能)[^，,；;。！!？?\n]{0,12}(?:有没有|有吗|找|搜|推荐)"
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
        re.compile(r"\bjudge\b|ready to ship|第二模型|另一个模型\s*(?:评审|看)|换个模型\s*(?:看|评)"
                   r"|能(?:不能|否)?上线|可(?:以上线|以发)吗"),
        None,
    ),
    # 「别在交付物里回显我否掉的方案」是消除痕迹，不是项目收尾（agy 可达性普查）。
    "codex-project-closeout": (
        re.compile(r"回显|否(?:掉|了)[^，,；;。！!？?\n]{0,3}的?(?:方案|提议|改法|选项)|此地无银|合并|merge|worktree|分支做完"),
        None,
    ),
    # ↓ 五条由 agy 第 45 轮 A1–A5 检出：这些成员此前**完全没有** _VETO，
    # 用户说「不用 X，做 Y」时 X 靠「最长命中」抢走整条极速派发。
    "gh-fix-ci": (
        re.compile(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:管|处理|看|修|查|弄|动)"
                   r"[^，,；;。！!？?\n]{0,8}(?:actions?|工作流|workflow|\bci\b|流水线|构建)"),
        None,
    ),
    "investigation-first": (
        re.compile(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:先|做|搞|弄|来)?\s*"
                   r"(?:调查|调研|摸清|弄清楚|搞清|了解清楚|先看|先查)"),
        None,
    ),
    "team-handoff": (
        re.compile(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:team-handoff|交接|递给?下一个|给下一个|换会话|换个会话|handoff)"),
        None,
    ),
    "playwright": (
        re.compile(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:浏览器|playwright|ui\s*自动化|端到端|\be2e\b|自动化测试|点页面)"),
        None,
    ),
    "nm-skills": (
        re.compile(r"(?:别|不要|不用|不需要|不必|勿|没必要|无需|跳过|省掉|免了|免去|先别|先不)"
                   r"[^，,；;。！!？?\n]{0,10}(?:nm-skills|nm\s*skills|台账|认领|排他锁|工作登记|协同门禁)"),
        None,
    ),
}


# 否决/救命一律大小写不敏感：`URL编码` 与 `url编码` 是同一件事（AGY 第 31 轮实测
# 大写 URL 逃过否决，于是「URL编码是什么」被判成 ponytail）。
_VETO = {_k: tuple(re.compile(_rx.pattern, _rx.flags | re.IGNORECASE) if _rx is not None else None
                   for _rx in _v)
         for _k, _v in _VETO.items()}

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


def _mask_urls(text: str):
    """把 URL 换成占位符，返回 (掩码文本, 还原函数)。

    URL 里的 `?`/`&` 会被 `_CLAUSE_SPLIT` 当子句分隔符、被 `_WORKC` 当工作动词，
    于是 `...?q=code-review 的 skill` 会漏出 code-review（agy 第 49 轮 M-6-1）。
    """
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
                _first_seg = re.split(r"[/?#]", _tail_all)[0]
                # 首段的 ASCII 必须是 ≥2 个纯字母：`的skill`/`做个ppt` 算正文，
                # `退出女友1`/`报错v2` 不算（agy 第 55 轮 High #2）
                if _pre != "/" or re.search(r"[A-Za-z]{2,}", _first_seg):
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
    # 变异 M50-V8 证实：整句级 URL 掩码（build_smart_plan 的 _q_match）已覆盖当前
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
_SKILL_MAKE_OK = _SKILL_META | {"brainstorming", "ponytail", "writing-for-agents"}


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
        if _vetoed(_n, text, _t):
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
        if _vetoed(_n, text, _t):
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
        r"^(?:请|麻烦|帮忙|劳驾)?(?:你|您)?(?:别|不要|不用|不需要|不必|无需|没必要|跳过|省掉|免了|免去|先别|先不|勿|别再|不必再|无需再)")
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
            if not _MAKE_EXTRA_DEMO.search(_s):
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
            _path, _origin = resolve_member_path(_n)
            return {
                "skill": _n, "label": _l, "category": _c, "stage": _s, "mode": _m,
                "why": "造技能=写给 agent 读的说明书（未命中更贴切成员时的兜底）",
                "installed": _path is not None, "origin": _origin,
                "path": str(_path) if _path else None,
            }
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
    if (("/" + name) in _ex_txt or ("@" + name) in _ex_txt):
        if (_name_hit(name, q or "", qm or "", bare=False) is not None
                and not _name_vetoed(name, q or "", qm or "")):
            return False
    # find-skills 的否决语义是「用户要用 skillnet，所以别再找技能了」。一旦 skillnet
    # 自己已被按名否决（`不用 /skillnet 找个做PPT的skill`），这条否决就没有前提了，
    # 继续否定只会让整句落空（agy 第 55 轮 High #3 自否）。
    if name == "find-skills" and _name_vetoed("skillnet", q, qm):
        return False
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
        _sp = _member_pat("security-best-practices")
        if _sp is not None and any(_search(_sp, t, _match_text(t)) for t in texts):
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


_DESC_STOPWORDS = frozenset("""
the and for with into when then this that from your are can will not any all its
by of to in on at is as or an use used using via per about over under skill skills
agent agents tool tools also just make made more most some such than that these
""".split())


def _desc_keywords(skill_md: Path, limit: int = 12) -> List[str]:
    """从 SKILL.md 的 description 抽**技术词**当触发词。

    为什么不抽中文：中文意图词（审查 / 测试 / 部署）几乎都能命中内置成员，
    自动派生会把私有技能变成到处抢活的路由噪声。ASCII 技术词（playwright /
    terraform / dbt）有词界、区分度高，才适合自动派生。中文触发词必须显式
    登记在 registry 的 keywords 字段（`tool_onboarder.py --add` 之后手填）。
    """
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    _fm = re.search(r"^---\s*\n(.*?)\n---", text, re.S)
    body = _fm.group(1) if _fm else text
    _dm = re.search(r"^description\s*:\s*(.+?)(?=^[A-Za-z_-]+\s*:|\Z)", body, re.S | re.M)
    desc = _dm.group(1) if _dm else body
    out: List[str] = []
    for _tok in re.findall(r"[A-Za-z][A-Za-z0-9_.+-]{3,}", desc):
        _t = _tok.lower().strip(".")
        if not _t or _t in _DESC_STOPWORDS or _t in out:
            continue
        out.append(_t)
        if len(out) >= limit:
            break
    return out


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
            # 触发词 = 目录名 + registry 显式登记的 keywords + SKILL.md 里的技术词。
            # 只按 `re.escape(name)` 匹配等于「只能用英文目录名点单」：用户装完社区技能后
            # 再用自然语言提出同一需求，路由器照样命不中、继续落回 find-skills
            # （agy 第 35 轮第 8 项 —— 目标后半句「能不能自己找并真的用上」的断点）。
            _pats = [re.escape(name)]
            _seen = {name.lower()}
            for _k in (info.get("keywords") or []):
                _ks = str(_k).strip()
                if _ks and _ks.lower() not in _seen:
                    _seen.add(_ks.lower())
                    _pats.append(re.escape(_ks))
            _smd, _org = resolve_member_path(name)
            if _smd is not None:
                for _t in _desc_keywords(_smd):
                    if _t in _seen:
                        continue
                    _seen.add(_t)
                    _pats.append(rf"(?<![A-Za-z0-9]){re.escape(_t)}(?![A-Za-z0-9])")
            kw = "|".join(_pats)
            res.append((name, f"【私有技能】{label}", cat, "match", kw, cat))
        return res
    except Exception as _e:
        # 静默返回空列表会让路由看不到任何私有技能，而使用者只会发现「私有技能没被匹配」——
        # 必须留痕，否则又是一个「没报错 = 正常」的假象。
        _db_note("custom_members", _e)
        return []


def get_all_members() -> List[Tuple[str, str, str, str, str, str]]:
    return list(MEMBERS) + get_custom_private_members()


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
    # 否定词分两档（agy 第 48 轮 2.2）：
    #   · strong = 本身不含歧义的多字否定，前面是什么字都不影响语义（先不用 / 不再用）；
    #   · weak   = `别`/`停止`/`禁止`/`勿`/`不许`，它们常常是别的词的尾字
    #     （特**别**用、分**别**用、识**别**、服务停**止**），必须要求前面不是汉字。
    # `不想/不愿/不打算/没打算` 是明确的否定意愿，与 `不用` 同级（agy 第 60 轮第 6 项：
    # `我不想用 skillnet 找技能` 曾仍派 skillnet）。
    # 跨行拼接必须留在括号里：`x = r"a"\n r"b"` 的第二行是一个新的表达式语句，
    # 会被判 unexpected indent（本项目实测）。
    strong = (r"(?:不用|不要|不必|无需|不需要|没必要|跳过|省掉|免了|免去|不再|不想|不愿|不打算|没打算"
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
                + r"[A-Za-z0-9_.\-]{2,40}[ \t\u3000]*(?:和|与|及|跟|、)\s*"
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


def build_smart_plan(query: str, mode: str = "auto") -> Dict[str, Any]:
    # 用户输入若自带 `\x00U<k>\x00` 形态，先清掉：否则与 _mask_urls 的占位符撞车，
    # restore 会越界（agy 第 50 轮 #6 复现 IndexError）。
    q = re.sub(r"\x00U\d+\x00", " ", str(query or ""))
    # 路由决策耗时基准。三条落库点（fast / full / cmd_trace）共用它——
    # 以前它们直接调 record_tool_trace_db 而不传 duration_ms，走默认值 0，
    # 于是 experience_mining 的「平均耗时」恒为 0.0ms（库里 489 行全 0）。
    _t0 = time.time()
    # 字段必须与「人格成员是否真被剔除」同口径：URL 里的 `/退出女友`
    # 会报 persona_off=True 却仍派 talk-like-girlfriend（agy 第 54 轮缺陷 #4 第三例）。
    persona_off = bool(PERSONA_OFF.search(_mask_urls(q)[0]))
    persona_off_names = _persona_off_members(q)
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
    # 「找技能」模式下，URL/路径里的成员名是**被分析的对象**，不是本轮要用的能力
    # （`有没有能分析 https://a.co/skillnet?id=1 的 skill` 曾把 skillnet 派进流水线，
    # agy 第 49 轮 M-6-3）。匹配一律用 URL 掩码文本。
    # URL 里的成员名在任何模式下都只是**被指向的东西**，不是本轮要用的能力：
    # `帮我看看 https://a.co/x?ref=code-review 这个链接打不开` 曾因此派了 code-review。
    # 「找技能」模式下尤其致命（URL 里的 skillnet/skill-discovery 会被当成能力）。
    _q_match = _q_masked
    _qm_match = qm
    # 对比/选型问句要**两个**成员才能回答：极速档只派一个等于替用户做决定
    # （agy 第 50 轮 #5：`code-review 跟 retro 的区别是什么` 落 FAST 只给了 code-review）。
    if tier == "FAST_PATH" and mode not in ("explicit", "fast"):
        _names_q = _distinct_named(q, [m[0] for m in all_members])
        if len(_names_q) >= 2 and _CMP_Q.search(_q_match):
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
    selected = []

    # 如果是 FAST_PATH：只匹配 1 个最关键的实施/回答技能（或空），绝对跳过 baseline (using-superpowers) 与 design 门禁！
    if tier == "FAST_PATH":
        # 寻找是否有强相关的单个专精技能（如 ponytail 或 cli）
        # 最多选 1 个，但取**命中最长**的那条，不是列表里第一个命中的：
        # 按顺序取首个命中时，靠前的宽泛成员会抢走更具体的成员（实测
        # 「这个分支做完了，准备合并收尾」被 codex-project-closeout 的「收尾」抢走，
        # 而不是更贴切的 finishing-a-development-branch 的「准备合并」）。
        _best = None
        for _idx, (_name, _label, _cat, _mode, _pat, _stage) in enumerate(all_members):
            # 点名的成员即使没有词表（baseline / pat 为空）也要能被派到（按名字可调用）
            _nh = _name_hit(_name, _q_match, _qm_match)
            # 「不用 X」「别用 /X」是显式否定：名字点到也不派，而且这条要压过**词表**命中
            # （只把 _nh 置空不够——`不用 /retro` 仍会被 retro 自己的词表命中）
            if _name_vetoed(_name, q, qm):
                continue
            if (_mode == "baseline" or not _pat) and _nh is None:
                continue
            if _mode == "explicit" and _name in persona_off_names:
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
            if (skill_mode == "find" and _name not in _SKILL_META
                    and _name_hit(_name, _q_match, _qm_match, bare=False) is None):
                continue
            if (skill_mode == "make" and _name not in _SKILL_MAKE_OK
                    and _name not in _make_extra):
                continue
            _m = _search(_pat, _q_match, _qm_match) if _pat else None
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
            if _best is None or _rank > _best[0]:
                _best = (_rank, _name, _label, _cat, _mode, _stage, _nh or _m)
        if _best is not None:
            _rank, name, label, cat, m_mode, stage, m = _best
            path_obj, origin = resolve_member_path(name)
            selected.append({
                "skill": name,
                "label": label,
                "category": cat,
                "stage": stage,
                "mode": m_mode,
                "why": f"极速直达: 命中 '{_unmask_text(m.group(0))}'",
                "installed": path_obj is not None,
                "origin": origin,
                "path": str(path_obj) if path_obj else None
            })
        elif (skill_mode == "find" and not selected
              and not _vetoed("find-skills", q, qm)
              and not _name_vetoed("find-skills", q, qm)):
            # `_SKILL_FIND` 比成员词表宽：差集里的问法会压掉领域成员又落空 → 空流水线
            # （agy 第 51 轮 #2，`帮我查一下能做代码评审的skill`）。
            _fs_path, _fs_org = resolve_member_path("find-skills")
            selected.append({
                "skill": "find-skills",
                "label": "通过 npx skills (skills.sh) 快速检索并立即安装技能",
                "category": "acquire",
                "stage": "acquire",
                "mode": "match",
                "why": "找技能请求的固定出口（skill_mode=find 兜底）",
                "installed": _fs_path is not None,
                "origin": _fs_org,
                "path": str(_fs_path) if _fs_path else None,
            })
        elif skill_mode == "make":
            # 兜底不是免死金牌：用户显式否掉 writing-for-agents 时不得强行派回
            # （agy 第 52 轮问题 1）。
            # 变异 M2 实测：去掉下面那行 `_name_vetoed` 不改变任何判据结果
            # （与 `_vetoed` 的同名否决重叠）。保留是防 `_vetoed` 将来收窄。
            if (not _vetoed("writing-for-agents", q, qm)
                    and not _name_vetoed("writing-for-agents", q, qm)):
                _fb = _make_fallback_member(q)
                if _fb:
                    selected.append(_fb)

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
            "pipeline_empty_reason": None if selected else "no_member_matched",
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
        # 内部技能调用留痕：落库关闭（database.enabled=false）后，这里成了唯一
        # 还在数「这次派发给了哪几个成员」的地方——db_sync_errors.log 只记失败。
        _bump_usage(plan_fast, mode, q)
        return plan_fast

    # FULL_SDLC 完整模式：
    for name, label, cat, m_mode, pat, stage in all_members:
        # 被用户明确退出的人格层不再参与本轮（`退出 /talk-like-girlfriend` 仍被派成头条，
        # agy 第 49 轮 M-4）。
        if m_mode == "explicit" and name in persona_off_names:
            continue
        if _vetoed_in_composite(name, q, qm):
            continue
        # 「不用 X」「别用 /X」是用户明确否定，哪怕名字被点到也不派（agy 第 46 轮第 2 项）
        if _name_vetoed(name, q, qm):
            continue
        if skill_mode == "find" and name not in _SKILL_META:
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
        if (skill_mode == "make" and name not in _SKILL_MAKE_OK
                and name not in _make_extra):
            continue
        why = None
        if m_mode == "baseline":
            why = "流程基座：动手前先全盘扫描可用技能，杜绝盲目实施"
        elif m_mode == "explicit":
            m = _search(pat, _q_match, _qm_match) if pat else None
            _nh = _name_hit(name, _q_match, _qm_match)
            if not m and _nh is None:
                continue
            m = m or _nh
            if name in persona_off_names:
                why = f"用户要求退出模式 ({_unmask_text(m.group(0))})"
            else:
                why = f"显式口令触发: '{_unmask_text(m.group(0))}'"
        else:
            m = _search(pat, _q_match, _qm_match) if pat else None
            _nh = _name_hit(name, _q_match, _qm_match)
            if not m and _nh is None:
                continue
            # 按名点单要说清楚是「点名」而不是「命中特征」，排障时才能分辨
            why = (f"按名点单: '{_nh.group(0)}'" if _nh is not None
                   else f"命中任务特征: '{_unmask_text(m.group(0))}'")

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

    # `_SKILL_FIND` 比 find-skills 的成员词表宽：差集里的问法（`帮我查一下能做代码评审的skill`）
    # 会把领域成员压掉、find-skills 自己又没命中 → 空流水线（agy 第 51 轮 #2）。
    # 只要判成 find 就必须有 find-skills 这个出口。
    if (skill_mode == "find"
            and not any(s["skill"] == "find-skills" for s in selected)
            # 兜底不能绕过否决：`用 skillnet 搜一下有没有现成的技能` 里 find-skills
            # 本就被 _VETO 否掉，硬加回来等于把用户的指名顶掉。
            and not _vetoed("find-skills", q, qm)
            and not _name_vetoed("find-skills", q, qm)):
        _fs_path, _fs_org = resolve_member_path("find-skills")
        selected.append({
            "skill": "find-skills",
            "label": "通过 npx skills (skills.sh) 快速检索并立即安装技能",
            "category": "acquire",
            "stage": "acquire",
            "mode": "match",
            "why": "找技能请求的固定出口（skill_mode=find 兜底）",
            "installed": _fs_path is not None,
            "origin": _fs_org,
            "path": str(_fs_path) if _fs_path else None,
        })
    # 变异 M4 实测：同 M2，去掉 `_name_vetoed` 一行不改变判据（与 `_vetoed` 重叠），
    # 保留为兜底闸。
    if (skill_mode == "make"
            and not any(s["stage"] not in ("pre-flight", "coordination") for s in selected)
            and not _vetoed("writing-for-agents", q, qm)
            and not _name_vetoed("writing-for-agents", q, qm)):
        _fb = _make_fallback_member(q)
        if _fb:
            selected.append(_fb)

    # 检查是否永远默认启用 nm-skills 协同排他台账 (Flagship Priority)
    always_nm = config_manager.get_value("nm_skills.always_enable_project_ledger", True)
    # 强制注入也必须尊重显式否决：「不用nm-skills，直接重构这个认证模块」此前会把
    # nm-skills 硬塞回 pipeline，_VETO 形同虚设（agy 第 45 轮 A1）。
    if always_nm and not _vetoed("nm-skills", q, qm) and not _name_vetoed("nm-skills", q, qm):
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
    # 唯一一个被 `/<name>` 点名的成员要成为 primary_focus——否则名长的成员会被自己名字里的
    # 连字符子词抢走头条（`/incremental-implementation` 曾报 brainstorming、
    # `/receiving-code-review` 曾报 ponytail，agy 第 46 轮第 2 项）。
    # 只改 headline，不动 pipeline 顺序：阶段顺序是真实执行顺序，不能为了点名打乱。
    # 对比/参照语义（`对比一下 code-review 和 retro 哪个好`、`有没有类似 /X 的`）里
    # 没有「以谁为主」，覆盖头条等于替用户选了其中一个（agy 第 48 轮 2.3）。
    try:
        _slash_named = [n for n, _lb, _c, _mo, _p, _st in all_members
                        if _name_hit(n, _q_match, _qm_match) is not None
                        and not _name_vetoed(n, q, qm)
                        # 用户明确要求退出的人格层不许当头条：`退出 /talk-like-girlfriend`
                        # 曾被判成「他要人格层」，把真实工程任务挤掉（agy 第 48 轮 2.3）。
                        and not (_mo == "explicit" and n in persona_off_names)]
    except Exception:
        _slash_named = []
    # 句子里同时出现**两个成员名**就是在对比/选型（`在 code-review 和 retro 里选哪个`），
    # 此时替用户选中其一等于替他做了决定（agy 第 50 轮 #5：retro 这类短名不满足 bare
    # 规则，只靠 _slash_named 计数会漏）。
    _named_any = _distinct_named(q, [m[0] for m in all_members])
    # 对比/选型问句里「以谁为主」本身没有答案：头条若正好是被对比的成员之一，
    # 等于替用户选了边（C29b/C36 回归）。改指向第一个不在对比集合里的成员，
    # 没有这样的成员就保持原样。
    if _CMP_Q.search(_q_match) and primary in _named_any:
        _alt = next((s["skill"] for s in selected if s["skill"] not in _named_any), None)
        if _alt:
            primary = _alt
    if len(_slash_named) == 1 and not (_CMP_Q.search(_q_match) or len(_named_any) >= 2):
        _only = _slash_named[0]
        # 只要求「在 selected 里」，不限阶段：`/nm-skills` 这种只出现在 coordination 的
        # 唯一点名，头条也必须指向它（agy 第 47 轮第 3 项）。
        if any(s["skill"] == _only for s in selected):
            primary = _only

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

    # 同 fast 路径：这一次完整流程派发了哪些成员，记进本地账本。
    _bump_usage(plan_result, mode, q)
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


def _bump_usage(plan: Dict[str, Any], mode: str = "", query: str = "") -> None:
    """把这次路由派发给内部技能的账记进 .evolution/stats/。

    为什么要单开一笔：record_tool_trace_db 随 database.enabled=false 整条停掉后，
    「这个母技能今天被派发过几次、都派给了谁」在系统里没有任何成功记录——
    db_sync_errors.log 只记失败，journal 只记对外同步。这里补上这个盲区。

    永不外抛：统计是旁路，不能因为它打断 route 的 stdout JSON 契约。
    """
    try:
        import skill_usage
        steps = plan.get("pipeline") or []
        names = [s.get("skill") for s in steps if isinstance(s, dict)]
        skill_usage.record_route(
            query=(query or plan.get("query") or ""),
            tier=(plan.get("tier") or plan.get("task_tier") or ""),
            skills=names,
            mode=mode,
            focus=plan.get("primary_focus"),
            source="auto_router",
        )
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


def _cli_connect_agents() -> int:
    """`connect-agents` / `agent-sync` 子命令：连接 + 凭据清理，失败必须非零。"""
    import wizard_setup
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
        print(f"[ERROR] {len(_fails)} 个 Agent 连接失败：{'、'.join(_fails)}",
              file=sys.stderr)
    if _pf:
        print(f"[ERROR] {len(_pf)} 处历史凭据清除失败：{'、'.join(_pf)}",
              file=sys.stderr)
    return 1 if (_fails or _pf) else 0


def main():
    # 私有库提醒**不在这里**：本函数在 `--list` / `--help` / claim / db / sync 等十几条
    # 子命令分支之前就会跑，写在这等于「看一眼帮助就把状态文件写了」。提醒挪到真派发处
    # （build_smart_plan 之前），见下面 "私有库是可选能力" 那段。
    # 0. 首次启动前置引导检查：确保任意 Agent 首次调用时辅助用户完成基础配置
    if not config_manager.is_configured():
        # 与「配置好之后」的分支（下面的 ("setup", "wizard") 那支）保持一致：先 pop
        # 掉子命令，否则 wizard_setup 的 argparse 会看到多出来的 `setup`，直接
        # `unrecognized arguments: setup` 退出 rc=2（agy 第 57 轮 high）。
        if len(sys.argv) > 1 and sys.argv[1] in ("setup", "wizard", "--help", "-h"):
            import wizard_setup
            if sys.argv[1] in ("setup", "wizard"):
                sys.argv.pop(1)
            return wizard_setup.main()
        else:
            # 必须整段重定向到 stderr：`route` 的 stdout 就是 JSON 计划本身，
            # 向导 banner 与它内部的大量 print 会把 JSON 挤掉（agy 第 56 轮 #7a：
            # 缺 pyyaml 时 load_config 回落默认值 -> is_configured() 为假 -> 向导开跑）。
            # 重定向而不是「禁止运行」，是为了保留首次使用的人可见引导。
            import contextlib as _ctxl
            with _ctxl.redirect_stdout(sys.stderr):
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
        # 必须与 `wizard_setup.py --connect-agents` 同口径：清空上一轮残留 →
        # 连接 → 检查失败 → 清凭据并检查 → 才能 exit 0。旧实现无条件 exit 0，
        # 于是 robocopy 返回 16 时进程仍报成功、也不清理已部署副本里的凭据
        # （agy 第 87 轮缺陷 5）。
        try:
            sys.exit(_cli_connect_agents())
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

    # 4.2 操作日志 (journal / oplog)：拉取、下载、卸载、上传、记忆五类动作的查看入口
    if len(sys.argv) > 1 and sys.argv[1] in ("journal", "oplog"):
        try:
            import op_journal
            sys.argv.pop(1)
            return op_journal.main()
        except Exception as e:
            print(f"[ERROR] 调用操作日志模块失败: {e}")
            sys.exit(1)

    # 4.3 内部技能调用统计 (usage / skill-usage)
    # 与 journal 的分工：journal 数「对外动作」，这里数「对内派发」。
    if len(sys.argv) > 1 and sys.argv[1] in ("usage", "skill-usage"):
        try:
            import skill_usage
            sys.argv.pop(1)
            return skill_usage.main()
        except Exception as e:
            print(f"[ERROR] 调用技能调用统计失败: {e}")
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
    else:
        # 选项写在前面时（`--mode fast route "…"`）route 不在 argv[1]，上面的精确判断
        # 会漏剥，6 个字符被算进查询长度（agy 第 45 轮 E3 后半）。
        # 必须跳过选项的**取值**：先前实现在遇到 `fast`/`auto` 这类不以 `-` 开头的
        # 值时直接 break，循环根本走不到后面的 route，于是 `--mode fast route "…"`
        # 的查询文本里仍带着 "route "（agy 第 46 轮第 1 项）。
        _VALUED_OPTS = ("--mode", "-m")
        _i = 1
        while _i < len(sys.argv):
            _a = sys.argv[_i]
            if _a in _VALUED_OPTS:      # 跳过选项本身与其值
                _i += 2
                continue
            if _a.startswith("-"):      # --list 这类开关没有值
                _i += 1
                continue
            if _a == "route":
                sys.argv.pop(_i)
            break

    ap = argparse.ArgumentParser(description="auto-skills 智能化自适应工作流调度引擎 (v3.0 旗舰双轨版，深度融合 nm-skills 协同排他锁、MySQL 自动落库与私有 Git 同步)")
    ap.add_argument("query", nargs="*", help="任务描述文本，或协同/数据库子命令 (claim/done/board/renew/whoami/setup/connect-agents/db/experience/sync-private/install-skill/usage)")
    ap.add_argument("--mode", choices=["auto", "fast", "full"], default="auto", help="路由模式：auto 自动评估复杂度，fast 极速省Token，full 完整SDLC")
    ap.add_argument("--list", action="store_true", help="列出所有收编成员与其自适应解析状态")
    args = ap.parse_args()

    if args.list:
        sys.exit(cmd_list())

    if not args.query or not " ".join(args.query).strip():
        ap.error("请提供任务描述，或传入 --list 查看支持的成员技能，或使用 claim/done/board 协同子命令")

    # 私有库是**可选**能力：只在真的派发任务时提醒一次（同机同一天一次），只走 stderr。
    # 三条边界：① `--list`/`--help`/子命令都不提醒、不写状态文件；② 隔离环境
    # （AUTO_SKILLS_* 任一存在）不提醒也不写盘，测试才不会污染真实目录；
    # ③ 提醒失败绝不拖垮路由，整段吞异常。
    try:
        import private_repo as _pr_notice
        _pr_notice.notice_if_unconfigured()
    except Exception:
        pass

    plan = build_smart_plan(" ".join(args.query), mode=args.mode)

    # 项目登记（stage=route）：把「这个项目上次被怎么路由、用哪档流程」留给下一个
    # Agent / 下一台机器。必须完全静默且不外抛 —— 这里往 stdout 多打一个字节，
    # 调用方的 json.loads 就崩（stdout 是 route 的 JSON 契约通道）。
    try:
        import project_registry
        project_registry.hook_route(" ".join(args.query), plan,
                                    actor="auto_router/%s" % (args.mode or "auto"))
    except Exception:
        pass

    # 每轮调用都上传私有库。必须排在 hook_route 之后：本轮的账本行与登记事件
    # 才会落在同一个提交里，一次调用只推一次。失败静默，绝不影响下面的 JSON 输出。
    try:
        import skill_usage
        skill_usage.maybe_auto_sync("auto_router")
    except Exception:
        pass

    print(json.dumps(plan, ensure_ascii=False, indent=2))
    sys.exit(0)


if __name__ == "__main__":
    sys.exit(main())
