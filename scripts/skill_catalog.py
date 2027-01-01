"""内置成员、技能根与私有扩展。供路由器和项目说明共用，不依赖 CLI。"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

SELF_DIR = Path(__file__).resolve().parent

if __package__:
    from . import config_manager, runtime_io
    from .runtime_io import log_db_error, note_optional_failure
else:
    import sys
    if str(SELF_DIR) not in sys.path and not any(
            isinstance(entry, str) and Path(os.path.abspath(entry)) == SELF_DIR for entry in sys.path):
        sys.path.insert(0, str(SELF_DIR))
    import config_manager
    import runtime_io
    from runtime_io import log_db_error, note_optional_failure

SKILL_ROOT = SELF_DIR.parent
INTERNAL_TOOLS = SKILL_ROOT / "tools"

USER_HOME = Path.home()
_USER_HOME_AT_IMPORT = USER_HOME


def user_home() -> Path:
    """当前用户目录：没被显式替换时**现算**（同进程切 USERPROFILE 也能跟上）。

    导入期固化的 Path.home() 会让「换 profile 再 reload」仍读旧目录；
    测试/嵌入方显式改写 USER_HOME 时仍以改写值为准。
    """
    return Path.home() if USER_HOME == _USER_HOME_AT_IMPORT else USER_HOME


def private_evolution_tools() -> Path:
    """私有技能根：**每次调用都重读配置**。

    目录状态不能在导入期固化：常驻调用方改完 `evolution_vault.custom_skills_dir`
    再重载路由入口时，导入期算出的旧值会继续生效（实测：配置读到新值、成员数
    仍按旧目录算、派发直接落空）。
    """
    # 模块导入和列目录都只读。首次安装由正常的路由/向导入口负责。
    with config_manager.read_only_config():
        return config_manager.configured_path(
            "evolution_vault.custom_skills_dir", SKILL_ROOT,
            SKILL_ROOT / ".evolution" / "custom_skills")


def private_entry_allowed(path: Path) -> bool:
    """默认私有区仅接受普通目录和文件。用户另行指定的外部根沿用原有定位规则。"""
    vault = SKILL_ROOT / ".evolution"
    try:
        parts = path.relative_to(vault).parts
    except ValueError:
        return True
    if not parts or ".." in parts:
        return False
    try:
        current = runtime_io.validate_evolution_root(vault)
        for part in parts[:-1]:
            current /= part
            if runtime_io.is_link_path(current):
                return False
        info = (current / parts[-1]).lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and not runtime_io.is_link_stat(info))
    except FileNotFoundError:
        # 新装用户可能还没有私有目录或登记表。
        return True
    except (OSError, ValueError, runtime_io.EvolutionRootError):
        return False


def candidate_roots(private_tools: Optional[Path] = None,
                    internal_tools: Optional[Path] = None) -> List[Path]:
    """固定优先根：自带工具 > 私有进化区 > 同级母技能 > 常见 harness 根。

    按规范化路径去重、保留首次出现：`custom_skills_dir` 指向本来就在这张表里的
    目录（如 `.codex/skills`）时，否则同一个根会出现两次、命中来源也会被算两遍。
    """
    home = user_home()
    roots = [
        INTERNAL_TOOLS if internal_tools is None else internal_tools,
        private_evolution_tools() if private_tools is None else private_tools,
        SKILL_ROOT.parent,
        home / ".codex" / "skills",
        home / ".agents" / "skills",
        home / ".dsh" / "skills",
        home / ".workbuddy-ai" / "skills",
    ]
    out: List[Path] = []
    seen = set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(str(root)))
        if key not in seen:
            seen.add(key)
            out.append(root)
    return out


# 兼容读取者：导入期快照。动态取用请调上面的函数（重载后才会刷新）。
# 导入时不输出配置诊断，实际请求首次读取时照常提示。
with config_manager.read_only_config(quiet=True):
    PRIVATE_EVOLUTION_TOOLS = private_evolution_tools()
CANDIDATE_ROOTS = candidate_roots(PRIVATE_EVOLUTION_TOOLS)



def _root_key(x: Path) -> str:
    return os.path.normcase(os.path.abspath(str(x)))


def discover_skill_roots(fixed_roots: Optional[List[Path]] = None) -> List[Path]:
    """动态发现本机其它 harness 的 skills 根，补上硬编码列表的盲区。

    硬编码只覆盖 4 个 harness；实测本机存在 20+ 个 skills 根
    （.claude / .hermes / .cursor / .gemini / .codebuddy / .zcode / .openclaw ...），
    用户在那些 harness 里装的技能，硬编码列表一个都解析不到 ——
    「零遗漏多根回退解析」就成了空话。

    判定：<home>/*/skills 与 <home>/.*/skills 中，目录里至少有一个子目录带
    SKILL.md 才算技能根（避免把恰好叫 skills 的无关目录当成根）。
    结果按路径排序。auto_router 在单次请求内缓存结果，跨请求不缓存：
    同一个宿主下第一次安装或卸载最后一个技能时，主目录和固定根都不会改变。
    """
    home = user_home()
    roots = candidate_roots() if fixed_roots is None else fixed_roots
    seen = {_root_key(r) for r in roots}

    # Windows 上 glob 对同一目录可能返回大小写不同的多个条目，必须按规范化键去重，
    # 否则同一根会被解析两遍（实测 20 个根被算成 33 个）；_root_key 就是那个键。
    found: List[Path] = []
    try:
        # pathlib 的通配符也覆盖点开头的目录，只需枚举一次。
        candidates = list(home.glob("*/skills"))
    except Exception:
        candidates = []
    for cand in sorted(candidates, key=_root_key):
        try:
            k = _root_key(cand)
            if not cand.is_dir() or k in seen:
                continue
            if any((sub / "SKILL.md").is_file() for sub in cand.iterdir() if sub.is_dir()):
                found.append(cand)
                seen.add(k)
        except Exception:
            continue

    return found


def all_skill_roots() -> List[Path]:
    """固定根优先，其后是动态发现的根（顺序稳定，便于排查命中来源）。"""
    fixed = candidate_roots()
    return fixed + discover_skill_roots(fixed)

# 成员定义：(id, 说明, 类别, 激活模式, 匹配正则, 推荐阶段)
Member = Tuple[str, str, str, str, str, str]

# 名称、说明、分类、模式、匹配式、执行阶段。顺序影响匹配平局。
# 这两个成员由宿主单独提供。在纯净安装中保留声明和匹配规则，不自动安装。
OPTIONAL_MEMBERS = ("ppt-skill", "hacker-skills")

MEMBERS: List[Member] = [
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
     r"|功能开发|创造性|方案设计|头脑风暴|脑暴|(想想|想一下|想个|出个|出几个).{0,6}(方案|思路|点子)|方案.{0,4}(怎么做|如何做)|brainstorm"
     # 「设计 + 目标物」必须独立成支：`设计一?个` 只认「设计一个」，`设计新的鉴权架构`、
     # `设计新版权限系统` 这类不带量词的设计意图此前整段漏进 implement
     # （agy 第 44 轮 A3 实测：该句 pipeline 里根本没有 design）。
     r"|设计[^，。；;]{0,8}(架构|方案|系统|机制|接口|策略|流程)",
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
     # 并发数、线程或队列的参数不是分派意图。要求代理、工作动作或明确的多路分工。
     r"parallel.?agents?|\bdispatch(?:ing)?\b[^.,;!?\n]{0,12}\bagents\b|(?:并行|并发)\s*(?:子?代理|agents?)"
     r"|并行\s*(?:执行|分派|安排|处理|推进|做|跑|完成)[^，,；;。！!？?\n]{0,8}(?:任务|工作)"
     r"|(?:安排|启动|执行|分派|开启|启用|跑|做)[^，,；;。！!？?\n]{0,4}(?:并行任务|多任务并行)"
     r"|^(?:并行任务|多任务并行)$|互不依赖的任务|并发执行多个(?:独立)?任务"
     r"|同时(?:开|跑).{0,4}(?:几|多)个\s*(?:任务(?!页面|列表|窗口|界面)|代理|agent)"
     r"|(?<![0-9.])(?:[2-9]|[1-9][0-9]+|[二两三四五六七八九十])\s*"
     r"(?:(?:(?:路|个|组)\s*)?并发\s*(?:进行|执行|推进|处理|分派|分配)"
     r"(?:[^，,；;。！!？?\n]{0,8}(?:任务|工作)"
     # 两项工作合起来常超过八个字，只对明确的测试与文档分工放宽。
     r"|\s*(?:(?:回归|单元|集成)测试\s*(?:和|与|及|以及|、)\s*文档(?:优化|编写|更新)"
     r"|文档(?:优化|编写|更新)\s*(?:和|与|及|以及|、)\s*(?:回归|单元|集成)测试)"
     r"(?:任务|工作)?(?=\s*(?:[，,；;。！!\n]|$)))"
     r"|路\s*(?:并发|并行)\s*(?:(?:推进|开展|执行|处理|进行)\s*)?(?:优化|修复|重构|开发|验收|升级)"
     # 「三路同时」还可能在谈音视频流。只认独立工作动作或明确的工作对象。
     r"|路\s*同时\s*(?:执行|推进|处理|优化|修复|重构|开发|验收|升级)"
     r"(?:\s*(?=[，,；;。！!\n]|$)|[^，,；;。！!？?\n]{0,8}(?:任务|工作|模块|代码|项目|补丁|文档|测试|性能))"
     r"|(?:(?:个|名|位)\s*)?(?:子?代理|agents?|AI\s*助手)\s*(?:并行|并发"
     r"|(?:分头|分别)\s*(?:改|做|修|写|完成|负责|调查|排查|处理|优化|验证|测试|检查|执行)))"
     r"|\b(?:two|three|four|five|six|seven|eight|nine|ten|[2-9]|[1-9][0-9]+)\s+(?:sub)?agents\s+"
     r"(?:in\s+parallel|(?:to|work\s+on)\s+(?:separate|independent)\s+tasks)\b"
     r"|(?:分成|拆成|拆为|分为|安排|用|开)\s*(?:[二两三四五六七八九十2-9]|[1-9][0-9]+)\s*路\s*"
     r"(?:并发|并行)(?=任务|[，,；;。！!\n]|$)",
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
     # `信息泄露 / 数据泄露 / 越权` 是最常见的中文安全诉求，此前两头落空：本成员不收，
     # code-review 又被自己的「泄露」否决掉，整句掉成空流水线（agy 第 34 轮 R6）。
     r"|信息泄露|数据泄露|敏感信息|越权|权限绕过|未授权访问"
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
     r"|(整理|梳理|清理).{0,10}记忆|(合并|去重).{0,10}(重复|记忆)|重复.{0,4}记忆"
     r"|记忆[^，。；！？、\s]{0,6}(?:整理|梳理|清理|去重|合并|归档)",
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
     r"|声称(完成|修好|通过)前|先跑(一遍|测试)再(说|交付)|验收(?!测试|用例)"
     r"|(?:当前|本次|这次|此次|这份|刚才)(?:变更|改动|提交|补丁)(?:做|进行|执行)(?:一次)?(?:最终|最后一次)(?:验证|检查|核验)"
     r"|(?:核验|检查|验证)(?:本次|当前|这些|这次)?(?:变更|改动|补丁|提交)后再(?:交付|发布)",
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


def _valid_name(name: str) -> bool:
    """成员名必须是单个有效目录名，与成员契约的路径约束一致。"""
    return (isinstance(name, str) and bool(name) and name not in (".", "..")
            and not re.search(r"[\s\x00/\\:]", name))


def _ordered_roots(private: Path, internal: Path) -> Iterator[Path]:
    """独立调用目录接口时也先查固定根，仅在未命中时遍历宿主目录。"""
    fixed = candidate_roots(private, internal)
    yield from fixed
    yield from discover_skill_roots(fixed)


def resolve_member_path(name: str, roots: Optional[List[Path]] = None,
                        private_tools: Optional[Path] = None,
                        internal_tools: Optional[Path] = None) -> Tuple[Optional[Path], str]:
    """按根顺序取第一个存在的成员，保留原有来源分类。

    `internal_tools` / `private_tools` 由调用方传入它自己那份（嵌入方会替换路由
    模块里的根）；默认值在调用期才解析——退回导入期常量会让「替换根之后来源
    分类」翻成 external_hub。
    """
    if not _valid_name(name):
        return None, "missing"
    private_root = private_evolution_tools() if private_tools is None else private_tools
    internal_root = INTERNAL_TOOLS if internal_tools is None else internal_tools
    search = _ordered_roots(private_root, internal_root) if roots is None else roots
    for root in search:
        target = root / name / "SKILL.md"
        if root == private_root and not private_entry_allowed(target):
            continue
        try:
            if not target.is_file():
                continue
        except OSError:
            continue
        if root == internal_root:
            origin = "internal_tools"
        elif root == private_root:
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
    if limit <= 0:
        return []
    try:
        with skill_md.open("r", encoding="utf-8-sig", errors="replace") as stream:
            first = stream.readline()
            if first.rstrip() == "---":
                # 已有元数据的文档只读到结束标记，正文可能包含大段代码或示例。
                lines = []
                for line in stream:
                    if line.startswith("---"):
                        break
                    lines.append(line)
                body = "".join(lines)
            else:
                # 兼容没有 frontmatter 的旧技能。
                body = first + stream.read()
    except (OSError, ValueError):
        return []
    _dm = re.search(r"^description\s*:\s*(.+?)(?=^[A-Za-z_-]+\s*:|\Z)", body, re.S | re.M)
    desc = _dm.group(1) if _dm else body
    out: List[str] = []
    for _tok in re.finditer(r"[A-Za-z][A-Za-z0-9_.+-]{3,}", desc):
        _t = _tok.group().lower().strip(".")
        if not _t or _t in _DESC_STOPWORDS or _t in out:
            continue
        out.append(_t)
        if len(out) >= limit:
            break
    return out


def private_registry_tools(private_tools: Path) -> dict:
    """缺表时仍可使用已安装的技能。遇到坏表要让路由调用方决定是否回退。"""
    path = private_tools / "registry.json"
    if not private_entry_allowed(path):
        raise OSError("无法确认私有台账路径")
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise OSError("私有台账必须是普通文件")
        data = runtime_io.strict_tool_registry(path.read_bytes())
    except FileNotFoundError:
        return {}
    return data.get("tools", {})


def get_custom_private_members(
    private_tools: Optional[Path] = None,
    resolve: Callable[[str], Tuple[Optional[Path], str]] = resolve_member_path,
    *,
    registry_tools: Optional[dict] = None,
) -> List[Member]:
    """
    动态扫描 .evolution/custom_skills/ 注册台账，加载用户个人自安装与私有技能
    """
    if private_tools is None:
        private_tools = private_evolution_tools()
    try:
        tools = private_registry_tools(private_tools) if registry_tools is None else registry_tools
        res = []
        names = {m[0].casefold() for m in MEMBERS}
        ignored = 0
        for name, info in tools.items():
            # 一个错误条目不应吞掉整份目录。内置成员保持最高优先级。
            if (not _valid_name(name) or not isinstance(info, dict)
                    or name.casefold() in names):
                ignored += 1
                continue
            names.add(name.casefold())
            label = info.get("description")
            label = label[:50] if isinstance(label, str) and label.strip() else f"私有自定义技能 {name}"
            cat = info.get("category")
            if not isinstance(cat, str) or not cat.strip():
                cat = "implement"
            # 触发词 = 目录名 + registry 显式登记的 keywords + SKILL.md 里的技术词。
            # 只按 `re.escape(name)` 匹配等于「只能用英文目录名点单」：用户装完社区技能后
            # 再用自然语言提出同一需求，路由器照样命不中、继续落回 find-skills
            # （agy 第 35 轮第 8 项 —— 目标后半句「能不能自己找并真的用上」的断点）。
            _pats = [re.escape(name)]
            _seen = {name.lower()}
            keywords = info.get("keywords") or []
            if isinstance(keywords, str):
                keywords = [keywords]
            if not isinstance(keywords, list):
                keywords = []
            for _k in keywords:
                if not isinstance(_k, str):
                    continue
                _ks = _k.strip()
                if _ks and _ks.lower() not in _seen:
                    _seen.add(_ks.lower())
                    _pats.append(re.escape(_ks))
            _smd, _org = resolve(name)
            if _smd is not None:
                for _t in _desc_keywords(_smd):
                    if _t in _seen:
                        continue
                    _seen.add(_t)
                    _pats.append(rf"(?<![A-Za-z0-9]){re.escape(_t)}(?![A-Za-z0-9])")
            kw = "|".join(_pats)
            res.append((name, f"【私有技能】{label}", cat, "match", kw, cat))
        if ignored:
            note_optional_failure(f"私有技能目录跳过 {ignored} 个格式无效或重名条目")
        return res
    except Exception as _e:
        # 静默返回空列表会让路由看不到任何私有技能，而使用者只会发现「私有技能没被匹配」——
        # 必须留痕，否则又是一个「没报错 = 正常」的假象。
        if config_manager.is_read_only():
            note_optional_failure("私有技能目录读取", _e)
        else:
            log_db_error("auto_router:custom_members", _e)
        return []


def get_all_members() -> List[Member]:
    return list(MEMBERS) + get_custom_private_members()
