"""路由判据回归：52 个成员全部可解析 + 真实口吻查询必须命中**预期**技能，且不许被别的成员抢走。

为什么要有这个文件：此前只有一次性脚本在 %TEMP% 里验路由（做完就丢），
于是「17 个成员从未被登记」「20 条真实口吻查询 0 命中」「宽泛成员抢走更贴切的成员」
这三个问题长期没人发现。判据固化到仓库后，改任何一个 `_pat` 都能立刻看出有没有
把别人抢走或让某类请求变成「零技能作答」。

三类断言缺一不可：
- EXPECT：这类请求必须落到这个成员（漏判会让任务没人接）；
- NEGATIVE：这类请求**不许**落到那个成员（误伤比漏判更难查 —— 派错技能会让人
  照着错的流程干活，而且看起来「有技能可用」）；
- TIER：档位判定（复杂任务不许被轻量特征截断、加两个礼貌字不许把极速变全流程）。

用时不得污染真实账本：本文件把 `AUTO_SKILLS_STATS_DIR` / `AUTO_SKILLS_DB_ISOLATE`
指向临时目录（实测不加时每跑一次就向 `.evolution/stats/skill-usage-<host>.jsonl`
写入 5.8KB 的测试样本，混进真实调用统计里）。

用法：python scripts/_test_router_routes.py [-v]
退出码：0=全过；1=有失败。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# 必须在 import auto_router 之前：技能调用账本会按这些环境变量决定落点。
_SANDBOX = tempfile.TemporaryDirectory(prefix="router-test-")
_ISOLATED = _SANDBOX.name
sys.dont_write_bytecode = True
os.environ["AUTO_SKILLS_STATS_DIR"] = _ISOLATED
os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(Path(_ISOLATED) / "router.sqlite")
os.environ["AUTO_SKILLS_JOURNAL_DIR"] = str(Path(_ISOLATED) / "journal")
os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(Path(_ISOLATED) / "registry")
os.environ["AUTO_SKILLS_SYNC_DISABLE"] = "1"
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto_router as ar  # noqa: E402

RESULTS = []


def check(name, ok, detail=None):
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + ("" if ok else f"  <- {detail}"))


def route(q):
    plan = ar.build_smart_plan(q, "auto")
    return plan.get("task_tier"), [m.get("skill") for m in (plan.get("pipeline") or [])]


def route_full(q):
    plan = ar.build_smart_plan(q, "full")
    return plan.get("task_tier"), [m.get("skill") for m in (plan.get("pipeline") or [])]


def naive_description(path: Path):
    """按 harness 目录的**朴素**方式取 description：`description:` 之后的字面值。

    宿主不展开 YAML 折叠标量（`description: >` 会被读成字面量 ">"），
    那样技能在 agent 的目录里等于「没有描述」，选技能时永远想不起它 ——
    这是「技能存在但调不动」的一种，路由命中率再高也发现不了。
    """
    text = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    for line in text[3:end].splitlines():
        if line.lower().startswith("description:"):
            value = line.split(":", 1)[1].strip()
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            return value
    return ""


# 查询 -> 期望命中的技能（FAST_PATH 时 pipeline 只含一个成员，断言完全相等）
EXPECT = [
    # ── agy 第 46 轮 48 个最小复现中的「恰好派一个」组 ───────────────────────
    # ① wizard 否决曾把裸 `了` 写进末支，「别配置了，带我走安装向导」整条归零。
    ("别配置了，带我走一遍安装向导", "wizard"),
    ("不用配置环境变量了，带我走安装向导", "wizard"),
    ("先别跑了，带我走配置向导", "wizard"),
    # ② 纯找技能句必须只派 find-skills，不许泄漏领域成员。
    ("有没有能写并查集算法的skill", "find-skills"),
    ("有没有写代码实现并查集的skill", "find-skills"),
    ("谢谢你，有没有能写单元测试的skill", "find-skills"),
    ("麻烦您，有没有能写单元测试的skill", "find-skills"),
    ("不好意思，有没有能写单元测试的skill", "find-skills"),
    # 收尾/合并/冲突：曾经被 codex-project-closeout 的「收尾」抢走
    ("这个分支做完了，准备合并收尾", "finishing-a-development-branch"),
    ("帮我把冲突解决一下", "resolving-merge-conflicts"),
    ("rebase 到主干时有冲突怎么办", "resolving-merge-conflicts"),
    ("帮我把新加的功能合并回主分支", "finishing-a-development-branch"),
    # 「硬编码」曾被子串误判成 ponytail（编码）
    ("提交前帮我检查下有没有硬编码密码", "security-best-practices"),
    ("这段登录逻辑有注入漏洞吗", "security-best-practices"),
    # 根因排查
    ("这段代码有问题，帮我查根因", "systematic-debugging"),
    ("线上报 500 了，先别急着改代码", "systematic-debugging"),
    ("接口报 200 但没生效", "systematic-debugging"),
    # 「两个接口同时报错了」曾被 using-git-worktrees 的「两个…同时」抢走
    ("两个接口同时报错了怎么排查", "systematic-debugging"),
    # 「请人帮我看一下这个报错」曾被 requesting-code-review 的宽尾巴抢走
    ("请人帮我看一下这个报错是什么原因", "systematic-debugging"),
    # 「查日志里的 api 报错」曾被 research 当成查资料
    ("查日志里的api报错", "systematic-debugging"),
    # agy 第 45 轮 A5/A6/A7：三个成员此前完全没有否定覆盖，显式否定 X 时 X 靠
    # 「最长命中」抢走整条极速派发。
    ("先别管actions报错，修bug", "ponytail"),
    ("不用管工作流失败，先修bug", "ponytail"),
    ("不用查官方文档，直接修bug", "ponytail"),
    ("别查官方说法，帮我修ci", "gh-fix-ci"),
    ("不用配置什么向导，直接修bug", "ponytail"),
    ("不用带我配置了，直接修ci", "gh-fix-ci"),
    # A8：TDD 三处绕过（单字后顾 / 先写测试无后顾 / 否决缺无需·没必要的 TDD 本身）。
    ("不必写单元测试了，直接修bug", "ponytail"),
    ("别先写测试了，直接修bug", "ponytail"),
    ("无需写单元测试，直接修bug", "ponytail"),
    # A10/A11：否决跨逗号误杀目标成员，pipeline 会直接为空。
    ("别头脑风暴，改代码", "ponytail"),
    ("别做安全检查，修bug", "ponytail"),
    ("别找资料了，做测试", "test-driven-development"),
    # A1：nm-skills 既无 _VETO，always_nm 又绕过 _vetoed 强制注入。
    ("不用nm-skills，帮我修bug", "ponytail"),
    # 技能失效诊断（曾零命中 / 被 find-skills 抢走）
    ("找一下为什么这个技能没触发", "diagnosing-skills"),
    ("为什么这个skill不触发", "diagnosing-skills"),
    # 验收 / 经验沉淀
    ("这个功能做完了，帮我验收", "verification-before-completion"),
    ("记一下这次踩的坑，下次用", "retro"),
    ("把这次调试过程写成可复用的方法", "retro"),
    # 开发方法论（中英混排：`\\btdd\\b` 曾经在「用TDD写」上永不命中）
    ("先写测试再实现", "test-driven-development"),
    ("用TDD写一下这个小功能", "test-driven-development"),
    ("写个验收测试用例", "test-driven-development"),
    ("审一下这段代码安全吗", "code-review"),
    ("检查这段代码复杂度", "code-review"),
    ("这个需求有矛盾，分析一下", "contradiction-analysis"),
    ("我想先弄清楚这个项目的入口在哪", "investigation-first"),
    # 技能生态（本轮修的「自己找 skill」链路）
    ("找个现成的高质量 skill 装上用", "find-skills"),
    ("先搜一下有没有现成技能，别自己造", "find-skills"),
    ("有没有现成技能能干这个", "find-skills"),
    ("评估一下这个社区技能值不值得装", "skill-discovery"),
    # 演示文稿（中英混排 + 未被 brainstorming 抢走）
    ("帮我做一个PPT汇报文件", "ppt-skill"),
    # 中英**直连**写法：归一文本插空格后必须原文也试一次，否则这些字面量整段失效
    ("ci失败了怎么办", "gh-fix-ci"),
    ("帮我修ci", "gh-fix-ci"),
    ("换agent继续做", "team-handoff"),
    ("做个UI自动化", "playwright"),
    ("帮我修bug", "ponytail"),
    ("帮我美化ppt", "ppt-skill"),
    # 隔离开发：单件操作不该拉成完整 SDLC
    ("帮我建个 git worktree 隔离开发", "using-git-worktrees"),
    # 记忆与并发（nm-skills 是协同中枢，允许与 baseline 同时出现在全流程里）
    ("整理一下记忆，合并重复条目", "memory-consolidate"),
    ("整理一下这次的记忆，已经攒了很多", "memory-consolidate"),
    # 反向语序：旧词表只认「整理+记忆」，`记忆` 在前时整段失配（实测落到 direct_reply）
    ("把记忆整理一下", "memory-consolidate"),
    ("记忆去重", "memory-consolidate"),
    # 显式人格口令（Fast-Path 曾整批丢掉它们，pipeline 为空）
    ("/gf", "talk-like-girlfriend"),
    ("/caveman", "caveman"),
    # 中英直连的救命词：`_vetoed` 逐文本独立判否决时，原文命中「表格」、救援词 `\bgit\b`
    # 只有在插过空格的归一文本里才有词界，整条被误判成非 git 冲突（AGY 第 32 轮实测 3 例）
    ("表格的git冲突怎么办", "resolving-merge-conflicts"),
    # 「表格冲突」本身不是 git 冲突（见 NEGATIVE），但句尾给了明确的 git 语境时算
    # 「表格文件的 git 冲突」——否决在子句、救命在整句，这是分层设计的意图边界。
    ("表格冲突怎么办，改git代码", "resolving-merge-conflicts"),
    ("需求文档rebase冲突怎么解", "resolving-merge-conflicts"),
    # 英文 skill 的诊断问法曾整批零命中（diagnosing-skills 只认中文「技能」）
    ("找一下这个skill没有触发的原因", "diagnosing-skills"),
    ("找一下这个skill失效了", "diagnosing-skills"),
    ("找一下这个skill坏了", "diagnosing-skills"),
    ("找一下这个skill没有生效", "diagnosing-skills"),
    # 口语式评审：`审.{0,4}` 够不着「审一下这个 PR 的改动」，实测 6/10 口语整批落到 direct_reply
    ("帮我审一下这个 PR 的改动", "code-review"),
    ("帮我看下这段代码有没有问题", "code-review"),
    ("这段代码帮我 review 下", "code-review"),
    ("review 一下", "code-review"),
    ("给我审一下这次提交", "code-review"),
    # 口语词表加宽后的配套边界：具体安全结论归安全审查，非代码产物不归代码评审
    ("帮我检查下这段代码有没有安全漏洞", "security-best-practices"),
    ("看看这个模块的复杂度", "code-review"),
    # 成员自己的领域词不在自己词表里（第 34 轮：叫得出名字却派不到）
    ("用最简单的方式实现这个功能", "ponytail"),
    ("我们头脑风暴一下这个新功能的方案", "brainstorming"),
    ("帮我做一次安全审计", "security-best-practices"),
    # 归一化边界（第 35 轮）：这四条口语整句曾整批零命中（pipeline 为空 = 任务没人接）
    ("docker 容器起不来怎么查", "systematic-debugging"),
    ("帮我优化一下这段 SQL 的性能", "code-review"),
    ("这段代码太复杂了，帮我简化", "ponytail"),
    ("帮我想想这个功能的方案", "brainstorming"),
    # 52 成员里没有 pdf/docx：格式转换请求由「去找技能」兜住，不再静默丢弃
    ("帮我把这个 pdf 转成 word", "find-skills"),
    ("帮我找一个能把 pdf 转成 word 的技能", "find-skills"),
    # 第 36 轮：成员词表缺词导致的高频请求零命中（排障 / 写函数 / 跑单测 / 异常兜底）
    ("线上支付接口一直超时怎么查", "systematic-debugging"),
    ("前端页面打开一直白屏没反应", "systematic-debugging"),
    ("帮我写个函数把树形菜单展平", "ponytail"),
    ("帮我跑一下单元测试看看过没过", "test-driven-development"),
    ("审一下这段代码对空指针的异常兜底", "code-review"),
    # 第 37 轮：同一批「收紧后是否漏掉真实说法」的正向样本（agy 反例里成立的那一侧）
    ("今天早上起来发现容器起不来", "systematic-debugging"),
    ("折腾了一晚上太累了，帮我查下这个内存泄漏", "systematic-debugging"),
    ("这段正则太复杂了，帮我简化成更好懂的写法", "ponytail"),
    ("这段逻辑写得太啰嗦了，帮我精简一下", "ponytail"),
    ("帮我写一段校验身份证号的正则表达式", "ponytail"),
    ("将 markdown 转为 html", "find-skills"),
    ("把 .md 文件转换成 .docx", "find-skills"),
    ("这条 SQL 跑了 10 秒太慢了，帮我调优一下", "code-review"),
    ("审一下这段代码异常怎么兜底", "code-review"),
    ("帮我设计一个用户权限安全校验模块", "brainstorming"),
    ("新增一个数据冲突自动合并功能", "brainstorming"),
    ("运行一下单元测试", "test-driven-development"),
    # 第 38 轮：否决从「裸名词」改成「意图短语」之后，这些必须同时成立
    ("帮我加个索引优化这条查询", "code-review"),
    ("审一下我写的这段 SQL 语句慢不慢", "code-review"),
    ("review 一下这次加索引的 PR", "code-review"),
    ("帮我写个脚本统计这段文字的字数", "ponytail"),
    ("写个正则把文章段落按句子切分", "ponytail"),
    ("写个函数汇总一下汇报用的数据", "ponytail"),
    ("线上接口异常兜底没生效，还是一直返回 500", "systematic-debugging"),
    ("设计一个前端全局报错弹窗组件", "brainstorming"),
    ("有没有把本地 pdf 转成 markdown 的现成 skill", "find-skills"),
    ("帮我找一个能自动分析报错日志的 skill", "find-skills"),
    ("先别运行测试了，先帮我看下为什么报错", "systematic-debugging"),
    ("跑单元测试一直报错怎么排查", "systematic-debugging"),
    ("帮我 debug 一下为什么页面一直卡死", "systematic-debugging"),
    ("我想做一个避免接口无响应的重试机制", "brainstorming"),
    ("redis 起不来怎么查", "systematic-debugging"),
    ("客户端点击没反应怎么办", "systematic-debugging"),
    ("用最简单的方式做个演示文稿", "ppt-skill"),
    # 第 39 轮：把「否决里的裸名词」改成「意图短语」之后，这些必须同时成立
    ("写一个脚本", "ponytail"),
    ("有没有能写一个周报的 skill", "find-skills"),
    ("有多个 pdf 转 word 的 skill 推荐吗", "find-skills"),
    ("当前工具不支持把 pdf 转成 word，有没有替代 skill", "find-skills"),
    ("有没有解决 pdf 转 word 乱码的 skill", "find-skills"),
    ("有没有提升图片清晰度的 skill", "find-skills"),
    ("找一个能批量清理目录里临时文件的 skill", "find-skills"),
    ("先别加依赖，帮我用最简方案实现这个功能", "ponytail"),
    ("先别重构，帮我写个小函数处理这个数据", "ponytail"),
    ("写个函数解析需求文档里的接口表", "ponytail"),
    ("帮我写个记录错误堆栈的工具函数", "ponytail"),
    ("先不运行测试了，帮我看为什么挂了", "systematic-debugging"),
    ("review 一下这次加缓存的 PR", "code-review"),
    ("审一下这段 SQL 为什么这么慢，加索引能优化吗", "code-review"),
    ("浏览器白屏了怎么办", "systematic-debugging"),
    ("前端白屏怎么办", "systematic-debugging"),
    ("后端无响应怎么办", "systematic-debugging"),
    ("设计一个自动生成测试脚本的框架", "brainstorming"),
    ("开发一个单元测试覆盖率统计系统", "brainstorming"),
    # 第 40 轮：三个成员原本用「裸词否决」，把本职请求一起挡掉（agy 第 38 轮点名）
    ("查一下官方文档里关于日志级别的配置用法", "research"),
    ("安全审计这个模块的并发安全与数据竞争", "security-best-practices"),
    ("带我配置一下数据库迁移向导", "wizard"),
    # 第 41 轮：识别出「找技能」意图后，句子里出现的领域词不再派成本轮要执行的成员
    ("搭建一个前端全局报错弹窗组件", "brainstorming"),
    ("帮我找一个能审代码的skill", "find-skills"),
    ("我想要一个能改代码的技能", "find-skills"),
    ("给我一个能做PPT的技能", "find-skills"),
    # 造技能零命中时的兜底：造 skill = 写给 agent 读的说明书
    ("帮我写一个能自动分析报错日志的 skill", "writing-for-agents"),
    # 第 44 轮（agy 第 43 轮第 4 项）：「你好」只是润色，不是另一件活。
    # 修复前它把整句拆成两子句 → 极速档被抬成完整流程，且 _SKILL_META 保护被解除，
    # 漏出 test-driven-development。
    ("你好，有没有能写单元测试的skill", "find-skills"),
    # ── 可达性普查：具体的成员被更泛的成员按字符串长度抢走（25/31 → 31/31）──
    # 每条的正主原本零命中，抢走者只命中 2~11 个字符。
    ("用 skillnet 搜一下有没有现成的技能", "skillnet"),
    ("judge 一下这个原型能不能上线", "100x-judge"),
    ("我想学逆向和漏洞挖掘", "hacker-skills"),
    ("别在交付物里回显我否掉的方案", "no-negative-echo"),
    ("帮我发起一次代码评审请求", "requesting-code-review"),
    # ── agy 第 47 轮：TDD 的「跑/运行/执行」否定前缀（旧表穷举漏了 不需要/别再/跳过）
    ("别用TDD，跳过先写测试，直接改代码", "ponytail"),
    ("不需要跑单元测试了，直接改代码", "ponytail"),
    ("别再运行单测了，直接改代码", "ponytail"),
    ("跳过运行单元测试，直接修bug", "ponytail"),
    # ponytail 的距离必须容忍状语（在这里/一上来就/现在就/把这段代码），
    # 但**不能**跨到「被否掉的另一个动作」——第 46 轮那条 `别头脑风暴直接改代码` 仍要成立。
    ("别在这里改代码了，先查资料", "research"),
    ("别一上来就写代码，先查资料", "research"),
    ("不用现在就写代码，先调研", "research"),
    ("别把这段代码简化了，先查资料", "research"),
    # wizard：被否的是「手动配置」，诉求正是向导（旧分支 2 把这两种都否决了）
    ("不用跑配置脚本了，带我走安装向导", "wizard"),
    ("别帮我配置环境了，带我走安装向导", "wizard"),
    ("不用走手动配置了，带我走一遍向导", "wizard"),
    ("不用你们的安装向导了，直接修ci", "gh-fix-ci"),
    # ── agy 第 47 轮 A5/A6：单件事含逗号/感叹号不许被抬成完整流程 ──────────────
    # 旧 `_clause_lost_member` 逐子句判定时用的是子句自身的否决上下文，且没过
    # `_match_text`；`_micro_clause_present` 又把「同一件事的两种说法」当成另一件活。
    ("帮我看下这段代码，为什么报错!", "systematic-debugging"),
    ("看下这段代码，有安全漏洞吗", "security-best-practices"),
    ("审一下这段代码，安全吗", "code-review"),
    ("做个小功能，用最简方案!", "ponytail"),
    ("不需要管actions报错，修bug", "ponytail"),
    ("不用再写测试了，改代码", "ponytail"),
    ("不用再修改代码了，查资料", "research"),
    ("帮我查，原因明了再写代码", "ponytail"),
    # ── 「能不能自己寻找使用优质的 skill」：发现、对比选型、指名渠道 ────────
    ("有什么现成的技能能干这个", "find-skills"),
    ("想找点能提升效率的技能", "find-skills"),
    ("这几个技能哪个更好", "skill-discovery"),
    ("对比一下这两个 skill", "skill-discovery"),
    ("帮我评估下这个技能靠不靠谱", "skill-discovery"),
    ("skillnet 上有没有做PPT的", "skillnet"),
    # ── agy 第 53 轮：礼貌前缀带人称、把字句、错误码里的裸 code ──────────────
    ("请你别管actions报错，修bug", "ponytail"),
    ("帮我把这段代码过一遍", "code-review"),
    ("接口返回code=500怎么排查", "systematic-debugging"),
    # ── agy 第 54 轮第 10 项：「并且」并列的是**能力定语**，整句只有一件事。
    # 切分点后仍是「…的skill」，劈成两段会让 _skill_object_mode 失效、泄漏领域成员。
    ("有没有能审代码并且修bug的skill", "find-skills"),
    # agy 第 54 轮 B 部分：`skill吗` 曾被 _FILLER_TAIL 漏成描述性尾巴 → 泄漏领域成员
    ("有没有能审代码并且修bug的skill吗", "find-skills"),
    # 口语「给…过一遍 / 把…给审一下」曾因动词必须紧贴名词而零命中
    ("把这段代码给审一下", "code-review"),
    ("给这段代码过一遍", "code-review"),
    # ── 第 61 轮：判断「某技能值不值得用」常不带评估动词、也不带「哪个/谁」。
    #    探针实测这三句此前落 direct_reply（零命中），属选型能力的入口漏判。
    ("这个技能靠不靠谱，值不值得装", "skill-discovery"),
    ("这技能靠谱吗", "skill-discovery"),
    ("这个 skill 值不值得用", "skill-discovery"),
    # ── agy 第 60 轮第 1 项：「修复报错的 PR」里的报错是**被评审对象的定语**，
    #    不是本轮要排查的活；否决词照旧会把整条评审判死（7 条复现）。
    #    这三条同时还会合理带上排障/安全成员（多意图），归属断言放 CONTAINS。
    # ── agy 第 60 轮第 8 项：`类似 /X`、`替代 /X` 里 X 是参照对象，不是口令；
    #    按点名处理会以 rank 3 挤掉 find-skills（4 条复现）。
    ("有没有类似 /code-review 的 skill", "find-skills"),
    ("有没有类似 /retro 的 skill", "find-skills"),
]

# 只要求「出现在计划里」的查询（协同中枢本身会与 baseline 一起入场）
CONTAINS = [
    # ── agy 第 46 轮：否决跨子句误杀的大批回归（每句都曾整条归零）──────────
    # A11 组：否决词与要做的活被同一条 `.{0,N}` 连在一起。
    ("别写代码了，头脑风暴一下这个新功能", "brainstorming"),
    ("别头脑风暴，改SKILL.md", "writing-for-agents"),
    ("别头脑风暴，先扫描技能重构代码", "using-superpowers"),
    ("打开这个页面，接口直接报500了", "systematic-debugging"),
    ("做个按钮! 报错组件挂了怎么办", "systematic-debugging"),
    ("看看日志，哪里有安全漏洞", "security-best-practices"),
    ("帮我找个skill，为什么没反应", "find-skills"),
    ("把代码改了，需求文档写个脚本", "ponytail"),
    # 3a 组：「别 X 直接 Y」里被否的是 X、要做的正是 Y。
    ("别头脑风暴直接改代码", "ponytail"),
    ("不用先写测试直接写代码", "ponytail"),
    ("别查文档直接改代码", "ponytail"),
    ("别搞设计直接重构", "ponytail"),
    # PT 组：豁免只认代码物（PPT/说明/报告/SKILL.md 都不是轻量实现）。
    ("不要写代码了，帮我写一个PPT", "ppt-skill"),
    ("不要写代码了，帮我写个SKILL.md", "writing-for-agents"),
    ("帮我写个函数，先别重构整个模块", "ponytail"),
    ("别写一个脚本了，先查资料", "research"),
    ("别再写个脚本了，先查资料", "research"),
    ("先不写个脚本了，先查资料", "research"),
    ("先不写代码了，先查资料", "research"),
    ("别简化这段逻辑了，先查资料", "research"),
    # CL 组：术语不能被切分器撕碎，纯找技能句要保留 find-skills。
    ("有没有能做代码评审以及安全检查的skill", "find-skills"),
    ("有没有能做内存再分配和代码重构的skill", "find-skills"),
    ("找个分析日志的skill顺手fix报错", "systematic-debugging"),
    ("帮我建个worktree顺手test一下", "using-git-worktrees"),
    ("找个日志skill并整理这次记忆", "memory-consolidate"),
    # B2 组：无理剥掉的「你好/辛苦/好的/hello」曾把刚过阈值的句子误降档。
    ("hello_api 返回 500 怎么排查", "systematic-debugging"),
    ("你好不容易搭好的服务今天报500错误了", "systematic-debugging"),
    ("辛苦排查了半天线上接口还是报500错误", "systematic-debugging"),
    ("多个 agent 同时改同一个任务怎么防撞", "nm-skills"),
    # 这句含「开发」，按现有档位规则走 FULL_SDLC（不是单技能极速通道），
    # 只断言 worktree 成员被派进流水线 —— 归一文本会把 `feature` 撑开，
    # `.{0,6}` 够不着时它就是漏派的那个。
    ("两个feature分支同时开发", "using-git-worktrees"),
    # 真实口吻可达性（本轮新增）：账本 676 条真实路由里这五个成员从未被派过，
    # 探针发现它们缺的正是**最自然的说法**——`CI 挂了`零命中、`摸清代码结构`零命中、
    # `反复拷问`零命中、`写成可逐步执行的计划`零命中。只断言能被命中，不断言独赢
    # （这些句子多数走 FULL_SDLC，与流程基座协同叠加是正常的）。
    ("CI 挂了，帮我看哪个 check 失败", "gh-fix-ci"),
    ("我刚接手这个仓库，帮我摸清楚代码结构", "codebase-onboarding"),
    ("帮我把这个方案反复拷问一遍", "grill-me"),
    ("把方案写成可逐步执行的计划", "writing-plans"),
    # 反向：补词不许把「执行已有计划」也抢过来（那是 executing-plans 的活）。
    ("按这份计划一步步执行", "executing-plans"),
    # HANDOFF.md 是跨轮 checkpoint 的载体：裸 HANDOFF 只有 7 字符，此前整句被
    # team-handoff 独占，codex-memory-guard 一次都没被派过。
    ("把当前进度写进 HANDOFF.md 记下来", "codex-memory-guard"),
    # 反向：真要做轻量实现时必须豁免（脚本/两字修饰也要认）
    ("先别重构，帮我写个小脚本处理数据", "ponytail"),
    ("帮我写个小工具函数，先别重构整个模块", "ponytail"),
    # 纯找技能句不许被 `以及` 切开后泄漏领域成员，但 find-skills 必须仍在
    ("有没有能做日志分析以及排查报错的skill", "find-skills"),
    ("有没有能合并整理多个文档的skill", "find-skills"),
    # 复合句里两件活都必须保留（子句候选 + 整句否决 + 归一文本三处都要对）
    ("用TDD写，也写个函数!", "test-driven-development"),
    ("改代码! 用TDD写", "test-driven-development"),
    ("先审一下PR，然后排查空指针异常", "systematic-debugging"),
    ("不知道为什么，有没有能审代码的skill", "find-skills"),
    ("写个新系统，函数先不管", "brainstorming"),
    ("先写个小函数调试，报错不用管", "ponytail"),
    ("别搞红绿重构了，直接改代码", "ponytail"),
    # 短问句只在「不含独立动作词」时才当追问：`能上线吗` 含「上线」= 另一件事
    ("改代码，能上线吗", "ponytail"),
    ("改代码，能上线吗", "100x-judge"),
    # ── agy 第 48 轮 P5：否决里的 .{0,N} 跨逗号（10 条曾整条归零或误派）──
    ("不知道为什么，审下这段代码的异常兜底", "code-review"),
    ("不知为什么，看下这段代码失败处理", "code-review"),
    ("审一下我写的代码，顺便用PPT汇报", "code-review"),
    ("找个技能，看仓库里有没有", "find-skills"),
    ("先做系统诊断，再找个技能", "find-skills"),
    ("把pdf转成图片，别丢失", "find-skills"),
    ("排查完，做个报错弹窗", "brainstorming"),
    ("做个新系统，再跑e2e", "brainstorming"),
    # 「找段代码」的宾语是代码不是技能：造技能判定生效后 find-skills 不该再被派出
    # （agy 第 34 轮 R7 的连带修正）。
    ("帮我找段代码，再写个skill", "writing-for-agents"),
    # ── agy 第 48 轮 P1：复合句里子句干净命中必须保留（曾被整句否决整批吃掉）──
    ("审一下这段代码，再查接口报错", "code-review"),
    ("审一下这段代码，再查接口报错", "systematic-debugging"),
    ("帮我review代码，再看注入漏洞", "code-review"),
    ("查一下资料，顺便看下这个报错", "research"),
    ("做个新功能，用TDD写", "brainstorming"),
    ("改代码，再查下报错", "ponytail"),
]

# 复合句里「另有活要干」时，领域成员必须仍然被派出（agy 第 41/42 轮反复点名）。
# 两档都断言：auto 曾把这类长句判成 FAST_PATH 只取单个最长命中，把另一半活丢掉。
WORK_KEPT = [
    ("先帮我排查线上报 500 的问题，然后找个能自动分析报错日志的 skill", "systematic-debugging"),
    ("帮我把这个接口的安全漏洞查一下，再把流程写成 skill", "security-best-practices"),
    ("先跑单测再写个汇总 skill", "test-driven-development"),
    ("帮我排查报错并推荐个日志分析技能", "systematic-debugging"),
    ("帮我写个单元测试并找个覆盖率 skill", "test-driven-development"),
    ("帮我找个审代码的 skill 并审代码", "code-review"),
    ("帮我找个审代码的 skill, 并审代码", "code-review"),
    ("找个 debug skill 修报错", "systematic-debugging"),
    ("找个测试 skill 跑单测", "test-driven-development"),
    ("找个测试 skill 写单测", "test-driven-development"),
    ("find a skill for debugging errors and fix this crash", "systematic-debugging"),
    ("find a skill for csv and debug this error", "systematic-debugging"),
    ("find a skill for PPT and audit security", "security-best-practices"),
    ("先审代码，再找个 PPT 技能", "code-review"),
    ("请review一下这段代码，再找个PPT技能", "code-review"),
    ("先fix这个报错，再找个PPT技能", "systematic-debugging"),
    ("先写个脚本处理数据，再找个 PPT 技能", "ponytail"),
    ("先建个 worktree，再找个审代码 skill", "using-git-worktrees"),
    ("先查根因，再找个 PPT 技能", "systematic-debugging"),
    ("先把代码简化一下，再找个单测 skill", "ponytail"),
    ("帮我找一个能审代码的 skill，然后帮我把这段代码审一下", "code-review"),
    # 第 44 轮（agy 第 43 轮第 1 项）：「顺手」是口语里第二件事最常见的开场。
    # 修复前整句不切分 → _skill_object_mode 判成「整句在找技能」→ 极速档单赢家截断，
    # 排障那半句直接丢掉（只剩 find-skills）。
    ("找个分析日志的skill顺手帮我查下线上接口500报错", "systematic-debugging"),
    # 第 44 轮（agy 第 43 轮第 2 项）：英文 then 与中文「然后」等价；
    # 修复前不切分 → 整句被判成找技能 → security-best-practices 被 _SKILL_META 过滤掉。
    ("is there a skill for log parsing then audit security of this login flow",
     "security-best-practices"),
    # agy 第 44 轮第 5 项：四类切分漏网（连接词 / 动词前瞻 / 英文副词 / 微任务复合句）。
    ("找个分析日志的skill回头帮我查下线上接口500报错", "systematic-debugging"),
    ("找个分析日志的skill顺手排查下线上500报错", "systematic-debugging"),
    ("is there a skill for log parsing also audit security of this login flow",
     "security-best-practices"),
    ("帮我建个worktree顺手帮我查下线上接口500报错", "systematic-debugging"),
    # agy 第 45 轮 D1/D2：切分器缺 re.I（THEN/ALSO/顺手Review 全漏切）、
    # 动词前瞻只枚举「帮把给找写做跑审查修排测看」，debug/检查/简化/以及 都不切分，
    # 后半件事被极速档按最长命中丢掉。
    ("is there a skill for log parsing THEN audit security of this login flow",
     "security-best-practices"),
    ("找个分析日志的skill顺手Review一下代码", "code-review"),
    ("帮我建个worktree顺手debug一下报错", "systematic-debugging"),
    ("找个分析日志的skill再检查下安全漏洞", "security-best-practices"),
    ("找个分析日志的skill并简化这段代码", "ponytail"),
    ("找个分析日志的skill以及排查线上500报错", "systematic-debugging"),
    # 「顺便看下复杂度」省了宾语，不能让前子句的「漏洞」把整个评审否掉
    ("帮我看下这段代码有没有漏洞，顺便看下复杂度", "code-review"),
    # ── agy 第 54 轮第 9 项：「再debug」的第二件事曾被英文动词漏切而整段丢掉 ──
    ("帮我建个worktree再debug一下报错", "using-git-worktrees"),
    ("帮我建个worktree再debug一下报错", "systematic-debugging"),
    # 同一句的反向断言：否定「写代码」后仍要把调研派出来（不许整条归零）
    ("请别再写代码了，先查资料", "research"),
    ("先别看代码了，先查资料", "research"),
    ("帮我把这几个bug一并fix掉", "systematic-debugging"),
    # 第 1 项 1a：评审意图保留（此时排障也在，属合理的双意图）
    ("帮我 review 一下这个修复报错的 PR", "code-review"),
    # 第 7 项 7g：`怎么用` 里的「用」是实义动词，不是否定短语的一部分，
    # 照旧阻断 `再` 会把第二件事（修bug）整段吞掉
    ("看文档怎么用再修bug", "systematic-debugging"),
    # 第 1 项 1c/1d/1e：否决词收窄后评审意图回到流水线（同时保留排障/安全成员）
    ("帮我 review 一下这次修漏洞的 PR", "code-review"),
    ("帮我 review 一下去掉硬编码密码的提交", "code-review"),
    ("帮我用 /code-review 审一下这个修复报错的 PR", "code-review"),
]

# 查询 -> 绝对不许命中的成员（误伤判据）
NEGATIVE = [
    # agy 第 54 轮：「不再 X」是否定短语，从「再」处切开会让子句绕过整句否决
    ("不再review了，直接合并", "code-review"),
    ("请别再review代码了，先查资料", "code-review"),
    # ── 第 53 轮第 1 项的回填：`(?<!再)写代码` 是这条句子的**唯一**守卫。
    # 变异把它删掉后 513/513 仍全绿（否决层没兜住），说明这句此前根本没被判据覆盖——
    # 差分探针实测：变异态会多派 ponytail。
    ("请别再写代码了，先查资料", "ponytail"),
    # ── agy 第 54 轮第 10 项：纯找技能句不许泄漏领域成员（探针显示曾派 code-review）──
    ("有没有能审代码并且修bug的skill", "code-review"),
    ("有没有能审代码并且修bug的skill", "gh-fix-ci"),
    # ── 第 53 轮（agy 48 第 2 项 / 第 3 项）：裸「写代码」会把「别写代码了」当成要做的事；
    # 「写个脚本的示例」要的是示例不是实现；「请别管…」是带礼貌前缀的否定，
    # 漏了前缀就会被当成本活儿把排障流程一起拉进来。
    ("这里别写代码了，请写个小脚本的示例", "ponytail"),
    # 注意不能写成「写个脚本**的**示例」——那样会被既有的「的」后顾先挡掉，
    # 示例/样例这条后顾就永远测不到（第 53 轮变异实测：删掉它仍全绿）。
    ("写个脚本示例给我看看", "ponytail"),
    ("写个函数示例", "ponytail"),
    # ── agy 第 46 轮第 6 项①：豁免词表从「写个/写一」放宽到任何代码物时，
    # 「写一下说明」「写一份排查报告」会被当成轻量实现而误豁免 ponytail。
    ("不要写代码了，帮我写一下说明", "ponytail"),
    ("别修bug了，先写一份排查报告", "ponytail"),
    # 非 git 的「冲突」不许进合并冲突流程
    ("如何解决需求冲突", "resolving-merge-conflicts"),
    ("日程冲突怎么办", "resolving-merge-conflicts"),
    ("合并单元格后冲突怎么处理", "resolving-merge-conflicts"),
    # 「编码」不等于「写代码」
    ("这个文件的字符编码是什么格式", "ponytail"),
    ("把音频重新编码成MP3格式", "ponytail"),
    ("请按最新编码规范统一接口", "ponytail"),
    # 「报 404 页面的原型」是设计，不是故障排查
    ("设计一个报 404 页面的原型", "systematic-debugging"),
    # 「验收测试用例」是测试，不是交付验收
    ("写个验收测试用例", "verification-before-completion"),
    # 「线程安全」是并发正确性，不是安全加固
    ("检查下这个线程安全性问题", "security-best-practices"),
    # 技能不触发是诊断，不是找技能
    ("找一下为什么这个技能没触发", "find-skills"),
    # 查日志报错是排障，不是查资料
    ("查日志里的api报错", "research"),
    # 数据库迁移脚本是工程实现，不是「带人走控制台」的向导
    ("写一个数据库迁移脚本", "wizard"),
    # 「两个…同时」不等于并行开发隔离
    ("两个接口同时报错了怎么排查", "using-git-worktrees"),
    # 「请人帮我看一下报错」不是发起代码评审
    ("请人帮我看一下这个报错是什么原因", "requesting-code-review"),
    # 做 PPT 不该先过设计门禁去抢
    ("帮我做一个PPT汇报文件", "brainstorming"),
    # 带「文件」二字的非 git 冲突不许进合并冲突（救命正则里曾有裸 `文件`）
    ("表格文件冲突怎么办", "resolving-merge-conflicts"),
    # 同一句话去掉 git 语境就不该进合并流程——与上面那条 EXPECT 成对，
    # 一起锁住「否决/救命」的分界，防止日后把救命词放宽成裸「冲突」。
    ("表格冲突怎么办", "resolving-merge-conflicts"),
    ("需求文档文件有冲突怎么解决", "resolving-merge-conflicts"),
    # 「技能为什么不灵」是诊断，不是找技能（否决词表曾漏 `不灵` 与倒装语序）
    ("找一下这个skill为什么不灵了", "find-skills"),
    # base64/URL 上下文不是「写代码」
    ("base64编码怎么解码", "ponytail"),
    ("URL编码是什么", "ponytail"),
    # 「写一个测试脚本」不该先过设计门禁
    ("写一个测试脚本", "brainstorming"),
    # 英文 skill 失效是诊断，不是找技能
    ("找一下这个skill坏了", "find-skills"),
    # 「代码为什么报错」是排障，不是审视质量（口语评审词表加宽后的配套否决）
    ("这段代码为什么报错", "code-review"),
    ("帮我看下这段代码报错是什么原因", "code-review"),
    ("帮我检查下这段代码有没有安全漏洞", "code-review"),
    ("帮我 review 下这个设计文档", "code-review"),
    # 上述加宽的配套边界：求解释不归极简实现；查日志位置不归安全审计
    ("用最简单的方法解释一下 OAuth 的授权流程", "ponytail"),
    ("这个页面的安全审计日志在哪看", "security-best-practices"),
    # 第 35 轮配套边界：文本简化 / 翻译 / 文件属性都不该落进实现类成员或找技能
    ("简化一下这段说明文字，太啰嗦了", "ponytail"),
    ("把这段话翻译成英文", "find-skills"),
    ("这个 pdf 有多大", "find-skills"),
    # 第 36 轮：四处加宽词表的实测误伤（独立复核给的反例，逐条固化）
    ("简化一下这段文字的逻辑", "ponytail"),
    ("这段说明文字的逻辑太复杂了", "ponytail"),
    ("这段复杂代码为什么报错了", "ponytail"),
    ("看下这段复杂逻辑有啥安全漏洞", "ponytail"),
    ("这个 pdf 转成图片有多清晰", "find-skills"),
    ("把这份 pdf 转发到群里", "find-skills"),
    ("为什么 pptx 动画转场这么卡", "find-skills"),
    ("优化一下电脑性能", "code-review"),
    ("帮我写一段优化后的 SQL 查询", "code-review"),
    ("为什么这条 SQL 查询这么慢", "code-review"),
    ("帮我想个解决合并冲突的方案", "brainstorming"),
    ("帮我想个排查线上报错的思路", "brainstorming"),
    ("帮我想个最简方案实现这个功能", "brainstorming"),
    ("今天太累了起不来床", "systematic-debugging"),
    # 第 37 轮：否决不许误杀真需求 / 排障不许被写代码抢 / 生活与硬件语境不进调试
    ("他摔了一跤起不来", "systematic-debugging"),
    ("车陷在泥里起不来了", "systematic-debugging"),
    ("蓝牙耳机连上没反应", "systematic-debugging"),
    ("Excel 打开大表格卡死了怎么办", "systematic-debugging"),
    ("想做一个防止界面卡死的交互方案", "systematic-debugging"),
    ("我用 python 把 word 转成 pdf 时报错了", "find-skills"),
    ("帮我写个函数把 excel 导出成 txt", "find-skills"),
    ("帮我搜一下仓库里所有包含 skill 的文件", "find-skills"),
    ("检查下这段代码为什么会抛异常", "code-review"),
    ("帮我写条 SQL 查一下订单表的性能", "code-review"),
    ("别跑单元测试了，先帮我看下为什么报错", "test-driven-development"),
    # 第 38 轮：乱码/丢图/python 导出这类「代码问题」不归技能市场；需求文档不算代码简化
    ("excel 导出成 csv 中文乱码怎么解决", "find-skills"),
    ("为什么 word 导出 pdf 后图片全没了", "find-skills"),
    ("怎么用 python 把 csv 导出成 excel", "find-skills"),
    ("把需求文档里的这段逻辑简化一下", "ponytail"),
    ("不用执行单元测试了，先修接口", "test-driven-development"),
    # 第 41 轮（agy 第 40 轮 D1）：「创造报错 UI」是设计任务，不许因子串「报错」进排障
    ("设计一个前端全局报错弹窗组件", "systematic-debugging"),
    ("搭建一个前端全局报错弹窗组件", "systematic-debugging"),
    ("为整个前端系统设计一个全局报错弹窗组件", "systematic-debugging"),
    # 第 41 轮（agy 第 40 轮 D2）：「找/造 一个技能」只准派技能检索与造技能成员，
    # 描述里的领域词（审代码/PPT/报错日志/加速开发）不许被当成这一轮要执行的技能。
    ("帮我找一个能审代码的skill", "code-review"),
    ("有没有能做PPT的技能", "ppt-skill"),
    ("我想找个能加速开发的技能", "brainstorming"),
    ("帮我找一个能自动分析报错日志的 skill", "systematic-debugging"),
    ("搭建一个自动分析报错日志的技能系统", "systematic-debugging"),
    ("帮我写一个 code review 的 skill", "code-review"),
    # 同上：「想要/给我 一个…技能」是找技能，不是这一轮就要执行的领域技能
    ("我想要一个能改代码的技能", "ponytail"),
    ("给我一个能做PPT的技能", "ppt-skill"),
    ("来个能调试报错的技能", "systematic-debugging"),
    # 英文语序：find a skill for debugging errors 也是「找技能」，不许派排障
    ("find a skill for debugging errors", "systematic-debugging"),
    # 第 42 轮：这四句曾靠 FULL_ALLOW 白名单放行，实际是子串误命中，现改为真否决
    ("审一下这段代码对空指针的异常兜底", "systematic-debugging"),
    ("审一下这段代码异常怎么兜底", "systematic-debugging"),
    ("帮我建个 git worktree 隔离开发", "brainstorming"),
    ("帮我写个记录错误堆栈的工具函数", "brainstorming"),
    # 第 42 轮：纯「找/造技能」句不许漏出领域成员（设计类 make 句曾误派 code-review / ppt-skill）
    ("帮我设计一个做PPT的 skill", "ppt-skill"),
    ("帮我设计一个审代码的 skill", "code-review"),
    ("开发时我想找个能审代码的 skill", "code-review"),
    ("find a skill for automatically analyzing error logs and stack traces", "systematic-debugging"),
    # 第 42 轮：以下三句曾靠 FULL_ALLOW 放行，实为裸词（做个/实现）误命中，现改正否决
    ("先写测试再实现", "brainstorming"),
    ("做个UI自动化", "brainstorming"),
    ("用最简单的方式实现这个功能", "brainstorming"),
    # 第 44 轮（agy 第 43 轮第 3 项）：`(1, len, -idx)` 排序下「头脑风暴」(len4,idx10)
    # 与「修bug」(len4,idx17) 等长、索引靠前者胜 —— 光靠排序救不回来，必须靠否定语境否决。
    ("别头脑风暴了，直接修bug", "brainstorming"),
    # 同上第 4 项的泄漏方向：问候语拆句后不许把领域成员放出来。
    ("你好，有没有能写单元测试的skill", "test-driven-development"),
    # agy 第 44 轮第 1 项：用户明确否定「写代码/改代码/修bug」时不许派 ponytail。
    # 修复前 `_VETO["ponytail"]` 只挡 `别急着|不要急着`，「不要写代码，帮我修ci」
    # 因 ponytail 在 MEMBERS 里索引靠前、与「修ci」等长而被整条抢走。
    ("不要写代码，帮我修ci", "ponytail"),
    ("别修bug了，先查资料", "ponytail"),
    ("不要写代码了，帮我检查下这个模块的并发安全与漏洞", "ponytail"),
    # 第 2 项：`writing-for-agents` 原本完全没有 _VETO 条目，
    # 「别改SKILL.md了，直接修bug」被 10 字的「改SKILL.md」压过 3 字的「修bug」。
    ("别改SKILL.md了，直接修bug", "writing-for-agents"),
    ("不用写AGENTS.md，先写个脚本", "writing-for-agents"),
    ("不要改CLAUDE.md，先查资料", "writing-for-agents"),
    # 第 3 项前半：brainstorming 的否决缺 `不需要` 与英文 no/skip。
    ("不需要头脑风暴了，直接修bug", "brainstorming"),
    ("skip brainstorming, just fix this bug", "brainstorming"),
    # 第 3 项后半：否决命中了却被**救命正则**救活（`写.{0,4}(单元测试|单测)`）。
    ("别写单元测试了，先查下为什么报错", "test-driven-development"),
    # 第 4 项：baseline 也走 _vetoed，显式否定必须生效（auto 档本就不含基座，靠 full 判据抓）。
    ("不用using-superpowers，帮我查下线上接口500报错", "using-superpowers"),
    ("跳过using-superpowers，直接审查全部代码安全性并修复所有漏洞", "using-superpowers"),
    ("不用先扫描技能了，直接重构这个认证模块", "using-superpowers"),
    # 第 6 项：问候语变体/语气词漏收时，子句数变化会泄漏 test-driven-development。
    ("请问一下，有没有能写单元测试的skill", "test-driven-development"),
    ("在么，有没有能写单元测试的skill", "test-driven-development"),
    # agy 第 45 轮 A8 ④：否定 TDD 本身。
    ("别用TDD了，直接重构这个认证模块", "test-driven-development"),
    # A11：跨逗号否决还波及 using-superpowers（`不用先扫了，直接改代码` 曾只剩 nm-skills）。
    ("不用先扫了，直接改代码", "using-superpowers"),
    # A1 后半：always_nm 分支此前完全绕过 _vetoed，会把 nm-skills 硬塞回完整流水线。
    # 只在 auto 档测 `不用nm-skills，帮我修bug` 抓不到它——那句走 FAST_PATH，
    # 根本不经过 always_nm（本级变异 M46-4 存活过，就是这条缺口）。
    ("不用nm-skills，直接重构这个认证模块", "nm-skills"),
    # ── agy 第 47 轮：ponytail 的豁免必须是「请求引导 + 代码物」，
    #    全句任意位置出现「写个函数」就豁免会让否决整个失效。
    ("别去写个函数了，别重构，先查资料", "ponytail"),
    ("别写代码了，先查一下怎么写个函数的资料", "ponytail"),
    ("不要写代码了，先review一下刚写个函数的PR", "ponytail"),
    ("别修bug了，先写一份代码说明", "ponytail"),
    ("不要写代码了，帮我写个接口文档", "ponytail"),
    # ponytail 的「写个…函数」不许吃定语（`写一个说明，顺便给函数看下`）
    ("写一个说明，顺便给函数看下", "ponytail"),
    # ── agy 第 53 轮：「示例」是前置定语、「怎么写代码」是文档标题、「不用写」是负向
    ("帮我写个示例脚本看看", "ponytail"),
    ("写一份怎么写代码的说明文档", "ponytail"),
    ("不用写代码了，请写个小脚本的示例", "ponytail"),
    # ── 第 61 轮配套反例：质量谓词必须挂在「技能/skill」上，
    #    否则「这个方案值不值得做」这类正常请求会被抢进技能选型。
    ("这个方案值不值得做", "skill-discovery"),
    ("这个 API 好不好用", "skill-discovery"),
    ("这套工具靠不靠谱", "skill-discovery"),
    # ── agy 第 60 轮第 1 项后半：否定前缀缺 `不想` / `再看…代码`，否定评审反而拉起评审
    ("不想 review 代码了，直接改代码", "code-review"),
    ("不用再看我刚改的代码了，直接合并", "code-review"),
    # ── 第 7 项 7a/7b：`不能` 也是否定（能力否定），此前不在任何否决词表里
    ("不能再review代码了，先查资料", "code-review"),
    ("不能再写代码了，先查资料", "ponytail"),
    # ── 第 7 项 7c/7d：`另外那个文件`/`另外那个CI` 里的「另外」是定语不是连接词，
    #    照切会让孤立子句绕过否定表、被否成员复活
    ("别在另外那个文件里改代码了，先查资料", "ponytail"),
    ("不用管另外那个CI失败了，修bug", "gh-fix-ci"),
    # ── 第 6 项 a/b：`不想` 不在 _name_vetoed 的强否定词表里，skillnet 照旧被派
    ("我不想用 skillnet 找技能", "skillnet"),
    ("不想用 skillnet 搜技能", "skillnet"),
    # ── 第 8 项 8e：`@name:v1` 是版本标注不是口令
    ("有没有能处理 @code-review:v1 的 skill", "code-review"),
]

# 查询 -> (不许命中, 必须命中)：「否定 X 却做了 Y」的正确行为是**两边都成立**。
# 只断言 `X not in names` 是弱判据——Y 被丢掉、或错派成第三个成员（甚至 pipeline 为空）
# 时它照样绿；agy 第 45 轮 C3 就是拿这类弱断言做消融、连删两条否决都没变红。
PAIR = [
    # 第 53 轮（agy 48 第 3 项）：带礼貌前缀的否定 `请别管…` 与 `先别管…` 同款 ——
    # 不许 CI 排障抢走，且必须仍能命中 ponytail（否则等于整句被否掉）。
    ("请别管actions报错，修bug", "gh-fix-ci", "ponytail"),
    # 删掉礼貌前缀后这条会掉进 FULL_SDLC 并带上 systematic-debugging（实测过），
    # 所以光断言「不许 gh-fix-ci」抓不到，必须直接断言不许带走排障流程。
    ("请别管actions报错，修bug", "systematic-debugging", "ponytail"),
    # ── agy 第 46 轮第 5 项：`_vetoed` 曾只看第一个否决片段，凡句中出现过
    # 一处否定就会把 TDD 的救命词当合法救命。这 11 句全部曾被派回 TDD。
    # 另：否定词表漏了 不必/无需/没必要/不用再/跳过/不需要，名词漏了 测试驱动/单元测试优先。
    ("别跑了，别用TDD了，直接改代码", "test-driven-development", "ponytail"),
    ("别跑了，没必要写单元测试，直接改代码", "test-driven-development", "ponytail"),
    ("不需要用TDD，直接改代码", "test-driven-development", "ponytail"),
    ("跳过TDD，直接改代码", "test-driven-development", "ponytail"),
    ("不必跑单元测试了，直接修bug", "test-driven-development", "ponytail"),
    ("没必要跑单测了，直接改代码", "test-driven-development", "ponytail"),
    ("不用再运行单元测试了，直接修bug", "test-driven-development", "ponytail"),
    ("无需执行测试了，改代码", "test-driven-development", "ponytail"),
    ("别搞测试驱动了，改代码", "test-driven-development", "ponytail"),
    ("不用单元测试优先了，直接修bug", "test-driven-development", "ponytail"),
    ("别头脑风暴，改代码", "brainstorming", "ponytail"),
    ("别做安全检查，修bug", "security-best-practices", "ponytail"),
    ("别找资料了，做测试", "research", "test-driven-development"),
    ("别写个脚本了，先查资料", "ponytail", "research"),
    ("先别管actions报错，修bug", "gh-fix-ci", "ponytail"),
    ("不用查官方文档，直接修bug", "research", "ponytail"),
    ("不用配置什么向导，直接修bug", "wizard", "ponytail"),
    ("不用nm-skills，帮我修bug", "nm-skills", "ponytail"),
    ("别修bug了，先查资料", "ponytail", "research"),
    ("不要写代码了，帮我review这个PR的实现", "ponytail", "code-review"),
]

# 查询 -> 期望档位（复杂任务不许被轻量特征截断；礼貌字不许把极速变全流程）
TIER = [
    # ── agy 第 46 轮第 9 项：句首问候必须带标点或紧跟请求引导词。
    # `hello_api` / `你好不容易` / `辛苦排查` / `好的测试策略` 都曾被削掉 2–5 字，
    # 把刚过 18 字阈值的句子误降成 FAST_PATH；反过来无词界也会把正常句子降档。
    ("hello what is base64", "FAST_PATH"),
    ("hello_api 返回 500 怎么排查", "FULL_SDLC"),
    ("你好不容易搭好的服务今天报500错误了", "FULL_SDLC"),
    ("辛苦排查了半天线上接口还是报500错误", "FULL_SDLC"),
    ("好的测试策略到底应该覆盖哪些具体的边界呢", "FULL_SDLC"),
    ("新建一个worktree并在里面重构整个认证系统、搭建新架构和全流程测试", "FULL_SDLC"),
    ("审查全部代码安全性并修复所有漏洞", "FULL_SDLC"),
    ("请你帮我评估一下这个社区技能值不值得装", "FAST_PATH"),
    ("帮我建个 git worktree 隔离开发", "FAST_PATH"),
    # agy 第 44 轮第 6 项：档位不该取决于礼貌语字数（20 字的「打扰一下」曾抬成完整流程）。
    ("打扰一下，有没有能写单元测试的skill", "FAST_PATH"),
    # agy 第 45 轮 B1/B2/B3：剥离器只循环 3 轮、且强制要求尾部标点，
    # 叠 4 段寒暄或「打扰一下有没有…」「hello what is…」全部漏剥 → 顶过 18 字阈值升档。
    ("你好，嗯，在吗，打扰一下，有没有能写单元测试的skill", "FAST_PATH"),
    ("打扰一下有没有能写单元测试的skill", "FAST_PATH"),
    ("hello what is base64", "FAST_PATH"),
    ("你好呀～有没有能写单元测试的skill", "FAST_PATH"),
    ("你好哇，有没有能写单元测试的skill", "FAST_PATH"),
    ("谢谢啦，有没有能写单元测试的skill", "FAST_PATH"),
    # 单件事 + 一个逗号/感叹号，档位必须仍是极速档（agy 第 47 轮第 6 项）
    ("帮我看下这段代码，为什么报错!", "FAST_PATH"),
    ("看下这段代码，有安全漏洞吗", "FAST_PATH"),
    ("审一下这段代码，安全吗", "FAST_PATH"),
    ("做个小功能，用最简方案!", "FAST_PATH"),
    ("不需要管actions报错，修bug", "FAST_PATH"),
    ("不用再写测试了，改代码", "FAST_PATH"),
    ("不用再修改代码了，查资料", "FAST_PATH"),
    ("改代码，能上线吗", "FULL_SDLC"),
    ("改代码，对不对", "FAST_PATH"),
]


@ar.config_manager.read_only_config()
def main() -> int:
    from _test_runtime_helpers import add_missing_optional_fixtures, isolated_script_copy
    fixtures = add_missing_optional_fixtures(ar, _ISOLATED)
    if fixtures:
        print(f"  [INFO] 未安装的可选项只使用临时元数据测试路由：{fixtures}")
    members = ar.get_all_members()
    missing = []
    for m in members:
        path, _origin = ar.resolve_member_path(m[0])
        if path is None or not path.exists():
            missing.append(m[0])
    check(f"{len(members)} 个声明全部可解析到 SKILL.md（临时可选元数据 {len(fixtures)} 项）", not missing, missing)

    # 每个**我们交付的**成员，frontmatter 必须「朴素解析也读得懂」：折叠标量会被
    # 宿主读成字面 ">"，技能在 agent 的目录里等于没有描述 —— 这是「技能存在但调不动」
    # 的一种，路由命中率再高也发现不了。
    #
    # 判定范围只到「本仓 + 同级母技能目录」（SKILL_ROOT 与 SKILL_ROOT.parent = 技能库）：
    # 别的 harness 里装的**他人副本**不是我们的交付物，改不动、也不该由本判据拉着整个
    # 套件变红。agy 第 37 轮 B 就是这么红的 —— 冻结快照里没有同级母技能，解析回落到
    # `~/.codex/skills/hacker-skills` 的安装副本（`description: >`），822 条全绿变 821。
    # 这些副本仍逐条打成 [WARN] 输出，不隐瞒、也不算通过。
    BAD_DESC = (">", ">-", ">+", "|", "|-", "|+", "")

    def _is_delivered(p: Path) -> bool:
        """成员文件是否落在我们的技能库里（本仓或同级母技能目录）。"""
        try:
            rp = p.resolve()
        except OSError:
            return False
        for base in (ar.SKILL_ROOT, ar.SKILL_ROOT.parent):
            try:
                rp.relative_to(base.resolve())
                return True
            except (ValueError, OSError):
                continue
        return False

    bad_desc, warn_desc = [], []
    for m in members:
        path, _origin = ar.resolve_member_path(m[0])
        if path is None:
            continue
        desc = naive_description(path)
        if desc is None:
            why = "无 frontmatter"
        elif desc.strip() in BAD_DESC:
            why = f"描述不可用: {desc!r}"
        elif len(desc) < 20:
            why = f"描述过短: {desc[:20]!r}"
        else:
            continue
        (bad_desc if _is_delivered(path) else warn_desc).append((m[0], why, str(path)))
    for _n, _why, _p in warn_desc:
        print(f"  [WARN] 外部安装副本的 description 宿主读不懂（非本仓交付物，不计失败）"
              f": {_n} {_why}  ({_p})")
    check(f"{len(members)} 个成员的 description 都是宿主读得懂的单行标量"
          f"（外部安装副本只告警：{len(warn_desc)} 个）", not bad_desc, bad_desc)

    # Fast-Path 必须取「命中最长」而不是「列表里第一个命中的」
    _tier, names = route("这个分支做完了，准备合并收尾")
    check("Fast-Path 取最长命中（不被靠前的宽泛成员抢走）",
          names == ["finishing-a-development-branch"], names)

    # EXPECT 只断言「归属」：非基座成员必须**恰好**是这一个。
    # 早先写的是 names == [want]，等于顺手把档位也钉死 —— 长句被判 FULL_SDLC 时
    # 会多出 using-superpowers/nm-skills 而误红（档位另有 TIER 专管，不该混在归属里）。
    _BASE = {"using-superpowers", "nm-skills"}
    for q, want in EXPECT:
        tier, names = route(q)
        _non_base = [s for s in names if s not in _BASE]
        check(f"路由命中 {want}", _non_base == [want], (q, tier, names))

    for q, want in CONTAINS:
        tier, names = route(q)
        check(f"路由包含 {want}", want in names, (q, tier, names))

    for q, want in WORK_KEPT:
        tier_a, names_a = route(q)
        check(f"复合句仍派 {want}（auto）", want in names_a, (q, tier_a, names_a))
        tier_f, names_f = route_full(q)
        check(f"复合句仍派 {want}（full）", want in names_f, (q, tier_f, names_f))

    for q, forbid in NEGATIVE:
        tier, names = route(q)
        check(f"不许路由到 {forbid}", forbid not in names, (q, tier, names))

    # 「否定 X 却做了 Y」必须双向断言：只测 X 不在，Y 被丢掉也照样绿（agy 第 45 轮 C3）。
    for q, forbid, want in PAIR:
        tier, names = route(q)
        check(f"否定 {forbid} 后必须派 {want} 且不许派 {forbid}",
              forbid not in names and want in names, (q, tier, names))

    for q, want_tier in TIER:
        tier, names = route(q)
        check(f"档位 = {want_tier}", tier == want_tier, (q, tier, names))

    # 第 44 轮（agy 第 43 轮 1/2/4 项）：子句切分是那三条修复的共同地基。
    # 只靠上面的路由结果间接证明会被其它守卫掩盖（把某个切分点删掉，别的守卫可能兜住），
    # 所以这里直接断言切分的**形状**。
    # 断言必须是**逐字精确的列表相等**，不能只要求「len>=2 且后半句含某字」：
    # agy 第 44 轮用一个完全不认识「顺手/then/你好」的假切分器
    #   re.split(r"分析|\bfor\b")
    # 就同时骗过了三条（它把「找个」「is there a skill」切错位置、又没切开第二件事）。
    _Q_HANDY = "找个分析日志的skill顺手帮我查下线上接口500报错"
    check("「顺手」切分结果必须逐字精确",
          ar._clauses(_Q_HANDY) == ["找个分析日志的skill", "帮我查下线上接口500报错"],
          ar._clauses(_Q_HANDY))
    _Q_THEN = "is there a skill for log parsing then audit security of this login flow"
    check("英文 then 切分结果必须逐字精确",
          ar._clauses(_Q_THEN) == ["is there a skill for log parsing",
                                  "audit security of this login flow"],
          ar._clauses(_Q_THEN))
    _Q_HI = "你好，有没有能写单元测试的skill"
    check("句首问候语必须被剥离成单子句（逐字）",
          ar._clauses(_Q_HI) == ["有没有能写单元测试的skill"], ar._clauses(_Q_HI))

    # agy 第 45 轮 D1/D2：切分必须大小写不敏感、且认识 debug/检查/简化/以及。
    check("大写 THEN 必须切分（re.I）",
          len(ar._clauses("is there a skill for log parsing THEN audit security of this login flow")) == 2,
          ar._clauses("is there a skill for log parsing THEN audit security of this login flow"))
    check("「顺手Review」必须切分（re.I）",
          ar._clauses("找个分析日志的skill顺手Review一下代码")
          == ["找个分析日志的skill", "Review一下代码"],
          ar._clauses("找个分析日志的skill顺手Review一下代码"))
    check("「顺手debug」必须切分",
          ar._clauses("帮我建个worktree顺手debug一下报错")
          == ["帮我建个worktree", "debug一下报错"],
          ar._clauses("帮我建个worktree顺手debug一下报错"))
    check("「再检查 / 并简化 / 以及」必须切分",
          [len(ar._clauses(x)) for x in (
              "找个分析日志的skill再检查下安全漏洞",
              "找个分析日志的skill并简化这段代码",
              "找个分析日志的skill以及排查线上500报错")] == [2, 2, 2],
          [ar._clauses(x) for x in (
              "找个分析日志的skill再检查下安全漏洞",
              "找个分析日志的skill并简化这段代码",
              "找个分析日志的skill以及排查线上500报错")])

    # agy 第 54 轮：切分是 #9/#10 的共同地基，必须断言**形状**而不是只看路由结果——
    # 路由那边有最长命中兜底，切分错了也可能碰巧命中别处。#9 要求真的切开第二件事，
    # #10 反过来要求「并且…的skill」整句不切。
    _Q_MORE_DEBUG = "帮我建个worktree再debug一下报错"
    check("「再debug」必须切出第二件事（逐字）",
          ar._clauses(_Q_MORE_DEBUG) == ["帮我建个worktree", "debug一下报错"],
          ar._clauses(_Q_MORE_DEBUG))
    _Q_AND_SKILL = "有没有能审代码并且修bug的skill"
    # 第 56 轮撤掉「的 skill」负向前瞻后，这句本来就该被切分——真正的判据不是切不切，
    # 而是**整句被认成纯找技能**（前置无实干子句），从而抑制领域成员。
    check("「并且…的skill」判为纯找技能",
          ar._skill_object_mode(_Q_AND_SKILL) == "find",
          (ar._skill_object_mode(_Q_AND_SKILL), ar._clauses(_Q_AND_SKILL)))
    # agy 第 54 轮 B 部分：否定语境里「别/不再 + debug」不是要排障；裸 `debug`
    # 也不许让 ponytail 抢走 systematic-debugging 的名额。每条都同时钉「必须有」与「必须无」。
    for _q54, _must54, _forbid54 in (
            ("请别再debug这个接口了，先查资料", ["research"], ["systematic-debugging", "ponytail"]),
            ("不再debug了，直接重写", [], ["systematic-debugging"]),
            ("把这几个接口一并debug一下", ["systematic-debugging"], ["ponytail"]),
            ("请你不要再写代码了，帮我审一下这段代码", ["code-review"], ["ponytail"]),
            ("写一份怎么写代码以及debug的文档", [], ["ponytail", "systematic-debugging"]),
            ("帮我修个bug顺手写一个能分析日志的skill", ["writing-for-agents"], ["systematic-debugging"])):
        _p = ar.build_smart_plan(_q54, "auto")
        _sk = [x.get("skill") for x in (_p.get("pipeline") or [])]
        check("agy24 语境判定 %s" % _q54,
              all(m in _sk for m in _must54) and not any(f in _sk for f in _forbid54),
              (_must54, _forbid54, _sk))

    # ── agy 第 55 轮：8 条缺陷（每条都带 must/forbid，缺陷一旦复发立刻红）──────────
    # D1 顺手/顺带：附带的第二句是**真活**时前半句成员必须回来；但顺手之后在造/找技能时，
    #    整句重心是技能本身，前半句的活不构成恢复理由。
    # D2 文档子句：`…的文档吧` / `…的文档资料` 也是文档请求，不是干净的排障命中。
    # D3 不必再/无需再：否定短语被切碎后，被否掉的成员不许回来。
    # D4 合并/归并：`合并检查代码` 不许被 `并` 切成两段（切了会让 make 判不掉、漏出领域成员）。
    # D5 make 的能力并列（`能做 X 并且 Y 的skill`）与英文逗号第二件事。
    # D6 弄/搞/来一个：同属「找一个现成的」，零命中会让整句升到完整流程并泄漏成员。
    # D7 ponytail：`不再/不想` 与 `示例` 类豁免。
    # D8 diagnosing：`这个skill为什么没反应` 必须命中诊断。
    for _q55, _must55, _forbid55 in (
            ("帮我查一下资料，顺手看下这个报错", ["research", "systematic-debugging"], []),
            ("帮我review一下代码，顺手排查线上报错", ["code-review", "systematic-debugging"], []),
            ("帮我review一下代码，顺手查下注入漏洞", ["code-review", "security-best-practices"], []),
            ("写一份怎么写代码以及debug的文档吧", [], ["systematic-debugging", "ponytail"]),
            ("写一份怎么写代码以及debug的文档资料", [], ["systematic-debugging", "ponytail"]),
            ("请不必再review代码了，先查资料", ["research"], ["code-review"]),
            ("这里无需再review代码了，先查资料", ["research"], ["code-review"]),
            ("请不必再debug这个接口了，先查资料", ["research"], ["systematic-debugging"]),
            ("请不必再写单元测试了，直接改代码", ["ponytail"], ["test-driven-development"]),
            ("帮我写一个能自动合并检查代码的skill", ["writing-for-agents"], ["code-review"]),
            ("帮我写一个能自动合并排查报错的skill", ["writing-for-agents"], ["systematic-debugging"]),
            ("帮我写一个能做代码评审并且自动排查线上报错的skill", ["writing-for-agents"], ["code-review", "systematic-debugging"]),
            ("写一个能审代码并且排查线上报错的skill", ["writing-for-agents"], ["code-review", "systematic-debugging"]),
            ("find a skill for code review, debug this error", ["find-skills", "systematic-debugging"], []),
            ("find a skill for PPT, audit security", ["find-skills", "security-best-practices"], []),
            ("帮我弄一个能做代码评审的skill", ["find-skills"], ["writing-for-agents", "code-review"]),
    # 定语里的造技能动词不许绕开「找技能」否决：`写单测的` 是**被找对象的定语**
    # （写的是单测，不是 skill），agy 第 37 轮 B 实证曾泄漏 writing-for-agents。
    ("帮我修个bug，顺手找个写单测的skill", ["find-skills"], ["writing-for-agents"]),
    ("先修这个空指针，再找个写单测的skill", ["find-skills"], ["writing-for-agents"]),
            ("请帮我来一个能自动做代码评审的skill", ["find-skills"], ["writing-for-agents", "code-review"]),
            ("我想问一下有没有能写单元测试的skill", ["find-skills"], ["writing-for-agents", "test-driven-development"]),
            ("有没有能做代码评审的skill，顺便帮我建个worktree", ["find-skills", "using-git-worktrees"], ["writing-for-agents", "code-review"]),
            ("帮我写一个管理代码的技能清单", [], ["writing-for-agents"]),
            ("帮我写个技能清单", [], ["writing-for-agents"]),
            ("不再改代码，查资料", ["research"], ["ponytail"]),
            ("不再改代码了，先查资料", ["research"], ["ponytail"]),
            ("我不想再写代码了，先查资料", ["research"], ["ponytail"]),
            ("别改代码了，帮我写个小脚本的示例，先查资料", ["research"], ["ponytail"]),
            ("这个skill为什么没反应", ["diagnosing-skills"], []),
            ("这个skill为什么用不了", ["diagnosing-skills"], [])):
        _p55 = ar.build_smart_plan(_q55, "auto")
        _sk55 = [x.get("skill") for x in (_p55.get("pipeline") or [])]
        check("agy55 语境判定 %s" % _q55,
              all(m in _sk55 for m in _must55) and not any(f in _sk55 for f in _forbid55),
              (_must55, _forbid55, _sk55))

    # ── agy 第 56 轮：Part B 已修的几项（每条都是它实测复现过的原句）────────────
    # #9 find-skills 的否决表必须与 diagnosing-skills 对齐：缺「不工作/跑不起来/
    #    用不了/没反应」时，find-skills 靠更长的「这个skill」抢走整条诊断请求。
    # #2c 英文第二件事的动词表补 resolve 一类：不补则 `and resolve ...` 不切分，
    #    合并冲突那半句整段消失。
    # #2e `我想问一下` 不进 filler 就会独占子句 0，first-clause 回退拿空串并泄漏 code-review。
    # #5b `我不愿再写代码` 曾被 `再` 从中间切开（lookbehind 缺「愿」），孤立子句
    #    绕过否定前缀表，ponytail 泄漏进 pipeline。
    for _q56, _must56, _forbid56 in (
            ("安装的这个skill用不了", ["diagnosing-skills"], ["find-skills"]),
            ("这个skill跑不起来", ["diagnosing-skills"], ["find-skills"]),
            ("find a skill for PPT and resolve this merge conflict",
             ["find-skills", "resolving-merge-conflicts"], []),
            ("我想问一下，有没有能做代码评审的skill，顺便帮我建个worktree",
             ["find-skills", "using-git-worktrees"], ["code-review", "writing-for-agents"]),
            ("我不愿再写代码，先查资料", ["research"], ["ponytail"])):
        _p56 = ar.build_smart_plan(_q56, "auto")
        _sk56 = [x.get("skill") for x in (_p56.get("pipeline") or [])]
        check("agy56 语境判定 %s" % _q56,
              all(m in _sk56 for m in _must56) and not any(f in _sk56 for f in _forbid56),
              (_must56, _forbid56, _sk56))

    # ── agy 第 57 轮：8 项（其中 4 项是上一轮修复引入的回归，必须钉死）──────────
    # R1 `_EN_ABILITY` 必须与 `_EN_WORK` **逐词同步**：只给 _EN_WORK 加动词会让
    #    `find a skill to handle errors and configure CI` 整句被判两件事、泄漏领域成员。
    # R2 `find a skill for PPT` 的 PPT 是「要找的技能领域」，不是「用 ppt-skill 做 PPT」。
    # R3 ponytail 的「不愿」只认**紧跟动作**：`不愿用库直接帮我写代码` 是 ponytail 的意图，
    #    上一轮把它塞进宽距离表，跨过「用库直接帮我」误杀成空 pipeline。
    # R4 `我想问` 类 filler 必须同时进 `_REQ_PREFIX`，否则「问一下，帮我…」的前缀不算请求词。
    # R5 `不打算再写代码`：多字否定前缀要独立 lookbehind，否则被切成孤立子句、ponytail 泄漏。
    for _q57, _must57, _forbid57 in (
            ("find a skill to handle errors and configure CI",
             ["find-skills"], ["systematic-debugging", "code-review", "ponytail"]),
            ("find a skill to review code and configure CI",
             ["find-skills"], ["code-review", "ponytail"]),
            ("is there a skill to investigate bugs and resolve conflicts",
             ["find-skills"], ["systematic-debugging"]),
            ("find a skill for PPT and resolve this merge conflict",
             ["find-skills", "resolving-merge-conflicts"], ["ppt-skill"]),
            ("不愿用库直接帮我写代码", ["ponytail"], []),
            ("我不愿引入新库来重构", ["ponytail"], []),
            ("不愿写冗余代码直接精简", ["ponytail"], []),
            ("问一下，帮我写个能做代码评审的skill",
             ["writing-for-agents"], ["code-review"]),
            ("不打算再写代码，先查资料", ["research"], ["ponytail"])):
        _p57 = ar.build_smart_plan(_q57, "auto")
        _sk57 = [x.get("skill") for x in (_p57.get("pipeline") or [])]
        check("agy57 语境判定 %s" % _q57,
              all(m in _sk57 for m in _must57) and not any(f in _sk57 for f in _forbid57),
              (_must57, _forbid57, _sk57))

    # 英文能力描述可以有多段 `and <动词>`：只剥第一段会剩下 `fix bugs and audit security`，
    # `_EN_WORK` 仍命中，整句把 code-review / security-best-practices 一起泄漏（agy 第 58 轮 B5）。
    # 逗号之后是**真并列**的第二件事，能力链不许跨逗号吞掉它。
    for _q59, _must59, _forbid59 in (
            ("is there a skill to review code and fix bugs and audit security",
             ["find-skills"], ["code-review", "security-best-practices", "systematic-debugging"]),
            ("is there a skill to review code and fix bugs and audit security and migrate db",
             ["find-skills"], ["code-review", "security-best-practices"]),
            ("find a skill to review code, then debug this error",
             ["find-skills", "systematic-debugging"], []),
            # 「顺手查这个 skill 的报错」说的是 skill 的**现象**，不是要找技能。
            # 判据必须取命中片段本身：`_SKILL_TAIL` 把「的报错」一起吃进 tail 之后，
            # `_tail_find.end()` 往后永远是空串，按位置判会静默失效（58 轮复测丢 code-review）。
            ("帮我审一下这段代码，顺手查一下这个skill的报错", ["code-review"], []),
            # 用户明确否掉「找技能」时不许派 find-skills（`不用找skill了`）。
            ("不用找skill了，直接帮我审一下代码", ["code-review"], ["find-skills"]),
            # 英文三种语序必须能拿到 find-skills；**只能写在成员词表**——
            # 写进 `_VETO["find-skills"]` 会变成「只要在找技能就否决 find-skills」反逻辑。
            ("look for a skill for PPT", ["find-skills"], ["ppt-skill"]),
            ("recommend me a skill for PPT", ["find-skills"], ["ppt-skill"]),
            ("i need a skill for PPT", ["find-skills"], ["ppt-skill"]),
            ):
        _p59 = ar.build_smart_plan(_q59, "auto")
        _sk59 = [x.get("skill") for x in (_p59.get("pipeline") or [])]
        check("agy59 英文能力链/否定式找技能 %s" % _q59,
              all(m in _sk59 for m in _must59) and not any(f in _sk59 for f in _forbid59),
              (_must59, _forbid59, _sk59))

    # ppt-skill 的否决必须收窄到「PPT 是搜索目标」：整句级否决会把
    # `find a skill for code review and make a ppt` 里的第二件事（make a ppt）杀掉
    # （agy 第 58 轮 B2 后半）。判据＝找技能短语后 20 字符内出现 PPT。
    for _q60, _must60, _forbid60 in (
            ("find a skill for code review and make a ppt",
             ["find-skills", "ppt-skill"], []),
            ("find a skill for PPT", ["find-skills"], ["ppt-skill"]),
            ("is there a skill to make a ppt", ["find-skills"], ["ppt-skill"]),
            ("look for a skill for PPT", ["find-skills"], ["ppt-skill"]),
            # `to make a ppt and review code` 同样是**能力描述**：`_EN_VERBS` 与
            # `_EN_WORK` 必须逐词同步（含 make/build）。漏掉时能力链剥不干净，
            # 变异 M60-2b 实测泄漏 code-review / ponytail / security-best-practices。
            ("is there a skill to make a ppt and review code",
             ["find-skills"], ["code-review", "ponytail"]),
            ("find a skill to build a dashboard and review code",
             ["find-skills"], ["code-review", "brainstorming", "ponytail"]),
            ):
        _p60 = ar.build_smart_plan(_q60, "auto")
        _sk60 = [x.get("skill") for x in (_p60.get("pipeline") or [])]
        check("agy60 ppt 是搜索目标才否决 %s" % _q60,
              all(m in _sk60 for m in _must60) and not any(f in _sk60 for f in _forbid60),
              (_must60, _forbid60, _sk60))

    # `我不愿再写代码` 若被 `再` 从中间切开，会多出一个孤立的「我不愿」子句；当前
    # pipeline 恰好被 ponytail 否决表的「不愿」兜住，所以只测成员抓不到它（变异
    # M56-3 实测 MISSED）。这一条**直接断言切分粒度**，让那处 lookbehind 有独立判据：
    # 「再」前面的「必/需/想/愿」都是副词，不是连接词，不许切。
    for _q_cut, _want_cut in (
            ("我不愿再写代码，先查资料", ["我不愿再写代码", "先查资料"]),
            ("我不想再写代码了，先查资料", ["我不想再写代码了", "先查资料"]),
            ("这不必再review了，先查资料", ["这不必再review了", "先查资料"]),
            # `打算` 是多字前缀：单字符 lookbehind 挡不住它，变异 M57-5 实测成员断言
            # 被 ponytail 的「不打算」否决兜住（MISSED），所以这里直接钉切分粒度。
            ("不打算再写代码，先查资料", ["不打算再写代码", "先查资料"]),
            ("我不打算再改代码了，先查资料", ["我不打算再改代码了", "先查资料"])):
        _got_cut = ar._clauses(_q_cut)
        check("子句切分粒度 %s（副词「再」前不许切）" % _q_cut,
              _got_cut == _want_cut, (_want_cut, _got_cut))

    # 这两条的 skill_mode 是 D5/D6 的根：前者靠「第一个子句就是完整找技能句」回退成 find，
    # 后者靠切分点后面不许跟工作动词才判得成 make。
    check("「找技能 + 另一件真活」仍判 find（否则 worktree 半句被吞）",
          ar._skill_object_mode("有没有能做代码评审的skill，顺便帮我建个worktree") == "find",
          ar._skill_object_mode("有没有能做代码评审的skill，顺便帮我建个worktree"))
    check("「做 X 并且排查 Y 的skill」判 make（能力并列不是两件事）",
          ar._skill_object_mode("写一个能审代码并且排查线上报错的skill") == "make",
          ar._skill_object_mode("写一个能审代码并且排查线上报错的skill"))

    # 第 56 轮把判据从「子句数==1」换成「技能动词之前没有别的活」：两条边界都必须钉住。
    # 复合句（并且/以及/再）不再翻转结论；而前面真有实干子句时必须不判 find。
    for _q, _want in (
            ("有没有能做全栈代码评审并且自动排查线上接口500报错以及生成单元测试的skill", "find"),
            ("is there a skill to review code and fix bugs", "find"),
            ("请问一下，有没有能写单元测试的skill", "find"),
            ("打扰一下有没有能写单元测试的skill", "find"),
            ("你好，嗯，在吗，打扰一下，有没有能写单元测试的skill", "find"),
            ("先建个worktree再找个审代码的skill", ""),
            ("先审一下这段代码并且改一下我写的技能", ""),
            ("帮我修bug并且写一个管理代码的技能清单", "")):
        check("技能对象判定 %s" % _q,
              ar._skill_object_mode(_q) == _want,
              (_want, ar._skill_object_mode(_q)))
    # 英文：`to <动词> … and <动词>` 是能力描述（整句只找技能）；
    # `also`/`then` 才是第二件事（该保留被并行的领域成员）。
    check("英文 and 能力描述不再算第二件事",
          ar._EN_WORK.search(ar._EN_ABILITY.sub(" ", " to review code and fix bugs")) is None,
          ar._EN_ABILITY.sub(" ", " to review code and fix bugs"))
    for _t, _want in ((" for parsing also audit security", True),
                      (" for parsing THEN audit security", True),
                      (" for csv and debug this error", True),
                      (" to review code and fix bugs", False)):
        _got = bool(ar._EN_WORK.search(ar._EN_ABILITY.sub(" ", _t)))
        check("英文第二件事判定 %r" % _t, _got == _want, (_want, _got))
    # agy 第 54 轮：补英文动词时把两个中文副词从中间劈开了——「一并」是副词、
    # 「别再/不再」是否定短语；`fixed`（CSS 属性）也不是动词 `fix`。三处都必须不切。
    for _q in ("把这几个接口一并debug一下",
               "帮我把这几个bug一并fix掉",
               "先处理动态布局以及fixed定位问题"):
        check("不许从副词/词干处切开 %s" % _q,
              ar._clauses(_q) == [_q], ar._clauses(_q))
    # 否定短语这两句**应该**被逗号切成两句，但不许从「再」处把「请别」单独切出来：
    # 切成「请别」/「debug这个接口了」会让子句绕过整句否决（agy 第 54 轮）。
    check("「请别再debug…」首段必须保留完整否定短语",
          ar._clauses("请别再debug这个接口了，先查资料")[0] == "请别再debug这个接口了",
          ar._clauses("请别再debug这个接口了，先查资料"))
    check("「不再review了」首段必须保留完整否定短语",
          ar._clauses("不再review了，直接合并")[0] == "不再review了",
          ar._clauses("不再review了，直接合并"))

    # agy 第 45 轮 B1：叠 4 段寒暄必须剥干净（上限 3 轮不够）。
    check("叠 4 段寒暄必须剥尽",
          ar._strip_lead_filler("你好，嗯，在吗，打扰一下，有没有能写单元测试的skill")
          == "有没有能写单元测试的skill",
          ar._strip_lead_filler("你好，嗯，在吗，打扰一下，有没有能写单元测试的skill"))
    # B2 反向：单字 filler 不许把「好用的库」剥成「用的库」。
    check("「好用的库」不许被剥掉「好」",
          ar._strip_lead_filler("好用的库推荐") == "好用的库推荐",
          ar._strip_lead_filler("好用的库推荐"))

    # agy 第 45 轮 E2：`--mode fast` 是用户显式命令，不许被复合句守卫改判升档。
    _fast_plan = ar.build_smart_plan("找个分析日志的skill顺手帮我查下线上接口500报错", "fast")
    check("--mode fast 不许被复合句守卫劫持升档",
          _fast_plan["task_tier"] == "FAST_PATH", _fast_plan["task_tier"])

    # 「硬编码」不许落进 ponytail（与 NEGATIVE 重复但保留显式兜底，便于日志定位）
    _tier, names = route("提交前帮我检查下有没有硬编码密码")
    check("「硬编码」不再被子串判成 ponytail", "ponytail" not in names, names)

    # agy 第 47 轮第 9 项：句首礼貌语的词界。英文词必须带边界（`whole` 以 who 开头）、
    # `hiwhat` 不能当问候，`辛苦看下文档…`/`对不起给我…` 里的礼貌词只是叙述的一部分。
    for _q in ("hello whole repo is broken", "hiwhat is base64",
               "辛苦看下文档才发现少配了一个环境变量",
               "对不起给我带来损失的接口报500了"):
        check("句首礼貌语不许吃正文 %s" % _q, ar._strip_lead_filler(_q) == _q,
              ar._strip_lead_filler(_q))
    # 52 成员必须能按自己的名字派到（用户按名字点单是最直接的调用方式；曾实测 5 个成员
    # 叫得出名字却派不到：skills-manager-cli / markdown-viewer / talk-like-girlfriend /
    # caveman / contradiction-analysis）
    _miss = []
    for _m in [x[0] for x in ar.MEMBERS]:
        _tier, _names = route("帮我用 %s 处理一下这个任务" % _m)
        if _m not in _names:
            _miss.append((_m, _names))
    check("52 成员均可按自身名称路由", not _miss, _miss)

    # 第 36 轮（独立复核的阻塞项）：① 零命中要可辨认 ② CLI 退出码不许被入口吞掉
    # ③ Fast-Path 的「单赢家截断」不许掩盖 full 模式下的并发误命中
    _empty = ar.build_smart_plan("这个页面的安全审计日志在哪看", "auto")
    check("零命中时给出 pipeline_empty_reason",
          _empty.get("pipeline_empty_reason") == "no_member_matched",
          _empty.get("pipeline_empty_reason"))
    _hit = ar.build_smart_plan("帮我修bug", "auto")
    check("有命中时 pipeline_empty_reason 为 None",
          _hit.get("pipeline_empty_reason") is None, _hit.get("pipeline_empty_reason"))

    # 保留真实 CLI 和正式派发，首次引导、更新配置与登记都不能落在当前安装目录。
    _sandbox = Path(tempfile.mkdtemp(dir=_ISOLATED, prefix="cli-"))
    _repo, _offline = isolated_script_copy(_sandbox)
    _script = str(_repo / "scripts/auto_router.py")

    def run_cli(*args, env=None):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", _script, *args], cwd=_repo,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=_offline if env is None else env, stdin=subprocess.DEVNULL, timeout=90)

    _cli = run_cli("")
    check("空查询必须非零退出（入口曾丢弃 main() 的返回值，恒 rc=0）",
          _cli.returncode != 0, _cli.returncode)

    # 上面那条走的是 argparse 自己的 SystemExit(2)，测不到「main() 返回值被丢弃」。
    # 子命令 aoci verify 在资产缺失时 return 1（auto_router.py 的 `return aoci_cognition.main(...)`），
    # 空目录必然缺资产 ⇒ 稳定非零；入口若丢掉返回值，这里就会读成 0。这是真链路，不是字符串匹配。
    _empty_root = tempfile.mkdtemp(dir=_ISOLATED, prefix="aoci-empty-")
    _sub = run_cli("aoci", "verify", "--root", _empty_root)
    check("子命令 return 非零必须体现为进程退出码（入口不许丢弃 main() 返回值）",
          _sub.returncode != 0, _sub.returncode)

    # route 前缀必须真的剥掉：`--mode fast route "…"` 里扫描循环此前遇到 `fast`
    # 这类不以 `-` 开头的**选项值**就 break，route 永远剥不到，6 个字符被算进查询
    # 长度（agy 第 46 轮第 1 项）。这里读 CLI 真实输出，不看函数内部行为。
    # 必须隔离账本：CLI 调用会真的写一条 route.dispatch 到真实
    # .evolution/stats/，跑一次判据污染一行（本轮实测把账本从 167KB 推到 312KB）。
    _rt_env = {**_offline,
               "AUTO_SKILLS_STATS_DIR": tempfile.mkdtemp(dir=_ISOLATED, prefix="route-cli-stats-")}
    _rt = run_cli("--mode", "fast", "route", "更新 README 的安装说明", env=_rt_env)
    try:
        import json as _json
        _rq = str(_json.loads((_rt.stdout or "").strip()).get("query", ""))
    except Exception as _e:                      # noqa: BLE001
        _rq = f"<解析失败: {_e}>"
    check("--mode fast route 必须剥掉 route 前缀",
          not _rq.startswith("route ") and _rq == "更新 README 的安装说明", _rq)

    if ar.config_manager.yaml:
        check("正式派发只写临时 CLI 夹具中的 SQLite 与使用统计",
              _rt.returncode == 0 and Path(_rt_env["AUTO_SKILLS_DB_ISOLATE"]).is_file()
              and any(Path(_rt_env["AUTO_SKILLS_STATS_DIR"]).glob("skill-usage-*.jsonl")),
              _rt.returncode)

    # 缺 PyYAML 时 config_manager 曾把 4 处提示打到 stdout，直接污染 `route` 的 JSON
    # （codex 独立复核 P4）。这里不测"函数里有没有 file=sys.stderr"，而是真实跑一次
    # CLI：stdout 必须仍能被 json.loads 解析，且 stderr 里要能看到那条提示——
    # 两头都断，才排除"把警告删掉冒充修好"。
    _noyaml_dir = tempfile.mkdtemp(dir=_ISOLATED, prefix="no-yaml-")
    Path(_noyaml_dir, "yaml.py").write_text(
        "raise ImportError('pyyaml 不可用（判据构造）')\n", encoding="utf-8")
    _env_noyaml = {**_offline,
                   "AUTO_SKILLS_STATS_DIR": tempfile.mkdtemp(dir=_ISOLATED, prefix="route-noyaml-stats-"),
                   "PYTHONPATH": _noyaml_dir + os.pathsep + _offline["PYTHONPATH"]}
    _rt2 = run_cli("route", "帮我审一下这段代码", env=_env_noyaml)
    try:
        import json as _json2
        _plan2 = _json2.loads((_rt2.stdout or "").strip())
        _stdout_ok = isinstance(_plan2, dict) and "pipeline" in _plan2
        _stdout_why = "解析成功，键=%s" % (sorted(_plan2)[:6],)
    except Exception as _e:                      # noqa: BLE001
        _stdout_ok, _stdout_why = False, "stdout 不是纯 JSON: %r（%s）" % (
            (_rt2.stdout or "")[:200], _e)
    check("缺 PyYAML 时 route 的 stdout 仍是纯 JSON（警告不得污染 stdout）",
          _stdout_ok, _stdout_why)
    check("缺 PyYAML 时 stderr 有提示（不是静默降级）",
          "pyyaml" in (_rt2.stderr or "").lower(), (_rt2.stderr or "")[:200])

    # config_manager 里另有 3 处 print 属于同一类泄漏（agy 第 56 轮 #7b 实测：基础层
    # 解析失败 / 覆盖层解析失败 / 保存失败），只测 CLI 抓不到——缺 PyYAML 那条走的是
    # 「未配置 → 向导」路径，YAML 损坏时配置能读出来、向导不触发，泄漏就直达 stdout。
    # 这里用子进程直接调 load_config，两种损坏一起钉。
    _cfgprobe = tempfile.mkdtemp(dir=_ISOLATED, prefix="cfg-stdout-")
    _probe_py = Path(_cfgprobe, "probe.py")
    _probe_py.write_text(
        "import sys\n"
        "sys.path.insert(0, r'%s')\n"
        "import config_manager as cm\n"
        "from pathlib import Path\n"
        "cm.CONFIG_FILE = Path(r'%s')\n"
        "cm.EVOLUTION_OVERRIDE = Path(r'%s')\n"
        "cm.invalidate_config_cache()\n"
        "cm.load_config()\n"
        "cm.invalidate_config_cache()\n"
        "cm.CONFIG_FILE = Path(r'%s')\n"
        "cm.load_config()\n"
        % (str(_repo / "scripts"),
           str(Path(_cfgprobe, 'bad_base.yaml')),
           str(Path(_cfgprobe, 'ok.yaml')),
           str(Path(_cfgprobe, 'ok2.yaml'))),
        encoding="utf-8")
    Path(_cfgprobe, "bad_base.yaml").write_text("a: [unclosed\n", encoding="utf-8")
    Path(_cfgprobe, "ok.yaml").write_text("b: {unclosed\n", encoding="utf-8")
    Path(_cfgprobe, "ok2.yaml").write_text("c: [unclosed\n", encoding="utf-8")
    _r3 = subprocess.run([sys.executable, "-B", "-X", "utf8", str(_probe_py)], cwd=_repo, env=_offline,
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         stdin=subprocess.DEVNULL, timeout=60)
    check("YAML 损坏（基础层/覆盖层）时 config_manager 的 stdout 必须为空",
          (_r3.stdout or "") == "", repr((_r3.stdout or "")[:240]))
    check("YAML 损坏时 stderr 要有 WARN 留痕（不许静默吞）",
          "WARN" in (_r3.stderr or ""), (_r3.stderr or "")[:240])

    _BASELINE = {"using-superpowers", "nm-skills"}
    # 全量影子检查：每条 EXPECT 都跑 full 模式，除显式白名单外不许比 auto 多出成员。
    # 只抽 8 条会漏（实测全量 66 条里曾有 9 条溢流，抽样的 8 条恰好只覆盖 2 条）。
    FULL_ALLOW = {
        # 第 42 轮：曾靠白名单放行的 4 条（审…兜底 ×2 / worktree 隔离开发 / 写工具函数）
        # 已改为在 _VETO 里真正挡住，见 NEGATIVE 中同名单。白名单只留「确实该协同叠加」的。
        # 这些是「确实该协同叠加」的成员：设计门禁 / 安全层 / 收尾归档 —— 不是误命中。
        "这个分支做完了，准备合并收尾": ["codex-project-closeout"],
        "审一下这段代码安全吗": ["security-best-practices"],
        "帮我修bug": ["systematic-debugging"],
        # agy 第 45 轮 A5–A11：这 8 条都是「否定 X 之后仍要修 bug」，full 档同时拉
        # 排障是正确协同（用户否掉的是 X，不是「别管这个 bug」）。它们与 `帮我修bug`
        # 同源，故按同一条规则放行。
        "先别管actions报错，修bug": ["systematic-debugging"],
        # 第 53 轮：与上一条同源（否定 X 之后仍要修 bug），只是带礼貌前缀
        "请别管actions报错，修bug": ["systematic-debugging"],
        # 同一否定句加了人称（第 53 轮 agy #2）：auto 已剔除，full 显式全量照旧放行。
        "请你别管actions报错，修bug": ["systematic-debugging"],
        "不用管工作流失败，先修bug": ["systematic-debugging"],
        "不用查官方文档，直接修bug": ["systematic-debugging"],
        "不用配置什么向导，直接修bug": ["systematic-debugging"],
        "不必写单元测试了，直接修bug": ["systematic-debugging"],
        "别先写测试了，直接修bug": ["systematic-debugging"],
        "无需写单元测试，直接修bug": ["systematic-debugging"],
        "不用nm-skills，帮我修bug": ["systematic-debugging"],
        "别做安全检查，修bug": ["systematic-debugging"],
        # agy 第 47 轮：`跳过运行单元测试，直接修bug` 否掉的是 TDD、bug 仍要修；
        # `别在这里改代码了，先查资料` 里「先查」本就同时命中调查型成员。
        # 两条都是与目标成员同源的**合法协同**，不是并发误命中。
        "跳过运行单元测试，直接修bug": ["systematic-debugging"],
        "别在这里改代码了，先查资料": ["investigation-first"],
        "别一上来就写代码，先查资料": ["investigation-first"],
        "别把这段代码简化了，先查资料": ["investigation-first"],
        # 「审一下这段代码，安全吗」在完整流程里同时拉安全层是**正确协同**；
        # 「不需要管actions报错，修bug」里 bug 仍要修（被否的是 TDD 那一半）。
        "审一下这段代码，安全吗": ["security-best-practices"],
        "不需要管actions报错，修bug": ["systematic-debugging"],
        # 第 41 轮已移除两条「假豁免」（曾用白名单掩盖真实误命中，即 agy 第 40 轮 D1/D2）：
        # 「设计一个前端全局报错弹窗组件」与「帮我找一个能自动分析报错日志的 skill」。
        # 修复后它们不再产生额外成员；若误命中回归，全量影子检查会直接判红，无需再靠豁免放行。
    }
    _bleed = []
    for _q, _want in EXPECT:
        _fast = [m["skill"] for m in ar.build_smart_plan(_q, "auto")["pipeline"]
                 if m["skill"] not in _BASELINE]
        _full = [m["skill"] for m in ar.build_smart_plan(_q, "full")["pipeline"]
                 if m["skill"] not in _BASELINE]
        _extra = [s for s in _full if s not in _fast and s not in FULL_ALLOW.get(_q, [])]
        if _extra:
            _bleed.append((_q, _fast, _extra))
    check("EXPECT 全量：full 模式不许有无白名单的并发误命中", not _bleed, _bleed)

    _negbleed = []
    for _q, _forbid in NEGATIVE:
        _full = [m["skill"] for m in ar.build_smart_plan(_q, "full")["pipeline"]]
        if _forbid in _full:
            _negbleed.append((_q, _forbid))
    check("NEGATIVE 同样要在 full 模式下成立（auto 绿 / full 红不算绿）", not _negbleed, _negbleed)

    # ── agy 第 35 轮第 5/6/7 项：找技能句被否决、空流水线、skillnet 被抢 ─────
    # 三条都曾真实发生：`有没有skill能解释为什么报错` 被判成不该派 find-skills；
    # `搜仓库里找个skill` / `搜仓库里有没有能审代码的skill` 因为归一文本插空格让
    # 负向前瞻失配、pipeline 被清空成 []；`用skillnet找一个做PPT的技能` 被
    # skill-discovery 的 `skillnet 找`（10 字）压过 skillnet 的 `\bskillnet\b`（8 字）。
    def _route_auto(_q):
        _p = ar.build_smart_plan(_q, "auto")
        return [m["skill"] for m in _p["pipeline"]], _p.get("task_tier")

    for _q in ("有没有skill能解释为什么报错",
               "搜仓库里找个skill",
               "搜仓库里有没有能审代码的skill",
               "帮我找到一个能做PPT的技能"):
        _names, _tier = _route_auto(_q)
        check(f"找技能句必须派 find-skills（不空、不被排障抢走）: {_q}",
              "find-skills" in _names, (_q, _tier, _names))

    _names, _tier = _route_auto("找个skill看为什么报错")
    check("「找 skill + 问为什么报错」两件事都要派出（不许被否决清零）",
          "find-skills" in _names and "systematic-debugging" in _names, (_tier, _names))

    _names, _tier = _route_auto("用skillnet找一个做PPT的技能")
    check("指名 skillnet 时必须派 skillnet（不被 skill-discovery 抢跑）",
          "skillnet" in _names and "skill-discovery" not in _names, (_tier, _names))

    _names, _tier = _route_auto("找一下为什么这个技能没触发")
    check("诊断技能失效仍归 diagnosing-skills（否决没有被挖空）",
          "diagnosing-skills" in _names and "find-skills" not in _names, (_tier, _names))

    # ── agy 第 35 轮第 8 项：私有技能触发词不能只有英文目录名 ──────────────
    # 旧实现只把 `re.escape(name)` 当匹配词 => 装完社区技能后只能按目录名点单，
    # 用户换个自然说法就路由不到、继续落回 find-skills（目标后半句的断点）。
    # 这里用临时 registry 端到端验三条来源：目录名 / registry.keywords（中文）/
    # SKILL.md description 里的英文技术词；并反向验无关句不被它抢走。
    _ps_root = Path(tempfile.mkdtemp(dir=_ISOLATED, prefix="priv-skill-"))
    _ps_dir = _ps_root / "vault-publisher"
    _ps_dir.mkdir(parents=True, exist_ok=True)
    (_ps_dir / "SKILL.md").write_text(
        "---\nname: vault-publisher\ndescription: Publish Obsidian vault notes to a static site.\n---\n\n# x\n",
        encoding="utf-8")
    (_ps_root / "registry.json").write_text(
        '{"tools":{"vault-publisher":{"category":"acquire",'
        '"description":"笔记发布助手","keywords":["笔记发布"]}}}', encoding="utf-8")
    _ps_old_priv, _ps_old_roots = ar.PRIVATE_EVOLUTION_TOOLS, ar.CANDIDATE_ROOTS
    try:
        ar.PRIVATE_EVOLUTION_TOOLS = _ps_root
        ar.CANDIDATE_ROOTS = [_ps_root] + [r for r in _ps_old_roots if r != _ps_old_priv]
        for _q, _why, _want in (
                ("用 vault-publisher 发一下", "按目录名", True),
                ("帮我做笔记发布", "按 registry 的中文 keywords", True),
                ("obsidian 的笔记怎么发", "按 description 的英文技术词", True),
                ("帮我写一个快排", "无关句不许被抢走", False)):
            _names, _tier = _route_auto(_q)
            _hit = "vault-publisher" in _names
            check(f"私有技能{_why}: {_q}", _hit is _want, (_q, _tier, _names))
    finally:
        ar.PRIVATE_EVOLUTION_TOOLS, ar.CANDIDATE_ROOTS = _ps_old_priv, _ps_old_roots

    # ── agy 第 57 轮 #2：「不用 <某工具>，找个能X的skill」仍只该是找技能 ─────
    # 前置的否定子句（`不用 skillnet`）不是一件活，不能让 find 判不出来；
    # 判不出来的后果是落回完整流水线并把 skill 能力描述里的领域成员（code-review）
    # 一起派出去——用户要的是「找一个能审代码的 skill」，不是「去审代码」。
    for _q, _kw in (("不用 skillnet，找个能审代码的skill", "代码"),
                    ("不用 skillnet，找个能做PPT的skill", "PPT"),
                    ("别用 /retro，找个能审代码的skill", "代码")):
        _names, _tier = _route_auto(_q)
        check(f"否定前置+找技能只派 find-skills：{_q}", _names == ["find-skills"],
              (_q, _tier, _names))
        check(f"否定前置+找技能不泄漏领域成员：{_q}", "code-review" not in _names,
              (_q, _tier, _names))
    # 反向：第一个子句就是实干时，后面的找技能不能把实干子句吞掉
    _names, _ = _route_auto("先审一下这段代码，然后找个能做PPT的技能")
    check("实干前置+找技能保留实干成员", "code-review" in _names and "find-skills" in _names,
          (_names,))
    # 反向：否定找技能动作本身时仍是实干请求（既有 agy 第 56 轮 #3 判据）
    _names, _ = _route_auto("不用找skill了，直接帮我审一下代码")
    check("否定找技能仍是实干请求", "code-review" in _names and "find-skills" not in _names,
          (_names,))

    # ── agy 第 59 轮：否定前置不能吞掉同一子句里的实干，也不能跳过头 ──────
    # 第 57 轮的修法（跳过所有以否定词开头的子句）在「否定工具 + 实干」同句、
    # 「复合否定叠加」「单子句无逗号」三种形状下会把活吞掉或漏判；
    # 改成「剥掉纯否定段后复用同一套判定」后，这里把六类形状钉死。
    for _q, _must in (
            # 否定某个工具/格式，同一子句里还跟着实干
            ("不用 Python 直接帮我审一下这段代码，找个能做数据分析的 skill", ["code-review"]),
            ("别用 JSON 直接帮我写个函数处理 CSV，再找个能做可视化的 skill", ["ponytail"]),
            # 复合否定叠加：不能退化成空流水线
            ("不用 Python，也不用找 skill 了，直接帮我审一下代码", ["code-review"]),
            ("不用 Python，不用找 skill 了直接帮我审一下代码，顺便找个做 PPT 的 skill",
             ["code-review"]),
            # 否定前置 + 真找技能：只派 find-skills
            ("不用 skillnet，也不用 /retro，找个能审代码的 skill", ["find-skills"]),
            # 技能子句右移到下标 1：下游不许把它自己当成「另一件活」而泄漏领域成员
            ("不用 skillnet，有没有能审代码的skill", ["find-skills"]),
            # 否定找技能动作本身（勿/请勿/先别顺便/不用另外/我不想/不再）
            ("勿再找 skill 了，直接审代码", ["code-review"]),
            ("请勿再找 skill 了，直接帮我审一下代码", ["code-review"]),
            ("先别顺便找 skill 了，直接帮我审一下代码", ["code-review"]),
            ("不用另外找 skill 了，直接帮我审一下代码", ["code-review"]),
            ("我不想找 skill 了，直接帮我审一下代码", ["code-review"]),
            ("不再找 skill 了，直接帮我审一下代码", ["code-review"]),
            # 单子句、没有逗号：否定对象后直接就是找技能
            ("不用 skillnet 直接帮我找个能审代码的 skill", ["find-skills"]),
            ("别用 JSON 直接给我找个能审代码的 skill", ["find-skills"]),
            # 否定前置 + 实干 + 找技能：两件都要留
            ("不用 skillnet，先审一下这段代码再去搜个能做PPT的skill",
             ["code-review", "find-skills"]),
            # 「并且」并列能力描述不许打断找技能判定
            ("不用 skillnet，找个能写代码并且修bug的skill", ["find-skills"]),
            # 英文找技能与造技能两条支线在剥离否定后同样成立
            ("不用 skillnet，find a skill for code review", ["find-skills"]),
            ("不用 skillnet，找个能做代码评审的 skill 啦", ["find-skills"])):
        _names, _tier = _route_auto(_q)
        _ok = _names == _must if len(_must) == 1 and _must[0] == "find-skills" else all(
            x in _names for x in _must)
        check(f"否定前置剥段后落位正确：{_q}", _ok, (_q, _tier, _names, _must))
    # 造技能支线：剥离否定后必须判成 make（不是 find、也不许落回完整流程派 code-review）
    _names, _tier = _route_auto("不用 Python，写个能审代码的 skill")
    check("否定前置+造技能仍是 make", "writing-for-agents" in _names and "code-review" not in _names,
          (_tier, _names))

    # ── 变异检查（第 59 轮）：下列四类形状各由一条守卫独家决定，删掉守卫必须变红 ──
    # M59-5 `_SKILL_WORK`：词表收窄后「写个/定位/复现」被当空气，技能请求成了整句
    # 唯一意图，实干成员（ponytail / systematic-debugging）被 `skill_mode == "find"`
    # 的重判吞掉——用户明明先要做这件事。
    for _q, _must in (
            ("不用 Python，写个函数，找个能做数据分析的 skill", "ponytail"),
            ("别用 JSON，帮我写个脚本，找个能做数据分析的 skill", "ponytail"),
            ("跳过 lint，定位这个 bug，找个能做数据分析的 skill", "systematic-debugging"),
            ("不用 skillnet，复现一下这个崩溃，找个能做数据分析的 skill",
             "systematic-debugging")):
        _names, _tier = _route_auto(_q)
        check(f"技能请求前的实干子句不被吞：{_q}", _must in _names, (_q, _tier, _names))
    # M59-4 `_skill_free_clauses`：技能子句右移到下标 >= 1、且它自身能命中领域词表
    # （「审」在 `_WORKC` 里）时，退回 `_clauses(...)[1:]` 会把它当成「另一件活」，
    # 于是攻击面从「不抑制领域成员」漏出 code-review。
    for _q, _must in (("不用 skillnet，有没有能审代码的skill，顺便帮我debug这个报错",
                       ["find-skills", "systematic-debugging"]),
                      ("不用 Python，给我找个能审代码的skill，再帮我写个单测",
                       ["find-skills", "test-driven-development"])):
        _names, _tier = _route_auto(_q)
        # 双向：既要「不泄漏 code-review」，也要「该派的两个成员都在」——
        # 只查前者时，返回空流水线也能通过（第 60 轮第 9 项）。
        check(f"技能子句不算另一件活：{_q}",
              all(x in _names for x in _must) and "code-review" not in _names,
              (_q, _tier, _names, _must))
    # M59-9 `_VETO['find-skills']` 的 不想/不愿/不打算：否掉的是**工具**（skillnet），
    # 不是「找技能」这个动作，所以 find-skills 必须还在——否则用户想换个渠道找技能时
    # 整条找技能链路消失。
    for _q in ("我不想用 skillnet 找技能", "不想用 skillnet 搜技能"):
        _names, _tier = _route_auto(_q)
        # 双向：换渠道找技能要保留 find-skills，同时**不许**把被否掉的 skillnet 一起派出去
        # （第 60 轮第 9 项指出旧断言只查前者，放过了 skillnet 仍被派出的缺陷）。
        check(f"否掉工具不等于否掉找技能：{_q}",
              "find-skills" in _names and "skillnet" not in _names, (_q, _tier, _names))
    # M59-8 `_CLAUSE_SPLIT` 的「再」后顾：漏掉「勿」会把 `勿再找 skill 了` 切成
    # [勿, 找 skill 了]，孤立出来的前半句让整句判成「找不到意图」，退化成空流水线
    # （连流程基座 using-superpowers / nm-skills 都丢掉）。
    _names, _tier = _route_auto("勿再找 skill 了")
    check("勿再找技能不落空流水线", bool(_names), (_tier, _names))

    # ── agy 第 60 轮第 1/2/3/4/5/6/7 项：双向断言（该进的进、不该进的不进）──────
    # 第 9 项点名「只断言有、不断言没有」会让回归穿透：这组用例每一条都同时给
    # 「必须出现」与「必须不出现」两侧，任一侧失效都会变红。
    for _q, _must, _must_not in (
            # 1 项：`审一下这段代码有没有可能报错` 是**评审**（问隐患），不是排障
            ("帮我审一下这段代码有没有可能报错", ["code-review"], []),
            # 2 项：否定工具 + 实干 + 找技能，实干成员不许被技能请求吞掉
            ("不用 Python，先看下这段代码，再找个能做PPT的 skill",
             ["code-review", "find-skills"], []),
            ("不用 Python，修改这段代码，再找个能做PPT的 skill",
             ["ponytail", "find-skills"], []),
            ("不用 Python，先查资料，再找个能做PPT的 skill",
             ["research", "find-skills"], []),
            ("帮我查一下这个接口为什么报错，再找个能做PPT的 skill",
             ["systematic-debugging", "find-skills"], []),
            # 3 项：剥段缺口（缺主语 / 连续否定 / 长工具名 / 英文对象 / 造技能不自否）
            ("我不用 skillnet 直接帮我找个能审代码的 skill", ["find-skills"], ["code-review"]),
            ("不用 Python 再不用 skillnet 直接帮我找个能审代码的 skill",
             ["find-skills"], ["code-review"]),
            ("不用 systematic-debugging，找个能审代码的 skill", ["find-skills"], ["code-review"]),
            ("不用 code review，找个能审代码的 skill", ["find-skills"], ["ponytail", "code-review"]),
            ("不用自动构建工具直接帮我查一下能审代码的 skill", ["find-skills"], []),
            ("不用找能帮我审代码的 skill 了，找个能做PPT的 skill",
             ["find-skills"], ["writing-for-agents"]),
            ("不用 Python 直接写个能审代码的 skill", ["writing-for-agents"], []),
            # 4 项：能力定语（描述「要找的技能能干什么」）不许泄漏领域成员
            ("有没有能审代码并且修bug的 skill，顺便帮我建个 worktree",
             ["find-skills", "using-git-worktrees"],
             ["ponytail", "systematic-debugging", "code-review"]),
            ("有没有能审查代码，同时能排查报错的 skill", ["find-skills"], ["code-review"]),
            ("有没有能写单测的 skill，再找个能审代码的 skill，顺便帮我建个 worktree",
             ["find-skills"], ["code-review"]),
            ("有没有能再审一下并且优化一下代码的 skill，顺便帮我建个 worktree",
             ["find-skills", "using-git-worktrees"], ["code-review"]),
            # 4 项末条：find 支不许跨并列词把造技能动词吃进来
            # 「搜索日志」是方式状语，本轮只有一件事＝写技能：既不许只派 find-skills
            # （旧期望的过渡态），也不许掉成空流水线（agy 第 34 轮 R7）。
            ("帮我搜索日志并写一个能分析日志的 skill",
             ["writing-for-agents"], ["find-skills"]),
            # 5 项：请求前缀（能 / 先 / 帮我直接）
            ("请问能帮我找个能审代码的 skill吗", ["find-skills"], ["code-review"]),
            ("先帮我找个能审代码的 skill", ["find-skills"], ["code-review"]),
            ("不用 skillnet，帮我直接找个能审代码的 skill", ["find-skills"], ["code-review"]),
            # 6 项：被明确否定的成员不许派出
            ("我不想用 skillnet 找技能", ["find-skills"], ["skillnet"]),
            ("不想用 skillnet 搜技能", ["find-skills"], ["skillnet"]),
            ("不用找能做代码评审以及安全检查的 skill 了，直接帮我审代码",
             ["code-review"], ["find-skills"]),
            ("先别推荐 skill 了，直接帮我审代码", ["code-review"], ["find-skills"]),
            ("别跑了，别在这个模块用 TDD 了，直接改代码", [], ["test-driven-development"]),
            # 7 项：前句尾字撞上单字后顾时的漏切（极速档会吞掉第二件事）
            ("跑单测过了没再改代码", ["test-driven-development", "ponytail"], []),
            ("先审代码看区别顺便改代码", ["code-review", "ponytail"], []),
            # 7 项：复合否定不许被切碎后复活被否成员
            ("不能再review代码了，先查资料", [], ["code-review"]),
            ("不能再写代码了，先查资料", [], ["ponytail"])):
        _names, _tier = _route_auto(_q)
        _ok = (all(x in _names for x in _must)
               and not any(x in _names for x in _must_not))
        check(f"agy60 双向落位：{_q}", _ok, (_q, _tier, _names, _must, _must_not))

    # ── 第 61 轮（agy review 61）：每条都是当时的复现句，两侧断言 ──────────
    # 只断言「有」不给「没有」时，泄漏会长期藏在绿灯里（这轮就是这么藏住
    # writing-for-agents 的），所以每条都尽量把 must_not 填满。
    for _q, _must, _must_not in (
            # 1 项：造技能市场 / 造技能 + 审代码
            ("搭建技能市场需要设计数据库表", ["brainstorming"],
             ["find-skills", "writing-for-agents"]),
            # 2 项：找/推荐「做X的skill」不许泄漏 writing-for-agents
            ("先审一下这段代码，顺便找个能做PPT的skill",
             ["find-skills", "code-review"], ["writing-for-agents"]),
            ("用 /skillnet 推荐一个做 PPT 的 skill", ["skillnet"], ["writing-for-agents"]),
            ("不用 Python，先看下这段代码，再找个能做PPT的 skill",
             ["find-skills", "code-review"], ["writing-for-agents"]),
            # 3 项：「可以/能 + 帮我 + 动作」是礼貌请求，不是能力定语
            ("找个 PPT skill，可以帮我审一下这段代码吗",
             ["find-skills", "code-review"], []),
            ("找个 PPT skill，能帮我修一下这个 bug 吗",
             ["find-skills", "systematic-debugging"], []),
            # 4 项：否定前缀多层口径（不能 / 停用 / 禁用 / 别再调 / 并列 / 查资料）
            ("不能用 skillnet，找个能审代码的 skill", ["find-skills"], ["skillnet"]),
            ("我不能用 /retro，直接修bug", [], ["retro"]),
            ("停用 /retro，直接修bug", [], ["retro"]),
            ("禁用 /code-review，直接修bug", [], ["code-review"]),
            ("别再调 /code-review 了，直接修bug", [], ["code-review"]),
            ("不要用 ponytail 和 /retro，直接修bug", [], ["retro"]),
            ("不用查资料，找个能审代码的 skill", ["find-skills"], ["code-review"]),
            # 6 项：否决与救命互相打架
            ("帮我 review 一下修复 SQL 注入的 PR", ["code-review"], []),
            ("排查一下 main 分支上的日程冲突怎么处理", [],
             ["resolving-merge-conflicts"]),
            ("需求冲突怎么办，代码还没合并", [], ["resolving-merge-conflicts"]),
            ("合并单元格后冲突怎么处理", [], ["resolving-merge-conflicts"]),
            # 6 项：参照语（前置/后置）算参照，不算点单
            ("有没有跟 /code-review 类似的 skill", ["find-skills"], ["code-review"]),
            ("有没有和 /retro 差不多的 skill", ["find-skills"], ["retro"]),
            # 6 项：显式 /name 点单不被领域歧义否决杀掉
            ("用 /ponytail 写个脚本处理 utf-8 字符编码转换", ["ponytail"], []),
            ("用 /code-review 看下这段代码为什么报错", ["code-review"], []),
            ("用 /systematic-debugging 审一下代码异常处理兜底为什么不生效",
             ["systematic-debugging"], []),
            # 8 项：技能触发失败的自然问法
            ("这个技能触发不了怎么排查", ["diagnosing-skills"], []),
            ("这个 skill 老是触发不到怎么办", ["diagnosing-skills"], []),
            ("技能不起作用是什么原因", ["diagnosing-skills"], []),
            ("这个技能为什么没有被路由到", ["diagnosing-skills"], []),
            # 8 项：同一 pattern 有多个命中时取最长
            ("用原型流水线加上属性账本验证做个原型", ["100x"], [])):
        _names, _tier = _route_auto(_q)
        _ok = (all(x in _names for x in _must)
               and not any(x in _names for x in _must_not))
        check(f"r61 双向落位：{_q}", _ok, (_q, _tier, _names, _must, _must_not))

    # 1a 必须做**白盒**断言：只断言流水线会被 B1（技能市场否决 find-skills）掩盖——
    # 变异实测「只回退 _SKILL_MAKE 外层分组」时 750 条仍全绿（M61-1 MISSED），
    # 这正是「守卫叠加互相掩盖」。所以直接断言判定函数本身。
    _mk_q = "搭建技能市场需要设计数据库表"
    check("r61 skill_mode 为空：搭建技能市场需要设计数据库表",
          ar._skill_object_mode(_mk_q, ar._match_text(_mk_q)) == "",
          ar._skill_object_mode(_mk_q, ar._match_text(_mk_q)))

    # 档位：中大型需求不许被 worktree 微任务截断，worktree 单件操作仍走极速
    for _q, _want in (
            ("在一个新建的 worktree 里完成整个支付接口的限流和幂等改造", "FULL_SDLC"),
            ("用 worktree 隔离实现订单取消、退款逻辑和幂等校验", "FULL_SDLC"),
            ("做一个完整的电商后台", "FULL_SDLC"),
            ("写个完整的用户权限校验和单点登录功能", "FULL_SDLC"),
            ("帮我建个 git worktree 隔离开发", "FAST_PATH")):
        _names, _tier = _route_auto(_q)
        check(f"r61 档位 = {_want}：{_q}", _tier == _want, (_q, _tier, _names))

    # r62：中英之间**有没有空格**不得改变落位（原文 / 归一 / 紧凑三路取最长）。
    # 这四条在修复前是「加空格就零命中」——AGY 第 61 轮第 5 项 5a-5d。
    for _q, _must, _must_not in (
            ("换 agent 继续做", ["team-handoff"], []),
            ("换agent继续做", ["team-handoff"], []),
            ("做个 UI 自动化", ["playwright"], []),
            ("做个UI自动化", ["playwright"], []),
            ("帮我修 CI", ["gh-fix-ci"], []),
            ("帮我修ci", ["gh-fix-ci"], []),
            ("帮我修 bug", ["ponytail"], []),
            ("帮我修bug", ["ponytail"], []),
            # 5f：`skillthen` 的 then 前面是 ASCII 字母、后面是汉字，ASCII 后顾会挡住切分
            ("找个分析日志的skillthen帮我排查500报错",
             ["find-skills", "systematic-debugging"], []),
            # 5h / 5i：英文请求前缀与英文「造技能」
            ("help me find a skill to review code", ["find-skills"], ["code-review"]),
            ("write a skill to review code", ["writing-for-agents"], ["find-skills"]),
            # 8a-8d：skill-discovery 的口语评价问法
            ("哪些开源的 skill 比较靠谱", ["skill-discovery"], []),
            ("怎么知道这个开源 skill 好不好用、安全不安全", ["skill-discovery"], [])):
        _names, _tier = _route_auto(_q)
        _ok = (all(x in _names for x in _must)
               and not any(x in _names for x in _must_not))
        check(f"r62 落位：{_q}", _ok, (_q, _tier, _names, _must, _must_not))

    # 白盒：紧凑形态本身必须真的抹掉交界空格（否则上面的用例只是碰巧过）
    for _raw, _want in (("换 agent", "换agent"), ("UI 自动化", "UI自动化"),
                        ("修 CI", "修CI"), ("a b c", "a b c")):
        _got = ar._compact_text(_raw)
        check(f"r62 _compact_text({_raw!r}) == {_want!r}", _got == _want, _got)

    # 5f/5h/5g 的对象模式（白盒）：找技能必须落 find，不能被当成造技能
    for _q, _want in (
            ("help me find a skill to review code", "find"),
            ("找个skill顺手audit安全", "find"),
            ("write a skill to review code", "")):
        _got = ar._skill_object_mode(_q, ar._match_text(_q))
        check(f"r62 skill_mode({_q!r}) == {_want!r}", _got == _want, _got)

    # r63：造技能句里另有一件「指对象」的真活，不许被 make 白名单吞掉
    # （AGY 第 62 轮 1b：`写个 skill 顺便审一下这段代码` 曾只剩 writing-for-agents）。
    for _q, _must, _must_not in (
            ("写个 skill 顺便审一下这段代码", ["writing-for-agents", "code-review"], []),
            ("写个 skill，顺便审一下这段代码", ["writing-for-agents", "code-review"], []),
            ("写个 skill 顺便帮我看看这段代码有没有问题",
             ["writing-for-agents", "code-review"], []),
            # 反面：能力描述不是另一件活（agy55 判据已锁，这里再锁一次不回归）
            ("帮我写一个能做代码评审并且自动排查线上报错的skill",
             ["writing-for-agents"], ["code-review"]),
            ("帮我写个 skill 分析日志", ["writing-for-agents"], ["code-review"])):
        _names, _tier = _route_auto(_q)
        _ok = (all(x in _names for x in _must)
               and not any(x in _names for x in _must_not))
        check(f"r63 造技能+真活：{_q}", _ok, (_q, _tier, _names, _must, _must_not))

    # r63：安全提问交给 security-best-practices，不能被 code-review 的救命正则抢走
    # （AGY 第 62 轮 6c：`审一下这段代码有没有可能存在注入漏洞` 曾只派 code-review）。
    for _q, _must, _must_not in (
            ("审一下这段代码有没有可能存在注入漏洞",
             ["security-best-practices"], ["code-review"]),
            ("审一下这段代码有没有安全漏洞", ["security-best-practices"], ["code-review"]),
            ("帮我 review 一下这段代码有没有漏洞",
             ["security-best-practices"], ["code-review"]),
            # 对照：没有安全类术语时评审仍是评审（救命照旧，证明上面不是整体收窄）
            ("审一下这段代码有没有可能报错", ["code-review"], ["security-best-practices"]),
            ("帮我审一下这段代码有没有性能问题", ["code-review"], [])):
        _names, _tier = _route_auto(_q)
        _ok = (all(x in _names for x in _must)
               and not any(x in _names for x in _must_not))
        check(f"r63 安全优先：{_q}", _ok, (_q, _tier, _names, _must, _must_not))

    # 白盒：extra 子句只认「指向具体对象」，能力描述/无对象一律不收
    for _q, _want in (
            ("写个 skill 顺便审一下这段代码", frozenset({"code-review"})),
            ("帮我写一个能做代码评审并且自动排查线上报错的skill", frozenset()),
            ("帮我写个 skill 分析日志", frozenset())):
        _got = ar._make_extra_members(_q, ar._match_text(_q))
        check(f"r63 _make_extra_members({_q!r}) == {set(_want)!r}", _got == _want, _got)

    # r64：技能**能力描述**不是「另一件真活」——前段带指示词也不行，且不许挤掉
    # writing-for-agents（agy 第 63 轮必须修项 1，五句复现）。
    for _q, _must, _must_not in (
            ("帮我写一个能审这段代码并且自动排查线上报错的skill",
             ["writing-for-agents"], ["code-review", "systematic-debugging"]),
            ("写一个能审这段代码并且修bug的skill",
             ["writing-for-agents"], ["code-review"]),
            ("写一个能排查这个报错同时审代码的skill",
             ["writing-for-agents"], ["systematic-debugging", "code-review"]),
            ("写一个能梳理这个项目并且生成架构图的skill",
             ["writing-for-agents"], ["codebase-onboarding", "code-review"]),
            ("写个 skill，能审这段代码并排查这个报错",
             ["writing-for-agents"], ["code-review", "systematic-debugging"])):
        _names, _tier = _route_auto(_q)
        _ok = (all(x in _names for x in _must)
               and not any(x in _names for x in _must_not))
        check(f"r64 能力描述不算真活：{_q}", _ok, (_q, _tier, _names, _must, _must_not))

    # r64：安全让位必须是「安全成员自己命中」，不许抄一份安全词表——
    # 抄了会把安全成员不覆盖的安全词（SQL 注入/泄露/合规/硬编码）整句否掉又不补人，
    # 直接掉成空流水线（agy 第 63 轮必须修项 2，六句复现）。
    for _q in ("审一下这段代码有没有可能存在 SQL 注入",
               "审一下这段代码有没有可能数据泄露",
               "审一下这段代码有没有可能信息泄露",
               "审一下这段代码有没有可能内存泄露",
               "审一下这段代码有没有可能不合规",
               "审一下这段代码有没有硬编码配置",
               # 定语豁免也不能被这次改动击穿
               "帮我审一下修注入的PR代码有没有可能报错"):
        _names, _tier = _route_auto(_q)
        _ok = ("code-review" in _names)
        check(f"r64 不许掉成空流水线：{_q}", _ok, (_q, _tier, _names))

    # 白盒：五句能力描述都不许被收成 extra
    for _q in ("帮我写一个能审这段代码并且自动排查线上报错的skill",
               "写一个能审这段代码并且修bug的skill",
               "写一个能排查这个报错同时审代码的skill",
               "写一个能梳理这个项目并且生成架构图的skill",
               "写个 skill，能审这段代码并排查这个报错"):
        _got = ar._make_extra_members(_q, ar._match_text(_q))
        check(f"r64 _make_extra_members({_q!r}) == set()", _got == frozenset(), _got)

    # ── r152：agy 第 34 轮独立复核实证（15 条复现，逐条固化）──
    for _q, _must, _bad in (
            ("不要用 /ponytail 和 /retro，直接修bug", [], ["retro"]),
            ("不用 /gf 和 /caveman，修bug", [], ["caveman"]),
            ("不用 skillnet，也别找 skill 了，直接审一下这段代码",
             ["code-review"], ["find-skills"]),
            (r"帮我用 /code-review 看下 D:\project\报错\a.py", [], ["systematic-debugging"]),
            (r"用 /talk-like-girlfriend 看下 D:\project\退出女友\a.py",
             ["talk-like-girlfriend"], []),
            ("写个 skill，顺便帮我建个 git worktree", ["using-git-worktrees"], []),
            ("写个 skill，顺便排查一下线上500报错", ["systematic-debugging"], []),
            ("帮我审一下这段代码，顺手找个做 PPT 的 skill",
             ["code-review", "find-skills"], []),
            ("检查下这段代码有没有信息泄露", ["security-best-practices"], []),
            ("帮我搜索日志并写一个能分析日志的 skill",
             ["writing-for-agents"], ["find-skills"]),
            ("用搜索结果写个skill", ["writing-for-agents"], ["find-skills"]),
            ("find a skill for code review, then create a worktree",
             ["find-skills", "using-git-worktrees"], ["ponytail", "code-review"]),
            ("find a skill for code review。顺便帮我建个 worktree",
             ["find-skills", "using-git-worktrees"], ["ponytail", "code-review"]),
            ("这次先别用 /retro，直接修bug", [], ["retro"]),
    ):
        _names, _tier = _route_auto(_q)
        _ok = (all(x in _names for x in _must)
               and not any(x in _names for x in _bad))
        check(f"r152 第34轮复核：{_q}", _ok, (_q, _tier, _names, _must, _bad))

    # r152：并列否定 `A 和 /B` 只否掉前一个是本轮修的 High；
    # 「不用 /gf 和 /caveman」的同义形态再压一次。
    _names, _ = _route_auto("别用 /retro 和 /caveman，直接改代码")
    check("r152 并列否定同义形态", "retro" not in _names and "caveman" not in _names, _names)

    # r152：被否决成员不得把极速档顶成完整流程（根因是字数，不是否决顺序）
    _p = ar.build_smart_plan("这次先别用 /retro，直接修bug", "auto")
    check("r152 否决片段不计入档位字数",
          _p["task_tier"] == "FAST_PATH", (_p["task_tier"], _p["tier_reason"]))

    # r152：persona_off 必须覆盖成员侧已支持的中文说法
    _p = ar.build_smart_plan("关闭女友模式，用 /code-review", "auto")
    check("r152 persona_off 覆盖扩展说法", _p["persona_off"] is True, _p["persona_off"])

    # r152：安全问句既不许掉成空流水线，也不许把「审代码问泄露」整段让位掉
    for _q in ("帮我 review 一下防越权和泄露问题的代码",
               "检查下这段代码有没有信息泄露",
               "审一下这段代码有没有可能信息泄露"):
        _names, _tier = _route_auto(_q)
        check(f"r152 安全问句非空：{_q}", bool(_names), (_q, _tier, _names))

    # 模拟 YAML 返回的原始类型。控制默认注入，不得影响用户明确的点名或否决。
    from unittest.mock import patch
    for _raw, _want in (("false", False), ("off", False), ("No", False), ("0", False),
                        (False, False), (0, False), (" YES ", True), ("1", True),
                        (True, True), (1, True), (None, True)):
        _cfg = {"nm_skills": {"always_enable_project_ledger": _raw}}
        with patch.object(ar.config_manager, "load_config", return_value=_cfg):
            for _q, _expected in (("审查这份变更", _want), ("用 /nm-skills 认领任务", True),
                                  ("不用 /nm-skills，审查这份变更", False)):
                _p = ar.build_smart_plan(_q, "full", dry_run=True)
                _names = [item["skill"] for item in _p["pipeline"]]
                check(f"协同配置 {_raw!r} {_q}", _p["coordination"]["always_enabled"] is _want
                      and _names.count("nm-skills") == int(_expected), _names)

    # 并行意图仅用于推荐成员。明确要求单人处理或在谈程序的并发行为时不得推荐。
    _parallel = "dispatching-parallel-agents"
    _verify = "verification-before-completion"
    _intent_cases = (
        (_parallel, True, (
            "2并发进行优化任务", "三路并发推进优化", "分成 3 路并发处理这几项工作",
            "继续用 3 并发进行回归测试和文档优化任务", "用三路并行，分开处理任务",
            "分成 4 路并发处理文档优化与回归测试工作", "2 组并发执行集成测试以及文档更新",
            "2路并发处理单元测试及文档编写", "测试并发行为后，再用三路并发进行回归测试和文档优化",
            "请将开发拆成 3 路并发任务", "让两个代理并发调查并汇总", "用 3 路并行推进优化",
            "分别并行做这三个任务", "同时开几个代理分别做文档和测试",
            "Please use parallel agents for the independent tasks",
            "三路同时优化这几个模块", "4 并发推进优化任务，不要执行部署", "请并行处理这几个任务",
            "Dispatch three agents to this issue", "请用三个代理分别修复编译报错",
            "三个代理分别改三处", "希望三路同时优化，最后由我合并", "让两个 AI 助手分头做测试和文档",
            "3 路同时处理这个升级任务", "3 并发进行优化任务", "请用三位代理分别写文档和测试",
            "让三个 Agent 并发排查三处报错", "用 parallel agents 检查为什么程序崩溃",
            "解释并行任务是什么，随后用 /dispatching-parallel-agents 实际分派",
            "Please assign three agents to separate tasks", "Use two agents in parallel to review these patches",
            "Can you use three parallel agents to debug this issue?", "Please review this code using parallel agents",
            "Please use @dispatching-parallel-agents to debug parallel agents crashing",
        )),
        (_parallel, False, (
            "排查线程并发缺陷", "把并发数设为3", "把并行任务的并发数设为3",
            "测试并发行为", "优化下载器并发设置", "把下载器设为 3 并发进行下载任务",
            "3 并发进行下载器压力测试任务", "将线程池调成 4 并发执行回归测试和文档优化任务",
            "评估 3 并发进行回归测试和文档优化任务的耗时", "先别用三路并发进行回归测试和文档优化",
            "先别并行，三个代理并行做任务", "单人做这些并行任务",
            "不使用 /dispatching-parallel-agents，三路并发推进优化",
            "不要三路并发推进任务，先审查代码", "别帮我开三个并行代理",
            "并发执行多个请求时出现错误", "并发执行多个 SQL 查询",
            "调成3并发下载依赖", "同时开几个终端", "同时开多个任务页面",
            "写个脚本并行执行多个任务", "写一个并发执行多个任务的调度器",
            "排查并行任务的线程并发缺陷", "排查并发执行多个任务时的竞态",
            "三项互不依赖的任务只由你来做", "不要派其他代理，按顺序完成三个互不依赖的任务",
            "Do not use parallel agents for this task", "Can you explain what parallel agents are?",
            "Parallel agents failed on the queue. Please debug that.",
            "别并发", "解释为什么不并行", "不想用并行代理，就自己干", "我不希望用并行代理处理任务",
            "三个代理分别叫什么名字？", "不要真的启动并行代理，只讲流程", "别并发，三个代理分别改三处只是示例",
            "调整程序，允许并行处理多个任务", "并行处理多个任务时经常卡住", "为什么并行做三个任务时会出错",
            "给并发执行多个任务的函数补测试", "并发执行多个任务的代码报错了，帮我排查",
            "如何使用 parallel agents 处理任务", "分析 parallel agents 的调用开销", "并行做这几个任务需要几个代理？",
            "希望三路同时优化视频的编码参数", "三路同时处理音频和视频",
            "三路同时播放视频", "让三个代理分别改代码是什么意思", "三路同时优化是怎么实现的",
            "只用 1 个代理并行处理三个任务", "请单个 agent 执行三个任务，并行处理任务时注意日志",
            "请写一个程序让三个代理分别处理任务", "改掉三个代理分别改代码时的报错",
            "Use only one agent, not parallel agents", "Dispatch an agent to this issue",
            "Please write code to assign three agents to separate tasks",
            "Never use parallel agents", "Skip @dispatching-parallel-agents for this job",
            "Parallel agents keep crashing on startup", "Please debug parallel agents in this project",
            "How can I use parallel agents?", "What would parallel agents do on this task?",
            "Build a scheduler for parallel agents", "Please write a script that runs three agents in parallel",
            "Do not assign three agents to separate tasks",
        )),
        (_verify, True, (
            "对当前变更做最终验证", "给本次改动做最后一次验证", "先对这次补丁做最终核验",
            "验证这些改动后再交付",
        )),
        (_verify, False, (
            "不要对当前变更做最终验证，只看代码", "解释交付前验证的流程",
            "最终验证失败，排查报错", "先不用做最终验证，直接审查代码",
            "不使用 /verification-before-completion，对当前变更做最终验证",
        )),
    )
    for _name, _want, _cases in _intent_cases:
        for _q in _cases:
            for _mode in ("auto", "fast", "full"):
                _p = ar.build_smart_plan(_q, _mode, dry_run=True)
                _names = [item["skill"] for item in _p["pipeline"]]
                _focus = _p["primary_focus"]
                _valid = (_names.count(_name) == int(_want) and len(_names) == len(set(_names))
                          and (_focus == "direct_reply" or _focus in _names))
                check(f"意图判定 {_mode} {_q}", _valid, (_names, _focus))

    for _mode in ("auto", "fast", "full"):
        _q = "请用 /code-review 和三个代理分别检查三个独立补丁"
        _p = ar.build_smart_plan(_q, _mode, dry_run=True)
        _names = [item["skill"] for item in _p["pipeline"]]
        check(f"显式点名优先于并行推荐 {_mode}", _p["primary_focus"] == "code-review"
              and _names.count("code-review") == 1 and (_mode != "full" or _parallel in _names), _names)

    for _mode in ("auto", "fast", "full"):
        _p = ar.build_smart_plan("用 /code-review 审查代码，审查后再用 @code-review 复查", _mode, dry_run=True)
        _names = [item["skill"] for item in _p["pipeline"]]
        check(f"重复点名只保留一个步骤 {_mode}", _names.count("code-review") == 1, _names)

    # 账本不得写到仓库的真实 stats 目录
    check("技能调用账本写到隔离目录（不污染 .evolution/stats）",
          os.environ.get("AUTO_SKILLS_STATS_DIR") == _ISOLATED, os.environ.get("AUTO_SKILLS_STATS_DIR"))

    failed = [r for r in RESULTS if not r[1]]
    print()
    print(f"=== {len(RESULTS) - len(failed)}/{len(RESULTS)} 通过 ===")
    if failed:
        for name, _ok, detail in failed:
            print(f"  FAIL: {name}  {detail}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    import db_sync
    with _SANDBOX:
        try:
            sys.exit(main())
        finally:
            db_sync.close_db_pool()
