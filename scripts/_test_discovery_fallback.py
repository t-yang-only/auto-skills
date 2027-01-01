# -*- coding: utf-8 -*-
"""_test_discovery_fallback.py — 发现链「上游整体不可用时必须换通道」的文档判据。

为什么需要这个脚本
------------------
2026-12-05 实测：`skillnet search` 的上游 `api-skillnet.openkg.cn` 连续 3 次
返回 502 Bad Gateway，keyword 与 vector 两种模式**打的是同一个上游**，于是
`tools/skillnet/SKILL.md` 里原本写的「504 → 降级 keyword + 英文关键词」在这种
情况下完全无效——keyword 打的是同一个坏掉的上游，重试只是把同一个错误再拿一遍。
发现链在这里直接断掉，而当时 `npx skills find` 明明是通的。

这类缺陷的形状是：**降级路径与主路径共用同一个故障点**。它不会报任何错，
只是让「能不能自己寻找优质 skill」这个能力在真实故障下静默归零 —— 靠人读文档
是记不住的，必须有机器判据盯着。

本脚本盯四件事（都只读文档，不联网、不安装）：
  1. skillnet 的 SKILL.md 必须显式区分「单次请求失败」与「上游整体不可用」。
  2. 上游整体不可用时，必须给出一条**异构**的备用通道（不是 skillnet 自己的另一个模式）。
  3. 备用通道必须可执行、与实际存在的工具一致，且不卡在 TTY 交互上。
  4. 换通道后拿到的技能必须能纳管进本仓路由（否则装完仍然路由不到）。

判据自己的假绿历史（每一轮都是独立复核实测出来的，不是自己想的）
------------------------------------------------------------------
第 101 轮（agy）判出三处，已修：
  M1 目标文件缺失时 `return 0`（判据一条都不跑却算通过）；
  M2 段落取不到时 `block=""`，在空串上判定同源正则 → 打印 [PASS]；
  M3 表格只按「行首 | 的连续行」聚拢（假红/假绿双向）。

第 102 轮（agy）再判出五处**更深的结构性假绿**，本版逐个修掉：
  N1 备用命令没有否定语境检查 —— `别用 \\`npx --yes skills find\\`` 这种句子
     只要带了 `--yes` 就算「有备用通道」；而 `--selftest` 的 S10 正因为漏写
     `--yes` 才被顺带抓到，属假绿用例。
  N2 `FENCE_NOISE` 里那张「假表」没有分隔行，第二阶段切表时根本没进判据 ——
     把 `parse_tables` 的围栏跳过逻辑整段删掉它照样绿；同时「防假红」判据
     写成 `not bad or skipped == 0`，`skipped == 0`（围栏过滤失效）时恒真，
     逻辑是反的。
  N3 `parse_tables` 三处（第 90 轮已按 md 真值重定切表口径：相邻表头+分隔行并入
     同一张表）：无空行相邻的两张表会**吞掉第二张表**（表头被当作
     上一张的末行）、行首内联反引号 `\\`\\`\\`cmd\\`\\`\\`` 被当成未闭合围栏开启
     （后续整篇被吞）、4 空格缩进代码块被当成表。
  N4 `same_origin_hits` 的四处绕过：围栏内 `\\` 续行（逐行切分让续行正则成死
     代码）、`--config foo.yaml` 这类带参选项、段内正文/列表/行内反引号处方、
     否定词跨子句盲扫（`别用旧法，改跑 skillnet search` 被误豁免）。
  N5 `find_section` 三处：`####` 子标题把专段提前截断（子节里藏同源命令）、
     多行 `<!-- -->` 注释包住的锚点仍算命中、无前导竖线的表头单元格命中锚点。

判据脚本自己也必须有负向判据：上面每一个反例都固化在 `--selftest` 里，
并且**按失败条目名断言**（不是只看「有没有红」——那会让任意无关报错也算抓到）。

用法：
    python scripts/_test_discovery_fallback.py            # 判真实文档
    python scripts/_test_discovery_fallback.py --selftest # 判判据自身（造缺陷→必须被抓）
退出码：0 = 全部符合预期；1 = 有判据未通过。
"""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import sys
import tempfile
import time
import unicodedata

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import _doc_tables  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILLNET = ROOT / "tools" / "skillnet" / "SKILL.md"
FIND_SKILLS = ROOT / "tools" / "find-skills" / "SKILL.md"
REGISTRY = ROOT / "tools" / "registry.json"

PASS, FAIL = [], []


# ==========================================================================
# 否定 / 描述性引用：判「这个词是不是被当成「别这么做」或「这是在讲它」」
# ==========================================================================
#
# 第 103 轮独立复核实测：这一块原来只做「命令**之前** 12 字内找 6 个否定词」，
# 71 个反例里绕过 63 个。真实绕过形状分四类，逐类修：
#   * 否定在命令**之后**（`npx … find` 已废弃，不要运行 / 是错的 / 不需要跑）；
#   * 否定词与命令之间超过 12 字（禁止在任何网络故障情况下私自运行 …）；
#   * 否定词不在词表里（不值得/没必要/用不着/反对/拒绝/放弃/绕开/不走/弃用/
#     淘汰/下线/休想/无需/不得/不建议）；
#   * 子句边界漏了括号/冒号/斜杠（别用旧法（改跑 skillnet search）被误豁免）。
# 因此改成「同一子句内、前后双向、距离放宽」，并把子句边界补全。

# 注意：`不存在` / `无效` 不进**前置**否定词表 —— 它们常出现在「查不存在的包」
# 「以防备用无效」这类正常句子里，当否定词会误豁免同源命令（第 104 轮 F4）。
NEG_WORDS = (
    r"(?:别(?!忘了|忘|急|怕|客气|担心)|不要|不能|不该|不必|不需(?:要)?|不用|禁止|严禁|切勿|勿|避免|不可(?!用)|"
    # 第 117 轮实测（agy 第 108 轮 NEW-5b）：漏 `不是` / `绝非` ——
    # `_is_double_negative` 注释里自己举的反例 `不是非降级不可` 实测判正向（假绿），
    # `绝非不可不降级` 同理。补进前置否定词表后，外层否定守卫
    # （`NEG_BEFORE_RE.search(head[:m.start()])`）才能拦下它们；
    # 而 `不是不` / `并非不` 这两条双重否定支不受影响（m.start() 落在「不是」处，
    # 其前只有 `504 时`）。
    r"不会|并非|而不是|不是(?!不)|绝非|决非|"
    r"不值得|没必要|用不着|反对|拒绝|放弃|绕开|不走|弃用|淘汰|下线|休想|"
    r"无需|不得(?!不)|不建议|压根|指望|"
    r"禁用|无须|不跑|不运行|不执行|切忌|莫|决不|绝不|"
    r"\b(?:do not|don't|never|deprecated|disabled)\b)")

# 否定词出现在命令**之后**时的说法（「X 已废弃，不要运行」「X 是错的」
# 「对降级方案予以禁止」）。第 103 轮实测：`对降级方案予以禁止` 里的「禁止」在后，
# 旧词表只有前置否定，于是「降级」被判成正向（假绿）。
# 注意：「予以禁止|禁止」是同一支的冗余写法（后者是前者的子串），变异时删掉
# 「予以禁止」不会改变任何结果 —— 要验这一支必须连「禁止」一起删。
NEG_AFTER_WORDS = (
    r"(?:已废弃|已弃用|已淘汰|已下线|不要运行|不能运行|不该运行|不许运行|"
    r"是错的|是错误|是误用|不推荐|不建议用|不要用|不能用|用不得|"
    r"不要跑|不能跑|不需要跑|不用跑|不会发生|绝对不会|作废|"
    # AGY-01（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：裸 `禁止`/
    # `严禁` 会把**后半句修饰别的对象**的词算作对前一条命令的否定 ——
    # `502 时改用 npx --yes skills find 禁止原地重试` 实测被判否定（假红）。
    # 收紧为「已/被/予以/遭到 + 禁止/严禁」（见下一行）。
    r"不可行|不能这么做|停用|不建议采用|"
    # F10-2（第 75 轮 agy 评审 + 我方 verify_r153 复现）：裸词 `不可用`/`禁止`/`失效`
    # 会把**后半句修饰别的对象**的词算作对前一条命令的否定 ——
    # `用 npx --yes skills find 解决上游整体不可用`、
    # `502 时改用 npx --yes skills find 禁止原地重试` 实测全被判否定（假红）。
    # 收紧为「紧邻 + 指向本命令」的搭配：必须紧跟在命令后且带已/被/予以等标记，
    # 或与运行类动词连用。
    # AGY-01：裸 `禁用` 同理（`… find 禁用旧通道` 实测假红），收成「已/被 + 禁用」。
    r"别用|别跑|别运行|不要执行|无需运行|已废除|"
    r"(?:已|被|予以|遭到)(?:禁止|严禁|禁用)|已不可用|(?:已|被)失效|"
    r"\b(?:do not|don't|never|deprecated|disabled)\b)")

# 描述性引用：这些词出现说明该处是在**讲**这条命令（历史实测/原写法），
# 不是让人现在去跑它。
HIST_WORDS = r"(?:实测|历史|此前|早先|曾经|当时|原写法|旧写法|原文|去年)"

# 处方信号：句子里只要有这些，就说明这是「现在该跑什么」，历史/描述豁免一律不成立。
# 第 103 轮实测：`实测 \`skillnet search\` 可用，502 时就跑它` 与
# `502 时请运行 \`skillnet search\` 的命令` 都被旧规则放过了。
PRESCRIBE_WORDS = (
    r"(?:请运行|请执行|就跑|就执行|改跑|改用|换成|换成用|继续跑|继续用|"
    r"备用|兜底|重试|可重试|直接跑|直接用|直接运行|直接执行|立刻|马上|优先)")
    # F8-3（第 75 轮 agy 评审 + 我方 verify_r153 复现）：`502 时运行 \`skillnet search\`
    # 的命令` 被判成描述性引用 -> same_origin_hits 漏报（假绿）。
    # **不能**把裸「运行/执行/调用」加进全局处方词表：probe_r164 实测那样会让
    # S31b（`禁止在任何网络故障情况下私自运行 <cmd>`，长定语前置否定）里的
    # 「运行」被当处方词、否定被解除 -> 判据该红不红（回归）。
    # 正确做法：只在 _descriptive 内部判「运行类动词**紧贴**命令引用」这一形状。

# 变异验证（M105-5）实测：`！!？?【】[]→` 这几个分隔符在本套自测里**没有独立
# 用例** —— 剥掉它们仍 118/118 全绿。原因是 `_negated_at` 里「否定词与命令之间
# 夹着处方词则否定不成立」这条规则已经覆盖了 `不要犹豫！立刻运行 skillnet search`：
# 无论 `！` 切不切子句，「立刻运行」都在 `between` 里，否定都被解除。
# 属防御性冗余（真实文档用中文标点），保留但不宣称有判据覆盖。
# 第 120 轮实测（agy 第 109 轮）：裸 `/` 会把 `scripts/auto_router.py` 切开，
# 于是 `装完不要运行 python scripts/auto_router.py install-skill` 的否定词
# 落在前一个子句、命令落在后一个子句 → 整句否定被判丢（假绿）。
# 只在 `/` 两侧都不是 ASCII 路径字符时才当子句边界。
_CLAUSE_SPLIT_RE = re.compile(
    r"[，,；;。、|\n（）()：:—！!？?【】\[\]→]"
    r"|(?<![A-Za-z0-9._-])/|/(?![A-Za-z0-9._-])")

# 第 115 轮新增（agy 第 107 轮 NEW-6）：**句子**边界（区别于子句分隔符）。
# `。`/换行/全角 `！`/`？` 之后是另一句话，处方词跨过去就与前句没有指代关系。
# 半角 `!`/`?` 在中文技术文档里同样作句末用，一并纳入。
_SENTENCE_SEPS = frozenset(("。", "\n", "！", "？", "!", "?"))

# 前置否定：否定词逐个扫，到命令的距离放宽到 40 字（实测反例是「禁止在任何网络
# 故障情况下私自运行」这种长定语），但仍限制在同一子句内，避免跨句误伤。
NEG_BEFORE_RE = re.compile(NEG_WORDS)

# **紧贴否定**：关键词正前方紧挨着「不/别/勿/没/无/非」就算被否定。
# 词表里只有「不跑/不运行/不执行」这类两字以上的组合，`504 时不降级` 的「不」
# 单独不在词表，于是「降级」被判成正向（第 105 轮实测假绿）。这里按位置判，
# 不扩词表 —— 扩「不」会把「不同/不断」这类正常词也变成否定。
# 注意：这条只管「关键词前**一个字符**是否定字」。`别忘了` / `不得不` 的末字分别是
# 「了」/「得」，够不到这里 —— 那两处假红的根因在 `NEG_WORDS` 的裸 `别` 与 `不得`，
# 第 112 轮曾误把固定说法塞进本条，反而让 `不降级` 的「不」匹配不上（S49 变红），
# 已撤回。
NEG_ADJACENT_RE = re.compile(r"(?:不|别|勿|没|无|非)$")
# 紧贴否定的**固定说法例外**：`不得不降级` 里紧贴「降级」的是「不」，但那个「不」属于
# 「不得不」这个固定说法，否定的是「得」不是「降级」（第 112 轮 FR6 实测假红）。
# `不降级` / `别降级` 不在此列，紧贴否定照常成立。
_ADJ_FIXED_RE = re.compile(r"(?:不得不|别忘了|别忘|没忘了|不用了|无论|无非|非常|非但)$")
NEG_AFTER_RE = re.compile(r"^[^\n]{0,40}?" + NEG_AFTER_WORDS)
HIST_TAIL_RE = re.compile(HIST_WORDS + r"[^\n]{0,12}$")
PRESCRIBE_RE = re.compile(PRESCRIBE_WORDS)

# 「否定 → 替代」信号：否定词与命令之间出现它，说明否定修饰的是**前一个做法**，
# 后面那句是处方（`别再犹豫 改跑 skillnet search`、`别用旧法（改用 npx …）`）。
# 反向（`禁止…直接跑 X`）不算，因为那是执行动词被否定。
# 第 115 轮实测（agy 第 107 轮 NEW-2 假红）：漏「换用」会让
# `502 时不要重试直接换用 \`npx --yes skills find "x"\`` 的最近处方词落在
# 「重试」上（head 为空 → 全是虚词 → 否定不成立）—— 合法备用命令被判否定。
_SWITCH_RE = re.compile(r"(?:改跑|改用|换成|换成用|换成跑|换用|改用成)")

# 「否定 → 替代」判定的虚词：处方词之前只剩这些，说明**没有**另一个被否定的动作。
# 第 115 轮实测（agy 第 107 轮 NEW-1，我方第 114 轮亲手引入的缺陷）：
# **多字词绝不能放进字符类** —— 字符类按单字符匹配，`未确认` 会退化成
# {未,确,认}、`的话` 退化成 {的,话}，于是「确认」这个真实动作词被当成虚词，
# `502 时不用确认直接跑 skillnet search` 的同源命令被判否定（假绿）。
# 多字词必须用 (?:...) 分组；标点/空白仍是字符类。
# 第 117 轮实测（agy 第 108 轮 NEW-1b）：**词与词之间也允许空白/标点**。
# 旧写法把 `^[\s标点]*` 放在 `(?:…)*$` 之外，只吃掉**开头**那串；
# `擅自 ` / `未确认 ` / `直接 ` 这类**词后带空格**的 head 全部失配，
# `禁止擅自 直接运行 npx --yes skills find "x"` 因此不判否定（假绿）。
# 正确写法：把 `^[\s标点]*` 放进 `(?:…)*` **内部**（每个词前都可带），
# 再补一个尾部 `^[\s标点]*` 收尾。
_BETWEEN_FILLER_RE = re.compile(
    r"^(?:[\s，,；;。、|（）()：:/—！!？?【】\[\]→]*"
    r"(?:再|也|就|先|并且?|然后|而是|且|仍|仍然?|还是|"
    r"请|必须|得|要|去|把|给|用|时|时候|的话|吧|呢|啊|"
    # 第 114 轮实测（N8/F7）：状语修饰的是**后面的处方动词**
    # 本身，不是「另一个被否定的动作」。少这一行时
    # `禁止擅自直接运行 X` / `严禁未确认直接运行 X` 的否定被解除
    # （假绿），`不要原地重试 skillnet` 被判成同源处置（假红）。
    r"擅自|私自|自行|随意|轻易|未确认|未经确认|未经|"
    r"原地|盲目|贸然|反复|立刻|立即|马上|直接|务必|一定))*"
    r"[\s，,；;。、|（）()：:/—！!？?【】\[\]→]*$")


# 双重否定与「否定 + 忘记」固定说法：字面含否定词，语义却是**要做**。
# 第 114 轮实测（F8）：`非降级不可`（紧贴「非」）、`不得已降级`（`不得`+`已`）、
# `不可不降级`、`别无选择只能降级`（`别`+`无选择只能`）、`不要忘了降级` 全被判成
# 「禁止降级」→ 假红。这些是「只能这么做」的强调式，语义等于正向处方。
# 尾部锚定：只看**命令之前那段文字的结尾**是不是这些固定说法。
# 首版写成「否定词 + between」的组合判据并传 `before[:m.end()]`，而 `不得已` /
# `别无选择只能` 跨越了否定词之后的文字，于是永不命中（F8 修完仍假红）。
# 第 115 轮实测（agy 第 107 轮 NEW-5 假红侧）：尾部锚定不容忍固定说法与关键词
# 之间的动词/引号（`不要忘了运行 X` / `不要忘了「降级」` / `非降级不行`）。
# 允许「0~4 个非否定插词」收尾：`运行/做/先/去/再/也/就` + 可选引号。
# 这些词都不含否定字，不会把外层真否定救活。
# 第 115 轮实测（agy 第 107 轮 NEW-5 假红侧）：尾部还必须允许**反引号** ——
# `不可不运行 \`npx --yes skills find "x"\`` 的 before 尾部是「运行 `」，
# 原字符类不含反引号，`$` 落空 → 双重否定不成立 → 合法备用命令被判否定。
# 第 115 轮实测（probe_r115_gap.py）：引号/反引号**前面允许有空格** ——
# `不可不运行 \`npx --yes skills find "x"\`` 的 before 尾部是「运行 `」（反引号前
# 有一个空格），原字符类只吃紧贴的引号，`$` 落空 → 双重否定不成立 → 合法备用
# 命令被判否定（假红）。
# 第 117 轮实测（agy 第 108 轮 NEW-6 假红）：
#   * `\s*` 只在 `(?:运行|…)*` **之后**，词间不允许空白 ——
#     `504 时不要忘了 先 降级` 的 head 尾部是「忘了 先 」，`$` 落空（假红）；
#   * 词表缺 `跑` / `试` / `调用` —— `不得不跑降级` / `不要忘了跑 \`npx…\``
#     与 `不可不跑 \`npx…\`` 全部判成否定（假红）。
# 修法：把 `\s*` 提到每个词**之前**（`(?:\s*词)*`），并补三个动词。
# 这些词都不含否定字，不会把外层真否定救活。
_DN_TAIL_GAP = (r"(?:\s*(?:运行|执行|跑|试|调用|做|先|去|再|也|就|把|给|用|请|要))*"
                r"\s*[「『\"'`（(]?")
# 第 115 轮实测（agy 第 107 轮 NEW-5 假红侧）：补同义双重否定形状 ——
# `不可能不降级` / `不是不降级` / `并非不降级` 语义都是「必须降级」。
_DOUBLE_NEG_TAIL_RE = re.compile(
    r"(?:"
    # 第 117 轮实测（agy 第 108 轮 NEW-5a）：**裸 `非` 会吞掉「并非」「绝非」的「非」**
    # —— `504 时并非做降级` 的 head 尾部被 `非` + gap 命中，
    # `head[:m.start()]` 残缺成「504 时并」逃过外层否定守卫，且 `m.group(0)`
    # 变成 `非做`/`非运行 \`` != `"非"` → 直接跳过 `_DN_AFTER_RE` 校验返回 True（假绿）。
    # 修法两处：① 用前视 `(?<!并|绝)` 把「并非/绝非」的「非」排除；② 改用**命名分组**
    # `(?P<fei>非)`，判定时只看该分组而不是整段 group(0)。
    r"(?P<fei>(?<!并|绝|决)非)"                      # 非…不可/不行/不成（看 after）
    r"|不可不|不能不|不会不|不得不|不得已"           # 双重否定
    r"|不可能不|不是不|并非不"                       # 第 115 轮补：同义形状
    r"|别无选择只能|别无选择只好|别无他法只能|别无办法只能"
    r"|不要忘了|不要忘记|勿忘|莫忘|别忘记"          # 否定 + 忘记
    r")" + _DN_TAIL_GAP + r"$")

# `非…不可` 的 after 侧同义形状（第 115 轮实测：`非降级不行` / `非降级不成`
# 语义同样是「必须降级」）。
# 第 115 轮实测：`并非降级不可取` 的 after 是「降级不可取」，`不可` 之后还有
# 「取」—— `非…不可<补字>` 仍是「必须这么做」的强调式，用 `^` 锚死会漏。
# 但这只解决形状；外层「并非」仍须由 `_is_double_negative` 的外层否定守卫拦下。
_DN_AFTER_RE = re.compile(r"^(?:不可|不行|不成)")


def _is_double_negative(before: str, after: str) -> bool:
    """命令之前那段文字的结尾是不是「双重否定 / 否定+忘记」这种语义正向的固定说法。

    只看**局部**：`before` 是关键词之前的子句片段，`after` 是关键词之后的片段。
    `非降级不可` 靠 before 尾「非」+ after 头「不可」配对；其余固定说法只要
    结尾命中即成立。整句仍带外层否定（如 `不是非降级不可`）时，外层否定词
    不在尾部，判定照常成立 —— 不做整句豁免，避免把真否定一起救活。
    """
    head = before.rstrip()
    if not head:
        return False
    m = _DOUBLE_NEG_TAIL_RE.search(head)
    if not m:
        return False
    # 第 115 轮实测（agy 第 107 轮 NEW-5）：**固定说法之前若还有独立的否定词，
    # 那是外层真否定**，不得连带豁免 —— `并非非降级不可` / `禁止不得已降级` /
    # `绝不能不可不降级` / `切勿不要忘了降级` / `不要别无选择只能降级` 语义都是否定。
    # 固定说法本身含否定字，所以只看它**之前**那段。
    if NEG_BEFORE_RE.search(head[:m.start()]):
        return False
    # 第 117 轮实测（agy 第 108 轮 NEW-5a）：必须判**命名分组**而不是 group(0) ——
    # gap 非空时 group(0) 是 `非做` / `非运行 \``，旧写法 `== "非"` 恒假，
    # 于是**跳过** `_DN_AFTER_RE` 校验直接 return True（假绿）。
    if m.group("fei") is not None:
        return bool(_DN_AFTER_RE.match(after.lstrip()))
    return True


def _has_other_action(between: str) -> bool:
    """处方词之前是否还有**另一个被否定的动作**。

    第 112 轮实测（B1）：`禁止直接跑 npx … find` / `切勿直接运行 …` / `禁止立刻运行 …`
    都被旧的「between 里有处方词就解除否定」放过了 —— 那里否定词与命令之间**只有**
    处方词，没有别的东西被否定，否定就该成立。
    反之 `502 时不用换通道直接跑 X`：处方词「直接跑」之前还有「换通道」这个被否定的
    动作，处方属于后面的命令，否定不成立。
    """
    # 第 115 轮实测（agy 第 107 轮 NEW-2）：只取**首个**处方词会让
    # `不要重试直接换用 X` 误判 —— 首个命中是「重试」（head 非虚词 → 判「存在
    # 另一个被否定的动作」→ 否定解除 → 合法备用命令被判否定，假红）。
    # 必须扫**全部**命中、取**最靠近命令**的那个（head 最短）来判：
    # 「直接换用」之前只有虚词，说明被否定的是它自己，否定就该成立。
    cands = list(PRESCRIBE_RE.finditer(between)) + list(_SWITCH_RE.finditer(between))
    if not cands:
        return False
    # 第 115 轮实测（agy 第 107 轮 NEW-2）：必须取**最靠近命令**的处方词（start 最大）。
    # 首版写成 `min(..., key=start)` 方向反了 —— `重试直接换用` 里选中的是「重试」，
    # head 为空 → 判「全是虚词」→ 否定不成立 → 合法备用命令被判否定（假红）。
    m = max(cands, key=lambda x: x.start())
    head = between[:m.start()]
    return not _BETWEEN_FILLER_RE.match(head)


def _clause_around(text: str, pos: int) -> tuple[str, str]:
    """取 pos 所在子句的（前段, 后段）。

    子句边界含 `|`（表格单元格）与换行：`| 502 | 禁止用 X |` 里「禁止用」与 X
    在同一格，上一格的 502 不会污染判定。括号/冒号/斜杠/破折号也算边界 —— 否则
    `别用旧法（改跑 skillnet search）` 会把「别用」和 skillnet 算进同一子句而误豁免。

    分隔符**各占一位**（`()` 两个字符算两次偏移），否则多字符边界会让 pos 落到
    错误的片段里、把命中切成两半（第 104 轮实测 `（` 处命中丢失）。
    """
    parts = _CLAUSE_SPLIT_RE.split(text)
    off = 0
    for p in parts:
        # 必须用 `>` 而不是 `>=`：pos 恰好落在分隔符位置时，`>=` 会把命中算进
        # 上一个片段（after 恒为空），后置否定就整片丢了。
        if off + len(p) > pos:
            i = pos - off
            # F6（第 75 轮 agy 评审 + 我方 verify_r135 复现）：当 pos 落在**分隔符
            # 本身**上时（`_negated_at` 传命令终点），上一片不满足 `>`，下一片
            # off = pos+1 -> i = -1 -> `p[-1:]` 取到的是**下一子句的最后一个字符**
            # （实测 `（npx … find）已废弃` 返回 ('已废','弃')）。负下标必须拒绝。
            # grok#1 / AGY-06（第 76 轮复审 + 我方 probe_r176e 实测）：
            # pos 落在分隔符**本身**上时（`_negated_at` 传命令终点），
            # 当前片段就是分隔符之后的下一子句 —— after 必须是它整段。
            # 旧实现返回 ("", "") -> `NEG_AFTER_RE.match("")` 恒 False
            # -> 后置否定整段丢失（假绿）。实测
            # `（npx --yes skills find）已废弃，不要运行` 的 _negated_at 为 False。
            # 不能顺手把 `i > len(p)` 也并进来返回下一子句，那会改变越界语义。
            if i < 0:
                return "", p
            if i > len(p):
                return "", ""
            return p[:i], p[i:]
        # 分隔符都是单字符（`_CLAUSE_SPLIT_RE` 是字符类），所以固定 +1。
        off += len(p) + 1
    return "", ""


def _clause_before(text: str, pos: int) -> str:
    return _clause_around(text, pos)[0]


def _negated_at(text: str, pos: int, end: "int | None" = None) -> bool:
    """pos 处的动作/命令是否被同一子句内的否定词否定。

    双向：前置（禁止用 X）与后置（X 已废弃，不要运行 / X 是错的）都算。
    `end` 是命令**结束**位置：后置否定必须从它之后起算，否则长命令本身
    （如 `` `npx --yes skills find "kubernetes deployment"` `` 已占 46 字符）
    会把紧挨着它的「已废弃」挤出 40 字窗口（第 104 轮 F4 实测绕过）。

    第 104 轮实测一条反向约束：**否定词与命令之间若夹着「替代/处方」信号，否定不成立** ——
    `别再犹豫 改跑 skillnet search` 里「别」修饰的是「犹豫」，不是「改跑」；
    `502 时不用换通道直接跑 skillnet search` 里否定的是「换通道」。否定词必须
    **逐个扫**并按它到命令的距离判，不能用一条贪婪尾巴把中间的词一起吞掉。
    """
    before, after = _clause_around(text, pos)
    # `after` 从关键词**起点**开始（含关键词本身），判「非…不可」必须看**终点之后**。
    # 第 114 轮实测：首版传 `after`（`降级不可`）去判 `startswith("不可")`，
    # 永远不成立 → F8a 修完仍假红。这里先算好 after_end 供两处共用。
    if end is None:
        end = pos
    _ae0 = min(end, len(text))
    # patch_r176j 的 B 修法让 `_clause_around` 在 pos 落在分隔符上时返回
    # `("", 下一子句)` —— 若那个分隔符是**句末标点**（。！？!? 与换行），
    # 跨过去就没有指代关系，不能算后置否定。dbg_r176m 实测
    # `npx --yes skills find。不要运行` 误判 True（假红）。
    # 与 _clauses_near 里 `prev_sep in _SENTENCE_SEPS` 的既有口径一致。
    if _ae0 < len(text) and text[_ae0] in _SENTENCE_SEPS:
        _, after_end = "", ""
    else:
        _, after_end = _clause_around(text, _ae0)
    if (NEG_ADJACENT_RE.search(before) and not _ADJ_FIXED_RE.search(before)):
        # F8（第 114 轮实测）：`非降级不可` / `不可不降级` 紧贴否定但语义正向。
        if not _is_double_negative(before, after_end):
            return True                   # 紧贴否定：不降级 / 别降级 / 没降级
    for m in NEG_BEFORE_RE.finditer(before):
        between = before[m.end():]
        if len(between) > 40:
            continue                      # 距离太远，不是修饰这条命令
        if _has_other_action(between):
            continue                      # 否定修饰前一个做法，后面是替代处方
        # F8（第 114 轮实测）：`不得已降级` / `不要忘了降级` / `别无选择只能降级`
        # 的否定词属于固定说法，语义是「只能这么做」＝正向处方。
        # 第 115 轮实测（agy 第 107 轮 NEW-5）：外层真否定会被内层固定说法
        # 连带豁免（`并非非降级不可` / `禁止不得已降级` / `绝不能不可不降级` 全判
        # 正向，假绿）。但**不能**改成只传 `between` —— `不可不降级` 的否定词匹配
        # 是 `不可`、between 只剩 `不`，尾部锚定再也命中不了（S95c 回归）。
        # 正确做法：仍传整段 before，由 `_is_double_negative` 内部拒绝
        # 「固定说法之前还有独立否定词」的外层否定。
        if _is_double_negative(before, after_end):
            continue
        return True
    # 后置否定：按命令**终点**切子句再匹配。
    if NEG_AFTER_RE.match(after_end):
        return True
    # grok#2（第 76 轮 grok 复审 + 我方 verify_r176d 复现）：命令带引号参数时
    # `after_end` 只剩 ` "code review"`，`，` 把 `不要运行` 切到了下一子句 ——
    # `npx --yes skills find "code review"，不要运行` 的后置否定整段丢失（假绿）。
    # 只在 after_end **只剩空白与引号参数**（没有别的实词）时才看紧接着的下一
    # 子句，避免把更后面的否定词连坐进来。
    if after_end.strip() and re.fullmatch(r'(?:\s*["\'`]?[^\s"\'`，,；;。、|]*["\'`]?)*\s*',
                                          after_end):
        _sp = _clause_spans(text)
        _ae = min(end, len(text))
        _idx = len(_sp) - 1
        for _k, (_s, _e, _sep) in enumerate(_sp):
            if _s <= _ae < _e or _e == _ae:
                _idx = _k
                break
        if _idx + 1 < len(_sp):
            # 判「当前子句**结束处**的分隔符」是否是句末标点 —— 即 `_sp[_idx][2]`，
            # 不是下一子句自己的 sep。dbg_r176k 实测：`npx … find "code review"，不要运行。`
            # 的 spans 是 [(0,5,'：'),(6,41,'，'),(42,46,'。'),(47,47,'')]，
            # _ae=27 落在 idx=1（sep=`，`），下一子句 idx=2 是 `不要运行`（sep=`。`）。
            # 旧守卫查 `_sp[_idx+1][2]`（`。`）-> 误判句界 -> 整支跳过（假绿）。
            # `，`/`；` 之后仍是同一句话的下一子句，否定词有指代关系。
            _cur_sep = _sp[_idx][2]
            if _cur_sep not in _SENTENCE_SEPS:
                _ns, _ne, _nsep = _sp[_idx + 1]
                _nxt = text[_ns:_ne]
                if NEG_AFTER_RE.match(_nxt):
                    return True
    return False


def _clause_spans(text: str):
    """按子句分隔符切分，返回 [(start, end, sep)]（不含分隔符本身）。

    `sep` 是该子句**之后**的那个分隔符（最后一段为 ""）。向下游交代分隔符是必须的：
    句号/换行是**句子**边界，处方词跨过它就与前面的命令没有指代关系（F9 实测）。
    """
    out, last = [], 0
    for mm in _CLAUSE_SPLIT_RE.finditer(text):
        out.append((last, mm.start(), mm.group(0)))
        last = mm.end()
    out.append((last, len(text), ""))
    return out


def _clauses_near(text: str, pos: int):
    """返回 pos 所在子句及**前后各一个**子句：[(相对下标, 子句文本)]。

    只看紧邻三个子句：更远的子句与这条命令没有指代关系，扫进去会连坐。
    """
    spans = _clause_spans(text)
    idx = len(spans) - 1
    for k, (s, e, _sep) in enumerate(spans):
        if s <= pos < e:
            idx = k
            break
    out = []
    # 向前 1 个子句。第 115 轮实测（agy 第 107 轮 NEW-6）：向前也必须判句界 ——
    # `504 偶发时可重试。实测 \`skillnet search\` 当天返回 502。` 里下一句的
    # 「可重试」会反杀前句的历史豁免（假红）。
    if idx - 1 >= 0 and spans[idx - 1][2] not in _SENTENCE_SEPS:
        s, e, _sep = spans[idx - 1]
        out.append((-1, text[s:e]))
    s, e, _sep = spans[idx]
    out.append((0, text[s:e]))
    # 向后：跳过括号里的短插注（`（见上）` / `（2026-12-05）`），最多再看 2 个实质子句。
    # 第 112 轮实测（B12a）：固定 ±1 窗口时，`实测 X 可用（见上），502 时就跑它`
    # 的处方子句在 +2，被括号插注挤出去 → 历史豁免照旧生效，同源命令被放过。
    k, seen = idx + 1, 0
    while k < len(spans) and seen < 2:
        # F9（第 114 轮实测）：句号/换行是**句子**边界 —— 跨过去看会把下一句里
        # 无关的「可重试 / 优先」当成对这条命令的处方，历史豁免被反杀（假红）。
        prev_sep = spans[k - 1][2]
        # 第 115 轮实测（agy 第 107 轮 NEW-6）：`！`/`？` 也是句子边界 ——
        # `实测 \`skillnet search\` 当天返回 502！504 偶发时可重试。` 里
        # 感叹号后的「可重试」不得反杀前句（假红）。
        if prev_sep in _SENTENCE_SEPS:
            break
        s, e, _sep = spans[k]
        body = text[s:e]
        out.append((k - idx, body))
        if len(body.strip()) > 6 or _has_command(body):
            seen += 1
        k += 1
    return out


_PRINT_WORD_RE = re.compile(r"\b(?:echo|print|printf|puts)\b")
_SEG_BREAK = "&|;"


def _quote_closes_at(text: str, i: int, q: str, limit: int) -> bool:
    """从 i+1 起、在 limit 之前是否存在**未被反斜杠转义**的同类引号。

    第 81 轮（agy / codex / grok 三方独立复核 + 我方 repro_r81_all 复现）：
    旧实现靠「前后都是 ASCII 字母」判词内撇号，四条判据同时错在两边 ——
    `users'` / `502's` / `'cause` / `echo's`（前接空格/数字）仍被当开引号（假红），
    而 `note'word …'` / `foo'bar'`（确实是成对引号）被当撇号（假绿）。
    **配对**才是判据：没有闭合引号的撇号是**正文撇号**，不是引号边界。
    """
    j = i + 1
    _bs = chr(92)
    while j < limit:
        ch = text[j]
        # 第 81 轮变异验证（M81-18）：删掉下面这个转义跳过，618 条自测仍全绿；
        # dbg_r81_missed2 用 5 组转义引号形状对拍确认零行为差 —— 主循环的
        # open_q 分支自己就跳转义，本函数只在「判断有没有配对」时用，
        # 两种写法对最终结果无差。属等价变异（防御性冗余）。
        if ch == _bs and j + 1 < limit:
            j += 2
            continue
        if ch == q:
            return True
        j += 1
    return False


def _in_string_arg(text: str, pos: int) -> bool:
    """pos 处的命令是否落在 echo/print/printf/puts 的**引号串参数**里。

    R76-03（第 76 轮 codex 复审 + 我方 locate_r176 复现）：
    `echo "npx --yes skills find x"` 里的命令只是**字符串参数**，
    不是可执行调用；旧实现照样把它当有效备用命令（假绿）。
    **不能**一律判「在引号里」—— `` `npx --yes skills find "x"` `` 的引号是
    命令**自己的参数**（开在 find 之后），必须仍算可执行。

    第 81 轮重写（agy 第 80 轮 / codex 第 80 轮 / grok 第 80 轮三方独立复核，
    我方 repro_r81_all + repro_r81_codex 逐条复现，7 类行为同时错）：
      1. **从行首扫描**，不再从「最后一个 echo|print」重启 —— 旧实现把字符串
         内部出现的 `print` 当命令起点，`echo "print" && npx …` 假红、
         `echo "say print npx …"` 假绿（双向错）。
      2. **引号必须配对**（见 `_quote_closes_at`）—— 正文撇号不再吞掉后面的命令，
         成对引号也不再被误当撇号。
      3. **反引号区域隔离** —— 行内代码里的裸引号不泄漏到区域外。
      4. 打印类词按 **shell 段**（`& | ;` 分隔）判定：`echo "print" && npx …`
         的 npx 在下一段，不是 echo 的参数（假红来源）。
    """
    _dq, _sq = chr(34), chr(39)
    _bs, _tick = chr(92), chr(96)
    n = len(text)
    end = pos if 0 <= pos <= n else 0
    open_q = None
    open_pq = False
    seg_start = 0
    region_end = None
    i = 0
    while i < end:
        ch = text[i]
        if open_q is not None:
            if ch == _bs and i + 1 < n:
                i += 2
                continue
            if ch == open_q:
                open_q = None
            i += 1
            continue
        # 第 81 轮变异验证（M81-03）：把下面 `region_end = found` 改成 `= n`
        # （取消行内代码区域隔离）后 615 条自测仍全绿，dbg_r81_missed 用 6 组
        # 反引号形状对拍确认零行为差 —— 因为引号必须配对（_quote_closes_at），
        # 反引号里那个孤立引号本来就没有配对、不会被当开引号。属等价变异，
        # 保留但不宣称有判据覆盖。
        limit = n if region_end is None else region_end
        if ch == _bs and i + 1 < n:
            i += 2
            continue
        if ch == _tick:
            if region_end is None:
                j = i + 1
                found = n
                while j < n:
                    if text[j] == _bs and j + 1 < n:
                        j += 2
                        continue
                    if text[j] == _tick:
                        found = j
                        break
                    j += 1
                region_end = found
            else:
                region_end = None
            seg_start = i + 1
            i += 1
            continue
        if ch == _dq or ch == _sq:
            if _quote_closes_at(text, i, ch, limit):
                open_q = ch
                open_pq = bool(_PRINT_WORD_RE.search(text, seg_start, i))
            i += 1
            continue
        if ch in _SEG_BREAK:
            # 第 81 轮变异验证（M81-04）：把 `seg_start = i + 1` 改成 `pass`
            # （取消 shell 段起点跟踪）后 615 条自测仍全绿，dbg_r81_missed 用
            # 8 组「引号串内再出现 print」形状对拍确认零行为差 —— 因为 open_pq
            # 只在「开引号前同一段内出现过打印类词」时为真，而引号串内部的 print
            # 已被 open_q 状态吃掉、走不到这个分支。属等价变异。
            seg_start = i + 1
        i += 1
    return open_q is not None and open_pq


def _has_command(clause: str) -> bool:
    """子句里是否含一条**未被否定**的可执行命令。

    第 112 轮实测（B12c）：`别用 npx --yes skills find "x"` 里的命令是被否定的，
    不能算「处方给了另一条命令」—— 否则它会让前一句的历史豁免重新生效、
    把本该判同源的 `实测 skillnet …` 放过去。
    """
    for rx in (NPX_FIND_RE, SAME_ORIGIN_RE):
        for m in rx.finditer(clause):
            if not _negated_at(clause, m.start(), m.end()):
                return True
    return False


def _in_print_args(text: str, pos: int) -> bool:
    """pos 处的命令是否是 echo/print/printf/puts 的**裸参数**（未加引号）。

    第 89 轮（codex 第 4 轮报 + probe_r89 F2b 复现）：`_in_string_arg` 只认
    「引号串参数」，于是决策表把处置写成
      | 502 / 503 | echo npx --yes skills find "x" |
    时，那条命令照样被当成可执行处置（假绿）—— echo 只会把整串**打印出来**，
    一个字节都不执行。shell 里打印类词之后的一切都是字面量参数。

    判定按 **shell 段**（`& | ;` 分隔）取段首：只有段首就是打印类词才算，
    所以 `echo hi && npx --yes skills find "x"` 里的 npx 在下一段、段首是
    `npx`，仍算可执行（防过宽；S187b2 / S179w 是它的正例对照）。只看段首
    也让「用 echo 而改用 npx … find」这类正文不会被误杀。
    """
    if not text or pos <= 0 or pos > len(text):
        return False
    start = 0
    i = 0
    _bs = chr(92)
    while i < pos:
        ch = text[i]
        if ch == _bs:
            i += 2
            continue
        if ch in "&|;":
            start = i + 1
        i += 1
    # 第 92 轮（grok 复核）：`\b` 在连字符处也成立，于是 `echo-server 挂了就 npx … find`
    # 被判成「打印参数」——可执行的备用通道被丢掉（假红）。打印动词必须**整词且后面是
    # 空白或行尾**；`printf` 放前面由前瞻保证（print 后紧跟 f 不满足 `(?=\s|$)`）。
    return bool(re.match(r"\s*`?(?:echo|printf|print|puts)(?=\s|$)",
                        text[start:pos], re.I))


def _not_executable(text: str, pos: int) -> bool:
    """该位置上的 `npx … skills find` 是否**不是**可执行调用。

    两个来源都算：打印类词的引号串参数（`_in_string_arg`）与打印类词之后的
    裸参数（`_in_print_args`）。下游所有「有没有可执行备用命令」的判据统一
    走这里 —— 第 89 轮 F2/F4 的根因就是各判据口径不一（同一种「假命令」在
    不同判据里得到相反结论）。
    """
    return _in_string_arg(text, pos) or _in_print_args(text, pos)


def _historical_at(text: str, pos: int) -> bool:
    """pos 处是否是描述性引用（「实测 `skillnet search ...` 的五个结果」）。

    但只要**该命令之后**有处方信号（请运行/就跑/改用/继续跑…），历史豁免立即失效 ——
    `实测 X 可用，502 时就跑它` 是在给处置，不是记历史。
    只看命令**之后**：同句里「实测」后面的其它历史句（如 `实测 2026-12-05 当天执行
    X 全部失败`）不该因为句尾有「继续跑」就被连坐判成处方。
    """
    before, after = _clause_around(text, pos)
    # 处方信号查**本子句**（前后都看）：`502 时请运行此前用的 skillnet search`
    # 里处方词在命令前面，只看后面会整句放过（第 104 轮 F5 实测绕过）。
    # 不能扫整行：`实测 skillnet … 502，现在必须改用 npx …` 里的 `改用` 是给
    # **另一条命令**的处方，扫整行会把历史实测句连坐判成同源（第 105 轮假红）。
    # **处方归属判定**（S32e 与 FR 两条用例的分界）：
    #   * `实测 skillnet search 可用，502 时就跑它` —— 下一个子句有处方词，且该
    #     子句**没有任何其它命令**，「它」回指 skillnet → 历史豁免失效；
    #   * `实测 skillnet … 502，现在必须改用 npx --yes skills find …` —— 处方词
    #     所在子句**含另一条命令**，处方属于那条命令 → 不连坐，保留历史豁免。
    # 第 106 轮只看本子句，把 S32e 的「它」丢了；第 105 轮扫整行，把 FR 判假红。
    for rel, clause in _clauses_near(text, pos):
        if not PRESCRIBE_RE.search(clause):
            continue
        if rel != 0 and _has_command(clause):
            continue                  # 处方属于别的命令，不连坐
        return False
    return bool(HIST_TAIL_RE.search(before))


def _has_positive(text: str, kw: str) -> bool:
    """文本里是否存在一处**未被否定**的关键词（「降级」不能说成「禁止降级」）。"""
    for m in re.finditer(re.escape(kw), text):
        if not _negated_at(text, m.start(), m.end()):
            return True
    return False


def _descriptive(text: str, m: "re.Match") -> bool:
    """行内反引号里的命令、且紧跟「的」——它在被当名词讲。

    「`skillnet search` 的 keyword 与 vector 两种模式打的是同一个上游」是
    对 skillnet 的**描述**，既不是处置也不是备用通道；判它同源是假红。
    而「502 时备用：`skillnet search "x"`」后面没有「的」，是处方，必须判。

    第 103 轮实测两处要修：
      * `502 时请运行 \\`skillnet search\\` 的命令` —— 有处方信号，不能豁免；
      * `` `npx --yes skills find` 的用法是直接运行 `` —— 说的是「怎么用」，
        不是否定该命令，原规则把它误杀成「无有效备用命令」（假红）。
        区分办法：描述性引用只对**同源**判定生效，专段备用命令判据不吃这一条。
    """
    before = text[:m.start()].rstrip()
    if not before.endswith("`"):
        return False
    # F8-2（第 75 轮 agy 评审 + 我方 verify_r153 复现）：只判 `before.endswith("`")`
    # 会把**已闭合**的反引号误当开反引号 ——
    # `` 502 时 `备注` skillnet search x` 的说明 `` 实测 `_descriptive=True`（期望 False，
    # 命令根本不在代码 span 内）。必须查 `_code_mask` 确认命中位置在行内代码里。
    try:
        _msk = _code_mask(text)
    except Exception:  # noqa: BLE001
        _msk = None
    if _msk is not None and m.start() < len(_msk) and not _msk[m.start()]:
        return False
    after = text[m.end():].lstrip()
    # 第 117 轮实测（agy 第 108 轮 B12/NEW-14）：**带参命令**的 `SAME_ORIGIN_RE`
    # 命中只吃到子命令（支1 以 `\b` 收尾），参数留在 after 里 ——
    # `` `skillnet search "code review"` 的两种模式打同一个上游。``
    # 的 after 是 `"code review"` 的…`，不以「的」开头 → 判成非描述（假红）；
    # `` `npx --yes skills find "code review"` 的请求失败…`` 同理会让
    # `section_has_valid_find` 误判为有效备用命令（假绿）。
    # 修法：先把残留的命令行参数（引号串 / 不含反引号与「的」的裸 token）跳过。
    # 裸 token 类**必须排除「的」与反引号**，否则会把真正的「的」吞掉。
    # 首版写成 `(?:\s+(…))*` 踩坑：上一行已 `lstrip()` 去掉前导空格，
    # 位置 0 处没有 `\s+` 可吃 → 整个参数跳过失效（B12 实测仍 `_descriptive=False`）。
    # 必须用 `\s*`，且每轮迭代前都允许零宽空白。
    # C（第 120 轮实测）：必须先找到**与开启游程等长**的闭合反引号，再在其后查「的」。
    # 旧实现把闭合反引号当可选，于是：
    #   假绿 —— `` `skillnet search 推荐的技能` `` 里「的」在反引号内，被当成描述性引用；
    #   假红 —— `` 502 时：`npx --yes skills find <你的关键词>` `` 被误判成描述性。
    # AGY-11（第 77 轮）：`_n_bt` 只数 `before` 尾部连续反引号，遇到内部
    # 长度不等的游程（如 `` `` `skillnet search` `` `` 里的单反引号）就误判闭合
    # （实测假红）。改用与 `_code_mask` 同套游程配对的 `_opening_run_len`。
    _n_bt = _opening_run_len(text, m.start())
    if _n_bt <= 0:
        _n_bt = len(before) - len(before.rstrip("`"))
    _i, _closed = 0, -1
    while _i < len(after) and after[_i] != "\n":
        if after[_i] == "`":
            _k = _i
            while _k < len(after) and after[_k] == "`":
                _k += 1
            if _k - _i == _n_bt:
                _closed = _k
                break
            _i = _k
            continue
        _i += 1
    if _closed < 0:
        return False
    after = after[_closed:].lstrip()
    if not after.startswith("的"):
        return False
    # F8-3b（见上）：运行类动词**紧贴**命令引用时是处方，不是描述。
    # 形状：`…运行 \`skillnet search\` 的命令` / `…执行 \`…\` 的用法`。
    # 判定窗口只取命令引用**前面 8 个字符**，避免吃到长定语里的「运行」
    # （S31b 的 `私自运行 ` 距命令引用超过 8 字）。
    _pre8 = text[max(0, m.start() - 8):m.start()]
    # AGY-11（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：
    # 旧正则只容忍 0–1 个反引号且不容忍冒号，于是
    # ``502 时运行 ``skillnet search "x"`` 的命令`` 与
    # ``502 时运行：`skillnet search "x"` 的命令`` 都被判成描述性引用（假绿）。
    # AGY-06b（第 78 轮）：`_pre8` 只取命令引用前 8 个字符，遇到
    # ``502 时运行 `` `skillnet search "x"` `` 的命令`` 这种**双层反引号且带空格**
    # 的形状，窗口被外层反引号与空格占满，内层反引号够不到 -> 判成描述性引用（假绿）。
    # 放宽到 12 字符并允许反引号与空格交替。
    _pre12 = text[max(0, m.start() - 12):m.start()]
    if re.search(r"(?:运行|执行|调用)[\s：:`]*$", _pre12):
        return False
    # 「…的命令 / …的用法」是名词化的说法，但同一子句里若有处方信号仍是处置。
    # 第 104 轮 F5 实测：`502 时请运行：`skillnet search` 的命令` 里 `：` 把
    # `请运行` 切进了上一子句 —— 因此除本子句外还要看**紧邻的前一个子句**，
    # 但不扫整句（否则别的命令的处方会连坐）。
    # F8-1（第 75 轮 agy 评审 + 我方 verify_r153 复现）：跨句假红 ——
    # `504 偶发时可重试。\`skillnet search\` 的两种模式打同一个上游。` 实测
    # `_descriptive=False`（期望 True）。原因：前向扫描不判句界，把**上一句**的
    # 「可重试」当成本句的处方词。必须要求处方词与本命令**同句**。
    b4, aft = _clause_around(text, m.start())
    # AGY-11（第 77 轮）：`_b4_same` 数学上恒等于 `b4`（`_CLAUSE_SPLIT_RE` 已含
    # `。！？!?\n`，`b4` 本来就止于句界），删除后全套自测 0 失败 —— 死代码。
    if PRESCRIBE_RE.search(b4) or PRESCRIBE_RE.search(aft):
        return False
    # 第 112 轮实测（B12b）：`\`skillnet search\` 的命令，502 时请运行` —— 处方词在
    # **后一个子句**（「请运行」），只看本子句与前两子句会把它当成纯描述放过。
    for _rel, clause in _clauses_near(text, m.end()):
        if _rel > 0 and PRESCRIBE_RE.search(clause) and not _has_command(clause):
            return False
    head = text[:m.start()]
    # F8-1（第 75 轮 agy 评审；probe_r168 定位真元凶）：`。` 是下面 split 的
    # 分隔符，于是**上一句**（`504 偶发时可重试。`）成了独立片段、其中的
    # 「可重试」被当成本命令的处方词 -> `_descriptive` 返回 False（假红）。
    # 前向扫描必须只扫**本句**（最后一个句末标点之后的部分）。
    _sb = max((head.rfind(_c) for _c in "。！？!?\n"), default=-1) + 1
    # AGY-06a（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78 复现）：切分符必须与
    # `_CLAUSE_SPLIT_RE` 同口径。旧正则漏了 `：:` 与 `—`，于是
    # `502 时可先查 \`npx …\`：改用：\`skillnet search\` 的两种模式`
    # 里冒号前的另一条命令与冒号后的处方词落进同一个 `parts[k]`，
    # `_has_command(parts[k])` 为 True 而跳过处方检查 -> 同源漏检（假绿）。
    parts = re.split(r"[，,；;。、|\n（）()：:—！!？?【】\[\]→]", head[_sb:])
    for k in range(len(parts) - 1, max(len(parts) - 3, -1), -1):
        # AGY-11（第 77 轮）：前向扫描必须排除**含其它命令**的子句 ——
        # ``现在必须改用 `npx --yes skills find "x"`，因为 `skillnet search` 的…``
        # 里「改用」属于前一条命令，不该解除本条 `skillnet search` 的描述豁免
        # （实测假红）。
        if PRESCRIBE_RE.search(parts[k]) and not _has_command(parts[k]):
            return False
    return True


# ==========================================================================
# 解析层：把「判据用到的结构」从文档里抽出来，抽不出必须报错而不是给空串。
# ==========================================================================

# 第 81 轮变异验证（M81-16）：把 `{0,3}` 放宽到 `{0,7}` 后 618 条自测仍全绿；
# dbg_r81_missed2 用 3 组缩进代码形状对拍确认零行为差 —— walk 在调
# `_fence_open` 之前已用 `_is_indented_code` 挡掉缩进代码，本正则的缩进上限
# 是第二道防线。属等价变异（防御性冗余），保留。
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# CommonMark：ATX 标题可缩进 0–3 个空格；4 空格起就是缩进代码块（不是标题）。
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+)$")

# 第 84 轮（codex 第 82 轮报、我方 repro_r84 复现）：`###` 单独一行在
# markdown-it 里是**有效标题**（heading_open + 空 inline，随后 table_open=1），
# 但上面这条正则要求 `\s+(.+)`，认不出空标题 —— 于是它不被当同级/跨级边界，
# 专段跨过它继续（假绿）。这里只补「是不是标题」的判定；**取层级仍走 _HEADING_RE**
# （空标题没有文本可读，group(2) 那条路径一律不动）。
_EMPTY_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]*$")


def _is_heading(line: str) -> bool:
    """这一行是否是 ATX 标题（含 `###` 这种空标题）。"""
    return bool(_HEADING_RE.match(line) or _EMPTY_HEADING_RE.match(line))

# Setext 标题（`Process\n=======`）：`_HEADING_RE` 认不出，
# 找不到 `#` 标题时 `_section_level` 会回退成 3，`### 子节` 遂提前截断专段（F8）。
_SETEXT_RE = re.compile(r"^(=+|-+)\s*$")


# AGY-10（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：thematic break
# （水平线）。作为 Setext 前驱时 `---` 在 GFM 里是 <hr> 而非 Setext H2 ——
# 相邻 hr（`***\n---` / `---\n---`）与多行列表续行实测误判（假绿）。
_THEMATIC_RE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
# 第 85 轮：能打断段落的 CommonMark HTML 块起始（Type 1~6 的常见形态）。
# 判定只认「缩进 ≤3 且是块级标签或注释」—— 4 空格缩进是缩进代码、`<span>` 之类是
# Type 7 行内标签，两者都**不能**打断段落，也就不能终止引用块（agy 第 34 轮反例）。
_HTML_BLOCK_RE = re.compile(
    r"</?(?:address|article|aside|blockquote|details|div|dl|fieldset|figure|"
    r"figcaption|footer|form|h[1-6]|header|hr|main|nav|ol|p|pre|section|table|ul)\b",
    re.I)


def _is_html_block_start(line: str) -> bool:
    """该行是否以「可打断段落的 HTML 块」开头（缩进 ≤3）。"""
    indent = len(line) - len(line.lstrip(" "))
    if indent > 3:
        return False
    s = line.lstrip(" ")
    if s.startswith("<!--"):
        return True
    return bool(_HTML_BLOCK_RE.match(s))


_HTML_T7_RE = re.compile(r"^</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>\s*$")


def _is_t7_start(line: str) -> bool:
    """整行只有一个完整标签（CommonMark Type 7 的形态）。

    第 97 轮（probe_r97 扩展语料对拍）：Type 7 **不能打断段落**，但它在文档
    开头或空行之后会开一个吞到空行的 HTML 块 —— `<span>` 打头再跟两行管道，
    md 真值是 0 张表（整块原样输出）。调用方负责补「上方无活跃段落」这一前置。
    """
    if len(line) - len(line.lstrip(" ")) > 3:
        return False
    return bool(_HTML_T7_RE.match(line.lstrip(" ")))

def _html_block_kind(line: str):
    """这一行是否开启一个**多行 HTML 块**？返回 (kind, closer) 或 None。

    第 97 轮（probe_r97a 对拍 markdown-it 4.3.0）：CommonMark 的 HTML 块有 7 类，
    其中 1/3/4/5 要吞到各自的闭合记号、6 类（块级标签）吞到**空行**。旧实现只把
    Type 2（`<!--`）与文档注释当隐藏，其余几类里的 markdown 照旧被当成正文解析，
    于是 `<div>` / `<script>` / `<?php` / `<![CDATA[` 包住的表行被误切成真表
    （md 全是 0 张）。

    kind="closer"：吞到 closer 出现（同行出现即单行块）；kind="blank"：吞到空行。
    Type 7（完整单行标签）**不在此列**：它不能打断段落，交给普通流程。
    """
    if len(line) - len(line.lstrip(" ")) > 3:
        return None
    s = line.lstrip(" ")
    m = _HTML_T1_RE.match(s)
    if m:
        return ("closer", "</%s>" % m.group(1).lower())
    if _HTML_T5_RE.match(s):
        return ("closer", "]]>")
    if _HTML_T3_RE.match(s):
        return ("closer", "?>")
    if _HTML_T4_RE.match(s):
        return ("single", None)
    if _HTML_BLOCK_RE.match(s):
        return ("blank", None)
    return None


_HTML_T1_RE = re.compile(r"<(script|pre|style|textarea)(?=[\s>]|$)", re.I)
_HTML_T3_RE = re.compile(r"<\?")
_HTML_T4_RE = re.compile(r"<![A-Za-z]")
_HTML_T5_RE = re.compile(r"<!\[CDATA\[")


def _fence_open(line: str):
    """这一行是否是围栏开启行？返回围栏标记（```或~~~）或 None。

    CommonMark 规定：反引号围栏的 info string **不得含反引号**。
    少了这一条，行首的 ```` ```cmd``` ```` 会被当成「开启一个未闭合围栏」，
    把后面整篇文档（含专段与表格）全部吞掉。

    变异验证（M103-4）实测：这条守卫在本套自测里**没有独立用例** —— S18 剥掉
    守卫后仍 46/46 全绿，因为那一行后面紧跟合规的 BASE_GOOD、不含 5xx 竖线行，
    吞不吞都无差。属防御性冗余（真实文档不出现该形状），保留但不宣称有判据覆盖。
    """
    m = _FENCE_OPEN_RE.match(line.rstrip("\n"))
    if not m:
        return None
    marker, info = m.group(1), m.group(2)
    if marker[0] == "`" and "`" in info:
        return None
    return marker


def _fence_close(line: str, marker: str, list_base: int = 0,
                 bq: int = 0, bq_bases=None) -> bool:
    """这一行是否关闭了当前围栏？（同字符、长度不短于开启、且没有其它内容）

    变异验证（M103-26）实测：长度条件在本套自测里**没有独立用例** —— 短于开启
    标记的闭合行（如用 ```` `` ```` 关 ```` ``` ````）在真实文档与全部用例里都不
    出现，剥掉长度条件仍 46/46 全绿。属防御性冗余，保留但不宣称有判据覆盖。
    """
    # C03c（第 75 轮 codex/agy 评审；probe_r162 实测 441 条仍全绿）：
    # CommonMark 规定闭合围栏**最多缩进 3 列**；4 列起整行是缩进代码块，
    # 不得闭合围栏。旧实现先 `line.strip()` 无条件去缩进，于是
    # ```` ```markdown\n    ``` ```` 里的 4 空格行提前闭合围栏（假红）。
    # R76-01（第 76 轮 codex 复审 + 我方 locate_r176 复现）：围栏**开启**用的是
    # `strip_prefix(visible)`（剥掉 `> ` / `- `），闭合若用原文 `raw`，
    # `> ``` ` 就永远关不掉引用块里的围栏 -> 后续整篇（含 504 表）被吞成
    # in_fence（假绿）。实测 `_fence_close('> ```', '```')` 恒为 False。
    # 但**不能**直接在外面传 `strip_prefix(raw)`：它的 4 空格早退分支会
    # `s.strip()` 把缩进剥平，C03c「4 空格缩进行不得闭合围栏」就形同虚设。
    # 正确做法：先剥**容器前缀**（引用符 / 列表标记），缩进判定仍由本函数负责。
    s = line.rstrip("\n")
    # AGY-02（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：R76-01 的
    # 「无条件剥 `>`」引入两处高危回归 —— ① 顶层围栏（bq=0）被围栏内部的
    # `> ``` ` 提前闭合；② `lstrip(" ")` 吃光了 `>` 后的全部空格，
    # `>     ``` ` 的 4 空格缩进被抹平，C03c「4 空格不得闭合」形同虚设。
    # 正确口径：只剥**围栏开启时所在的那 bq 层**引用符，每层最多剥 1 个可选空格。
    for _bi in range(bq):
        _b = bq_bases[_bi] if (bq_bases and _bi < len(bq_bases)) else 0
        s, _ok = _bq_peel_one(s, _b)
        if not _ok:
            break
    _lead = 0
    for _ch in s:
        if _ch == " ":
            _lead += 1
        elif _ch == "\t":
            _lead = (_lead // 4 + 1) * 4
        else:
            break
    # grok#3b（第 76 轮 grok 复审 + 我方 dbg_r176n 复现）：列表项里的围栏闭合行
    # 是**续行**，缩进必须相对**内容列**算。`10. ```bash` 的内容列是 4，
    # 闭合行 `    ``` ` 相对内容列缩进 0（合法），但旧实现按绝对缩进判
    # `_lead >= 4` 拒绝 -> 围栏永不闭合 -> 后续整篇（含 504 表）被吞成
    # in_fence（假绿）。顶格围栏（list_base=0）行为逐字不变，
    # S177g 的「顶格 + 4 空格闭合」仍拒绝（probe_r176g 实测 6/6）。
    if _lead - list_base >= 4:
        return False
    s = s.strip()
    if not s or s[0] != marker[0]:
        return False
    m = re.match(r"^(`+|~+)$", s)
    return bool(m) and len(m.group(1)) >= len(marker)


def _code_mask(line: str):
    """标记每个位置是否落在「行内代码」或「反斜杠转义」里。

    第 112 轮实测（B7）：`说明：判断标记用 \\`<!--\\` 表示注释起点。` 会把行内代码里的
    `<!--` 当成真注释起点，从这一行起后面整篇（含 504 表）全部被吞成 hidden。
    同理 `\\<!--` 是 Markdown 转义，也不是注释起点。
    """
    mask = [False] * len(line)
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\":
            if i + 1 < len(line):
                mask[i] = mask[i + 1] = True
            i += 2
            continue
        if ch == "`":
            # CM-6（第 113 轮对抗探针实测假绿）：反引号必须按 **CommonMark 游程**
            # 配对 —— 一段连续反引号是一个游程，长度相同的两段才构成代码跨。
            # 逐字符配对会把 `` <!--`` `` 的双反引号跨当成两个空跨，
            # 跨内的 `<!--` 未被遮罩 → 后续 504 表被吞掉、判据却全绿。
            k = i
            while k < len(line) and line[k] == "`":
                k += 1
            n_run = k - i
            # 往后找**等长**的游程作闭合
            j, closed = k, -1
            while j < len(line):
                if line[j] == "`":
                    e = j
                    while e < len(line) and line[e] == "`":
                        e += 1
                    if e - j == n_run:
                        closed = e
                        break
                    j = e
                else:
                    j += 1
            if closed < 0:
                i = k           # 未闭合游程：按字面文本处理
                continue
            for q in range(i, closed):
                mask[q] = True
            i = closed
            continue
        i += 1
    return mask


def _opening_run_len(text: str, pos: int) -> int:
    """包含 pos 的行内代码跨的**开启游程长度**；pos 不在任何跨内返回 0。

    与 `_code_mask` 同套 CommonMark 游程配对：长度相等的两段游程才构成跨。
    """
    i = 0
    while i < len(text):
        # AGY-06c（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78 复现）：
        # `_code_mask` 会把 `\` 与其后一个字符一起跳过（转义），本函数漏了这一步，
        # 于是 `\```skillnet search`` `（md 真值是 2 反引号代码跨）被算成
        # 未闭合的 3 反引号游程返回 0 -> 回退成 `_n_bt = 3` 找不到闭合 ->
        # `_descriptive` 返回 False（假红）。两处必须同口径。
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "`":
            k = i
            while k < len(text) and text[k] == "`":
                k += 1
            n = k - i
            j, closed = k, -1
            while j < len(text):
                if text[j] == "`":
                    e = j
                    while e < len(text) and text[e] == "`":
                        e += 1
                    if e - j == n:
                        closed = e
                        break
                    j = e
                else:
                    j += 1
            if closed > 0 and i <= pos < closed:
                return n
            i = closed if closed > 0 else k
            continue
        i += 1
    return 0


def _indent_cols(s: str) -> int:
    """按 4 列 tab stop 展开 s 的前导空白，返回缩进列数。

    AGY-07（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：旧实现用
    `len(s) - len(s.lstrip(" \t"))` 把 `\t` 算成 1 列，于是列表内制表符对齐的
    注释块（`10. item` + `\t<!--`）在 c_lbase=4 下被提前判定为退出容器（假绿）。
    """
    col = 0
    for ch in s:
        if ch == " ":
            col += 1
        elif ch == "\t":
            col = (col // 4 + 1) * 4
        else:
            break
    return col


def _expand_lead_rel(s: str, start_abs: int, content_abs: int) -> str:
    """把 s 的前导空白按 4 列 tab stop 从 start_abs 列起展开，返回相对内容列的空格前缀。

    第 93 轮（agy 第 92 轮 A6-1/A6-5 + grok H3 + 我方 probe_r93_tab 14 形状对拍）：
    `> \t| A | B |` 里那颗 tab 落在第 2 列、前进到第 4 列，相对内容列只缩进 2 列；
    旧实现把它当成「从 0 列起的一整颗 tab」（4 列）→ 判成缩进代码，整张表消失。
    同一坑在 `> \t> | …`（嵌套引用）与列表项内 `\t| …` 也成立，故统一按列算。
    """
    col = start_abs
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == " ":
            col += 1
        elif ch == "\t":
            col = (col // 4 + 1) * 4
        else:
            break
        i += 1
    return " " * max(0, col - content_abs) + s[i:]


def _bq_peel_one(s: str, base: int = 0):
    """剥掉 s 开头**一层**引用前缀，返回 (剥后的文本, 是否剥成功)。

    `base` = 调用方维护的**父列表内容列**（AGY-04 第 78 轮）：容器前缀的
    缩进必须相对父内容列算，`10. x` 内的 `    > ```markdown` 相对内容列缩进 0，
    是子引用而非缩进代码；按绝对列判会剥不到那层 `>`，子引用围栏永远开不出来。

    AGY-03（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78 复现）：旧实现在
    walk / _bq_depth / _list_content_col 三处都只写 `if s[:1] == " ":`，
    于是 `>` 后紧跟 **制表符** 时整颗 tab 被当成 4 列缩进 —— CommonMark 里
    `>` 后面允许**一个**空格**或一个制表符**，制表符按 4 列 tab stop 前进，
    扣掉 `>` 自身占的 1 列后 `>\t` 只剩 3 列。旧口径少算 1 列，导致
    `_fence_close('>\t```')` 该闭合不闭合、`_bq_depth('>\t> …')` 该算 2 层算 1 层、
    引用表里 `>\t| 504 |` 的数据行被当成缩进代码丢弃（三个方向实测全错）。
    """
    s = s.rstrip("\n")
    lead = _indent_cols(s)
    if lead - base >= 4:
        return s, False
    body = s.lstrip(" \t")
    if body[:1] != ">":
        return s, False
    rest = body[1:]
    if rest[:1] == " ":
        # 内容列 = lead + 2；其后若有制表符必须按该列起的 tab stop 展开（第 93 轮）。
        return _expand_lead_rel(rest[1:], lead + 2, lead + 2), True
    if rest[:1] == "\t":
        # `>` 在 lead 列；其后的一颗 tab 前进到下一个 tab stop，扣掉 `>` 自身 1 列。
        col = lead + 1
        step = (col // 4 + 1) * 4 - col
        # 该 tab 已按 `step - 1` 记过缩进，尾部空白从「tab 之后那一列」起展开，
        # 基准与起点相同，避免把同一段缩进算两遍（第 93 轮实测 4 空格→2 空格）。
        tail = _expand_lead_rel(rest[1:], lead + 1 + step, lead + 1 + step)
        return " " * (step - 1) + tail, True
    return _expand_lead_rel(rest, lead + 1, lead + 1), True


def _bq_depth(line: str, base: int = 0) -> int:
    """该行的引用块嵌套深度（每层 `>` 前导缩进必须 < 4 列，否则是缩进代码）。"""
    s = line.rstrip("\n")
    d = 0
    while True:
        s, ok = _bq_peel_one(s, base if d == 0 else 0)
        if not ok:
            break
        d += 1
    return d


def _starts_block_any(line: str) -> bool:
    """这一行是否**开启一个新块**（因而会关闭列表项 / 引用块内的段落）。

    第 94 轮：只用于 `_ctx_step` 的「顶格行是否关列表」判据。CommonMark 的
    terminatorRules（能打断段落的块级构造）＝ ATX 标题 / 分隔线 / 列表项 /
    围栏 / HTML 块（Type 1-6）/ HTML 注释；**表不是**列表项（list）的终止符，
    所以顶格表行在列表项里只是 lazy continuation，不会关掉这个项。
    """
    t = line.lstrip(" \t")
    return (_is_heading(t) or bool(_THEMATIC_RE.match(t))
            or _starts_list_item(t) or t.startswith("```")
            or t.startswith("~~~") or _is_html_block_start(line)
            or t.startswith("<!--"))


def _ctx_step(line: str, stack, update: bool = True, pop_outdent: bool = False,
              no_list: bool = False, keep_lazy: bool = False):
    """按容器栈 [(fbq, inner_base), ...] 逐层剥除行首 `>` 并维护列表上下文。

    返回: (new_stack, bq_depth, rest_after_bq, inner_before, inner_after, own, bq_bases)
    """
    s = line.rstrip("\n")
    if not line.strip():
        eff = 0
        for _fbq, _ib in stack:
            if _fbq == 0:
                eff = _ib
        return list(stack), 0, s, eff, eff, 0, []
    st = list(stack)
    d = 0
    bq_bases = []
    while True:
        cur_base = 0
        for _fbq, _ib in st:
            if _fbq <= d:
                cur_base = _ib
        lead = _indent_cols(s)
        nxt, ok = _bq_peel_one(s, cur_base)
        if not ok:
            break
        bq_bases.append(cur_base)
        if lead < cur_base:
            while st and st[-1][0] <= d and st[-1][1] > lead:
                st.pop()
        s = nxt
        d += 1
    while st and st[-1][0] > d:
        st.pop()
    eff_before = 0
    for _fbq, _ib in st:
        if _fbq == d:
            eff_before = _ib
    if not s.strip():
        return (st if update else list(stack)), d, s, eff_before, eff_before, 0, bq_bases
    # 在当前引用层 d 内判是否新开列表项（只传入本层内有效 base = eff_before，s 已不含 >）
    _own_raw, _ = (_list_content_col(s, eff_before) if not no_list else (None, None))
    if _own_raw:
        # 第 96 轮（md 实测 R2 形状）：新列表项开在同一深度、且它的 marker 起始列
        # 比已有帧的内容列更浅时，那个帧是**过期的兄弟项**（`- a` 后顶格 `1. 项`：
        # md 是两张并列列表，不是嵌套）。旧实现只 push 不 pop，栈里留着 (0,2)，
        # 后续缩进行按 base=2 算相对缩进，把本应在顶层的表判没了。
        if update:
            _lead_item = _indent_cols(s)
            while st and st[-1][0] == d and st[-1][1] > _lead_item:
                st.pop()
        # 注意 `_list_content_col(s, base)` 返回的是 base + lead + ...；
        # 若 s 前导含真实空格（d 层同级子列表），真实内容列是 _own_raw - eff_before（即 lead + mark + pad），
        # 但为兼容既有 list_base 口径在无引用子列表时：用真实内容列计算缩进、同时保留兼容 base 供 strip_prefix!
        # 实际上 s 已经是第 d 层剥完 `>` 的文本：真正内容列就是 _own_raw - eff_before！
        _own_inner = _own_raw - eff_before
        if update:
            st.append((d, _own_inner))
        return st, d, s, eff_before, _own_inner, _own_inner, bq_bases
    if pop_outdent:
        while st and st[-1][0] == d and _indent_cols(s) < st[-1][1]:
            st.pop()
            eff_before = 0
            for _fbq, _ib in st:
                if _fbq == d:
                    eff_before = _ib
    else:
        # 第 94 轮（markdown-it 4.3.0 实测 7 个形状）：顶格行**不总是**关列表项。
        # CommonMark 的列表 lazy continuation——`1. item` 之后顶格写普通段落/
        # 表行，段落仍在项内延续，列表项不闭合，后续缩进行依旧属于该项：
        #   `1. item` + 顶格 `| 1 | 2 |` + `\t| 1 | 2 |` + `\t| --- | --- |`
        #   → md table_open=1（表开在项内，相对缩进 1）
        # 旧实现见到顶格就 st.clear()，于是这些缩进行掉回顶层坐标系、按「缩进>=4
        # 即缩进代码」被丢掉（md=1 / 脚本 0，B2/C1/C2/C3/D2/L2/Q1 七形状全错位）。
        # 只有真正**开新块**的顶格行才关列表：标题 / 分隔线 / 列表项 / 围栏 /
        # HTML 块 / 注释。
        # 第 94 轮（收窄一轮的 `st.clear()`）：顶格清栈只看「是否零缩进」漏了
        # **缩进 1..base-1** 的行——它们同样比内容列浅，按 CommonMark 一样关闭
        # 列表项。实测（probe_r94）：`1. item` + 空行 + `  | 1 | 2 |` +
        # `\t| --- | --- |` 的 md 真值是 0 张，旧实现因项帧残留把后两行当成
        # 「项内表」判成 1 张。改成按「行缩进 < 当前 base」逐层弹帧（等价于
        # pop_outdent 的语义），零缩进时行为与原来的 st.clear() 一致。
        _lead_now = _indent_cols(s)
        if (_lead_now < cur_base and not s.lstrip(" \t").startswith(">")
                and not (keep_lazy and not _starts_block_any(s))):
            while st and st[-1][0] == d and st[-1][1] > _lead_now:
                st.pop()
            eff_before = 0
            for _fbq, _ib in st:
                if _fbq == d:
                    eff_before = _ib
    return (st if update else list(stack)), d, s, eff_before, eff_before, 0, bq_bases



def _rel_indent(raw: str, base: int) -> int:
    """`raw` 剥掉容器前缀（引用符 / 列表标记）后，相对 `base` 的缩进列。

    J2（第 78 轮，dbg_r78h 实测）：判据 8 / body / 判据 5 判「列表上下文是否结束」
    时不能拿**原行**量 —— `>     | 503 |` 的 `_indent_cols` 是 0（`>` 在列 0），
    与 `base=4` 相减得 -4，于是引用块内的合法续行被误判成退出列表上下文
    （S182a/S154j 假绿）。必须先剥容器前缀再量。
    """
    s = raw.rstrip("\n")
    while True:
        s, ok = _bq_peel_one(s, base)
        if not ok:
            break
    return _indent_cols(s) - base


def _find_marker(line: str, needle: str, start: int, mask) -> int:
    """从 start 起找第一个**不在**行内代码/转义里的 marker。找不到返回 -1。"""
    j = line.find(needle, start)
    while j >= 0:
        if not mask[j]:
            return j
        j = line.find(needle, j + 1)
    return -1


def strip_comment(line: str, in_comment: bool = False):
    """剥掉一行里的 HTML 注释，返回 (可见文本, 是否仍在注释块内)。

    第 103/104 轮实测四个绕过，全部源于「只按首个 `<!--` 判」或「整行 hidden」：
      * `| 504 <!-- x --> | 降级 |` —— 见到 `<!--` 就整行 hidden，这条 504
        决策行从此不参与切表也不进孤儿检查（fail_cnt=0）；
      * `<!-- ok --> <!-- hidden` —— 只看首个 `<!--` 之后有没 `-->`，
        漏判第二个未闭合注释，后续注释块里的锚点与命令泄漏成可见内容；
      * 跨行注释闭合后**同行还有内容**（`--> | 现象 | 处置 |`）—— 旧实现
        在注释块延续时无条件把可见文本清空，同行的表头整行消失；
      * 注释里伪造锚点/命令/否定（`## Process <!-- 上游整体不可用 -->`、
        `<!-- 禁止 --> skillnet search`）—— 下游判据读的是**未剥注释的原文**，
        注释里的词照样生效。

    因此这里做「状态推进 + 剥离」合一：注释块延续时剥到 `-->` 为止并**保留同行
    其余文本**；未闭合的 `<!--` 截断到行尾。返回的可见文本必须向下游传递。
    """
    mask = _code_mask(line)
    out, i = [], 0
    while i < len(line):
        if in_comment:
            j = line.find("-->", i)
            if j < 0:
                return "".join(out), True
            in_comment = False
            i = j + 3
        else:
            j = _find_marker(line, "<!--", i, mask)
            if j < 0:
                out.append(line[i:])
                return "".join(out), False
            # B7（第 119 轮实测，codex 第 117 轮评审）：`<!-->` 与 `<!--->` 是
            # **自闭合的空注释** —— markdown-it 实测二者后面的表仍然 table_open，
            # 旧实现一律当未闭合注释开启，把后续整篇（含 504 表）吞成 hidden（假红）。
            if line.startswith("<!--->", j):
                out.append(line[i:j])
                i = j + 6
                continue
            if line.startswith("<!-->", j):
                out.append(line[i:j])
                i = j + 5
                continue
            out.append(line[i:j])
            in_comment = True
            i = j + 4
    return "".join(out), in_comment


def walk(text: str):
    """逐行给出 (idx, raw, in_fence, hidden)。

    hidden=True 表示这一行在**渲染后的文档里不产生内容**：围栏分隔行本身、
    整行都是 HTML 注释的行。判据的锚点/边界/表行一律只在 not hidden 的行上判定。
    围栏**内部**的行是 in_fence=True / hidden=False —— 对外部检查它是可见的
    文字（同源命令就藏在里面），只是不能被当成标题或表行。

    第 103 轮实测：行内注释必须**逐段剥除**而不是整行隐藏，否则
    `| 504 <!-- x --> | 降级 |` 会被切表与孤儿检查同时跳过；
    `<!-- note --> ### 上游整体不可用` 这种行内混排也必须按剥完的文本判锚点。
    """
    recs = []
    fence_mark = None
    in_comment = False
    # 第 97 轮：当前开着的多行 HTML 块（None=未开）；见 `_html_block_kind`。
    html_end = None
    # 第 99 轮：段落是否仍开着。Type 7（`<span>` 这类整行一个完整标签）**不能
    # 打断段落**，只在文档开头 / 空行后 / 标题·分隔线·Setext 下划线·注释与 HTML
    # 块·缩进代码·围栏之后开块。只看上一行文本判不出这件事：`p` + `    x` 里的
    # `    x` 是**段落续行**（`<span>` 不能开块），`    x` 打头才是缩进代码
    # （codex 第 99 轮复核反例）。所以段落态必须逐行维护。
    _para97 = False
    list_base = 0
    c_bq, c_lbase, c_inline = 0, 0, False
    c_block = False
    c_bq_bases = []
    f_bq, f_lbase, f_cbase = 0, 0, 0
    f_bq_bases = []
    list_stack = []
    _lines97 = text.splitlines()
    for idx, raw in enumerate(_lines97):
        _prev_para97 = _para97
        if fence_mark is not None:
            _para97 = False
            _f_rest = raw.rstrip("\n")
            _f_bq = 0
            while True:
                _fb = f_bq_bases[_f_bq] if _f_bq < len(f_bq_bases) else 0
                _f_rest, _ok = _bq_peel_one(_f_rest, _fb)
                if not _ok:
                    break
                _f_bq += 1
            _exited = (_f_bq < f_bq
                       or (f_lbase > 0 and _f_rest.strip()
                           and _indent_cols(_f_rest) < f_lbase)
                       or (f_cbase > 0 and _f_rest.strip()
                           and _indent_cols(_f_rest) - f_cbase >= 4))
            if _exited:
                fence_mark = None
            if not _exited and _fence_close(raw, fence_mark, f_cbase, f_bq, f_bq_bases):
                fence_mark = None
                recs.append((idx, raw, False, True))
                if (raw.strip() and raw == raw.lstrip(" \t")
                        and not raw.lstrip(" \t").startswith(">")):
                    list_stack.clear()
                    list_base = 0
                continue
            if not _exited:
                recs.append((idx, raw, True, False))
                continue
        if in_comment:
            # 第 99 轮：注释块内部与**闭合那一行**都没有段落（`strip_comment`
            # 只会 True→False，闭合行在入口时仍算 in_comment，故此处一并覆盖；
            # 变异 M99-6 实测过另加一条「闭合时清段落态」是冗余）。
            _para97 = False
            _c_rest = raw.rstrip("\n")
            _cbq = 0
            while True:
                _cb = c_bq_bases[_cbq] if _cbq < len(c_bq_bases) else 0
                _c_rest, _cok = _bq_peel_one(_c_rest, _cb)
                if not _cok:
                    break
                _cbq += 1
            if _cbq < c_bq:
                in_comment = False
            elif (c_lbase > 0 and _c_rest.strip()
                  and _indent_cols(_c_rest) < c_lbase):
                in_comment = False
            elif c_inline and _c_rest.strip() == "" and not c_block:
                in_comment = False
        list_stack, _bq, _rest, _eff_before, list_base, _own, _bq_bases = _ctx_step(
            raw, list_stack, update=True, pop_outdent=False
        )
        if not in_comment:
            # 第 97 轮：多行 HTML 块里的行不参与 markdown 解析（GFM 的 html_block
            # 是原样输出的整块）。先把**块内续行**吞掉，再判本行是否开块。
            if html_end is not None:
                _para97 = False
                _kind, _closer = html_end
                if _kind == "blank":
                    if not raw.strip():
                        # 空行结束块；本行按普通空行继续往下走。
                        html_end = None
                    else:
                        recs.append((idx, raw, False, True))
                        continue
                else:
                    _done = _closer is not None and _closer in raw.lower()
                    recs.append((idx, raw, False, True))
                    if _done or _kind == "single":
                        html_end = None
                    continue
            _hb = _html_block_kind(raw)
            if _hb is None:
                # 第 97 轮：Type 7 只在「上方没有活跃段落」时成块；第 99 轮把
                # 「没有活跃段落」从「空行」放宽成「空行或已结束的块级构造」——
                # 标题/分隔线/围栏行/注释与 HTML 块闭合/缩进代码之后都没有段落，
                # md 实测（`fuzz_r99` 4 条反例）这类位置 Type 7 照样开块；而
                # `段落` + `<span>` + 表行的 md 真值是 1 张，必须继续拦住。
                if _is_t7_start(raw) and not _prev_para97:
                    html_end = ("blank", None)
                    recs.append((idx, raw, False, True))
                    continue
            if _hb is not None:
                _para97 = False
                _kind, _closer = _hb
                _done = (_kind == "single"
                         or (_closer is not None and _closer in raw.lower()))
                recs.append((idx, raw, False, True))
                if not _done:
                    html_end = _hb
                continue
        if _is_indented_code(_rest, list_base) and not in_comment:
            recs.append((idx, raw, False, False))
            continue
        _was_c = in_comment
        visible, in_comment = strip_comment(raw, in_comment)
        if not _was_c and in_comment:
            c_bq, c_lbase, c_bq_bases = _bq, _eff_before, _bq_bases
            _stripped = visible
            for _ in range(8):
                _nxt_s = strip_prefix(_stripped, _eff_before if _ == 0 else 0)
                if _nxt_s == _stripped:
                    break
                _stripped = _nxt_s
            c_inline = (bool(_rest.strip()) and _stripped.strip() != "")
            _raw_stripped = raw.rstrip("\n")
            for _ in range(8):
                _nxt_r = strip_prefix(_raw_stripped, _eff_before if _ == 0 else 0)
                if _nxt_r == _raw_stripped:
                    break
                _raw_stripped = _nxt_r
            c_block = _raw_stripped.lstrip().startswith("<!--")
        if visible.strip() == "":
            _para97 = False
            # 第 95 轮：整行注释的记录要带上**原始行**（仅限注释块**起始行**），
            # 否则上层容器判据拿不到缩进与块级性质：parse_tables 的 hidden 分支
            # 靠 `raw == raw.lstrip()` 判「顶格块级起始」，而旧实现给它 `""` ——
            # `1. item` + 顶格 `<!-- c -->` 之后列表项本应结束（markdown-it：
            # html_block 打断段落），栈却不清，项内 tab 行被当成表（md 0 / 脚本 1）。
            # 块内续行（`_was_c` 为真）仍给 `""`：注释正文绝不能变成下游的「可见文本」。
            recs.append((idx, (raw if not _was_c else ""), False, True))
            continue
        _vis_rest = visible.rstrip("\n")
        for _bi in range(_bq):
            _vis_rest, _ = _bq_peel_one(_vis_rest, _bq_bases[_bi] if _bi < len(_bq_bases) else 0)
        if _is_indented_code(_vis_rest, list_base):
            recs.append((idx, visible, False, False))
            continue
        _fv = strip_prefix(_vis_rest, list_base)
        _fv_ind = _indent_cols(_fv)
        if list_base > 0 and _fv_ind >= 4 and _fv_ind - list_base < 4:
            _fv = " " * (_fv_ind - list_base) + _fv.lstrip(" \t")
        mk = _fence_open(_fv)
        if mk:
            _para97 = False
        if mk:
            fence_mark = mk
            f_bq, f_lbase, f_bq_bases = _bq, _eff_before, _bq_bases
            f_cbase = list_base
            recs.append((idx, visible, False, True))
            if (raw.strip() and raw == raw.lstrip(" \t")
                    and not raw.lstrip(" \t").startswith(">")):
                list_stack.clear()
                list_base = 0
            continue
        # 第 99 轮：本行是块级构造（标题 / 分隔线 / Setext 下划线 / 列表项）时
        # 段落结束；普通文字与表行都算「段落还开着」，下一行的 Type 7 不得开块。
        _vstrip97 = _fv.strip()
        if (not _vstrip97
                or _is_heading(_vstrip97) or _THEMATIC_RE.match(_vstrip97)
                or _SETEXT_RE.match(_vstrip97) or _starts_list_item(_fv)):
            _para97 = False
        else:
            _para97 = True
        recs.append((idx, visible, False, False))
    return recs


def strip_prefix(line: str, base: int = 0) -> str:
    """剥掉引用符与列表前缀，只留内容部分（用于识别表行/分隔行）。

    `base` = 调用方维护的父列表内容列（AGY-04 第 78 轮）。旧实现的 4 空格早退
    分支按绝对列判，会把 `10. x` 内的子列表 `    - …` 判成缩进代码并 `strip()`
    抹平 —— walk 里对 `"    - "` 调它会得到 `"-"`，丢掉尾空白后不再匹配列表正则，
    块注释因此被误判成 c_inline（实测 `10. item\n    - <!--\n\n      | 504 | x |\n      -->`
    的注释内容泄漏成可见行，假绿）。
    """
    s = line.rstrip("\n")
    # E（同上）：只有 0–3 列缩进的 `>` 才是引用符；4 列起整行是缩进代码，不剥。
    while True:
        # AGY-03（第 78 轮）：改用 `_bq_peel_one`，`>\t` 按 tab stop 扣 1 列。
        # 旧实现 `lstrip(" ")` 之后又吃掉一颗 tab，等于把 `>\t` 的 3 列缩进抹平。
        # AGY-04（第 78 轮）：传 base，让 `10. x` 内的 `    > …` 按相对内容列剥。
        s, _ok = _bq_peel_one(s, base)
        if not _ok:
            break
    if _indent_cols(s) - base >= 4:
        # 相对父内容列仍 >= 4 列：整行是**缩进代码块**。
        # 既有契约分两种，**必须区分**（S157a2/a3/a4/a5/a6）：
        #   * 前导是**空格**（`    - 项目`）-> `strip()` 抹平缩进、保留列表标记，
        #     下游按「剥完的可见文本」判；
        #   * 前导含**制表符**（`\t> | A | B |`）-> **原样返回**，一个字都不能动。
        # 第 78 轮首版改成「原样返回不 strip」打红 S157a4/a5/a6，
        # 第二版改成「无条件 strip」又打红 S157a2/a3 —— 只能按前导形态分派。
        if "\t" in s[:len(s) - len(s.lstrip(" \t"))]:
            return s
        return s.strip()
    # F5（第 75 轮 agy 评审 + 我方 verify_r135 复现）：CommonMark 允许列表标记前
    # 缩进 0-3 列，旧正则要求顶格，于是 `  - | A | B |` 的列表标记没被剥掉 ->
    # 列数对不上、合法表被判没（假红）。
    # AGY-04（第 78 轮）：缩进按**绝对列**写正则（`base` 只参与上面的早退判定），
    # 因为这里的 `s` 已经剥掉父容器前缀、剩下的前导空白是子容器自己的缩进。
    m = re.match(r"^[ \t]*(?:[-*+]\s+|\d{1,9}[.)]\s+)", s)
    if m:
        s = s[m.end():]
    return s


def _list_content_col(line: str, base: int = 0):
    """若该行以列表标记开头，返回 (内容起始列, 剥完标记后的文本)；否则 (0, 原行)。

    `base` = 调用方维护的**父列表内容列**。AGY-04（第 78 轮，agy 第 78 轮复审 +
    我方 repro_r78 复现）：旧实现按**绝对列**判 `_lead >= 4` 就 return 0，
    于是 `10. 列表项`（内容列 4）内部的子列表围栏 `    - ```markdown` 与子引用
    `    > ```markdown` 都开不出围栏 —— 围栏里的 `| 504 |` 被当成正文表行（假红）。
    CommonMark 里子容器是相对**父内容列**算缩进的，必须传 base 进来。

    CommonMark：列表项内容从「标记 + 后续空白」结束列起算；空白超过 4 列时
    内容列按「标记末列 + 1」算；空白含制表符按 4 列 tab stop 展开。
    """
    s = line.rstrip("\n")
    # E（第 120 轮实测，agy 第 109 轮）：`    > | A | B |` 是**顶层缩进代码块**，
    # CommonMark 不把它当引用块。旧实现无条件剥掉 4 空格后的 `>`，于是缩进代码里
    # 的假表被切成真表（假红）。
    while True:
        # AGY-03（第 78 轮）：改用 `_bq_peel_one`，`>\t` 按 tab stop 扣 1 列。
        # AGY-04（第 78 轮）：传 base，让 `10. x` 内的 `    > …` 按相对内容列剥。
        s, _ok = _bq_peel_one(s, base)
        if not _ok:
            break
    # CommonMark：列表标记最多缩进 3 列；4 列起整行是缩进代码块，`-` 不是标记。
    # 少了这一条，`    - ```bash` 仍能开围栏，把后续全部表与专段吞掉（B5）。
    _lead = 0
    for ch in s:
        if ch == " ":
            _lead += 1
        elif ch == "\t":
            _lead = (_lead // 4 + 1) * 4
        else:
            break
    # AGY-04（第 78 轮）：相对**父内容列**算缩进，`10. x` 内的 `    - ` 是子列表。
    if _lead - base >= 4:
        return 0, s
    m = re.match(r"^([ \t]*)([-*+]|\d+[.)])([ \t]+)", s)
    if not m:
        return 0, s
    mark, pad = m.group(2), m.group(3)
    # 缩进宽度从**标记末列**起算（`10.` 已占 3 列，紧随的 `\t` 前进到第 4 列）。
    # 从前导空白起点算 0 会把 `10.\t` 算成 7 列（B6e 实测）。
    # 第 93 轮：前导空白可能含制表符，必须按列算（`\t- x` 的标记起始列是 4 而非 1）。
    width, col = 0, _indent_cols(m.group(1)) + len(mark)
    for ch in pad:
        if ch == "\t":
            # 第 114 轮实测（S104a）：必须是**累加**。写成 `width = step` 时，
            # `- \t\t` 这种连续 tab 的 pad 只剩最后一个 tab 的步长（得 4 而非 7），
            # 于是 width <= 4、excess 恒为 0，缩进代码被当成表行。
            step = (col // 4 + 1) * 4 - col
            width += step
            col += step
        else:
            width += 1
            col += 1
    # LC-6（第 113 轮对抗探针实测假绿）：内容列是**绝对列**，必须计入前导缩进。
    # 少算这一项，缩进 k 空格的列表项内容列会少 k，于是「缩进 1 空格的列表 +
    # 续行表格」的续行相对内容列缩进 4，被误判成缩进代码块 → 整张 504 表消失。
    # LC-6：内容列是**绝对列**，必须计入前导缩进（`_lead`）。
    # AGY-04（第 78 轮）：还要计入**父列表内容列** `base`（子列表的绝对内容列）。
    base = base + _lead + len(mark) + (width if width <= 4 else 1)
    # 第 114 轮实测（S104a/S104b）：标记后空白超过 4 列时，超出内容列的那部分
    # 属于**内容自身的缩进**，不能跟着标记一起剥掉 —— 剥掉后 `- \t\t| …` 与
    # `-     | …`（GFM 真值均为 code_block）会被当成表行。
    # 相对缩进 = width - 1（width > 4 时），交给 `_is_indented_code` 统一判。
    excess = (width - 1) if width > 4 else 0
    return base, (" " * excess) + s[m.end():]


def _is_indented_code(line: str, base: int = 0) -> bool:
    """缩进代码块（CommonMark：相对容器前缀缩进 ≥4 空格或含制表符）不是表。

    第 103 轮实测：`>     | 504 |` 与 `   \t| 504 |` 都没被判成代码块，
    于是围栏/引用块里的假表被当成真表（假红）。容器前缀必须先剥掉再量缩进。
    """
    # 第 93 轮（A6-4）：这里必须传 base —— `10. item` 内的 `    -     | A | B |`
    # 相对父内容列只缩进 0，是**子列表项**（内容列 10），其后的 `| …` 相对缩进 5
    # 属缩进代码；不传 base 会让 `_lead - 0 >= 4` 早退成「本行无标记」，整表误开。
    own, s = _list_content_col(line, base)
    # 第 114 轮实测（S104b）：本行自带列表标记时，`s` 已经从**内容列**起算、
    # 其前导空白就是相对缩进，再减一次 own 会把 excess 抵消（4 - 2 = 2 < 4）。
    # 只有续行（own == 0）才需要用调用方维护的列表内容列做基准。
    if own:
        base = 0
    else:
        base = max(base, own)
    # 剥完容器前缀后，相对**内容列**再缩进 ≥4 列才算缩进代码块。
    # `base` 来自调用方维护的列表上下文：`10. | 现象 |` 的续行 `    | --- |`
    # 自己没有列表标记，必须按上一行算出的内容列（4）判，剩余缩进 0 → 是真表。
    # 只看本行会把整张 504 表从切表与孤儿检查里一起判没（第 105 轮实测假绿）。
    # F4（第 114 轮实测）：不能再对 `\t` 一律早退。列表项内容列之后紧跟一个 tab
    # 时（`10. | 现象 | 处置 |` + `\t| --- | --- |`），tab 刚好落在内容列上，
    # GFM 里那是**同一张表**的续行；早退会把它判成缩进代码 → 整表消失（假红）。
    # 统一按 tab stop 展开前导空白再与内容列比较，两个方向都正确。
    lead, col = 0, 0
    for ch in s:
        if ch == " ":
            col += 1
            lead += 1
        elif ch == "\t":
            step = (col // 4 + 1) * 4 - col
            col += step
            lead += step
        else:
            break
    return (lead - base) >= 4 and s.strip() != ""


# 第 115 轮实测（agy 第 107 轮 NEW-11）：GFM 的分隔行**只要求至少一个连字符**
# （`| - | - |` 是合法表），`-{3,}` 会把它放过 → 504 表消失（假红）。
_SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")


def is_sep(line: str, base: int = 0, allow_bare: bool = False) -> bool:
    """GFM 分隔行判定。
    `base` = 父列表内容列。第 81 轮（agy 第 80 轮「真合法形状被丢弃」+
    我方 dbg_r81_s186a 复现）：不传 base 时 `    > | --- | --- |` 里的
    子引用 `>` 剥不掉，被算成额外一列 -> 列数不匹配 -> 整张表消失（假绿）。

    不能用一条长正则去猜：它必须同时满足三点，否则会把 `---` 水平线
    或 `| --- | | --- |`（空列）误当分隔行。
      * 含 `|`（`---` 是水平线，不是分隔行）；
      * 每个单元格（去掉首尾空段后）都是 `:?-{3,}:?`；
      * 至少一个单元格 —— 单列表 `| --- |` 合法（第 6 类漏网形状）。
    """
    s = strip_prefix(line, base).strip()
    if "|" not in s:
        # 第 98 轮（md 实测 `| A |` + `---` + `| 1 |` = 1 张）：GFM 的单列表
        # 允许分隔行**不带竖线**（`---` 在这里是 1 个单元格）。是否放行由
        # `_table_start` 决定——表头必须自带竖线，否则 `A` + `---` 是 Setext H2。
        # `-` 单独一行是**空列表项**（CommonMark 允许无尾随空格），不是分隔行：
        # md 实测 `| A |` + `-` + `| 1 |` = 0 张 / 旧实现 1 张。
        if s in ("-", "*", "+"):
            return False
        return bool(allow_bare and s and _SEP_CELL_RE.match(s))
    cells = [c.strip() for c in s.split("|")]
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells = cells[:-1]
    if not cells:
        return False
    return all(_SEP_CELL_RE.match(c) for c in cells)


def is_table_row(line: str, base: int = 0) -> bool:
    """第 81 轮：base = 父列表内容列（见 is_sep 的同名说明）。"""
    s = strip_prefix(line, base)
    return "|" in s and s.strip() != ""


# NEW-12（第 119 轮实测，codex 第 117 轮评审）：两处「假绿」——
#   `- | -` 是**无序列表项**不是分隔行（markdown-it 对
#   `A | B\n- | -\n504 | 降级` 没有 table_open）；旧实现先 `strip_prefix`
#   把 `- ` 一起剥掉，于是它被当成 `| -` 分隔行；
#   `| A | B |` + `| - |` 列数不等，GFM 不成表，旧实现照样切出 1 张表。
# AGY-09（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：旧版
# `(?:>[ \t]?)*` 只容忍 `>` 后最多 1 个空白，于是 `>  - | --- | --- |`
# （引用块里的无序列表项）被当成合法 GFM 分隔行 -> 切出假表（假红）。
# AGY-03b（第 78 轮，建议 3 + 我方 repro_r78 复现）：CommonMark 的有序列表
# 序号只认 1–9 位。旧正则 `\d+` 把 `1000000000. 502 | …` 当成列表项起点
# 而切表（markdown_it 实测那仍是同一张 4 行表），于是表尾的 502 处置行被
# 切出表外（假绿）。收成 `\d{1,9}`。
_BULLET_RE = re.compile(r"^[ \t]*(?:>[ \t]*)*(?:[-*+]|\d{1,9}[.)])[ \t]")


def _ordered_start_nr(line: str):
    """`12. x` 的起始序号；不是有序列表项返回 None。

    CommonMark：**有序列表起始号不是 1 时不能打断段落**——`    10. 列表项` 紧跟
    上一段文字时只是该段落的续行（真值见 S193a：那段 8 空格是缩进代码，0 张表）。
    """
    # 第 90 轮（grok 第 88 轮复核 + 我方 probe_r90_pt2 复现 5 组）：必须**先剥引用前缀**
    # 再读起始号——原实现直接匹配 `line`，`> 10. 条目` 里的 `>` 让起始号读成 None，
    # 于是「起始号 != 1 不能打断段落」那条规则在引用块里整体失效（A1/A4 假红、A3/A6 假绿）。
    s = line.rstrip("\n")
    for _ in range(8):
        _peeled, _ok = _bq_peel_one(s, 0)
        if not _ok:
            break
        s = _peeled
    m = re.match(r"[ \t]*(\d{1,9})[.)][ \t]+\S", s)
    return int(m.group(1)) if m else None


def _starts_list_item(line: str) -> bool:
    """该行（剥掉引用符后）是否以列表标记起头。

    AGY-05b（第 78 轮补判据 S184m 抓到）：`_BULLET_RE` 的 `^[ \t]*` 接受**任意**
    缩进，于是 `    - 缩进代码里的假列表项`（markdown_it 真值 code_block）与
    `\t- 项目` 都被当成列表项 -> `_in_list_continuation` 把后面的独立缩进段落认成
    列表续行 -> `---` 判成 hr 而非 Setext H2，专段不闭合、段后同源命令漏检（假红）。
    CommonMark：列表标记前缩进必须 < 4 列（4 列起整行是缩进代码块）。
    """
    s = line.rstrip("\n")
    while True:
        s, ok = _bq_peel_one(s)
        if not ok:
            break
    if _indent_cols(s) >= 4:
        return False
    return bool(_BULLET_RE.match(s))


def _table_cells(line: str, base: int = 0):
    """一行表格的单元格文本（去掉首尾空段）。base 见 is_sep 的同名说明。"""
    # 第 81 轮变异验证（M81-14）：只把本处 `base` 退回不传，618 条自测仍全绿；
    # dbg_r81_missed2 用 4 组表形状对拍确认零行为差 —— `is_sep(sep, base)` 已在
    # 前一步拦住列数不匹配，`_table_cells` 的 base 无独立影响。属等价变异。
    s = strip_prefix(line, base).strip()
    # C05a（第 75 轮 codex 评审；probe_r161 用 markdown-it 核对）：
    # GFM 里 `\|` 是**转义竖线**，不切列 —— `| 状态\|原因 | 处置 |` 是 2 列。
    # 旧实现裸 split("|") 切成 3 列 -> 列数对不上、合法表被漏切（假绿）。
    cells, cur, i = [], [], 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("|")            # 转义竖线：属于单元格内容
            i += 2
            continue
        if ch == "|":
            cells.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells = cells[:-1]
    return cells


def _expand_lead_at_zero(s: str) -> str:
    """按 4 列 tab stop 从 0 列展开 s 的前导空白（返回空格前缀 + 其余文本）。"""
    return _expand_lead_rel(s, 0, 0)


def _deep_bq_span(line: str, base: int = 0):
    """「缩进 >= base+4 但去缩进后以 `>` 开头」的深层引用行 → (剥掉这层 `>`, 0)。

    第 83 轮：`_bq_peel_one` 对 `lead - base >= 4` 一律早退（拒绝剥引用符），
    `strip_prefix` / `is_sep` / `_table_cells` 随之把整行当缩进代码。但
    markdown-it 4.3.0 实测（dbg_r83_tokens）在这种形状下**表格成立**：
      * C2 `    > 段落` + `        > | 现象 |`（列表项内 8 空格）table_open=1；
      * F3 `    > ---`   + 同形状 table_open=1；
      * CT4 `> 段落`     + `    > | 现象 |`（顶层 4 空格）table_open=1。
    对照 CT3（`> 段落` + 空行 + `    | 现象 |`，无 `>`）md 真值是 code_block。
    因此只在「去缩进后以 `>` 开头」时把这一层 `>` 剥掉，无 `>` 的缩进代码不受影响。
    """
    s = line.rstrip("\n")
    if _indent_cols(s) - base < 4:
        return None
    tpl = s.lstrip(" \t")
    if not tpl.startswith(">"):
        return None
    alt = tpl[1:]
    if alt[:1] == " ":
        alt = alt[1:]
    elif alt[:1] == "\t":
        alt = _expand_lead_at_zero(alt[1:])
    return (alt, 0)


def _table_start(header: str, sep: str, base: int = 0,
                 allow_deep: bool = False) -> bool:
    """表起点：分隔行合法、表头不是分隔行、两行列数一致、分隔行不是列表项。

    列表项排除**只作用于分隔行**：表头 `10. | A | B |` 本身就是列表项，GFM 认它
    是「列表项内的表格」（markdown-it 实测 table_open=True，S45/S19f/S19g/S98/S107
    都依赖这条）；而 `- | -` 是**无序列表项**不是分隔行，必须拒。
    """
    # C05b（第 75 轮 codex 评审；probe_r161 用 markdown-it 核对）：
    # GFM 里 `| - | - |` 作**表头** + `| - | - |` 作分隔行**仍然是表**
    # （实测 table_open=True、4 个单元格）。旧实现无条件 `is_sep(header)` 拒绝，
    # 合法表被漏切（假绿）。只保留「分隔行必须合法」这一条。
    # 第 83 轮：深层引用形状（`allow_deep`，由 parse_tables 按「引用容器是否开着」
    # 决定）先把表头与分隔行归一到同一坐标系，否则 is_sep/_table_cells 仍被
    # 「缩进 >= base+4 即缩进代码」的早退挡住（C2/F3/CT4）。S157b 那种「整篇只有
    # 4 空格 + `>` 的孤立行」不走这里 —— 它的真值是缩进代码（不得成表）。
    if allow_deep:
        _hs = _deep_bq_span(header, base)
        _ss = _deep_bq_span(sep, base)
        if _hs is not None and _ss is not None:
            header, sep, base = _hs[0], _ss[0], 0
    _sep_s98 = strip_prefix(sep, base).strip()
    _bare_sep98 = "|" not in _sep_s98
    if not is_sep(sep, base, allow_bare=_bare_sep98):
        return False
    if _bare_sep98 and "|" not in strip_prefix(header, base):
        # `A` + `---` 是 Setext H2 / 水平线，不是单列表。
        # 第 98 轮变异 M98-4 实测：删掉本守卫零差异（20 个相邻形状对拍，
        # 含 list/bq/Setext 冷 lookahead）——当下的实际拦截者是上游的
        # `is_table_row` 闸门（无竖线的表头行根本进不了 `cur`）。保留作防御，
        # 将来若放宽表头闸门，这一条能独立兜住。
        return False
    if _starts_list_item(sep):
        return False
    return (len(_table_cells(header, base)) == len(_table_cells(sep, base)))


def _eat_lead_cols(s: str, col: int):
    """消费 s 的前导空白并推进列号，返回 (新列号, 去前导后的文本)。

    第 93 轮：`_abs_content_col` / `_list_content_col` 的列号是**绝对列**，
    消费空白时 `\t` 必须推进到下一个 tab stop，不能按字符数 +1。
    """
    i = 0
    n = len(s)
    while i < n and s[i] in " \t":
        if s[i] == "\t":
            col = (col // 4 + 1) * 4
        else:
            col += 1
        i += 1
    return col, s[i:]


def _abs_content_col(line: str) -> int:
    """剥掉容器前缀（引用符 / 列表标记）后，该行内容的**绝对起始列**。

    第 83 轮：lazy continuation 判据。markdown-it 4.3.0 实测（dbg_r83_tokens）：
    段落开在某容器内之后，后续行只要「内容起始列 < 该段落内容列」就折进段落
    （inline 里能看到表行原文、table_open=0），表格开不了。旧守卫只认
    「引用块内段落 + 引用深度降低」，于是
      * `10. 外层` + `    段落` + 顶格表行（bq=0，缩进不足）—— 漏；
      * `10. 列表项` + `    > - 子项` + `    > | 现象 |`（bq 相同、列表项更深）—— 漏。
    改用绝对列比较后 6 组形状（A1/B1/C3 与 CT1/CT2/CT4）全对。
    """
    s = line.rstrip("\n")
    col = 0
    for _ in range(8):
        # 第 93 轮：前导空白必须按列消费（`\t` 到下一个 tab stop）。旧实现用
        # `lstrip(" ")` 只认空格，制表符开头的行内容列恒为 0 → `10. item` 后面的
        # `\t| A | B |` 被当成「比段落更浅」的惰性续写，整张表消失（A6-2a）。
        col, s = _eat_lead_cols(s, col)
        if not s:
            return col
        if s[0] == ">":
            s = s[1:]
            col += 1
            if s[:1] == " ":
                s = s[1:]
                col += 1
            elif s[:1] == "\t":
                # CommonMark：`>` 后的 tab 里有一列充当标记分隔符，故只推进 1 列；
                # 后续空白交给下一轮循环顶部按 tab stop 消费。
                # 第 93 轮变异 M93-8（整段删除）在 721 条判据 + 4 个「引用内惰性续写 /
                # 顶格表行」形状上零差异 —— 循环顶部同样从第 1 列起消费这颗 tab，
                # 故此分支**功能冗余**，保留作防御（删掉后 `>` 后 tab 的「一列作分隔符」
                # 语义只能靠上游巧合成立，改上游就会破）。
                s = s[1:]
                col += 1
            continue
        m = _BULLET_RE.match(s)
        if m:
            n = len(m.group(0))
            s = s[n:]
            col += n
            continue
        break
    return col




def _marker_col(line: str) -> int:
    """列表标记的**绝对起始列**（先剥掉引用前缀，不含标记自身宽度）。

    第 90 轮：`_no_list` 要回答的是「这个有序项是不是真嵌在当前列表项里」，量是
    标记起始列。`_abs_content_col` 会把标记宽度一起算进去，于是
    `* 外层`（内容列 2）后面的顶格 `10. 列表项` 得到 4 >= 2，被误判成嵌套项。
    """
    s = line.rstrip("\n")
    col = 0
    for _ in range(8):
        lead = len(s) - len(s.lstrip(" "))
        col += lead
        s = s[lead:]
        if not s.startswith(">"):
            break
        s = s[1:]
        col += 1
        if s.startswith(" "):
            s = s[1:]
            col += 1
    return col


def _rel_to_base(s: str, base: int) -> str:
    """去掉容器已占用的 base 列（tab 按 4 列展开），剩下的才是「本块内容」。

    第 92 轮（agy 复核 A1a/A1b）：`_absorb_ok` 判「本行是不是块级终止符」必须用它——
    列表项内 4 空格对齐的 `---` / `# H` 相对**内容列**仍是分隔线/标题（md 会切出
    第二张表），直接拿带缩进的原行去匹配 `^ {0,3}` 会漏掉，表体把两张表吞成一张。
    """
    if base <= 0:
        return s
    t = s.expandtabs(4)
    k = 0
    while k < len(t) and k < base and t[k] == " ":
        k += 1
    return t[k:]


def parse_tables(text: str):
    """路线 A（第 100 轮用户决策）：顶层表扫描器。

    容器语义（引用块 / 列表项 / HTML 块）不再由本文件实现——过去那套 534 行的
    GFM 容器状态机被证明与 markdown-it 在 11 个形状上分歧（decodex C1–C7b），
    且判据无法覆盖。现在统一委托 `_doc_tables.parse_tables`（三份真实文档与
    markdown-it 取表数一致；容器/围栏/注释的边界分歧由 T28 的守卫兜住，见
    _test_doc_tables.py），容器内写表由 `_doc_tables.nested_table_lines`
    / `html_leading_lines` 在文档守卫层**报错**，而不是在这里近似建模。
    """
    return _doc_tables.parse_tables(text)


_BOLD_ANCHOR_RE = re.compile(r"^\*\*(上游整体不可用[^\n*]*)\*\*[^\n]*$")


def _anchor_line(raw: str):
    """这一行是不是「上游整体不可用」专段锚点？返回 (类型, 结束层级) 或 (None, None)。

    两种形态：
      * Markdown 标题 `### 上游整体不可用时…` → 结束层级 = 自身层级；
      * 独占一行的加粗段落 `**上游整体不可用时…：**` → 没有自身层级，
        结束层级取**所在小节的标题层级**（找不到则按 3）。
    加粗分支要求「短语在同一个加粗对之内、整行不含 `|`、且锚点后不再出现
    第二个加粗对」：否则表头单元格 `**上游整体不可用** | 处置` 与
    `**提示**：如果上游整体不可用，**请换通道**` 都会冒充锚点。
    """
    s = raw.rstrip("\n")
    m = _HEADING_RE.match(s)
    if m and "上游整体不可用" in m.group(2):
        return ("heading", len(m.group(1)))
    t = s.strip()
    if "|" in t:
        return (None, None)
    m = _BOLD_ANCHOR_RE.match(t)
    if m:
        # 锚点后面再出现 `**` 就是「**上游整体不可用**：…，**别原地重试**」这类
        # 同句补充，不是独占锚点。注意必须从**加粗对闭合处**往后看（`m.end(1)+2`），
        # 用 `m.end()` 会指到行尾、永远查不到第二个加粗对（变异 M104-1 抓到）。
        tail = t[m.end(1) + 2:]
        if "**" not in tail and "__" not in tail:
            return ("bold", None)
    return (None, None)


def _in_list_continuation(meta, j: int) -> bool:
    """meta[j] 是否处于**未结束的列表项**内（列表项本身或它的续行）。

    AGY-10（第 77 轮，agy 第 76 轮复审 + 我方 truth_r177_setext /
    probe_r177_setext_guard 对拍 markdown_it 4.3.0 定成，16/16 全对）：
    现有守卫只认「前驱本身是列表项」，漏了**缩进续行**与 **lazy continuation**
    两种形状 —— `- 第一行\n  第二行\n---` 与 `- 第一行\n顶格段落\n---` 在 GFM 里
    `---` 都是 <hr>，却被判成 Setext H2 提前截断专段（假绿）。

    反向边界同样重要：**独立缩进段落**（`  第二行`，上方没有列表上下文）后面
    的 `---` 仍然是 Setext H2 —— 不能一律把缩进行当续行。
    """
    if j < 0 or j >= len(meta):
        return False
    raw = meta[j][1]
    if not raw.strip():
        return False
    if _starts_list_item(raw):
        return True                    # 列表项本身
    _saw_blank = False
    _saw_lazy = False
    for k in range(j - 1, -1, -1):
        rk, fk, hk = meta[k][1], meta[k][2], meta[k][3]
        # AGY-05b（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78b 复现）：围栏内行与
        # hidden 行（注释块 / 围栏分隔行）**不是**列表上下文的一部分。旧实现一律
        # 当普通行参与判定，于是
        #   ```markdown + `- list inside fence` + ``` + `  后续无关章节` + `---`
        # 里围栏内的假列表项把后面的独立缩进段落认成续行 -> `---` 判成 hr 而非
        # Setext H2，专段不闭合，段后的同源命令漏检（假红）。
        if fk or hk:
            continue
        if not rk.strip():
            _saw_blank = True          # 空行不断列表
            continue
        if _starts_list_item(rk):
            col = _list_content_col(rk)[0]
            if _indent_cols(raw) >= col:
                return True            # 对齐内容列的续行
            # 顶格但中间**没有空行** -> CommonMark lazy continuation
            return not _saw_blank
        if rk == rk.lstrip(" \t") and not rk.lstrip(" \t").startswith(">"):
            # AGY-05a（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78b 复现）：
            # **多行 lazy continuation** —— 旧实现撞到第一个顶格续行就
            # `return False`，于是 `- item\nlazy1\nlazy2\n---` 的 `---`
            # 被判成 Setext H2（md 真值是 hr），专段被提前截断（假绿）。
            # 正确口径：顶格段落行本身**也是 lazy 续行**，必须继续往上找列表项；
            # 只有「顶格段落 + 后面隔着空行」才真正结束列表上下文。
            if _saw_blank:
                return False            # 空行之后的顶格段落：列表上下文结束
            if _saw_lazy:
                return False            # 连续两行顶格段落：已不是同一列表项
            _saw_lazy = True
            continue
        # 引用行（`> …`）不是列表上下文：它自成容器，列表上下文到此为止。
        if rk.lstrip(" \t").startswith(">"):
            return False
    return False


def _section_level(meta, idx: int) -> int:
    """第 idx 行所在小节的标题层级（向上找最近的可见标题）；找不到返回 3。

    Setext 标题（`Process` + `=======`）也认：`====` 是 1 级、`----` 是 2 级。
    不认它时回退成 3，同级 `### 子节` 会把专段提前截断（第 104 轮 F8）。
    """
    for j in range(idx - 1, -1, -1):
        raw, in_fence, hidden = meta[j][1], meta[j][2], meta[j][3]
        if hidden or in_fence:
            continue
        m = _HEADING_RE.match(raw.rstrip("\n"))
        if m:
            return len(m.group(1))
        sm = _SETEXT_RE.match(raw.strip())
        # AGY-05c（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78b 复现）：
        # 前驱本身是 **Setext 下划线**（`====` / `--`）时，`---` 是 thematic
        # break 而非 Setext H2 —— `标题\n====\n---` 的 md 真值是 h1 + hr。
        # 旧实现只排 `_THEMATIC_RE`（hr 形状），漏了 `_SETEXT_RE`，
        # `_section_level` 把 level 从 1 抬到 2，同级 `## 无关章节` 提前闭合
        # 专段（假绿）。
        if (sm and j > 0 and not _SETEXT_RE.match(meta[j - 1][1].strip())):
            prev, pf, ph = meta[j - 1][1], meta[j - 1][2], meta[j - 1][3]
            # 第 115 轮实测（agy 第 107 轮 NEW-4）：前驱守卫必须与
            # find_section / find_section_spans **同口径**。少这两条时，
            # `### Step 1` + 表格 + `---`（GFM 是 hr）被当成 Setext H2，
            # level 从 3 被抬到 2，后续 `### 子节` 漏进专段（假绿）。
            # F4（第 75 轮 agy 评审 + 我方 verify_r137 复现）：列表项（`- ...`）与
            # 引用块（`> ...`）后面的 `---` 在 CommonMark 里是 <hr>，不是 Setext H2。
            # 少了这两条，专段被提前截断、段后同源命令整段漏检（假绿）。
            # AGY-10（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：
            # ① 缺「本行是缩进代码」的检查 —— `    ----`（4 空格）被当成
            #    Setext H2，level 从 3 抬到 2，`### 后续无关章节` 关不掉专段，
            #    吸收后续无关章节的 `npx`（假绿）；
            # ② 相邻 thematic break（`***\n---` / `---\n---`）与多行列表续行
            #    （`- 第一行\n  第二行\n---`）的前驱不是段落，`---` 是 <hr>
            #    而非 Setext H2 —— 实测专段被提前截断（假绿）。
            if (not ph and not pf and prev.strip() and not _is_indented_code(prev)
                    and not _is_indented_code(raw)
                    and not _THEMATIC_RE.match(prev.strip())
                    and not _is_heading(prev.rstrip("\n"))
                    and not is_table_row(prev)
                    and not _starts_list_item(prev)
                    # 第 77 轮变异验证（probe_r177_mutcheck2 的 F4a）：单删
                    # `_starts_list_item(prev)` 后 S182c/S182d **仍 PASS** ——
                    # 被本轮新增的 `_in_list_continuation`（它对列表项本身也返回
                    # True）完全兜住。属**防御性冗余**，不补判据，保留原守卫。
                    and not _in_list_continuation(meta, j - 1)
                    and not prev.lstrip(" \t").startswith(">")):
                return 1 if sm.group(1)[0] == "=" else 2
    return 3


def find_section(text: str):
    """取「上游整体不可用」专段的正文，返回 (行列表, 是否找到)。

    行列表元素是 `(raw, in_fence)`，已剔除 hidden 行（围栏分隔行、注释块）。
    保留 `in_fence` 是必须的：专段里最常见的同源命令就写在围栏里，
    而重建字符串后再 walk 一次会丢掉围栏状态（分隔行已被剔除）。

    边界规则：
      * 锚点与边界都只在**渲染后可见、在围栏之外、且不是缩进代码块**的行上判定
        （跳过围栏、HTML 注释块与缩进代码）。围栏内的 `# 注释` 不是标题，
        围栏里的 `### 上游整体不可用` 也不是专段 —— 实测真实文档第 94 行就有一条
        shell 注释，而第 102 轮变异证明漏了这条会让「行首内联反引号」整篇吞掉却仍全绿。
      * **全文每一个锚点都要检查**：只查首个锚点时，末尾第二个
        `### 上游整体不可用（补充）` 里藏的同源命令会整段漏检。
      * 结束条件是「标题层级 <= 锚点层级」——`#### 备用命令` 之后的内容
        仍算本节。少了这条，子标题可以藏一条 `skillnet search` 而判据看不见。
    """
    meta = walk(text)
    spans = []
    for idx, raw, in_fence, hidden in meta:
        if hidden or in_fence or _is_indented_code(raw):
            continue
        kind, level = _anchor_line(raw)
        if kind is None:
            continue
        if level is None:
            level = _section_level(meta, idx)
        start = idx + 1
        end = len(meta)
        for j in range(start, len(meta)):
            r2, f2, h2 = meta[j][1], meta[j][2], meta[j][3]
            if h2 or f2 or _is_indented_code(r2):
                continue
            m = _HEADING_RE.match(r2.rstrip("\n"))
            if m and len(m.group(1)) <= level:
                end = j
                break
            # B3：Setext 标题（`后续章节` + `=======`）同样是关闭边界。
            # 少了这一条，Setext 1 级标题之后的无关章节会被算进专段，
            # 其中的 `npx --yes skills find` 冒充「本段给出备用命令」。
            sm = _SETEXT_RE.match(r2.strip())
            # AGY-05c（第 78 轮）：前驱是 Setext 下划线时 `---` 是 hr（见 _section_level）。
            #
            # 第 79 轮曾把这里判成「等价变异 / 防御性冗余」——**该结论已被推翻**
            # （第 81 轮 agy / codex / grok 三方独立复核 + 我方 repro_r81_m79_05 复现）。
            # 退回本处与 find_section_spans 的同款 2 处守卫后自测确实仍全绿，
            # 但 10 组 Setext 前驱形状里 5 组有**真实行为差**：`# H1` 下
            # 「子标题 + `--` + `====`」这类形状（md 真值是 h1 + 一个段落，
            # `====` 不是下划线）在退回后把专段从 6 行截成 2 行，
            # 「**锚点** + `--` + `====`」更直接截成 0 行 —— 段后同源命令漏检（假绿）。
            # `_section_level` 序列前后相同，说明**它兜不住**本函数的向后扫描边界：
            # 那道守卫不是冗余，它就是这条边界的唯一判据。
            if (sm and j > 0 and not _SETEXT_RE.match(meta[j - 1][1].strip())):
                prev, pf, ph = meta[j - 1][1], meta[j - 1][2], meta[j - 1][3]
                # N5（第 114 轮实测）：Setext 下划线必须紧跟在**段落**行之后。
                # 前一行是 ATX 标题（`#### 子节` + `=====`）或表行时，GFM 里那是
                # 两个独立块，下划线不构成 Setext —— 照旧当边界会把专段提前截断，
                # 段后的同源命令整段漏检（假绿）。
                # F4（第 75 轮 agy 评审 + 我方 verify_r137 复现）：列表项（`- ...`）与
                # 引用块（`> ...`）后面的 `---` 在 CommonMark 里是 <hr>，不是 Setext H2。
                # 少了这两条，专段被提前截断、段后同源命令整段漏检（假绿）。
                # AGY-10（第 77 轮，dbg_r177c 定位）：`_THEMATIC_RE` 首版只加进了
                # `_section_level`，本处（find_section / find_section_spans）还缺 ——
                # 相邻 hr（`***\n---` / `---\n---`）实测仍把专段提前截断（假绿）。
                if (not ph and not pf and prev.strip()
                        and not _is_indented_code(prev)
                        and not _THEMATIC_RE.match(prev.strip())
                        and not _is_heading(prev.rstrip("\n"))
                        and not is_table_row(prev)
                        and not _starts_list_item(prev)
                        and not _in_list_continuation(meta, j - 1)
                        and not prev.lstrip(" \t").startswith(">")):
                    sev = 1 if sm.group(1)[0] == "=" else 2
                    # F1（第 114 轮实测）：下划线紧跟锚点**自身**时它属于该锚点
                    # （`**上游整体不可用**\n------` 渲染成 H2），不是结束边界。
                    # 旧实现把 end 设成 j-1 = 锚点行，专段被自己截成空段（假红）。
                    if j - 1 == idx:
                        # 第 115 轮实测（agy 第 107 轮 NEW-3）：不能写 `if sev < level`。
                        # `# 一级标题` 下 `**锚点**\n----` 的 GFM 真值是 h2（sev=2），
                        # 但 2 < 1 为假 → level 仍停在 1，同级 `## 无关章节` 无法闭合
                        # 专段，里面的同源命令整段漏检（假绿）。锚点自身层级必须**取** sev。
                        level = sev
                        start = j + 1
                        continue
                    if sev <= level:
                        end = j - 1
                        break
        spans.append((start, end))
    if not spans:
        return ([], False)
    out = []
    for start, end in spans:
        # AGY-05（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：旧实现
        # `if not meta[j][3]` 把 hidden 行（空行 / 整行注释 / 围栏分隔行）**丢掉**，
        # 于是 `_logical_lines` 永远看不到空行 -> `npx --yes \` + 空行 +
        # `skills find "x"` 被硬拼成一条完整命令（假绿）。必须传空串占位。
        out.extend((meta[j][1] if not meta[j][3] else "", meta[j][2])
                   for j in range(start, end))
    return (out, True)


def find_section_spans(text: str):
    """返回每个锚点各自的专段行列表（逐段独立校验用）。

    第 104 轮 S1 实测：多锚点直接合并时，首段无有效备用命令会被次段的合法命令
    掩护。判据 2 改为「**每一段**都必须给出可执行备用命令」。
    """
    meta = walk(text)
    out = []
    for idx, raw, in_fence, hidden in meta:
        if hidden or in_fence or _is_indented_code(raw):
            continue
        kind, level = _anchor_line(raw)
        if kind is None:
            continue
        if level is None:
            level = _section_level(meta, idx)
        start = idx + 1
        end = len(meta)
        for j in range(start, len(meta)):
            r2, f2, h2 = meta[j][1], meta[j][2], meta[j][3]
            if h2 or f2 or _is_indented_code(r2):
                continue
            m = _HEADING_RE.match(r2.rstrip("\n"))
            if m and len(m.group(1)) <= level:
                end = j
                break
            # B3：Setext 标题（`后续章节` + `=======`）同样是关闭边界。
            # 少了这一条，Setext 1 级标题之后的无关章节会被算进专段，
            # 其中的 `npx --yes skills find` 冒充「本段给出备用命令」。
            sm = _SETEXT_RE.match(r2.strip())
            # AGY-05c（第 78 轮）：前驱是 Setext 下划线时 `---` 是 hr（见 _section_level）。
            #
            # 第 79 轮曾把这里判成「等价变异 / 防御性冗余」——**该结论已被推翻**
            # （第 81 轮 agy / codex / grok 三方独立复核 + 我方 repro_r81_m79_05 复现）。
            # 退回本处与 find_section_spans 的同款 2 处守卫后自测确实仍全绿，
            # 但 10 组 Setext 前驱形状里 5 组有**真实行为差**：`# H1` 下
            # 「子标题 + `--` + `====`」这类形状（md 真值是 h1 + 一个段落，
            # `====` 不是下划线）在退回后把专段从 6 行截成 2 行，
            # 「**锚点** + `--` + `====`」更直接截成 0 行 —— 段后同源命令漏检（假绿）。
            # `_section_level` 序列前后相同，说明**它兜不住**本函数的向后扫描边界：
            # 那道守卫不是冗余，它就是这条边界的唯一判据。
            if (sm and j > 0 and not _SETEXT_RE.match(meta[j - 1][1].strip())):
                prev, pf, ph = meta[j - 1][1], meta[j - 1][2], meta[j - 1][3]
                # N5（第 114 轮实测）：Setext 下划线必须紧跟在**段落**行之后。
                # 前一行是 ATX 标题（`#### 子节` + `=====`）或表行时，GFM 里那是
                # 两个独立块，下划线不构成 Setext —— 照旧当边界会把专段提前截断，
                # 段后的同源命令整段漏检（假绿）。
                # F4（第 75 轮 agy 评审 + 我方 verify_r137 复现）：列表项（`- ...`）与
                # 引用块（`> ...`）后面的 `---` 在 CommonMark 里是 <hr>，不是 Setext H2。
                # 少了这两条，专段被提前截断、段后同源命令整段漏检（假绿）。
                # AGY-10（第 77 轮，dbg_r177c 定位）：`_THEMATIC_RE` 首版只加进了
                # `_section_level`，本处（find_section / find_section_spans）还缺 ——
                # 相邻 hr（`***\n---` / `---\n---`）实测仍把专段提前截断（假绿）。
                if (not ph and not pf and prev.strip()
                        and not _is_indented_code(prev)
                        and not _THEMATIC_RE.match(prev.strip())
                        and not _is_heading(prev.rstrip("\n"))
                        and not is_table_row(prev)
                        and not _starts_list_item(prev)
                        and not _in_list_continuation(meta, j - 1)
                        and not prev.lstrip(" \t").startswith(">")):
                    sev = 1 if sm.group(1)[0] == "=" else 2
                    # F1（第 114 轮实测）：下划线紧跟锚点**自身**时它属于该锚点
                    # （`**上游整体不可用**\n------` 渲染成 H2），不是结束边界。
                    # 旧实现把 end 设成 j-1 = 锚点行，专段被自己截成空段（假红）。
                    if j - 1 == idx:
                        # 第 115 轮实测（agy 第 107 轮 NEW-3）：不能写 `if sev < level`。
                        # `# 一级标题` 下 `**锚点**\n----` 的 GFM 真值是 h2（sev=2），
                        # 但 2 < 1 为假 → level 仍停在 1，同级 `## 无关章节` 无法闭合
                        # 专段，里面的同源命令整段漏检（假绿）。锚点自身层级必须**取** sev。
                        level = sev
                        start = j + 1
                        continue
                    if sev <= level:
                        end = j - 1
                        break
        # AGY-05（同上）：保留空串占位，判据 2 的逐段校验才能 flush。
        out.append([(meta[j][1] if not meta[j][3] else "", meta[j][2])
                    for j in range(start, end)])
    return out


# skillnet 自己的子命令 = 同源。覆盖：反引号包裹、拆开反引号、前置选项（含**带参
# 且带空格引号**的选项 `--config "my file.yaml"`）、选项写在子命令前、大小写、
# 可执行文件名 `skillnet.exe`、模块调用 `python -m skillnet_ai`。
# 全角写法由 `_ascii_fold()` 归一后同一套正则命中。
# 第 118 轮实测（agy 第 108 轮 N10x）：第 116 轮修完仍有 7 种同源写法漏判 ——
#   1. `` `skillnet` `--config` `a.yaml` `search` ``（参数与值分装两个反引号）
#   2. `` `skillnet` `--config="a b c"` `search` ``（反引号内含等号带空格引号）
#   3. `skillnet --config="a b c" search`（支1 `=\S+` 吞不掉带空格引号值）
#   4. `` `skillnet.exe` `search` ``（支3 硬写 `skillnet` 漏 `.exe`）
#   5. `` `python` -m skillnet_ai ``（支4 漏反引号启动器）
#   6. `py -3.11-64 -m skillnet_ai`（Windows py 架构标签）
#   7. `python --foo "a b" -m skillnet_ai`（支4 长选项值带空格引号）
# 七种与 `skillnet search` 打同一个上游，放进专段后 evaluate 全绿（假绿）。
#
# 探针 v1 踩坑：支1 写成 `\b(?:skillnet(?:\.exe)?|`skillnet(?:\.exe)?`)\b`，
# 末尾 `\b` 落在「字母 + 反引号」之间，反而让 `` `skillnet` --config a.yaml search ``
# 这类既有形状失配（回归 2 种）。v2 把**名字支显式分离**（裸名 / 反引号名各一支），
# 选项区允许每个选项与值各自被反引号包裹。
#
# 组件：
#   _SO_VAL   值形态：双引号串 / 单引号串 / 反引号串 / 裸 token（不含反引号空白、不以 - 开头）
#   _SO_OPT   选项本体：`-\S+` 或 `--long`，可被反引号包裹
#   _SO_UNIT  一个「选项 + 可选值」，值可被反引号包裹
_SO_SUBCMD = r"(?:search|evaluate|analyze|orchestrate)\b"
# D（第 120 轮实测，agy 第 109 轮）：旧版 `_SO_UNIT` 用 `\s*` 且值用 `\S+`，
# 允许在无空白串内任意裂解回溯 → 指数级 ReDoS（实测 n=18 耗 5.8s）。
# 新版规定**每个选项前必须有空白**，值首字符不得是 `-`，裂解点唯一。
_SO_QVAL = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s`"']+)"""
_SO_VAL = r"""(?:"[^"\n]*"|'[^'\n]*'|[^- \t`"'][^\s`]*)"""
_SO_OPT = r"""-[^\s`="']+(?:=""" + _SO_QVAL + r""")?"""
# F1（第 75 轮 agy 评审 + 我方 verify_r135 实测 n=22 达 1.3-2.4s）：
# 旧写法结尾是 `` `?(?:\s+`?_SO_VAL`?)?`? `` —— 值组被跳过时退化成**连续两个可选
# 反引号** `` `?`? ``，每个 `` `-a` `` 有 2 条匹配路径 -> O(2^n) 回溯。
# 新写法把「有值」与「无值」拆成**互斥**两支，反引号各自闭合，不再出现 `` `?`? ``。
_SO_UNIT = (r'(?:\s+`?' + _SO_OPT + r'`?\s+`?' + _SO_VAL + r'`?'
            r'|\s+`?' + _SO_OPT + r'`?)')
_SO_OPTS = r"(?:" + _SO_UNIT + r")*"
# 名字支：裸名（词界）与反引号名显式分开，避免 `\b` 卡在字母与反引号之间。
# 第 89 轮（codex 第 4 轮报 + probe_r89 F1a/F1b 复现）：带**引号**的命令名整条漏判 ——
# PowerShell / bash 里 `& 'skillnet.exe' search 'x'` 与 `"skillnet" search "x"`
# 都是可执行写法，而旧 `_SO_NAME` 只认裸名与反引号名：闭合引号落在名字之后，
# `_SO_OPTS` 又要求空白，于是整条同源命令从判据里消失（假绿）。
# 改成「词界 + 名字 + **可选闭引号**」，单/双/反引号都算。
# 开引号**不能**被吃掉：`_descriptive` 判「行内反引号里的命令」靠
# `before.endswith("`")`（`_descriptive` 第 721 行），吞掉开引号会让
# 「`skillnet search` 的两种模式」一律判成非描述（S3e/S65/S144a-d/S183z 八条假红）。
_SO_QC = r"""["'`]"""
_SO_NAME = r"\bskillnet(?:\.exe)?\b" + _SO_QC + r"?"
# 支4 启动器：允许反引号包裹；`py` 允许版本与架构标签（`-3.11` / `-3.11-64`）。
# 启动器必须带 `\b` 词边界（否则 `copy -m skillnet_ai` / `mypython -m` 被误判同源），
# 且**不吞开反引号**（否则 `` `python -m skillnet_ai` 的两种模式 `` 的 `_descriptive` 失效）；
# `py` 支持 `-3.11` / `-3.11-64` / `-3.11-arm64`。
_SO_LAUNCH = (r'\b(?:python[0-9.]*(?:\.exe)?'
              r'|py(?:\s+-\d+(?:\.\d+){0,2}(?:-(?:32|64|arm64))?)?)\b`?')
# F1 根因 2 + agy F17：旧版第二支 ``|\s+[^\s`]+=[^\s`]+`` 与第一支的
# ``_SO_OPT``（已含 ``=_SO_QVAL``）对 `` -a=b`` **重叠匹配** -> 又一处 O(2^n)；
# 且它不是合法 Python 选项写法，无任何用例依赖，直接删。
# F1c（第 75 轮）：与 _SO_UNIT 同因 —— 值组被跳过时 `` `?(?:…)?`? `` 退化成
# 连续两个可选反引号 `` `?`? ``，每个 `` `-a` `` 有 2 条匹配路径 -> O(2^n)。
# 实测 `python + " `-a`"*30` 旧版 289s；改互斥两支后 0.0003s，
# 且 21 条正样本 / 5 条负样本命中与旧版完全一致（probe_r149 对拍）。
_SO_OPT_PY = (r'(?:\s+`?(?!-m\b)' + _SO_OPT + r'`?\s+`?' + _SO_VAL + r'`?'
              r'|\s+`?(?!-m\b)' + _SO_OPT + r'`?)')

SAME_ORIGIN_RE = re.compile(
    # 支1：可执行名（裸名或反引号名）+ 任意选项 + 子命令。
    # 尾部 `` `? `` 吃「子命令被反引号包住」的开引号。
    _SO_NAME + _SO_OPTS + r"\s+`?" + _SO_SUBCMD
    # 支2：skillnet + --mode。
    # F10-1（第 75 轮 agy 评审 + 我方 verify_r153 复现）：旧写法
    # `` \bskillnet\b[^\n`]*--mode\b `` 会**跨中文子句**贪婪扫描，于是
    # `skillnet 已不可用，改用其他 CLI 工具的 --mode fast 即可。` 被判同源（假绿）。
    # 与支 1/支 3 统一：名字后只允许合法选项，再接 --mode。
    # AGY-17b（第 77 轮）：原支 3 `` |`skillnet(?:\.exe)?` + _SO_OPTS + --mode ``
    # 是支 2（`_SO_NAME` 已含反引号名）的**严格子集** —— 删掉后全套自测 0 失败，
    # 属死代码。
    + r"|" + _SO_NAME + _SO_OPTS + r"\s+`?--mode\b"
    # 支4：模块调用（python / py 启动器 + 任意长短选项 + `-m skillnet[_ai]`）。
    + r"|" + _SO_LAUNCH + _SO_OPT_PY + r"*\s+`?-m`?\s+`?skillnet(?:_ai)?\b",
    re.I,
)

# 备用通道命令：`npx` 与 `skills find` 之间允许 `--yes`（find-skills 要求一律带）。
NPX_FIND_RE = re.compile(r"\bnpx\s+(?:--yes\s+)?skills\s+find\b", re.I)
NPX_FIND_YES_RE = re.compile(r"\bnpx\s+--yes\s+skills\s+find\b", re.I)
# 「带 --yes」必须按正则判，不能用 `startswith("npx --yes")` —— 双空格
# （`npx  --yes skills find`）是合法写法，硬编码单空格会把它判成缺 --yes（B13b）。
_NPX_YES_RE = re.compile(r"^npx\s+--yes\s+skills\s+find\b", re.I)


def _ascii_fold(text: str) -> str:
    """把全角 ASCII（ｓｋｉｌｌｎｅｔ、全角空格与标点）折成半角，供匹配用。

    第 103 轮实测：全角写的 `ｓｋｉｌｌｎｅｔ search` 在正则里完全不可见，
    判据全绿但文档里躺着一模一样的无效降级命令。
    """
    return unicodedata.normalize("NFKC", text)


def _continues(prev: str) -> bool:
    """上一行是否未结束（需要与下一行合并成一条逻辑行）。

    三种续行：围栏内 `\\` 结尾、**围栏外** `\\` 结尾（Markdown 允许）、
    PowerShell 尾反引号 `` ` `` 结尾。
    """
    s = prev.rstrip()
    # F1（第 122 轮实测）：**不能**在这里 `if s.endswith("\\"): return True` 无条件早退 ——
    # 那样第 119 轮加的反斜杠奇偶判断就是死代码，行尾 2 个反斜杠（转义）仍判续行。
    # 硬换行只有**奇数个**行尾反斜杠才算（偶数个互相转义）。
    if not (s.endswith("`") or s.endswith("\\")):
        return False
    # B4：行尾反引号只有在**未配对**时才是 PowerShell 续行。普通正文行常以行内
    # 代码收尾（`` 502 时别再试 `skillnet` ``），那里末尾的反引号是**闭合符**；
    # 判成续行会把下一行的 `npx … skills find` 合并进前句并被「别再试」否定。
    # 判据：数一遍未被转义的反引号，奇数=未闭合=续行；偶数=闭合=不是续行。
    # CT-4（第 113 轮对抗探针实测）：必须按**游程**配对而不是逐字符计数 ——
    # `文字 ``` ` 结尾是长度 3 的未闭合游程（奇数=续行），但 `` `` `` 是已配对的
    # 双反引号跨（偶数=不是续行）；逐字符计数会把两者都判成续行。
    # B4（第 119 轮实测，codex 第 117 轮评审）：回斜杠转义**只在行内代码 span
    # 之外**生效。旧实现无条件 `i += 2`，会把 `\`` 里那个**闭合**反引号一起跳掉：
    #   `502 时别再试 `\``   → 游程只剩 [1]（闭合符被吞）→ 奇数 → 判成续行（假红）；
    #   `502 时说明 ``a`b``  → 游程 [2,1,2] 配对后剩 1 → 判成续行（假红）。
    # CommonMark 的真值：span 一旦开启，只有**等长游程**能闭合它，其间其它游程
    # 与回斜杠都只是字面内容。
    i = 0
    delim = None      # 当前行内代码 span 的开端游程长度；None = 不在 span 内
    while i < len(s):
        if delim is None and s[i] == "\\":
            i += 2
            continue
        if s[i] == "`":
            k = i
            while k < len(s) and s[k] == "`":
                k += 1
            n = k - i
            if delim is None:
                delim = n
            elif n == delim:
                delim = None
            i = k
            continue
        i += 1
    if delim is not None:
        return True
    # 回斜杠硬换行：行尾一个未被转义的反斜杠（Markdown 硬换行）。
    n_bs = 0
    j = len(s) - 1
    while j >= 0 and s[j] == "\\":
        n_bs += 1
        j -= 1
    return n_bs % 2 == 1


def _logical_lines(pairs):
    """把续行合并成一条逻辑行（围栏内外的 `\\` 与 PowerShell 尾 `` ` `` 都算）。

    `SAME_ORIGIN_RE` 里写了 `\\\\\\s*\\n\\s*` 之类的续行分支并不够 —— 只要调用方
    逐行喂进来，`\\n` 永远不会出现，那条分支就是死代码（实测绕过了三种写法）。
    """
    out, buf = [], []
    _prev_fence = None
    # G3（第 75 轮 grok 评审；probe_r156 定位旧补丁恒假）：普通段落软换行把
    # `skillnet` 与子命令拆到两行时，同源命令整条漏检（假绿）。但**不能**把所有
    # 软换行都合并（S72 要求「完整命令落在下一行」时保持分开）。
    # 只在「**上一行**以 skillnet 家族结尾 **且 当前行**以子命令开头」时合并 ——
    # 旧实现把两个条件都判在当前行 `seg` 上（同一行不可能既以 skillnet 结尾
    # 又以子命令开头），条件恒假、软换行从未合并过。必须用跨行状态 `_prev_seg`，
    # 并把上一条已输出的行 pop 出来与当前行拼接。
    _prev_seg = None
    for raw, in_fence in pairs:
        # 引用块里的续行：`> skillnet \` + `>   search` 合并后必须先剥掉
        # 每段自己的引用符，否则拼出 `> skillnet >   search`（第 104 轮 F6）。
        # C06（第 75 轮 codex 评审 + 我方 verify_r153 复现）：
        # 跨行拼接**不得**穿过空行与围栏边界 —— `npx --yes \` + 空行 + `skills find x`
        # 与「第一行在围栏内、第二行在围栏外」实测都被合并成一条（假绿）。
        # 调用方把 hidden 行传成空串占位，这里遇空串先 flush；in_fence 状态切换时
        # 也必须 flush，否则围栏内的续行会把围栏外的命令并进同一逻辑行。
        if not raw.strip():
            if buf:
                out.append((" ".join(buf),
                            _prev_fence if _prev_fence is not None else in_fence))
                buf = []
            _prev_seg = None
            continue
        if _prev_fence is not None and in_fence != _prev_fence:
            if buf:
                out.append((" ".join(buf), _prev_fence))
                buf = []
            _prev_seg = None
        _prev_fence = in_fence
        seg = strip_prefix(raw).strip()
        cont = _continues(raw)
        if cont:
            seg = seg[:-1].rstrip()
        # AGY-04（第 76 轮 agy 复审 + 我方 verify_r176c 复现）：软换行合并
        # **只能并两行**。旧实现 `out.pop()` 后把上一行塞进 buf 并 continue，
        # 第三行进来时走 `if buf:` 分支被继续追加 —— 实测
        # `[("502 时别再试 skillnet",F),("search",F),('npx … find "y"',F)]`
        # 三行被拼成一条 -> 合法备用命令被前两行的否定句吞掉（假红）；
        # 反向 `… skillnet` + `search "x"` + `已废弃，不要运行` 三行拼一条，
        # 后置否定覆盖前句 -> 同源漏检（假绿）。合并后必须**立即输出**。
        # 另外两个正则缺 re.I（`SKILLNET` 漏）与开反引号（`` `search` `` 漏）。
        if (not buf and not cont and _prev_seg is not None
                and re.search(r"(?:\bskillnet(?:\.exe)?\b|`skillnet(?:\.exe)?`)$",
                              _prev_seg, re.I)
                and re.match(r"^`?(?:search|evaluate|analyze|orchestrate)\b",
                             seg, re.I)):
            if out:
                _pr, _pf = out.pop()
                _merged = strip_prefix(_pr).strip() + " " + seg
                out.append((_merged, _pf))
            else:
                out.append((seg, in_fence))
            _prev_seg = None
            continue
        if buf:
            buf.append(seg)
            if not cont:
                out.append((" ".join(buf), in_fence))
                buf = []
                _prev_seg = None
            continue
        if cont:
            buf.append(seg)
            continue
        out.append((raw, in_fence))
        _prev_seg = seg
    if buf:
        # AGY-04c：旧实现硬编码 True —— 实测
        # `[("502 时请改用 skillnet",F),('search "x"',F)]` 输出 in_fence=True
        # （期望 False），下游按围栏状态分支会走错。必须用真实状态。
        out.append((" ".join(buf),
                    _prev_fence if _prev_fence is not None else False))
    return out


def _visible_pairs(pairs):
    """丢掉注释块里的行（`<!--` … `-->` 之间）。

    第 105 轮实测（S1）：把备用命令整条塞进注释块，`section_has_valid_find`
    仍返回 True —— 注释里的命令不是处置。`walk()` 已按可见文本重建专段，
    但专段行是「行首带 `<!--` 标记」的可见行，必须在这里再滤一次。
    """
    out, in_c = [], False
    for raw, inf in pairs:
        # B2：围栏内的行不解析 HTML 注释 —— 围栏里的 `# <!--` 是普通文本，
        # 按注释开状态会把后面的 `skillnet search` 一并吞掉（同源命令藏身成功）。
        if inf:
            out.append((raw, inf))
            continue
        # 第 115 轮实测（agy 第 107 轮 NEW-8）：缩进代码块同样不能解析 HTML 注释 ——
        # 专段里 `    # <!--` 会开启一个永不闭合的注释，把后面的同源命令吞掉（假绿）。
        # 与 walk() L598 的口径一致。
        if not in_c and _is_indented_code(raw):
            out.append((raw, inf))
            continue
        vis, in_c = strip_comment(raw, in_c)
        # AGY-05（同上）：空行必须以空串形式**留在序列里**，`_logical_lines`
        # 靠它 flush；直接过滤掉等于把「跨空行续行」重新放行。
        out.append((vis if vis.strip() else "", inf))
    return out


def section_has_valid_find(pairs) -> bool:
    """专段里是否给出了**可执行**的备用通道命令。

    既要排除否定（「禁止用 npx …」），也要排除描述性引用 —— 「`npx --yes skills
    find` 的请求失败会被静默吞成 0 结果」是在**讲**这条命令，不是让人现在去跑它。
    少了后一条，把专段里的命令全否定掉、只留这句提醒，判据照样绿。

    但「的用法是直接运行」这类**讲怎么用**的说法不是否定，必须算有效 ——
    靠处方词表收 `直接运行/直接执行` 覆盖；而 `静默吞成 0 结果` 那种纯提醒仍被
    `_descriptive` 豁免（否则把命令全否定掉、只留提醒，判据照样绿 = S25）。
    """
    for raw, _inf in _logical_lines(_visible_pairs(pairs)):
        # 第 84 轮（codex 第 82 轮报、repro_r84 复现）：围栏里的 **shell 注释行**
        # 不是可执行命令。本函数逐行扫围栏内外，于是
        #   ```bash
        #   # npx --yes skills find "code review"
        #   ```
        # 这种「只有注释」的围栏被当成备用通道（假绿）。
        if _inf and raw.lstrip().startswith("#"):
            continue
        # B8（第 114 轮实测）：位置取自折叠串、否定判定却传原文 —— NFKC 把 `…`
        # 折成 `...` 后折叠串更长，pos 越过原文长度，`_clause_around` 返回空串，
        # 于是**被否定**的命令被当成有效备用命令（假绿）。必须同一个串里取位也判。
        _f = _ascii_fold(raw)
        for m in NPX_FIND_RE.finditer(_f):
            if _negated_at(_f, m.start(), m.end()) or _descriptive(_f, m):
                continue
            # R76-03：echo/print 的字符串参数不是可执行调用。
            if _not_executable(_f, m.start()):
                continue
            return True
    return False


def same_origin_hits(pairs):
    """专段里「作为处置/备用通道给出的」skillnet 同源命令。

    段内每一行都扫（围栏与正文都算）——因为专段的语义就是「怎么办」，
    在里面写 `skillnet search` 无论包不包反引号都是同一上游的无效降级。
    只排除三类**不该算**的引用：
      * 被否定的（`别再试 skillnet`）；
      * 描述性的（`实测 ...` 的历史记录）；
      * 行内反引号里紧跟「的」的（把命令当名词讲）。
    """
    hits = []
    # 变异验证（M108-4）实测：这里的 `_visible_pairs` 在本套自测里**没有独立用例**
    # —— 剥掉它仍 118/118 全绿。原因是 `walk()` 已把整行注释标成 hidden，
    # `find_section` / `find_section_spans` 根本不会把注释块里的行交给本函数。
    # 属防御性冗余（防止将来有别的调用方直接喂未过滤的行），保留但不宣称有判据覆盖。
    for text, _in_fence in _logical_lines(_visible_pairs(pairs)):
        # 第 89 轮（codex 第 4 轮报 + probe_r89 F4b 复现）：围栏里的 **shell 注释行**
        # 不是可执行命令 —— 与 `section_has_valid_find` 的既有口径对齐（那边一直跳过
        # `# npx … find`），而这里以前照样把 `# skillnet search "x"` 算成同源（假红）。
        if _in_fence and text.lstrip().startswith("#"):
            continue
        folded = _ascii_fold(text)
        if not re.search(r"skillnet", folded, re.I):
            continue
        # 全角写法先折成半角再判（返回给调用方的原文仍是未折叠的）。
        for m in SAME_ORIGIN_RE.finditer(folded):
            if _negated_at(folded, m.start(), m.end()) or _historical_at(folded, m.start()):
                continue
            if _descriptive(folded, m):
                continue
            hits.append((text.strip()[:160], m.group(0)))
            break
    return hits


def rows_with_504(table):
    """表体里写 504 的行。

    AGY-15（第 76 轮 agy 复审）：旧实现扫**整张表**，与 R76-02b 新加的
    `_table_body` 口径不对称 —— 表头写 `504`、表体没有 504 也能骗过 `t504`
    （假绿）；无关说明表表头带 `504` 会误触 `inv`（假红）。
    """
    return [ln for ln in _table_body(table) if re.search(r"\b504\b", ln)]


def _table_body(table):
    """表体数据行：跳过表头行与 GFM 分隔行。

    R76-02b（第 76 轮 codex 复审 + 我方 locate_r176 复现）：旧实现扫**整张表**，
    于是 `502` 与备用命令写在**表头**里、正文只留 504 也能通过（假绿）。
    判据 7 要求的是「决策表里给出 502/503 的处置」，处置只能落在数据行。
    """
    if len(table) < 2:
        return list(table)
    return list(table[2:])


def _cell_index_at(line: str, pos: int) -> int:
    """该位置落在第几个单元格（0 起），按 GFM 的 `|` 切分口径。

    第 84 轮（codex 第 82 轮报、repro_r84 复现）：`rows_with_502_and_find` 只要
    命令出现在该行任意位置就算有效，但 GFM 渲染时**超出表头列数的单元格会被丢弃** ——
    `| 502 | 等待恢复 | npx --yes skills find \"x\" |` 的第三列在页面上根本看不见。
    """
    head = line[:pos]
    n = head.count("|")
    # 必须先剥掉容器前缀（引用符 / tab / 缩进）再判断「首个字符是不是竖线」：
    # 只 lstrip 空格时，`\t| a | b |` 与 `>     | a | b |` 的前导竖线会被当成
    # 分隔符多算一格，命令在第 2 列却被判成第 3 列 -> 合法表被误跳过（假红，
    # S98/S107/S154j 实测三条同源回归）。
    trimmed = head.lstrip(" \t>")
    if trimmed and trimmed.startswith("|"):
        n -= 1
    return max(n, 0)


def _row_fallback_ok(ln: str, hdr_cols: int = 0) -> bool:
    """这一行是否给出了**可执行**的 `npx … skills find`（口径集中在本函数）。

    第 89 轮把「什么算可执行备用命令」收成一个函数：判据 1/2/3/4/7 与新增的
    逐行校验都用它，否则同一种假命令（`echo npx … find`、被注释掉的命令、
    落在不可见列里的命令、被否定/描述性引用的命令）会在不同判据里得到相反结论
    —— 那正是 F2/F4 五处缺口的共同根因。
    """
    _f = _ascii_fold(ln)
    for m in NPX_FIND_RE.finditer(_f):
        # R76-03 / 第 89 轮：echo/print 的字符串参数与裸参数都不是可执行处置。
        if _not_executable(_f, m.start()):
            continue
        # G2（第 75 轮 grok 评审 + 我方 verify_r139 复现）：描述性引用
        # （`参见 \`npx --yes skills find\` 的说明`）不是可执行处置。
        if _negated_at(_f, m.start(), m.end()) or _descriptive(_f, m):
            continue
        # 第 84 轮：越列表格单元格里的命令在页面上不可见，不算处置。
        if hdr_cols and _cell_index_at(_f, m.start()) >= hdr_cols:
            continue
        return True
    return False


def _retry_before_fallback(ln: str) -> bool:
    """这一行是否在备用命令**之前**还要求先重试故障通道。

    codex 第 5 轮复现：`先用 `skillnet search "x"` 重试，之后用 `npx --yes skills find "x"``
    同时含 502 与可执行备用命令，旧口径（只看有没有命令）判它合规 —— 但读者会按前半句
    先打故障上游，结论与「立刻换通道」冲突。判据：备用命令**之前**出现未被否定的
    重试类指令即算冲突；「仍失败再等待」这类**兜底次序**（出现在命令之后）不算。
    """
    _f = _ascii_fold(ln)
    _pos = None
    for m in NPX_FIND_RE.finditer(_f):
        if _not_executable(_f, m.start()):
            continue
        if _negated_at(_f, m.start(), m.end()) or _descriptive(_f, m):
            continue
        _pos = m.start()
        break
    if _pos is None:
        return False
    _pre = _f[:_pos]
    # 只认**要求重试故障通道**的动词。`继续`/`等待` 太宽：skillnet 文档里
    # `该次若 504：改用英文 keyword 重查一次或直接跳过继续主任务` 的 `继续` 是
    # 讲 504 分支的，不是让人原地重试上游（真实文档实测误判）。
    # 第 92 轮（grok 复核）：`重试预算已用完` / `重试次数上限` 里的「重试」是名词，
    # 不是「先重试故障通道」的指令（假红）。`原地` 单独出现（原地等待）也不算，
    # 真正的「原地重试」由 `重试` 覆盖。
    for r in re.finditer(r"重试|再试", _pre):
        if re.match(r"(?:预算|次数|上限|策略|间隔|配置|参数)", _pre[r.end():r.end() + 2]):
            continue
        if not _negated_at(_pre, r.start(), r.end()):
            return True
    return False


def rows_with_502_and_find(table):
    """502/503 与**非否定的**备用命令必须落在同一行（且必须是**表体**行）。

    第 89 轮（codex 第 4 轮报 + probe_r89 F3b 复现）：502/503 **标签**也必须落在
    表头列数之内的单元格 —— `| 立刻换通道 npx … find "x" | 上游挂 | 502 |` 在 GFM
    渲染时第三列（含 502）整列被丢弃，读者看到的是一行「没有故障标签的处置」，
    旧实现照样判它满足「写明 502/503 → 命令」（假绿）。
    """
    ok = []
    _hdr_cols = len(_table_cells(table[0])) if table else 0
    for ln in _table_body(table):
        _f = _ascii_fold(ln)
        _m5 = re.search(r"\b50[23]\b", _f)
        if not _m5:
            continue
        if _hdr_cols and _cell_index_at(_f, _m5.start()) >= _hdr_cols:
            continue
        if _row_fallback_ok(_f, _hdr_cols):
            ok.append(ln)
    return ok


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           ("  —— " + str(detail)[:260]) if (detail and not ok) else ""))


# ---- 自测脚手架自己的两条守卫：抽成具名函数，好让它们也能被变异验证 ----

def named_hit(fails, want: str) -> bool:
    """失败清单里是否**正好有**目标判据（不是「有红就行」）。

    只看 `bool(fails)` 会把「红了、但红的是别的判据」当成通过 —— 那种错位
    正是判据缺口最常见的形状。S26/S26b/S27 是它的正反元用例。
    """
    return any(want in f for f in fails)


def fence_counts_equal(text: str, base_count: int) -> bool:
    """一份带围栏的文档切出的表数是否等于基线表数（围栏过滤是否生效）。"""
    return len(parse_tables(text)[0]) == base_count


def evaluate(skillnet_path: pathlib.Path, find_skills_path: pathlib.Path,
             registry_path: pathlib.Path, verbose: bool = True):
    """对指定文档跑全部判据，返回 (失败清单, 逐条结果)。

    抽成函数是为了让 --selftest 能对临时文档跑同一套判据。
    """
    results = []

    def c(name, ok, detail=""):
        results.append((name, bool(ok), detail))
        if verbose:
            check(name, ok, detail)

    # ---- 0. 目标文件必须存在（M1：缺文件必须 FAIL，不能 SKIP 放行）----
    if not skillnet_path.is_file():
        c("skillnet SKILL.md 必须存在（缺失＝判据失效，不得静默放行）",
          False, "找不到 %s" % skillnet_path)
        return [r[0] for r in results if not r[1]], results
    text = skillnet_path.read_text(encoding="utf-8")

    # ---- 0b. 结构契约（第 102 轮 agy 复核 D1 实测：这三条守卫原来只在
    # _test_doc_tables.py 里对 3 份固定文档跑，被测文档根本没被检查 ——
    # - 注意： 后紧跟表（md 真值 0 张表）时 evaluate() 原样放行。----
    _g1 = _doc_tables.nested_table_lines(text)
    _g2 = _doc_tables.html_leading_lines(text)
    _g3 = _doc_tables.missing_leading_pipe_lines(text)
    _g4 = _doc_tables.lazy_table_lines(text)
    c("文档不得有嵌套表（缩进或引用内写表）", not _g1, "行号 %s" % _g1)
    c("文档不得有行首 HTML 标签（会吞掉后面的表）", not _g2, "行号 %s" % _g2)
    c("表行的行首竖线必须在第 0 列（GFM 允许省略，本扫描器不支持）", not _g3, "行号 %s" % _g3)
    c("决策表不得紧跟在列表项/引用行之后（会被并进该段，md 不成表）", not _g4, "行号 %s" % _g4)
    # G5（第 120 轮，codex 第四轮实测）：`| x |` + `---` 是 GFM 单列表，但本扫描器
    # 只认行首竖线、切不出表。这类「切不出」过去只进 parse_tables 的 skipped，
    # 而 evaluate() 从不消费 skipped —— 门禁静默放行。单独成守卫后才真正拦住。
    _g5 = _doc_tables.bare_sep_table_lines(text)
    c("表行后紧跟裸分隔行的单列表必须改写成带行首竖线的分隔行（本扫描器不支持）",
      not _g5, "行号 %s" % _g5)

    meta = walk(text)
    # AGY-16b（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：判据 1/2 只
    # 过滤 hidden，围栏内的代码注释（```bash\n# 504 降级\n# 502 npx … find\n```）
    # 仍能冒充正文里的 502/504 处置（假绿）。围栏行一律不进 body。
    # AGY-08（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78 复现）：第 77 轮只排了
    # `in_fence`（围栏代码块），**4 空格缩进代码块**（walk 输出 in_fence=False、
    # hidden=False）仍能冒充正文处置 —— `    # 504 降级` / `    # 502 npx … find`
    # 实测让判据 1/2 假绿。md 真值是 code_block，必须一并排除。
    _bstack = []
    body = []
    for i, raw, _inf, hidden in meta:
        if hidden or _inf:
            if (hidden and raw.strip() and raw == raw.lstrip(" \t")
                    and not raw.lstrip(" \t").startswith(">")):
                _bstack.clear()
            continue
        _bstack, _, _brest, _, _ibody, _, _ = _ctx_step(
            raw, _bstack, update=True, pop_outdent=True
        )
        if _is_indented_code(_brest, _ibody):
            continue
        body.append((i, raw))

    # ---- 1. 必须显式区分两类故障（锚到行，且命令不得是否定语境）----
    hit502 = []
    for i, raw in body:
        if not re.search(r"\b50[23]\b", raw):
            continue
        # 第 92 轮（grok 复核）：ATX 标题不是可执行步骤——`# 502 时 npx --yes skills find "x"`
        # 不能冒充「502 → 备用命令」这一行（判据 5 早已跳过标题，判据 1 没有）。
        if _is_heading(raw):
            continue
        # B8：NFKC 折叠可能改变长度（`…`→`...`、`ﬁ`→`fi`），拿折叠串的位置去
        # 判原文会切到错位的片段。必须**同一个串**里取位置也判否定。
        _f = _ascii_fold(raw)
        for m in NPX_FIND_RE.finditer(_f):
            # AGY-03（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：
            # 判据 1 漏了 `_descriptive` 与 `_in_string_arg` ——
            # `参见 \`npx --yes skills find "x"\` 的说明` 与 `echo "npx … find"`
            # 都能冒充「502 → npx skills find」（假绿），而 rows_with_502_and_find
            # 早已跳过它们（口径不对称）。
            if (_negated_at(_f, m.start(), m.end())
                    or _descriptive(_f, m)
                    or _not_executable(_f, m.start())):
                continue
            hit502.append((i, raw))
            break
    c("必须有一行同时写明「502/503 → npx skills find」（且该命令不是被否定的）",
      bool(hit502),
      "没有任何一行同时出现 502/503 与非否定的备用命令（否定语境不算）")

    # codex 第 5 轮复现：`上周曾经执行降级，但现在应等待恢复` 曾被判合规 ——
    # 历史叙述不是当前处置。含明确时间/过去标记的行不参与「写成 504 → 降级」。
    # 第 92 轮（grok 复核，两处都实测）：
    #  * 裸 `曾` / 裸 `过去` 是子串——`曾称超时`、`别走过去的原地重试` 会把**当前仍有效**
    #    的 504 处置整行扔掉（假红）。
    #  * 反向漏判：`当时的写法是降级 keyword` / `去年的做法是降级 keyword` 是历史叙述，
    #    却因为词表没有「当时/去年」被当成现行步骤（假绿）。
    _HIST504_RE = re.compile(r"曾经|上周|以前|此前|原先|原本|旧版|上一版|当时|去年")
    hit504 = [(i, raw) for i, raw in body
              if re.search(r"\b504\b", raw) and _has_positive(raw, "降级")
              and not _HIST504_RE.search(raw)]
    c("必须有一行写明「504 → 降级」（单次失败兜底不能整个删掉，也不能写成「禁止降级」）",
      bool(hit504), "没有任何一行同时出现 504 与未被否定的「降级」")

    # ---- 2. 整体不可用时必须指向异构备用通道 ----
    section, found = find_section(text)
    # AGY-05：section 现在带空串占位，判空必须按「有没有非空行」。
    c("必须有「上游整体不可用」的专段锚点（可见的标题或独占一行的加粗段落）",
      found and any(_r.strip() for _r, _f in section),
      "找不到这样的锚点行（围栏内/注释里的不算）")

    # 逐段校验：每个锚点自己的专段都必须给出可执行备用命令（合并校验会被次段掩护）。
    spans = find_section_spans(text)
    bad_spans = [k for k, sp in enumerate(spans, 1) if not section_has_valid_find(sp)]
    sec_hit = bool(spans) and not bad_spans
    c("该段必须给出可执行的 npx skills find 备用命令（否定句与描述性引用都不算）",
      sec_hit, "第 %s 段没有有效的 npx skills find" % (bad_spans,))

    hits = same_origin_hits(section)
    c("该段不得把 skillnet 自己的子命令当处置或备用通道（同一上游＝无效降级）",
      not hits, "段内出现同源命令：%r" % (hits[:3],))

    # ---- 3. 备用通道必须真实存在且可执行 ----
    c("备用通道对应的 find-skills 成员必须是文件",
      find_skills_path.is_file(), str(find_skills_path))
    fs_ok = False
    if find_skills_path.is_file():
        fs = find_skills_path.read_text(encoding="utf-8")
        # NEW-15-3（第 119 轮实测）：必须走逻辑行 —— `npx --yes \\` + `skills find x`
        # 这种跨反斜杠续行按物理行切会让两行都不含完整命令，被判成「没有带 --yes 的用法」。
        # C06b（第 75 轮 codex 评审；probe_r168 定位）：旧调用点用 `if not hidden`
        # 把 hidden 行**过滤掉**，于是 `_logical_lines` 永远看不到空行 -> buf 跨过
        # 空行把两段命令合并（假绿）。必须传空串占位，让 `_logical_lines` 能 flush。
        for raw, _inf in _logical_lines(
                [(r if not hidden else "", inf)
                 for _i, r, inf, hidden in walk(fs)]):
            # 第 89 轮（codex 第 4 轮报 + probe_r89 F4a 复现）：文档把命令写成 shell
            # 注释时，读者看到的是「这条命令被注释掉了」，不是「这样运行」。旧实现
            # 照样算「有带 --yes 的用法」（假绿），与判据 2 跳过围栏注释的口径不对称。
            if _inf and raw.lstrip().startswith("#"):
                continue
            _f = _ascii_fold(raw)
            for m in NPX_FIND_RE.finditer(_f):
                if _negated_at(_f, m.start(), m.end()):
                    continue
                # C07（第 75 轮 codex 评审 + 我方 verify_r153 复现）：
                # find-skills 文档只写 `` `npx --yes skills find` 的退出码曾是 0。``
                # 这类**历史/描述性引用**时，旧实现仍判「有带 --yes 的用法」（假绿）。
                # 与判据 1/逐表不变式（G2）同一口径：描述性引用不算可执行用法。
                if _descriptive(_f, m):
                    continue
                # AGY-02b（第 78 轮，建议 2）：判据 1/2/7 都已调 `_in_string_arg`，
                # 判据 3 漏了 —— find-skills 文档里只写 `echo "npx --yes skills find x"`
                # 时那条命令只是**字符串参数**，不是可执行用法（实测 evaluate=[] 假绿）。
                if _not_executable(_f, m.start()):
                    continue
                # 「带 --yes」必须查**当前这一处命中**的前缀，不能查整行 ——
                # 同一行里另一条带 --yes 的命令会掩护缺 --yes 的这条（第 103 轮绕过）。
                if _NPX_YES_RE.match(m.group(0)):
                    fs_ok = True
                    break
            if fs_ok:
                break
    c("find-skills 文档里必须至少有一条「带 --yes」的 npx skills find 用法",
      fs_ok, "find-skills 里没有可执行的备用命令（或缺 --yes，或只有「已废弃」式否定说明）")

    reg_ok, reg_detail = False, "读不到 registry.json"
    if registry_path.is_file():
        try:
            reg = json.loads(registry_path.read_text(encoding="utf-8"))
            tools = reg.get("tools") or {}
            ent = tools.get("find-skills") or {}
            path_ok = str(ent.get("path") or "").strip("/") == "tools/find-skills"
            reg_ok = (bool(ent) and ent.get("has_skill_md") is True
                      and not ent.get("disabled") and path_ok)
            reg_detail = ("registry 的 find-skills 不合格：需要 has_skill_md=true、"
                          "无 disabled、path=tools/find-skills")
        except Exception as e:  # noqa: BLE001
            reg_detail = "registry.json 解析失败：%r" % (e,)
    c("tools/registry.json 必须把 find-skills 登记为可用成员",
      reg_ok, reg_detail)

    # ---- 4. 备用命令必须带 --yes（否则 TTY 下卡在 Ok to proceed?）----
    missing_yes = []
    # 走逻辑行：续行/引用块里的命令与行内注释里的否定都得按合并后的文本判（F7）。
    # I（第 120 轮实测）：描述性引用（`` `npx skills find` 的默认行为在非 TTY 下会卡住 ``）
    # 不是让人执行的命令，不得算「缺 --yes」（假红）。`_descriptive` 已在 C 段修好闭合反引号。
    # C06b（同上）：hidden 行传空串占位，跨空行/跨围栏时必须 flush。
    for raw, _inf in _logical_lines([(r if not h else "", inf)
                                     for _i, r, inf, h in meta]):
        _f = _ascii_fold(raw)
        for m in NPX_FIND_RE.finditer(_f):
            # codex 第 5 轮（误报）：围栏里被注释掉的示例（`# npx skills find example`）
            # 不是让人执行的命令，与其它检查一致地跳过；否则合规文档被判「缺 --yes」。
            if (_negated_at(_f, m.start(), m.end()) or _descriptive(_f, m)
                    or _f.lstrip().startswith("#")):
                continue
            # AGY-02b（第 78 轮，建议 2）：与判据 1/2/3/7 同口径 —— 落在
            # `echo "npx skills find x"` 字符串参数里的命令不是可执行调用，
            # 不得算「缺 --yes」（否则合法文档被判红）。
            if _not_executable(_f, m.start()):
                continue
            # 同样按**当前命中**判，不能查整行：同行另一条带 --yes 的命令
            # 会掩护这条缺 --yes 的（第 103 轮实测绕过）。
            if not _NPX_YES_RE.match(m.group(0)):
                missing_yes.append(raw.strip()[:120])
    c("文档里的 npx skills find 备用命令必须带 --yes（否则 TTY 下会卡住）",
      not missing_yes, "缺 --yes 的行：%r" % (missing_yes[:3],))

    # ---- 5. 必须提醒「0 结果不等于没有」（且不能被否定成「不会静默」）----
    silent_ok = False
    # G4（第 75 轮 grok 评审 + 我方 verify_r153 复现）：`静默吞成` 与 `「0 结果」`
    # 被折到两行时，旧正则 `[^\n]{0,60}` 匹配不到 -> 合规提醒被判缺（假红）。
    # 先把本行与紧邻的下一可见行拼成一块再匹配。
    _SILENT_RE = re.compile(r"静默[^\n]{0,60}0\s*结果")
    _sbase = 0
    for idx, raw, _inf, hidden in meta:
        # AGY-08（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：
        # ① 围栏内的代码注释（```bash\n# npx … find 静默吞成 0 结果\n```）
        #    能直接满足判据 5（假绿）；② 标题行参与 `_cand` 与扩块，标题里的
        #    `npx` 冒充正文绑定、或正文 + 下一行标题跨块凑出「静默…0 结果」
        #    （假绿）。标题与围栏行一律不参与本判据。
        if hidden or _inf or _is_heading(raw.rstrip("\n")):
            if hidden and raw.strip():
                _sbase = 0
            continue
        # AGY-08（第 78 轮）：**缩进代码块**同样不得满足判据 5 ——
        # `    # npx --yes skills find 静默吞成 0 结果` 的 md 真值是 code_block，
        # 第 77 轮只排了围栏，实测该行让判据 5 假绿。
        #
        # 第 78 轮变异验证（M78-14）：把下面这道 `_is_indented_code` 守卫整段删掉，
        # 595 条自测**仍全绿** —— 被本判据最后那道「扩块后必须有**非否定的**
        # `npx … skills find`」兜住（缩进代码块里没有 find 命令，`silent_ok`
        # 恒为 False；dbg_r78m 逐条件追踪确认）。属**防御性冗余**，保留但不宣称
        # 有判据覆盖：一旦将来放宽「块内 find」的判定，这道守卫就是唯一防线。
        _own5, _ = _list_content_col(raw, _sbase)
        if _own5:
            _sbase = _own5
        elif (raw.strip() and _rel_indent(raw, _sbase) < 0):
            _sbase = 0
        if _is_indented_code(raw, _sbase):
            continue
        _nxt = ""
        for _k in range(idx + 1, min(idx + 2, len(meta))):
            if (meta[_k][3] or meta[_k][2] or not meta[_k][1].strip()
                    or _is_heading(meta[_k][1].rstrip("\n"))):
                break
            _nxt = meta[_k][1]
            break
        _cand = raw + ("\n" + _nxt if _nxt else "")
        sm = _SILENT_RE.search(_cand.replace("\n", " "))
        if not sm:
            continue
        # AGY-08（第 77 轮）：命中**起点**必须落在本行。旧实现允许 `sm` 起点
        # 落在拼进来的下一行，于是 idx 与命中行错位，`_pre`/`_sm_off`/`lo`/`hi`
        # 全部偏移（假绿）。**不能**把搜索范围缩到本行 —— S177r 要求跨行短语
        # 仍须识别（`静默吞成` + 换行 + `「0 结果」`）。
        # 第 77 轮变异验证（dbg_r177_cls2）：单删本守卫后 6 种语义形状**全零差**
        # —— 被上面 AGY-08a 的「标题/围栏行不参与判据 5」完全兜住（标题形状的
        # `sm` 起点本就落在下一行，被 08a 先 continue 掉）。属**防御性冗余**，
        # 保留但不宣称有判据覆盖。
        if sm.start() >= len(raw):
            continue
        raw = _cand
        # 用正则命中位置判否定，不能用 `raw.index("静默")`（那取的是全行首个）。
        if _negated_at(raw, sm.start(), sm.end()):
            continue
        # N11d（第 114 轮实测）：`find 的请求失败**没有**被静默吞成 0 结果` 是
        # **反向**表述（说它不静默），但「没有」不在全局否定词表里，于是这句被
        # 当成正向提醒（假绿）。全局表不能加「没有」（会误伤 `没有安装 X 就跑`
        # 这类修饰别的动作的句子），所以在这条判据上做局部否定。
        # 第 115 轮实测（agy 第 107 轮 NEW-7）：`没被/不是被/从不被/不会被` 也是
        # 反向表述，且提醒句常被折行 —— 必须在**展平**后判，并放宽到 16 字。
        # 展平后按**「静默」在展平串里的位置**切片。不能用 `rfind(raw[:sm.start()])`
        # 反查 —— 「静默」在本行行首时 `raw[:sm.start()]` 是**空串**，`rfind("")`
        # 返回最后一个位置，`_pre` 会变成整段（含「静默」自身），局部否定永不命中
        # （第 115 轮 S126 实测假绿）。
        # G（第 120 轮实测，agy 第 109 轮）：旧实现用 `rfind(raw[sm.start():sm.start()+2])`
        # 反查「静默」在展平串里的位置 —— 句内出现第二个「静默」时会错位到那一个，
        # 于是本句真正的否定词被漏掉（假绿），或把后半句的否定词误算到本句（假红）。
        # 改为**直接拼出精确前缀**：前两行（可见行）+ 本行 `sm.start()` 之前的部分。
        # K1（第 121 轮实测）：`_pre` 只能取**紧邻的正文续行**。旧实现无条件向前取两行，
        # 于是标题行（`### 上游不存在缓存`）与围栏内行（`echo "未曾启用"`）里的否定词
        # 被算成本句的否定 → 真提醒被判红（假红）。遇空行 / 标题 / 围栏 / 注释即停。
        _pre_lines = []
        for _j in range(idx - 1, max(-1, idx - 3), -1):
            _r, _f_j, _h_j = meta[_j][1], meta[_j][2], meta[_j][3]
            if _h_j or _f_j or not _r.strip():
                break
            if re.match(r"^\s{0,3}#{1,6}\s", _r):
                break
            _pre_lines.insert(0, _r)
        _pre = (" ".join(_pre_lines) + (" " if _pre_lines else "")) + raw[:sm.start()]
        # F7-2（第 75 轮 agy 评审 + 我方 verify_r153 复现）：跨行 `不是`
        # （`…的请求失败不是\n静默吞成「0 结果」`）实测漏检（假绿）——
        # 旧词表只有 `不是被`/`并不是`，缺裸 `不是`。
        # AGY-08（第 77 轮）：旧词表缺 `绝不`/`决不`/`不可能`/`不能`，且只查
        # **前置**否定 —— `…的请求失败绝不\n静默吞成「0 结果」` 与
        # `…会被静默吞成「0 结果」\n不会发生。` 实测全绿（假绿）。
        # AGY-07（第 78 轮，agy 第 78 轮复审 + 我方 repro_r78 复现）：
        # 裸 `不能` 误杀 —— `看到 0 结果时不能下结论 —— …静默吞成「0 结果」。`
        # 的「不能」讲的是**读者该怎么做**，与真实文档第 102 行的「不能断言」同类，
        # 却被当成本句的否定（假红）。前置否定必须排除「读者动作宾语」。
        #
        # 第 78 轮首版把窗口从 40 字收到 6 字，**收过头了** —— S154aa（>16 字局部
        # 否定）与 S130（否定词距静默超 10 字）实测假绿（dbg_r78a 第 6 节）。
        # 窗口必须保持 40 字（长定语是否定该事实的正常形状），只加读者动作宾语排除。
        if re.search(r"(?:没有|并未|从未|不曾|未曾|不存在|没被|不是被|从不被|不会被|未被|不是|绝非|决非"
                     r"|并不是|并非|不会|绝不会|绝不|决不|不可能|不能)"
                     r"[^。！？!?，,；;]{0,40}$", _pre):
            # `不能` 只有在**不接读者动作宾语**时才算否定该事实。
            if re.search(r"不能[^。！？!?，,；;]{0,40}$", _pre) and re.search(
                    r"不能[^。！？!?，,；;]{0,6}"
                    r"(?:断言|下结论|得出结论|认为|说明|以为|判断|排除)", _pre):
                pass    # 读者动作：不否定「会被静默吞成」这条事实
            else:
                continue
        # 后置否定（展平后同句）：`…吞成「0 结果」 不会发生。`
        # AGY-08#6（第 77 轮，dbg_r177d 定位）：首版用 `re.match(r"\s*(?:不会|…)")`
        # 锚定位置 0，而展平后置片段是 `」 不会发生。` —— `」` 不是空白，
        # `\s*` 匹配空后仍要求「不会」紧跟，永不命中（实测 False）。
        # 必须用 `re.search` + **有界窗口**：`[^。！？!?]{0,6}` 允许跨过闭合引号等
        # 收尾标点，但不许跨句末标点（否则会把下一句的否定连坐到本句）。
        # **首版把词表放宽到「不能/不会」是过宽**：真实文档第 102 行
        # `> **静默吞成「0 结果」**（退出码仍是 0）—— 所以看到 0 结果时不能断言…`
        # 的「不能断言」讲的是**读者该怎么做**，不是否定「会被静默吞成」这条事实
        # -> 合法提醒被判红（dbg_r177e 实测，真实文档 15/15 掉到 14/15）。
        # 因此后置否定只认**明确否定该事实发生**的词，且窗口内不许出现
        # 「断言/认为/说明」这类「读者动作」宾语（那种句子不是否定）。
        _flat_post = _cand.replace("\n", " ")[sm.end():]
        # AGY-07c（第 78 轮）：词表补 `绝不会`/`决不会`（裸形式，`…吞成「0 结果」，绝不会。`
        # 实测假绿），但**必须排除修饰别的谓语的 `并不会`/`不会`** ——
        # `…静默吞成「0 结果」，并不会报错。` 的「不会」否定的是「报错」，不是「静默」，
        # 旧实现把 `并不会` 收进词表导致这条合法提醒被判红（假红）。
        # 判据：否定词后必须**紧跟「发生/出现」这类指代本事实的谓语**，或以句末收尾。
        # codex 第 5 轮复现：`$` 分支在 `_flat_post` 为空时恒真 —— 正确提醒若直接
        # 以「0 结果」收尾，会被这句误判成「被否定」而整条跳过（假红）。只有真的还有
        # 后置文字时才做否定判定。
        if _flat_post.strip() and re.search(
                r"^[^。！？!?]{0,6}"
                r"(?:(?:绝不会|决不会|不会|绝不|决不|不可能|并不会|并未|没有)"
                r"(?:发生|出现)|(?:绝不会|决不会|绝不|决不)[。！？!?]|$)",
                _flat_post):
            continue
        # 段必须按**可见文本**拼：注释块与围栏分隔行不得进段（否则注释里的
        # `npx --yes skills find` 会冒充绑定，第 104 轮 F7 实测绕过）。
        lo, hi = idx, idx
        # B14b：扩块遇到围栏标记行 / 围栏内行 / 注释行立即截断 —— 上一段紧挨着
        # 无空行的代码围栏时，旧实现会一路爬进围栏，把里面的 `npx … find`
        # 当成本句的绑定（实测假绿）。
        # H（第 120 轮实测）：扩块不得越过标题行 —— 否则上方标题里的否定词
        # （`### 上游不存在缓存`）会被算成本句的否定（假红）。
        while (lo > 0 and meta[lo - 1][1].strip()
               and not meta[lo - 1][2] and not meta[lo - 1][3]
               and not re.match(r"^\s{0,3}#{1,6}\s", meta[lo - 1][1])):
            lo -= 1
        while (hi + 1 < len(meta) and meta[hi + 1][1].strip()
               and not meta[hi + 1][2] and not meta[hi + 1][3]
               and not re.match(r"^\s{0,3}#{1,6}\s", meta[hi + 1][1])):
            hi += 1
        block = "\n".join(meta[j][1] for j in range(lo, hi + 1) if not meta[j][3])
        if not re.search(r"\bfind\b", block, re.I):
            continue
        # 提醒句若明说「与 … 无关」，那段备用命令并不绑定这条提醒（假绿）。
        # 第 115 轮实测（agy 第 107 轮 NEW-7 假红）：`与…无关` 太宽 —— 正常备注
        # 「（与本地环境无关）」被整块误杀（假红）。只认**主语是 skillnet/find** 的
        # 免责句，且必须是「与 <主语> 无关」而非任意插入语。
        # NEW-9b（第 119 轮实测）：旧写法 `与 … (skillnet|find) … 无关` 允许中间夹
        # 任意名词，于是「（与 skillnet **密钥**无关）」把整句豁免掉，正常的 find
        # 静默提醒被判红（假红）。免责必须**只针对命令本身**：无关要直接跟在主语后。
        # K2（第 121 轮实测）：`skillnet` 主语仍要求「无关」紧跟（否则
        # `（与 skillnet 密钥无关）` 会被误豁免 = 假红），但 `find` 主语必须允许
        # 有界间隔 —— `（与 \`npx --yes skills find\` 这个备用发现通道完全无关）`
        # 讲的是别的机制，不得算 find 的提醒（假绿）。
        if (re.search(r"与\s*`?skillnet`?\s*(?:本身)?\s*无关", block, re.I)
                or re.search(r"与[^。！？!?，,；;]{0,30}\bfind\b"
                             r"[^。！？!?，,；;]{0,40}无关", block, re.I)):
            continue
        # 「静默…0 结果」这条提醒若整句在讲 skillnet（`skillnet` 不会静默…），
        # 说的是另一条通道；必须有**非否定的** `npx … skills find` 出现才算绑到备用通道。
        # 第 105 轮实测：提醒句自己在讲 skillnet（`skillnet` … 静默）时，同句后面
        # 挂的 `npx … skills find` 说的是「改用什么」，并不等于「提醒 find 会静默」。
        # B14a：主语判定必须双向 —— `skillnet` 可能写在「静默」之后
        # （`静默吞成 0 结果的是 skillnet（与 npx … 不同）`），只查前向会漏判。
        # N11a（第 114 轮实测）：提醒句常被折行/引用块拆成多行，单行正则看不见
        # 另一行的主语 skillnet，于是「讲 skillnet 静默」的句子冒充成「find 静默」。
        # 判主语要看**展平后**的整块（换行折成空格），但仍不许跨句号。
        _flat = block.replace("\n", " ")
        # K3（第 121 轮实测）：对比短语必须在**含本次「静默」的同一句**里找。
        # 旧实现扫整块，跨句的 `这与 \`skillnet\` 旧文档不同。` 会把讲 skillnet
        # 静默的句子整块豁免（假绿）。
        _prefix_b = "\n".join(meta[j][1] for j in range(lo, idx) if not meta[j][3])
        _sm_off = (len(_prefix_b) + 1 if _prefix_b else 0) + sm.start()
        _s_lo = max((_flat.rfind(ch, 0, _sm_off) for ch in "。！？!?"), default=-1) + 1
        _cands = [p for ch in "。！？!?" if (p := _flat.find(ch, _sm_off)) >= 0]
        _s_hi = min(_cands) if _cands else len(_flat)
        _sent = _flat[_s_lo:_s_hi]
        # NEW-8（第 119 轮实测）：40 字窗口不够 —— 实测一句里 `skillnet` 与
        # 「静默」相距 71 字，主语守卫命中不了，讲 skillnet 的句子被当成 find 的
        # 提醒（假绿）。同一句内放宽到 80 字，并显式排除句末标点。
        if (re.search(r"`?skillnet`?[^。！？!?；;|]{0,80}静默", _flat, re.I)
                or re.search(r"静默[^。！？!?；;|]{0,80}`?skillnet`?", _flat, re.I)):
            # 第 115 轮实测（agy 第 107 轮 NEW-7）：
            # ① 缺 re.I → 大写 `SKILLNET` 绕过主语守卫（假绿）；
            # ② 提醒句里**合规地对比**提及 skillnet（`…（与 skillnet 返回 502 不同）`）
            #    不是「在讲 skillnet 静默」，主语守卫不该整块豁免（假红）。
            #    对比词/并列介词出现时主语不是 skillnet，不豁免。
            # NEW-9a（第 119 轮实测）：旧表含单字 `同` —— `同上，\`skillnet\` … 静默`
            # 被当成「在对比 skillnet」，主语守卫整块豁免，讲 skillnet 的句子冒充
            # find 的提醒（假绿）。对比必须显式（不同/不一样/区别/无关/而非），
            # 且左向也必须落到对比词上，不能只靠「与 … skillnet」就豁免。
            # F7-1（第 75 轮 agy 评审 + 我方 verify_r153 复现）：第二支只要求
            # `skillnet` 后面跟对比词，于是
            # `` `skillnet` 的两种模式不同，请求失败都会静默吞成「0 结果」``
            # 里「两种模式不同」命中第二支、整块被豁免（假绿）。
            # 第二支必须也要求**前面有并列介词**（与/和/跟/不像/不同于）。
            _cmp = re.search(r"(?:与|和|跟|不像|不同于)[^。！？!?；;|]{0,12}`?skillnet`?"
                             r"[^。！？!?；;|]{0,10}(?:不同|不一样|区别|无关|而非|而不是)",
                             _sent, re.I)
            if not _cmp:
                continue
        # codex 第 5 轮复现：扫整块时「缓存查询失败会被静默吞成『0 结果』。
        # 另见 `npx --yes skills find`。」把下一句的旁注当成 find 的提醒（假绿）。
        # 但也不能要求同句 —— skillnet 文档里提醒句只讲「静默吞成 0 结果」，
        # `find` 出现在同一块的另一句里（真值合规，要求同句会假红）。
        # 折中：块内扫，但**跳过「另见/参见/详见/参考」引出的旁注**。
        _fb = _ascii_fold(block)
        # 裸 `见` 太宽：`所以看到 0 结果时…` 的「看到」、`可见`、`意见` 都会命中，
        # 把真提醒判成旁注（S154u/S154v/S175y 三条正例假红）。只认明确的旁注词。
        # 第 92 轮（grok 复核）：旁注窗口按**子句**算，不是数 8 个字 ——
        # `另见官方说明书中的完整示例 npx --yes skills find "x"` 间隔 12 字，
        # 旧 `{0,8}` 匹配不上，旁注里的 find 被当成「这条提醒绑定的命令」（假绿）。
        _ASIDE_RE = re.compile(r"(?:另见|参见|详见|参考|见(?:下|上)文)"
                               r"[^。！？!?]*$")
        for m in NPX_FIND_RE.finditer(_fb):
            if _ASIDE_RE.search(_fb[:m.start()]):
                continue
            if not _negated_at(_fb, m.start(), m.end()):
                silent_ok = True
                break
        if silent_ok:
            break
    c("必须提醒 find 的失败会被静默吞成 0 结果（且不是被否定成「不会静默」）",
      silent_ok, "没有「静默…0 结果」的正向提醒，或那句没和 find 绑在一起")

    # ---- 6. 装完必须纳管进本仓路由（正向表述，不能说成「不用跑」）----
    # J（第 120 轮实测）：必须走逻辑行 —— `装完不要运行 python scripts/auto_router.py \`
    # + `install-skill <目录>` 的否定词在上一行，逐物理行扫会漏判（假绿）。
    # 同时补 `m.end()` 与 `_ascii_fold`（B 段已修好路径 `/` 不再误切子句）。
    inst_ok = False
    # C06b（同上）：hidden 行传空串占位，跨空行/跨围栏时必须 flush。
    for raw, _inf in _logical_lines([(r if not h else "", inf)
                                     for _i, r, inf, h in meta]):
        _f = _ascii_fold(raw)
        # C09a（第 75 轮 codex 评审 + 我方 verify_r153 复现）：`uninstall-skill`
        # 里的 `install-skill` 子串被当成纳管提醒（假绿）。必须加命令词边界：
        # 前面不能是字母数字或连字符。
        # R76-06（第 76 轮 codex 复审 + 我方 locate_r176 复现）：左边界挡住了
        # `uninstall-skill`，但**右边界缺失** -> `install-skill-guide.md` 里的
        # `install-skill` 前缀照样被当成纳管提醒（假绿）。必须同时要求
        # 后面不是字母数字/连字符/下划线（即完整的命令词）。
        # AGY-16a（第 77 轮，agy 第 76 轮复审 + 我方 repro_r177 复现）：左边界
        # 漏了 `_` -> `my_install-skill` 的子串被当成纳管提醒（假绿）。
        # 第 89 轮（codex 第 4 轮报 + probe_r89 F5 复现）：只认命令**词形**时，
        # 「`install-skill` 是一个子命令名。」这种**描述**也能当纳管提醒（假绿）。
        # 判据要的是「照着能跑」，因此必须给出 `auto_router.py install-skill` 这个
        # 可执行形状（`<目录>` 之类占位符无所谓）。右边界仍保留 —— 它挡住
        # `install-skills` / `install-skill-extra` / `install-skill-guide.md`。
        # codex 第 5 轮复现：围栏里被注释掉的 `# python scripts/auto_router.py
        # install-skill ./example` 与 `echo` 打印的同一串都曾被当成纳管提醒（假绿）——
        # 与其它检查同口径：注释行与 printf/echo 参数不是可执行步骤。
        if _f.lstrip().startswith("#"):
            continue
        for m in re.finditer(
                r"auto_router\.py[\s`]+install-skill(?![A-Za-z0-9_-])", _f):
            # 第 92 轮（grok 复核）：历史叙述（`此前曾经执行 …，现在不再纳管`）与
            # 旁注（`另见 python scripts/auto_router.py install-skill … 的帮助页`）
            # 都不是「装完还要纳管」的当前步骤（假绿）。与备用命令那套过滤同口径。
            if re.search(r"(?:另见|参见|详见|参考|见(?:下|上)文)", _f[:m.start()]):
                continue
            # `_historical_at` 会用 PRESCRIBE_WORDS 解除历史豁免，而「执行」就是处方词——
            # `此前曾经执行 … install-skill` 反而被判成现行步骤。这里按**过去时间词**独立判，
            # 不看处方词（实测 S202f 需要）。
            if re.search(r"(?:曾经|此前|上周|以前|原先|原本|旧版|上一版|当时|去年)",
                         _f[:m.start()]):
                continue
            if (_negated_at(_f, m.start(), m.end())
                    or _not_executable(_f, m.start())
                    or _historical_at(_f, m.start())
                    or _descriptive(_f, m)):
                continue
            inst_ok = True
            break
        if inst_ok:
            break
    c("必须提醒装完还要 install-skill 纳管（否则路由不到；「不需要跑」不算）",
      inst_ok, "文档没有正向的 install-skill 纳管提醒")

    # ---- 7. 逐表不变式：写 504 的表里必须也有 502/503 → 备用命令 ----
    tables, table_idxs, skipped = parse_tables(text)
    c("必须至少存在一张含 504 的决策表（否则逐表不变式在空转）",
      any(rows_with_504(tb) for tb in tables),
      "切出 %d 张表，没有任何一张含 504" % len(tables))

    bad = [n for n, tb in enumerate(tables, 1)
           if rows_with_504(tb) and not rows_with_502_and_find(tb)]
    c("凡是写 504 的决策表，同一张表里必须也有「502/503 → npx skills find」（非否定的）",
      not bad, "有 %d 张表只写了 504：表序号 %s" % (len(bad), bad))
    # R76-04（第 76 轮 codex 复审 + 我方 locate_r176 复现）：判据 7 只在
    # `rows_with_504` 非空时触发，于是「只写 503、处置是等待恢复」的表
    # 完全没有备用通道也不检查（假绿）。方向对称：凡是写了 502/503 的表，
    # 处置也必须是换通道。probe_r176b 实测零回归。
    bad2 = [n for n, tb in enumerate(tables, 1)
            if not rows_with_504(tb)
            and any(re.search(r"\b50[23]\b", _ln) for _ln in _table_body(tb))
            and not rows_with_502_and_find(tb)]
    c("只写 502/503 的决策表也必须给出「→ npx skills find」处置（非否定的）",
      not bad2, "有 %d 张表写了 502/503 却没给备用通道：表序号 %s"
      % (len(bad2), bad2))

    # 第 89 轮（codex 第 4 轮报 + probe_r89 F3a 复现）：上面两条只要求「表里**存在**
    # 一条满足的行」，于是
    #   | 502 / 503 | 立刻换通道 `npx … find` |
    #   | 503 | 等待上游恢复，继续原地重试 |
    # 可以并存且全绿 —— 后一行把结论直接推翻，读者完全可以照着「继续原地重试」做。
    # 逐**行**校验：凡是点了 502/503 的表体行，处置就必须是换通道。
    bad3 = []
    for _tb in tables:
        _hc = len(_table_cells(_tb[0])) if _tb else 0
        for _ln in _table_body(_tb):
            _fb = _ascii_fold(_ln)
            _m5 = re.search(r"\b50[23]\b", _fb)
            if not _m5:
                continue
            # 标签落在渲染时被丢弃的列里 → 这行没告诉读者是 502/503，不参与本判据。
            if _hc and _cell_index_at(_fb, _m5.start()) >= _hc:
                continue
            # codex 第 5 轮：「先重试故障通道，之后用 npx … find」也算冲突
            # （同一行里命令在场，但结论被前半句推翻）。
            if not _row_fallback_ok(_fb, _hc) or _retry_before_fallback(_fb):
                bad3.append(_ln.strip()[:80])
    c("凡是点了 502/503 的表体行，处置都必须指向换通道（不能另起一行写「继续重试」）",
      not bad3, "有 %d 行写了 502/503 却没给换通道处置：%r" % (len(bad3), bad3[:3]))

    # ---- 8. 含 5xx 的竖线行必须归入某张表（切表漏掉的决策行不算数）----
    orphans = []
    _ostack = []
    for idx, raw, in_fence, hidden in meta:
        if hidden or in_fence:
            if (hidden and raw.strip() and raw == raw.lstrip(" \t")
                    and not raw.lstrip(" \t").startswith(">")):
                _ostack.clear()
            continue
        _ostack, _, _orest, _, _obase, _, _ = _ctx_step(
            raw, _ostack, update=True, pop_outdent=True
        )
        if _is_indented_code(_orest, _obase):
            continue
        if not re.search(r"(?<!\\)(?:\\\\)*\|", strip_prefix(_orest, _obase)):
            continue
        if not re.search(r"\b50[234]\b", raw):
            continue
        if idx in table_idxs:
            continue
        orphans.append(raw.strip()[:120])
    c("凡是含 5xx 的竖线行都必须归入某张表（切表漏掉的决策行不算数）",
      not orphans, "有 %d 行含 5xx 却没归入任何表：%r" % (len(orphans), orphans[:3]))

    return [r[0] for r in results if not r[1]], results


# ==========================================================================
# 自测：每个反例都必须被判据抓到，并且**按失败条目名**断言。
# ==========================================================================

BASE_GOOD = """# skillnet

## Process

### Step 1: Pre-Task Search

```bash
skillnet search "code review" --limit 5
```

### 上游整体不可用时必须换通道（2026-12-05 实测）

502 / 503 / 连接被拒 / DNS 失败或连续两次 5xx 时，立刻换通道，别再试 skillnet：

```bash
npx --yes skills find "code review"
```

> `npx --yes skills find` 的请求失败会被**静默吞成「0 结果」**（退出码仍是 0）。

装完之后还要纳管进本仓路由：`python scripts/auto_router.py install-skill <目录>`。

| 现象 | 处置 |
| --- | --- |
| 504 Gateway Timeout（偶发） | 降级 keyword + 英文关键词继续主任务，不重试 |
| **502 / 503 / 连接失败**（上游整体挂） | **立刻换通道** `npx --yes skills find "<英文关键词>"` |
"""

ANCHOR = "### 上游整体不可用时必须换通道（2026-12-05 实测）\n"
ROW_FALLBACK = '**立刻换通道** `npx --yes skills find "<英文关键词>"`'
ROW_504 = "降级 keyword + 英文关键词继续主任务，不重试"
SILENT = ("`npx --yes skills find` 的请求失败会被**静默吞成「0 结果」**"
          "（退出码仍是 0）。")
INSTALL = ("装完之后还要纳管进本仓路由："
           "`python scripts/auto_router.py install-skill <目录>`。\n")
FENCE_CMD = 'npx --yes skills find "code review"'

# 第 115 轮补判据用：文档尾部三件套（表 + 静默提醒 + install 提醒），
# 供 S119/S120 这类「自造文档骨架」的用例复用，保证其余判据不连带变红。
TBL_TAIL = ("| 现象 | 处置 |\n| --- | --- |\n"
            "| 504 偶发 | 降级 keyword |\n"
            '| **502 / 503** | **立刻换通道** `npx --yes skills find "x"` |\n'
            "\n")
SIL_TAIL = ("提醒：`npx --yes skills find` 的请求失败会被"
            "**静默吞成「0 结果」**。\n")
INS_TAIL = "装完还要纳管：`python scripts/auto_router.py install-skill <目录>`。\n"

# 期望的失败条目名（子串）。按名字断言：任意无关报错不算「抓到了」。
EXPECT = {
    "missing": "必须存在",
    "502": "必须有一行同时写明「502/503 → npx skills find」",
    "504": "必须有一行写明「504 → 降级」",
    "anchor": "必须有「上游整体不可用」的专段锚点",
    "sec_find": "该段必须给出可执行的 npx skills find",
    "same": "该段不得把 skillnet 自己的子命令",
    "fs_file": "find-skills 成员必须是文件",
    "fs_yes": "find-skills 文档里必须至少有一条",
    "reg": "registry.json 必须把 find-skills 登记为可用成员",
    "yes": "备用命令必须带 --yes",
    "silent": "静默吞成 0 结果",
    "install": "install-skill 纳管",
    "t504": "至少存在一张含 504 的决策表",
    "inv": "凡是写 504 的决策表",
    "orphan": "含 5xx 的竖线行",
    "row502": "凡是点了 502/503 的表体行",
    # 第 104 轮 grok F7：四条结构契约原来只有「挂上了」没有「断言到」——EXPECT 里
    # 没有它们的名字，删掉 evaluate() 里那四行 c() 自测照样全绿。这四个键是唯一
    # 覆盖，配套的 S210a-d 各自只引入一种违规，删任一守卫必有一条用例变红。
    "nest": "文档不得有嵌套表",
    "html_tbl": "文档不得有行首 HTML",
    "col0": "行首竖线必须在第 0 列",
    "lazy_tbl": "不得紧跟在列表项",
}


def _mut(old: str, new: str) -> str:
    assert old in BASE_GOOD, "自测基线里没有 %r" % old
    return BASE_GOOD.replace(old, new, 1)


def _cases():
    """(标签, 期望失败的判据键, 变异后的文档文本)。

    变异验证（mut_r103）要求：**每条守卫都要有一条只靠它才能抓到的用例**。
    多条守卫叠加时互相兜底，删掉其中一条测试照样绿 —— 所以下面的用例都按
    「只让目标守卫可能命中」的形状构造。
    """
    fence_extra = FENCE_CMD + "\n" + 'skillnet search "code review"'
    table_504_only = (
        "| 现象 | 处置 |\n| --- | --- |\n| 504 偶发 | 降级 keyword |\n")
    return [
        # --- 第 92 轮：grok 独立复核（xAI）报 8 条判据缺陷，逐条复现后修掉 6 条 ---
        # a（防假红）：`echo-server` 曾被 `\b` 当成打印动词 → 可执行的备用通道被丢掉。
        ("S202a 打印动词必须整词：echo-server 后面仍是可执行备用命令", None,
         _mut(ROW_FALLBACK, 'echo-server 挂了就 npx --yes skills find "<英文关键词>"')),
        # b（防假红）：`重试预算已用完` 里的「重试」是名词，不是「先重试故障通道」。
        ("S202b 「重试预算已用完」不算「先重试故障通道」", None,
         _mut("| **502 / 503 / 连接失败**（上游整体挂） |",
              "| **502 / 503**（重试预算已用完） |")),
        # c（防假红）：裸 `曾` 命中「曾称超时」，把当前仍有效的 504 处置整行扔掉。
        ("S202c 504 行写「偶发，曾称超时」仍是有效的 504 → 降级", None,
         _mut("| 504 Gateway Timeout（偶发） |", "| 504 Gateway Timeout（偶发，曾称超时） |")),
        # d（防假绿）：反过来，「当时的写法是降级」是历史叙述，不能算现行处置。
        ("S202d 504 处置写成「当时的写法是…」必须判红（历史叙述）", "504",
         _mut(ROW_504, "当时的写法是降级 keyword")),
        # e（防假绿）：旁注窗口按子句算——长「另见」里的 find 不再绑定静默提醒。
        ("S202e 长旁注里的 find 不算「静默提醒绑定的命令」", "silent",
         _mut(SILENT, "请求失败会被**静默吞成「0 结果」**。"
                      "另见官方说明书中的完整示例 npx --yes skills find \"x\"。")),
        # g（防假绿）：ATX 标题能冒充「502 → 备用命令」这一行（判据 5 早已跳过标题，
        #    判据 1 原来没有）——删掉表格里的 502 行、只留一个标题，必须判红。
        ("S202g ATX 标题不得冒充「502 → 备用命令」那一行", "502",
         _mut("| **502 / 503 / 连接失败**（上游整体挂） | " + ROW_FALLBACK + " |\n", "")
         + "\n# 502 时 npx --yes skills find \"x\"\n"),
        # f（防假绿）：历史叙述的 install-skill 不是「装完还要纳管」的当前步骤。
        ("S202f 历史叙述的 install-skill 不算纳管提醒", "install",
         _mut(INSTALL, "此前曾经执行 python scripts/auto_router.py install-skill <目录>，"
                       "现在不再纳管。\n")),
        # --- N1 否定语境 ---
        ("S10 502 行的备用命令写成「禁止用 npx --yes skills find」，必须 FAIL",
         "502", _mut(ROW_FALLBACK,
                      "禁止用 `npx --yes skills find`，请原路重试 skillnet")),
        ("S10b 判据 2 被否定：把 504 行写成「禁止降级，必须反复重试」，必须 FAIL",
         "504", _mut(ROW_504, "禁止降级，必须反复重试 vector 直到成功")),
        ("S10c 引用块里的备用命令缺 --yes，也必须被查到",
         "yes", _mut(INSTALL, INSTALL + '\n> 备用命令：npx skills find "code review"\n')),
        ("S10d 把「静默吞成 0 结果」改成否定句，必须 FAIL",
         "silent", _mut(SILENT,
                        "`skillnet` 不会静默返回「0 结果」，所以 0 结果就是没有。")),
        # 只靠「静默那句不能被否定」这一条守卫：句子里仍带 npx … skills find，
        # 去掉否定检查（M103-20）它就会变绿。
        ("S10d2 「npx skills find 不会静默返回 0 结果」整句被否定，必须 FAIL",
         "silent", _mut(SILENT,
                        "`npx --yes skills find` 不会静默返回「0 结果」，"
                        "所以 0 结果就是没有。")),
        ("S10e 把 install-skill 说成「不需要跑」，必须 FAIL",
         "install", _mut(INSTALL, "装完不需要跑 install-skill，直接可用。\n")),
        # 只靠「逐表不变式」这一条：行级判据要求 502/503 同行出现，删掉后它不红。
        ("S10f 502 行保留、备用命令改成否定语境 → 只剩逐表不变式能抓，必须 FAIL",
         "inv", _mut("| **502 / 503 / 连接失败**（上游整体挂） | "
                     + ROW_FALLBACK + " |\n",
                     "| 502 / 503 / 连接失败 | 禁止用 `npx --yes skills find`，"
                     "原路重试 skillnet |\n")),
        # --- codex 第 5 轮复核（4 条假绿 / 1 条假红）---
        # 同一行里「先重试故障通道，之后用 npx … find」= 结论被前半句推翻。
        ("S199a 502 行写成「先重试 skillnet，之后用 npx … find」必须 FAIL",
         "row502", _mut(ROW_FALLBACK,
                        "先用 `skillnet search \"x\"` 重试，之后用 "
                        "`npx --yes skills find \"x\"`")),
        # 围栏注释里的纳管命令不是可执行步骤。
        ("S199b 纳管提醒写在围栏注释里必须 FAIL", "install",
         _mut(INSTALL, '```bash\n# python scripts/auto_router.py '
                       'install-skill ./example\n```\n')),
        # 历史叙述不是当前处置。
        ("S199c 504 处置写成历史叙述（上周曾经降级）必须 FAIL", "504",
         _mut(ROW_504, "上周曾经执行降级，但现在应等待恢复")),
        # 静默提醒讲的是别的故障，只是同一块里「另见 find」。
        ("S199d 静默提醒讲别的故障、同块另见 find 必须 FAIL", "silent",
         _mut(SILENT, "缓存查询失败会被静默吞成「0 结果」。"
                      "另见 `npx --yes skills find`。")),
        # 反方向：围栏里注释掉的示例不得被判「缺 --yes」（假红）。
        ("S199e 围栏里注释掉的 find 示例不得被判缺 --yes（防假红）", None,
         BASE_GOOD + '\n```bash\n# npx skills find example\n```\n'),

        # --- N4 同源命令的四种绕过 ---
        ("S3 围栏内再写一条 skillnet search，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra)),
        ("S3a 围栏内用 `\\` 续行写 skillnet search，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra.replace(
             'skillnet search "code review"',
             'skillnet \\\n  search "code review"'))),
        ("S3b 围栏内用带参选项 --config foo.yaml 写 skillnet search，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra.replace(
             "skillnet search", "skillnet --config foo.yaml search"))),
        ("S3c 正文列表里写「502 时备用：`skillnet search`」，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra.replace(
             'skillnet search "code review"',
             '- 502 时备用：`skillnet search "code review"`'))),
        ("S3d 正文里「改用 skillnet search」，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra.replace(
             'skillnet search "code review"',
             '改用 skillnet search "code review" 即可'))),
        # 5xx 不出现在这一行 → 退回旧「只扫 5xx 表行/围栏」口径就抓不到。
        # 必须落在**围栏之外**：FENCE_CMD 本身在 ```bash 里，用 `_mut(FENCE_CMD, …)`
        # 追加的行也在围栏内，会被 in_fence 那一支兜住，删掉「无 5xx 就跳过」这条
        # 守卫它照样绿（变异 M103-14 实测零差异）。故追加在 INSTALL 那行之后。
        ("S3f 专段正文（围栏外、无 5xx）里写 skillnet search，必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n备用方案：skillnet search "x"\n')),
        # 非围栏、无 5xx 的普通正文行里出现 skillnet 子命令。
        ("S3g 专段正文里直接写「也可以 skillnet search」，必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n也可以 skillnet search "code review"。\n')),
        ("S3e 「`skillnet search` 的两种模式」是描述性引用，不得误判同源",
         None, _mut(FENCE_CMD, FENCE_CMD + "\n\n`skillnet search` 的两种模式打同一个上游。")),
        # 历史实测引用不得误判同源（否则真实文档第 128 行那条会被假红）。
        ("S3h 「实测 skillnet search 的五个结果」是历史引用，不得误判同源",
         None, _mut(FENCE_CMD,
                    FENCE_CMD + '\n\n实测 skillnet search "code review" 的五个结果里有三个都是 343601。')),
        # --- N5 find_section 的三种绕过 ---
        ("S14 用 #### 子标题把同源命令藏进子节，必须判同源",
         "same", _mut(ANCHOR, ANCHOR + "#### 备用命令\n\n```bash\n"
                      'skillnet search "code review"\n```\n\n')),
        ("S14a 用多行 HTML 注释包住锚点，锚点判据必须 FAIL",
         "anchor", _mut(ANCHOR, "<!--\n" + ANCHOR + FENCE_CMD + "\n-->\n")),
        ("S14b 锚点写在无前导竖线的表头单元格里，不得冒充锚点",
         "anchor", _mut(ANCHOR, "**上游整体不可用** | 处置\n--- | ---\n"
                      "502 | npx --yes skills find x\n\n")),
        ("S14c 「**提示**：如果上游整体不可用…」不是在给专段，不得算锚点",
         "anchor", _mut(ANCHOR, "**提示**：如果上游整体不可用请参考下表。\n")),
        # 锚点写在围栏里：围栏内的 ### 不是标题（真实文档第 94 行的同类形状）。
        ("S14d 锚点写在代码围栏里，不得算专段锚点",
         "anchor", _mut(ANCHOR, "```bash\n# " + ANCHOR + FENCE_CMD + "\n```\n\n")),
        # 锚点行本身用行首内联反引号收尾：不得因此被当成围栏开启而吞掉专段。
        # --- N3 parse_tables 的三种形状 ---
        ("S15 空行分隔的第二张表只写 504，必须被逐表不变式抓到（表二不得整张消失）",
         "inv", BASE_GOOD + "\n" + table_504_only),
        ("S16 把 502 行整行删掉，逐表不变式与行级判据都必须 FAIL",
         "inv", _mut("| **502 / 503 / 连接失败**（上游整体挂） | "
                     + ROW_FALLBACK + " |\n", "")),
        ("S16a 把 504 行删光，含 504 的表判据必须 FAIL",
         "t504", _mut("| 504 Gateway Timeout（偶发） | " + ROW_504 + " |\n", "")),
        ("S16b 把 502 换成 5020（子串假绿），必须 FAIL",
         "inv", _mut("**502 / 503 / 连接失败**", "**5020 / 5031 端口异常**")),
        # 单列表：is_sep 退回「≥2 列」长正则时整张表切不出来 → 504 表判据变红。
        ("S16c 单列决策表只写 504，必须被逐表不变式抓到（is_sep 不得要求 ≥2 列）",
         "inv", BASE_GOOD + "\n| 现象 |\n| --- |\n| 504 偶发 |\n"),
        # 无行首竖线的标准 GFM 表：必须被切出来（漏掉就是假绿，故按负向断言）。
        # 决策行漏进表格之外（含 5xx 却不是合法表）：只有「孤儿行」判据能抓。
        ("S24 含 5xx 的竖线行落在表格之外（切表漏掉），必须 FAIL",
         "orphan", BASE_GOOD + "\n| 502 / 503 连接失败 | 换通道 |\n"),
        # --- 其余基础判据 ---
        ("S2 把锚点改成别的话，段落判据必须 FAIL",
         "anchor", _mut(ANCHOR, "### 换通道的说明\n")),
        ("S4 备用命令写成大写 SKILLNET search，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra.replace("skillnet", "SKILLNET"))),
        ("S5 备用命令写成 skillnet --mode keyword，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra.replace(
             "skillnet search", "skillnet --mode keyword"))),
        ("S6 备用命令写成 skillnet --verbose search，必须判同源",
         "same", _mut(FENCE_CMD, fence_extra.replace(
             "skillnet search", "skillnet --verbose search"))),
        ("S7 备用命令去掉 --yes，必须 FAIL",
         "yes", _mut(FENCE_CMD, 'npx skills find "code review"')),
        # 专段判据本身：锚点下的备用命令全被否定时，该段必须判「无有效备用命令」。
        # 注意形状：注释块必须在**围栏之外**——围栏里的 `<!--` 是普通文本
        # （CommonMark），塞进围栏里等于什么都没测到（本轮实测踩过）。
        ("S25 专段内的备用命令全被否定，该段判据必须 FAIL",
         "sec_find", BASE_GOOD
         .replace("```bash\n" + FENCE_CMD + "\n```", "<!--\n" + FENCE_CMD + "\n-->", 1)
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`，原路重试 skillnet", 1)),
        # --- 第 104 轮：agy 第 103 轮 5 条必须修的固化用例 ---
        # 1. 锚点
        # 注意形状：`**提示**：如果…` 根本进不了加粗分支（正则要求行首就是锚点），
        # 拿它当用例会让「第二个加粗对」这条守卫永远测不到（变异 M104-1 实测零差异）。
        ("S28 `**提示**：如果上游整体不可用，**请换通道**` 不得冒充锚点",
         "anchor", _mut(ANCHOR, "**提示**：如果上游整体不可用，**请换通道**\n")),
        ("S28z `**上游整体不可用**：立刻换通道，**别原地重试**` 不得冒充锚点（第二个加粗对）",
         "anchor", _mut(ANCHOR, "**上游整体不可用**：立刻换通道，**别原地重试**\n")),
        ("S28a 锚点写在缩进代码块里，不得算锚点",
         "anchor", _mut(ANCHOR, "    **上游整体不可用时必须换通道：**\n    " + FENCE_CMD + "\n")),
        ("S28b 第二个锚点里藏同源命令，必须判同源（不得只查首个锚点）",
         "same", BASE_GOOD + '\n### 上游整体不可用（补充）\n\n```bash\n'
                           'skillnet search "code review"\n```\n'),
        ("S28c 加粗锚点在 `##` 下，`###` 子节里的同源命令必须判同源（不得硬编码层级 3）",
         "same", "## Process\n\n**上游整体不可用时必须换通道：**\n" + FENCE_CMD
         + '\n\n### 备用子节\n\n```bash\nskillnet search "x"\n```\n'),
        ("S28d 加粗锚点之前的 `###` 子节不得算进专段",
         None, _mut("## Process\n", "## Process\n\n### 子节\nskillnet search \"x\"\n")
         .replace(ANCHOR, "**上游整体不可用时必须换通道：**\n" + FENCE_CMD + "\n")),
        # 2. walk 的 HTML 注释
        ("S29 行内注释不得让 504 决策行从切表里消失（必须被逐表不变式抓到）",
         "inv", BASE_GOOD + "\n| 现象 | 处置 |\n| --- | --- |\n| 504 <!-- x --> | 降级 |\n"),
        ("S29a `<!-- ok --> <!-- hidden` 的第二个未闭合注释必须遮住后续锚点",
         "anchor", _mut(ANCHOR, "<!-- ok --> <!-- hidden\n" + ANCHOR + FENCE_CMD + "\n-->\n")),
        # 3. 判据 3/4/5 的整行误用
        ("S30 同行另一条带 --yes 的命令不得掩护缺 --yes 的那条",
         "yes", _mut(INSTALL, INSTALL
                     + '\nnpx --yes skills find "a" && npx skills find "b"\n')),
        ("S30a 提醒句明说「与 … 无关」时不得算绑到备用通道",
         "silent", _mut(SILENT, "`skillnet` 的请求失败会被**静默吞成「0 结果」**"
                               "（与 `npx --yes skills find` 无关）。")),
        # 4. 否定语境
        ("S31 后置否定「已废弃，不要运行」必须让专段判据 FAIL",
         "sec_find", _mut(FENCE_CMD, "`npx --yes skills find` 已废弃，不要运行。")
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")),
        ("S31a 后置否定「是错的」必须让专段判据 FAIL",
         "sec_find", _mut(FENCE_CMD, "npx --yes skills find 是错的")
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")),
        ("S31b 长定语前置否定（距离 > 12 字）必须 FAIL",
         "sec_find", _mut(FENCE_CMD, "禁止在任何网络故障情况下私自运行 " + FENCE_CMD)
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")),
        # 后置否定若只删「予以禁止」这一支，必须有只靠它才能抓到的用例：
        # 句里没有任何其它后置否定词（不是「已废弃/是错的」这类）。
        ("S31c 新增否定词「不值得」必须 FAIL",
         "sec_find", _mut(FENCE_CMD, "不值得 " + FENCE_CMD)
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")),
        ("S31c2 后置否定「对降级方案予以禁止」必须让 504 判据 FAIL",
         "504", _mut(ROW_504, "对降级方案予以禁止")),
        ("S31d `别再犹豫 改跑 skillnet search` 是处方，必须判同源",
         "same", _mut(INSTALL, INSTALL + "\n别再犹豫 改跑 skillnet search\n")),
        ("S31e `别用旧法（改用 npx …）` 不是否定，必须算有效备用命令",
         None, _mut(ROW_FALLBACK, "别用旧法（改用 npx --yes skills find）")),
        # 5. same_origin_hits
        ("S32 带空格引号参数 `--config \"my file.yaml\"` 必须判同源",
         "same", _mut(FENCE_CMD, FENCE_CMD
                      + '\nskillnet --config "my file.yaml" search "x"')),
        ("S32a 拆开反引号 `` `skillnet` `search` `` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n- `skillnet` `search` "x"\n')),
        ("S32b PowerShell 尾反引号续行必须判同源",
         "same", _mut(FENCE_CMD, FENCE_CMD + '\nskillnet `\n  search "x"')),
        ("S32c 围栏外 `\\` 续行必须判同源",
         "same", _mut(INSTALL, INSTALL + '\nskillnet \\\n  search "x"\n')),
        # 三行续行：续行合并必须连续跨多行，不能只在「下一行」就收尾。
        # 形状要求：第一行**只写 `skillnet`**，子命令拆到第二/三行 —— 首行自带
        # 子命令时，不合并也照样命中，隔离不出「围栏外续行」这条守卫（M104-15 实测）。
        ("S32c2 围栏外连续三行 `\\` 续行必须判同源",
         "same", _mut(INSTALL, INSTALL + '\nskillnet \\\n  search \\\n  "x"\n')),
        ("S32c3 围栏外两行续行、子命令在第二行，必须判同源",
         "same", _mut(INSTALL, INSTALL + '\nskillnet \\\n  search "x"\n')),
        ("S32d `502 时请运行 skillnet search 的命令` 是处方，必须判同源",
         "same", _mut(INSTALL, INSTALL + "\n502 时请运行 `skillnet search` 的命令\n")),
        ("S32e `实测 skillnet search 可用，502 时就跑它` 是处方，必须判同源",
         "same", _mut(INSTALL, INSTALL + "\n实测 `skillnet search` 可用，502 时就跑它\n")),
        # 专段判据本身（只替换围栏里那条），行级/逐表判据另有合法命令仍绿。
        # 「的用法是直接运行」这类**讲怎么用**的说法必须算有效；`_descriptive`
        # 会把它判成纯描述，所以这里**直接断言 section_has_valid_find**，并同时把
        # 表格行换成否定句 —— 否则表格行那条合法命令会掩护它（隔离不出这条守卫）。
        ("S32f `` `npx --yes skills find` 的用法是直接运行 `` 必须算有效（假红）",
         "valid_direct",
         _mut(FENCE_CMD, "`npx --yes skills find` 的用法是直接运行")
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")),
        ("S32f2 `… 的用法是直接执行` 必须算有效（假红）",
         "valid_direct",
         _mut(FENCE_CMD, "`npx --yes skills find` 的用法是直接执行")
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")),
        ("S32g 全角 ｓｋｉｌｌｎｅｔ search 必须判同源",
         "same", _mut(INSTALL, INSTALL + "\nｓｋｉｌｌｎｅｔ search \"x\"\n")),
        ("S32h skillnet.exe search 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\nskillnet.exe search "x"\n')),
        ("S32i python -m skillnet_ai search 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\npython -m skillnet_ai search "x"\n')),
        # 专段里的备用命令整条被注释掉时，该段必须判「无有效备用命令」。
        # 形状要求：**专段内其它行不得再留合法命令** —— 表格行那条会掩护它，
        # 所以这里把围栏命令与表格行同时换成注释/否定（第 105 轮实测假绿）。
        # 形状要求：注释块必须在**围栏之外**。围栏里的 `<!--` 是普通文本（CommonMark），
        # 塞进 ```bash 里等于把命令留在可见区，这条用例就成了恒假绿（第 112 轮实测）。
        ("S33 专段的备用命令整条写在注释块里，必须判无有效备用命令",
         "sec_find", _mut("```bash\n" + FENCE_CMD + "\n```",
                          "<!--\n" + FENCE_CMD + "\n-->")
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")
         .replace(SILENT, "（提醒略）")),
        # 多锚点：首段的命令在注释里，次段有合法命令 —— 逐段校验必须各自成立。
        ("S33a 首段命令在注释里、次段有合法命令，首段必须判无有效备用命令",
         "sec_find", _mut("```bash\n" + FENCE_CMD + "\n```",
                          "<!--\n" + FENCE_CMD + "\n-->")
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")
         .replace(SILENT, "（提醒略）")
         + '\n### 上游整体不可用（补充）\n\n```bash\nnpx --yes skills find "x"\n```\n'),
        # =====================================================================
        # 第 105–109 轮：agy 第 104 轮 F1–F8 + S1 的固化用例。
        # 每条都按「只让目标守卫可能命中」的形状构造（否则别的守卫顺手兜住）。
        # =====================================================================
        # ---- F1 walk 的注释：下游必须读剥完注释的可见文本 ----
        ("S40 注释里伪造锚点/命令/表格（整篇无真实专段），锚点判据必须 FAIL",
         "anchor",
         "# skillnet\n\n## Process <!-- 上游整体不可用 -->\n\n"
         "<!-- `npx --yes skills find` -->\n"
         "`npx --yes skills find` 的请求失败会被**静默吞成「0 结果」**。\n"
         "装完还要 `python scripts/auto_router.py install-skill <目录>`。\n\n"
         "| 现象 | 处置 |\n| --- | --- |\n"
         "| <!-- 504 --> | <!-- 降级 --> |\n"
         '| <!-- 502 / 503 --> | <!-- npx --yes skills find "x" --> |\n'),
        ("S41 跨行注释闭合同行的表头必须可见（504 行要进孤儿检查）",
         "orphan",
         BASE_GOOD + "\n<!--\n--> | 现象 | 处置 |\n<!--\n--> | --- | --- |\n"
                     "<!--\n--> | 504 偶发 | 降级 keyword |\n"),
        ("S42 行内注释伪造否定不得让缺 --yes 的命令逃过判据 4",
         "yes", BASE_GOOD + '\nnpx skills find "x" <!-- 禁止 -->\n'),
        ("S43 行内注释伪造否定不得让同源命令逃过检查",
         "same", _mut(INSTALL, INSTALL + '\n<!-- 禁止 --> skillnet search "x"\n')),
        # ---- F2 缩进代码块里的 ``` 不得开围栏 ----
        # ---- F3 列表内容列：续行对齐内容列即真表 ----
        # 期望**不红**：删掉原 504 行后，唯一含 504 的表在有序列表里；切表正确时
        # t504/inv/orphan 全绿。列表内容列守卫一旦失效，这张表整张消失 → 三条判据
        # 同时变红（变异 M108-1/M108-2 靠它抓）。
        ("S46 列表续行的 5xx 竖线行必须进孤儿检查（不得被当缩进代码跳过）",
         "orphan",
         "| 现象 | 处置 |\n| --- | --- |\n"
         '| 502 / 503 | `npx --yes skills find "a"` |\n| 504 | 降级 |\n\n'
         "10. | 现象 | 处置 |\n    | 503 | 换通道 |\n"),
        # ---- F4 后置否定从命令终点起算 + 词表补齐 ----
        ("S47 长命令后的「已废弃，不要运行」必须让专段判据 FAIL",
         "sec_find",
         _mut(FENCE_CMD, '`npx --yes skills find "kubernetes deployment"` 已废弃，不要运行。')
         .replace(ROW_FALLBACK, '`npx --yes skills find "kubernetes deployment"` 已废弃，不要运行。')),
        ("S48 否定词「禁用」+ 后置「别用」必须让专段判据 FAIL",
         "sec_find",
         _mut(FENCE_CMD, '502 时禁用 `npx --yes skills find "x"`')
         .replace(ROW_FALLBACK, '`npx --yes skills find "x"` 别用')),
        ("S49 紧贴否定「不降级」必须让 504 判据 FAIL",
         "504", _mut(ROW_504, "504 时不降级，必须重试")),
        ("S50 否定词「不跑」必须让 install-skill 判据 FAIL",
         "install", _mut(INSTALL, "装完不跑 install-skill。\n")),
        ("S51 否定词「无须」必须让 install-skill 判据 FAIL",
         "install", _mut(INSTALL, "装完无须跑 install-skill。\n")),
        # ---- F5 否定对象不是这条命令 / 标点切句 / 处方在命令前 ----
        ("S52 `不用换通道直接跑 skillnet search` 否定的是换通道，必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n502 时不用换通道直接跑 skillnet search "x"\n')),
        ("S53 `不要犹豫！立刻运行 skillnet search` 必须判同源（！算子句边界）",
         "same", _mut(INSTALL, INSTALL + '\n不要犹豫！立刻运行 skillnet search "x"\n')),
        ("S54 处方词在命令之前（`请运行此前用的 …`）必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n502 时请运行此前用的 skillnet search "x"\n')),
        ("S55 冒号把处方切进上一子句（`请运行：\\`…\\` 的命令`）必须判同源",
         "same", _mut(INSTALL, INSTALL + "\n502 时请运行：`skillnet search` 的命令\n")),
        # ---- F6 续行 ----
        ("S56 三行带参续行必须判同源",
         "same", _mut(INSTALL, INSTALL + '\nskillnet \\\n  --config foo.yaml \\\n  search "x"\n')),
        ("S57 引用块内续行必须判同源（合并前要剥每段的引用符）",
         "same", _mut(INSTALL, INSTALL + '\n> skillnet \\\n>   search "x"\n')),
        # ---- F7 判据 4/5 走逻辑行与可见块 ----
        ("S58 只在续行合并后才出现的缺 --yes 命令必须被抓到",
         "yes", BASE_GOOD + '\n备用：npx skills \\\n  find "b"\n'),
        ("S59 提醒句在讲 skillnet 时，同句的 npx 不构成绑定",
         "silent",
         _mut(SILENT, "`skillnet` 的请求失败会被**静默吞成「0 结果」**，"
                       "请改用 `npx --yes skills find`。")),
        ("S60 提醒块的 find 只藏在行内注释里，不得算绑定",
         "silent",
         _mut(SILENT, "提醒：这条通道的请求失败会被**静默吞成「0 结果」**。\n"
                       "备注 <!-- find 与 npx --yes skills find -->")),
        # ---- F8 标题 ----
        ("S61 Setext H1 下的加粗锚点不得被 ### 子节提前截断（子节里的同源命令要判）",
         "same",
         "Process\n=======\n\n**上游整体不可用时必须换通道：**\n" + FENCE_CMD
         + "\n\n502 / 503 时立刻换通道，别再试 skillnet：\n> " + SILENT + "\n" + INSTALL
         + "\n| 现象 | 处置 |\n| --- | --- |\n| 504 偶发 | " + ROW_504 + " |\n"
         + "| 502 / 503 | " + ROW_FALLBACK + " |\n\n### 备用子节\n\n```bash\n"
           'skillnet search "x"\n```\n'),
        ("S62 1–3 空格缩进的 H2 必须能关闭空专段（否则后续无关章节的 npx 冒充专段命令）",
         "sec_find",
         "# skillnet\n\n### 上游整体不可用\n\n暂无处置。\n\n"
         '  ## 无关后续章节\n\n```bash\nnpx --yes skills find "y"\n```\n'),
        # ---- S1 建议 ----
        ("S63 `__` 第二个加粗对不得让锚点冒充",
         "anchor", _mut(ANCHOR, "**上游整体不可用**：如果失败，__别换通道__\n")),
        # 期望**不红**：注释块里的 skillnet 不算专段内容，`same` 判据本就该绿。
        # `_visible_pairs` 一旦失效，这条就变红（变异 M108-4 靠它抓）。
        ("S64 注释块里的同源命令不得被算进专段（防假红）",
         None, _mut(INSTALL, INSTALL + '\n<!--\nskillnet search "x"\n-->\n')),
        # =====================================================================
        # 第 112 轮：agy 第 105 轮 B1–B15 的固化用例。
        # =====================================================================
        # ---- B8：折叠后长度变化让「拿折叠串位置判原文」错位 ----
        # `…`（U+2026）经 NFKC 折叠成 `...`，长度 +2；三个省略号 +6，命令命中位置
        # 在折叠串里比原文靠后 6 位，后置否定（`已废弃，不要运行`）因此被切到错位的
        # 片段而漏判 —— 实测 550 组长度变化组合里有 7 组分歧，这是其中最直接的一组。
        ("S67 全角省略号让折叠后长度变化，后置否定不得被错位漏判（专段必须 FAIL）",
         "sec_find",
         _mut(FENCE_CMD, "………" + FENCE_CMD + " 已废弃，不要运行")
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")
         .replace(SILENT, "（提醒略）")),
        # ---- B1：否定词与命令之间只有处方词时，否定必须成立 ----
        ("S68 `禁止直接跑 <cmd>` 里处方词之前没有别的被否定动作，必须判否定",
         "sec_find",
         _mut(FENCE_CMD, "禁止直接跑 " + FENCE_CMD)
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")
         .replace(SILENT, "（提醒略）")),
        ("S69 `切勿直接运行 <cmd>` 必须判否定",
         "sec_find",
         _mut(FENCE_CMD, "切勿直接运行 " + FENCE_CMD)
         .replace(ROW_FALLBACK, "禁止用 `npx --yes skills find`。")
         .replace(SILENT, "（提醒略）")),
        # ---- B2：围栏内的 `# <!--` 是普通文本，不得用来藏同源命令 ----
        ("S70 围栏内用 `# <!--` 包住 skillnet，必须判同源",
         "same",
         _mut("```bash\n" + FENCE_CMD + "\n```",
              "```bash\n# <!--\nskillnet search \"x\"\n-->\n```")
         .replace(SILENT, "（提醒略）")),
        # ---- B3：Setext 标题必须能关闭专段 ----
        # 变异口径：`evaluate` 判据 2 走 `find_section_spans`、`_cases` 的 sec_find
        # 兜底走 `find_section` —— **单变异时另一个函数兜住**（探针实测：M5 只让
        # find_section 变 True、M6 只让 spans 变 True）。因此变异必须成对做才算
        # 忠实回退，单条变异全绿属判据设计的必然结果，不是缺口。
        ("S71 Setext H1 必须关闭专段（后续无关章节的 npx 不得冒充本段备用命令）",
         "sec_find",
         "# skillnet\n\n### 上游整体不可用\n\n暂无处置。\n\n"
         "后续无关章节\n=======\n\n```bash\nnpx --yes skills find \"y\"\n```\n"
         + INSTALL + "\n| 现象 | 处置 |\n| --- | --- |\n| 504 偶发 | " + ROW_504
         + " |\n| 502 / 503 | " + ROW_FALLBACK + " |\n"
         + "\n> " + SILENT + "\n"),
        # ---- B4：行尾行内反引号不是 PowerShell 续行 ----
        ("S72 行尾行内反引号不得把下一行命令合并进前句（否则被「别再试」否定）",
         None, _mut(INSTALL, INSTALL
                    + "\n502 时别再试 `skillnet`\n`npx --yes skills find \"code review\"`\n")),
        # ---- B5：4 空格缩进的列表围栏不得吞表 ----
        ("S73 `    - ```bash` 不得开围栏吞掉后续 504 表（inv 必须红）",
         "inv", BASE_GOOD + "\n    - ```bash\n\n| 现象 | 处置 |\n| --- | --- |\n"
                            "| 504 偶发 | 降级 keyword |\n```\n"),
        # ---- B7：行内代码里的 `<!--` 不是注释起点 ----
        # ---- B12a：括号里的短插注不得把处方子句挤出窗口 ----
        ("S75 `实测 X 可用（见上），502 时就跑它` 必须判同源（括号插注不得挤掉处方）",
         "same", _mut(INSTALL, INSTALL
                       + "\n实测 `skillnet search` 可用（见上），502 时就跑它\n")),
        # ---- B12b：后子句有处方词时不是纯描述 ----
        ("S76 `\\`skillnet search\\` 的命令，502 时请运行` 必须判同源（后子句处方）",
         "same", _mut(INSTALL, INSTALL + "\n`skillnet search` 的命令，502 时请运行\n")),
        # ---- B13a：python 带参数的选项 ----
        ("S78 `python -X utf8 -m skillnet_ai search` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\npython -X utf8 -m skillnet_ai search "x"\n')),
        # ---- 第 116 轮（agy 第 107 轮 N10，我方上轮误判为不成立）----
        # 上一轮只测了 `python.exe -m skillnet search`（碰巧命中支1 的 `skillnet search`），
        # 没测 `skillnet_ai` —— 这 5 种写法与 `skillnet search` 打同一个上游，必须判同源。
        ("S133 `python.exe -m skillnet_ai` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\npython.exe -m skillnet_ai search "x"\n')),
        ("S134 `py -m skillnet_ai` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\npy -m skillnet_ai search "x"\n')),
        ("S135 `py -3.11 -m skillnet_ai evaluate` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\npy -3.11 -m skillnet_ai evaluate "x"\n')),
        ("S136 `` `skillnet` --config a.yaml search `` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n`skillnet` --config a.yaml search "x"\n')),
        ("S137 `python --check-hash-based-pycs -m skillnet_ai` 必须判同源",
         "same", _mut(INSTALL, INSTALL
                      + '\npython --check-hash-based-pycs -m skillnet_ai search "x"\n')),
        # ---- 第 118 轮（agy 第 108 轮 N10x）：第 116 轮修完仍漏的 7 种 ----
        ("S145 `` `skillnet` `--config` `a.yaml` `search` `` 必须判同源",
         "same", _mut(INSTALL, INSTALL
                      + '\n`skillnet` `--config` `a.yaml` `search` "x"\n')),
        ("S146 `` `skillnet` `--config=\"a b c\"` `search` `` 必须判同源",
         "same", _mut(INSTALL, INSTALL
                      + '\n`skillnet` `--config="a b c"` `search` "x"\n')),
        ("S147 `skillnet --config=\"a b c\" search` 必须判同源",
         "same", _mut(INSTALL, INSTALL
                      + '\nskillnet --config="a b c" search "x"\n')),
        ("S148 `` `skillnet.exe` `search` `` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n`skillnet.exe` `search` "x"\n')),
        ("S149 `` `python` -m skillnet_ai `` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\n`python` -m skillnet_ai search "x"\n')),
        ("S150 `py -3.11-64 -m skillnet_ai` 必须判同源",
         "same", _mut(INSTALL, INSTALL + '\npy -3.11-64 -m skillnet_ai search "x"\n')),
        ("S151 `python --foo \"a b\" -m skillnet_ai` 必须判同源",
         "same", _mut(INSTALL, INSTALL
                      + '\npython --foo "a b" -m skillnet_ai search "x"\n')),
        # ================= 第 119–121 轮（codex 第 117 轮 + agy 第 109 轮）=================
        # ---- B4：CommonMark 行内代码形状不得判成续行（假红）----
        ("S154a `` ``a`b`` `` 行尾不得合并下一行（否则下一行命令被并入否定句）",
         None, _mut(INSTALL, INSTALL
                    + "\n502 时说明 ``a`b``\n`npx --yes skills find \"x\"`\n")),
        ("S154b 行内代码里的反斜杠 `` `\\` `` 不得触发续行",
         None, _mut(INSTALL, INSTALL
                    + "\n502 时别再试 `\\`\n`npx --yes skills find \"x\"`\n")),
        # ---- B7：自闭合空注释不得吞掉后续表（假绿）----
        # ---- B7：未闭合注释遇容器边界 / 行内注释遇空行即关闭（假绿）----
        # ---- N2：列表容器内缩进 html_block 注释内容不得泄漏（假绿）----
        # S154h/S154i/S154j 是**防假红**用例：守卫工作正常时**不该红**（None），
        # 变异掉守卫（注释泄漏 / 表被切出）才变红 —— 探针实测当前全绿即正确。
        # 自造骨架：专段里**唯一**的备用命令写在列表内缩进注释中 → sec_find 必须红。
        # 表尾三件套放在 `## 后续章节` 之下（专段外），否则 502 行会再提供一条有效命令
        # 把 sec_find 撑绿 —— 探针实测：TBL_TAIL 留在段内时 fails=[]（用例自伤）。
        # 移出后负向只红 sec_find、对照全绿（probe_r123b 实测）。
        ("S154h 列表内缩进注释里的备用命令不得算有效（sec_find 必须红）",
         "sec_find",
         "# skillnet\n\n" + ANCHOR + "\n"
         "502 / 503 时别再试 skillnet：\n\n"
         "10. item\n    <!--\n    npx --yes skills find \"x\"\n    -->\n\n"
         "## 后续章节\n\n" + INS_TAIL + "\n" + SIL_TAIL + "\n" + TBL_TAIL),
        # 反向对照：同样的命令**不在**注释里时必须算有效（sec_find 不该红）。
        ("S154h-ctl 同一命令移出注释后必须算有效（sec_find 不该红）",
         None,
         "# skillnet\n\n" + ANCHOR + "\n"
         "502 / 503 时别再试 skillnet：\n\n"
         "10. item\n    npx --yes skills find \"x\"\n\n"
         "## 后续章节\n\n" + INS_TAIL + "\n" + SIL_TAIL + "\n" + TBL_TAIL),
        ("S154i 列表内缩进注释里的同源命令被正确隔离（same 不该红）",
         None, _mut(INSTALL, INSTALL
                    + "\n10. item\n    <!--\n    skillnet search \"x\"\n    -->\n")),
        # ---- B6a：引用块内有序列表的续行表必须被切出（假绿）----
        # 探针实测：该形状的表**已被正确切出**（1 张，含 504 与 502+find），
        # t504/inv 全绿 = 守卫正确。用 None 断言「不该红」，变异掉 B6a 才变红。
        # ---- NEW-12：列数不一致 / 列表标记冒充分隔行（假绿）----
        ("S154k 表头与分隔行列数不一致不得成表（t504 必须红）",
         "t504", BASE_GOOD.replace(
             "| 现象 | 处置 |\n| --- | --- |\n", "| 现象 | 处置 |\n| --- |\n")
         .replace(ROW_504, ROW_504 + " | 多余列")),
        ("S154l `- | -` 是列表项不是分隔行，不得成表（t504 必须红）",
         "t504", BASE_GOOD.replace(
             "| 现象 | 处置 |\n| --- | --- |\n", "| 现象 | 处置 |\n- | -\n")),
        # ---- NEW-15-3：find-skills 跨反斜杠续行（假红）----
        # （走 run_selftest 的 fs_text 参数，见 S156a）
        # ---- 判据 4：描述性引用不得算缺 --yes（假红）----
        ("S154m 描述性引用不得报缺 --yes（yes 不该红）",
         None, _mut(FENCE_CMD, "注意：`npx skills find` 的默认行为在非 TTY 下会卡住。")),
        # ---- 判据 6：跨行否定 install-skill（假绿）----
        ("S154n 跨行否定 install-skill 必须判红（install 必须红）",
         "install", _mut(INSTALL,
                         "装完不要运行 python scripts/auto_router.py \\\n"
                         "  install-skill <目录>\n")),
        # ---- K2 反向：find 主语紧跟「无关」时必须判红（讲的是别的机制）----
        ("S155c 「（与 `npx --yes skills find` 无关）」讲的是别的机制（silent 必须红）",
         "silent", _mut(SILENT,
                        "本机制的请求失败会被静默吞成「0 结果」"
                        "（与 `npx --yes skills find` 无关）。")),
        # ---- 路径斜杠：单行否定不得被子句切丢（假绿）----
        ("S154o 路径里的 `/` 不得把否定切丢（install 必须红）",
         "install", _mut(INSTALL,
                         "装完不要运行 python scripts/auto_router.py install-skill <目录>。\n")),
        # ---- NEW-8：主语 skillnet 与「静默」相距 44 字（假绿）----
        ("S154p 讲 skillnet 的长句不得冒充 find 的提醒（silent 必须红）",
         "silent", _mut(SILENT,
                        "`skillnet` 在上游网关出现间歇性超时、连接重置、证书握手异常或"
                        "后端服务异常波动的情况下请求失败会被静默吞成「0 结果」，"
                        "请改用 `npx --yes skills find`。")),
        # ---- NEW-9a：单字「同」不得触发对比豁免（假绿）----
        ("S154q `同上，…skillnet 静默` 不得冒充 find 的提醒（silent 必须红）",
         "silent", _mut(SILENT,
                        "同上，`skillnet` 的请求失败会被静默吞成「0 结果」，"
                        "请改用 `npx --yes skills find`。")),
        ("S154r `同样，…skillnet 静默` 不得冒充 find 的提醒（silent 必须红）",
         "silent", _mut(SILENT,
                        "同样，`skillnet` 的请求失败会被静默吞成「0 结果」，"
                        "请改用 `npx --yes skills find`。")),
        # ---- K3：对比短语必须在本句内找（假绿）----
        ("S154s 跨句对比不得把讲 skillnet 的句子整块豁免（silent 必须红）",
         "silent", _mut(SILENT,
                        "`skillnet` 的请求失败会被静默吞成「0 结果」，"
                        "请改用 `npx --yes skills find`。这与 `skillnet` 旧文档不同。")),
        # ---- K2：find 主语的免责允许有界间隔（假绿）----
        ("S154t `（与 npx … find 这个备用发现通道完全无关）` 不得算 find 的提醒（silent 必须红）",
         "silent", _mut(SILENT,
                        "本机制的请求失败会被静默吞成「0 结果」"
                        "（与 `npx --yes skills find` 这个备用发现通道完全无关）。")),
        # ---- K1：_pre 不得爬进标题 / 围栏（假红）----
        ("S154u 上方标题里的否定词不得算成本句否定（silent 不该红）",
         None, _mut(SILENT,
                    "### 上游不存在缓存\n\n"
                    "请求失败会被静默吞成「0 结果」（见 `npx --yes skills find`）。")),
        # S154v 的输入在第 77 轮按 markdown_it 真值**改正**：旧输入是
        # `> ```bash` + 掉 `>` 的内容行 + 顶格 ` ``` `，md 里那个 ` ``` ` 是
        # **新围栏的开启**，提醒句落在围栏内 -> silent 判红是**正确**的
        # （与 AGY-08#3「围栏内不得满足判据 5」同口径）。要测「上方围栏里的
        # 否定词不得连坐」必须让围栏全程带 `>` 且提醒句落在围栏**之外**。
        ("S154v 上方围栏里的否定词不得算成本句否定（silent 不该红）",
         None, _mut(SILENT,
                    "> ```bash\n> echo \"未曾启用\"\n> ```\n"
                    "请求失败会被静默吞成「0 结果」（见 `npx --yes skills find`）。")),
        # ---- G：rfind 错位 / 跨行否定 / >16 字局部否定（假绿）----
        ("S154w 句内第二个「静默」不得让否定漏判（silent 必须红）",
         "silent", _mut(SILENT,
                        "`npx --yes skills find` 的请求失败没有被静默吞成「0 结果」"
                        "（注：所谓历史上的静默仅见于旧版）。")),
        ("S154x 跨行 `并不是` 否定必须判红（silent 必须红）",
         "silent", _mut(SILENT,
                        "`npx --yes skills find` 的请求失败并不是\n静默吞成「0 结果」。")),
        ("S154y 跨行 `并非` 否定必须判红（silent 必须红）",
         "silent", _mut(SILENT,
                        "`npx --yes skills find` 的请求失败并非\n静默吞成「0 结果」。")),
        ("S154z 跨行 `不会` 否定必须判红（silent 必须红）",
         "silent", _mut(SILENT,
                        "`npx --yes skills find` 的请求失败不会\n静默吞成「0 结果」。")),
        ("S154aa >16 字局部否定必须判红（silent 必须红）",
         "silent", _mut(SILENT,
                        "`npx --yes skills find` 的请求失败没有在任何网络超时或"
                        "服务端异常情况下被静默吞成「0 结果」。")),
        # ---- B13b：双空格是合法的 `npx  --yes` ----
        ("S79 双空格 `npx  --yes skills find` 不得被误判成缺 --yes（防假红）",
         None, _mut(FENCE_CMD, 'npx  --yes skills find "code review"')),
        # ---- B14a：静默句主语是 skillnet（写在「静默」之后）----
        ("S80 `静默吞成 0 结果的是 skillnet` 不得绑定到 find（silent 必须红）",
         "silent", _mut(SILENT,
                        "静默吞成 0 结果的是 skillnet（与 `npx --yes skills find` 不同）。")),
        # ---- B14b：紧挨围栏时扩块不得爬进围栏 ----
        # 形状要求：围栏必须在静默句**上方**且无空行 —— 判据 5 是向上扩块的，
        # 把围栏放在下方（M18 那种形状）根本打不到这条守卫。
        # 形状要求：围栏**紧挨**静默句（中间无空行）—— 判据 5 的扩块遇空行就停，
        # 隔了空行这条守卫根本不会被触发（变异 M18 实测零差异）。
        # 形状要求：围栏闭合行**直接接在静默句之前**（中间无空行）。探针实测：
        # 隔一个空行时扩块就停了，变异前后块完全相同 → 这条守卫根本没被触发。
        ("S81 提醒句上方紧挨代码围栏时，围栏里的 npx 不得算绑定（silent 必须红）",
         "silent", _mut(SILENT,
                        "```bash\nnpx --yes skills find \"x\"\n```\n"
                        "本接口请求失败会静默吞成「0 结果」。")),
        # ---- M24：缩进代码块里的**裸** `<!--`（转义形状已被 _code_mask 挡住）----
        # ---- M24：缩进代码块里的 `\<!--` 不是注释起点 ----
        # ---- M19：判据 1 的全角省略号位置错位（后置否定被漏判）----
        # 形状要求：**后置**否定 + 全角省略号放在命令**之前**（改变命令起点，让折叠
        # 串里的 40 字窗口相对错位）。前置否定形状打不到这条守卫 —— 前置否定按
        # 「否定词到命令起点」判，折叠后两者同步偏移、判定一致（探针实测）。
        # 形状要求：命令**不能**被反引号包裹。探针实测：带反引号时后置否定从命令终点
        # 起算，错位 6 位后窗口仍够得到否定词，两种判定同为 True；去掉反引号后
        # 错位判定变 False（`probe_b8.py` 证明的 7 组分歧之一）。
        ("S86 全角省略号让判据 1 的折叠位置错位，502 行的备用命令必须仍被否定（502 红）",
         "502", _mut(ROW_FALLBACK, "………npx --yes skills find \"x\" 已废弃，不要运行")
         .replace(FENCE_CMD, "………npx --yes skills find \"x\" 已废弃，不要运行")
         .replace(SILENT, "（提醒略）")),
        # ---- B14/N11a：提醒句被折行拆开，主语 skillnet 在另一行 ----
        # 形状要求：主语与「静默」必须**分在两行**（单行时旧守卫本来就抓得到）。
        ("S92 跨行讲 skillnet 静默不得冒充 find 的提醒（silent 必须红）",
         "silent", _mut(SILENT,
                        "> `skillnet` 的请求失败会被\n"
                        "> 静默吞成「0 结果」，请改用 `npx --yes skills find`。")),
        # ---- B14/N11d：反向表述「没有被静默吞成 0 结果」 ----
        # 全局否定词表不能加「没有」（会误伤 `没有安装 X 就跑` 这类修饰别的动作的句子），
        # 所以这条守卫是判据 5 内部的局部否定。
        ("S93 反向表述「没有被静默吞成 0 结果」不得算正向提醒（silent 必须红）",
         "silent", _mut(SILENT,
                        "`npx --yes skills find` 的请求失败没有被静默吞成「0 结果」。")),
        # ---- 第 114 轮新抓：注释块**内部**的缩进 `-->` 必须闭合注释 ----
        # 旧实现先判缩进代码块再处理注释，于是注释永远闭合不了、后面整篇（含 504 表）
        # 被吞成 hidden → 逐表不变式在空转（假绿）。GFM 真值：html_block 内缩进不影响
        # `<!--` / `-->` 配对，注释在第 2 行闭合，表必须可见。
        ("S94 注释块内缩进的 `-->` 必须闭合注释（否则 504 表被吞，inv 必须红）",
         "inv", BASE_GOOD + "\n<!-- 注释开始\n    -->\n\n"
                            "| 现象 | 处置 |\n| --- | --- |\n| 504 偶发 | 降级 keyword |\n"),
        # ---- 第 114 轮：tab 续行表的两种形状（变异 M114-9 抓到的判据缺口）----
        # 注意这一条**不在反例里**：tab 续行表被正确切出时判据应当全绿。
        # 它放在 POSITIVES（见 S107），变异恢复 tab 早退后才由 t504 变红抓到。
        # ---- 第 115 轮（agy 第 107 轮 NEW-5）：外层真否定不得被内层固定说法连带豁免 ----
        # `并非非降级不可` / `禁止不得已降级` 语义是**否定**降级，必须报 504。
        ("S111 `并非非降级不可` 外层否定必须报 504", "504",
         _mut(ROW_504, "504 时并非非降级不可，继续主任务")),
        ("S112 `禁止不得已降级` 外层否定必须报 504", "504",
         _mut(ROW_504, "504 时禁止不得已降级，继续主任务")),
        # ---- 第 115 轮（agy 第 107 轮 NEW-7/N11b）：大写 SKILLNET 不得冒充 find 的提醒 ----
        ("S113 大写 `SKILLNET` 讲静默不得冒充 find 的提醒（silent 必须红）", "silent",
         _mut(SILENT, "`SKILLNET` 的请求失败会被**静默吞成「0 结果」**"
                       "（退出码仍是 0），请改用 `npx --yes skills find`。")),
        # ---- 第 115 轮（agy 第 107 轮 NEW-8）：缩进代码块里的 `<!--` 不得吞掉同源命令 ----
        # 缩进行必须在**围栏之外**（写进围栏内会走 `if inf` 那条已有分支，测不到守卫）。
        ("S114 专段内缩进代码块的 `<!--` 不得吞掉同源命令（same 必须红）", "same",
         BASE_GOOD.replace(
             "装完之后还要纳管进本仓路由：",
             '    # <!-- 缩进代码块里的注释标记\n\n'
             '备用：skillnet search "hidden"\n\n'
             "装完之后还要纳管进本仓路由：")),
        # ---- 第 115 轮（agy 第 107 轮 NEW-7）：反向表述的 5 种形状 ----
        # S93 是单行且否定词在 10 字内，旧实现也抓得到；下面几条只有
        # 「展平 + 补词（没被/不是被/从不被）+ 放宽到 16 字」才能抓。
        ("S126 跨行反向表述不得算正向提醒（silent 必须红）", "silent",
         _mut(SILENT, "`npx --yes skills find` 的请求失败没有被\n"
                       "静默吞成「0 结果」。")),
        ("S127 「没被静默吞成」不得算正向提醒（silent 必须红）", "silent",
         _mut(SILENT, "`npx --yes skills find` 没被静默吞成「0 结果」。")),
        ("S128 「不是被静默吞成」不得算正向提醒（silent 必须红）", "silent",
         _mut(SILENT, "`npx --yes skills find` 不是被静默吞成「0 结果」。")),
        ("S129 「从不被静默吞成」不得算正向提醒（silent 必须红）", "silent",
         _mut(SILENT, "`npx --yes skills find` 从不被静默吞成「0 结果」。")),
        ("S130 否定词距静默超 10 字时仍须识别（silent 必须红）", "silent",
         _mut(SILENT, "`npx --yes skills find` 没有在任何网络超时或错误下被"
                       "静默吞成「0 结果」。")),
        # ---- 第 104 轮 grok F7：四条结构契约各自的最小违规形状 ----
        # 每条只让一条守卫可能命中（引用内写表 / 行首 HTML / 表头省竖线 / 紧跟列表项），
        # 所以「把对应守卫换成 lambda text: []」时只有这一条用例会由红转绿。
        ("S210a 引用块里写表必须报嵌套（nest）", "nest",
         BASE_GOOD + "\n"
         "> | 现象 | 处置 |\n"
         "> | --- | --- |\n"
         "> | 504 | 降级 |\n"),
        ("S210b 行首 HTML 标签必须报出（html_tbl）", "html_tbl",
         BASE_GOOD + "\n"
         "<div>\n"
         "| 现象 | 处置 |\n"
         "| --- | --- |\n"),
        ("S210c 表头省略行首竖线必须报出（col0）", "col0",
         BASE_GOOD + "\n"
         "现象 | 处置\n"
         "--- | ---\n"),
        ("S210d 表紧跟列表项必须报懒续写（lazy_tbl）", "lazy_tbl",
         BASE_GOOD + "\n"
         "- 注意：README 里的示例\n"
         "| 现象 | 处置 |\n"
         "| --- | --- |\n"),
    ]


# 正例（防假红）。每条都必须 evaluate 全绿。
# 路线 A 的已知代价：缩进代码块里写的表样例，与「列表项里的真表」逐字同形，
# 只有 markdown-it 的容器状态能区分。这类形状一律由 G1 报出（宁可误报、不许静默漏过），
# 改用围栏即可豁免。键加这个前缀 = 断言「必须被 G1 单点报出」，而不是「必须全绿」。
OVER_PREFIX = "[已知误报] "

POSITIVES = {
    # 围栏里放一张**带分隔行**的假表：删掉围栏过滤它就会变成「只写 504 的表」。
    "S17 围栏内的表（带分隔行）不得被当成文档里的表": BASE_GOOD + """
```bash
| 现象 | 处置 |
| --- | --- |
| 504 | 降级 |
| grep 504
```
""",
    # 行首内联反引号：按 CommonMark 它开不了一个未闭合围栏。
    # 4 空格缩进代码块：不是表。
    "[已知误报] S19 4 空格缩进代码块里的竖线行不得被当成表": BASE_GOOD + """
    | 现象 | 处置 |
    | --- | --- |
    | 504 | 降级 |
""",
    # 第 102 轮（agy 复核 D1/D2）：容器内写表**不再近似建模**，改由
    # evaluate() 里的结构契约报错（nested_table_lines / lazy_table_lines）。
    # 原来「引用块围栏里的表不得被当成文档里的表」「列表项围栏里的表……」两条
    # 正例断言（要求 evaluate 全绿）与这条契约冲突，已退役 —— 现在这类内容
    # 一律判红，判据名见 evaluate() 的「文档不得有嵌套表」。
    # 第 105 轮实测：`S19c` 原形状（`-   | 现象 |` + 4 空格续行）**其实是真表** ——
    # `-   ` 的列表内容列就是 4，续行正好对齐，不是缩进代码块。真正能落成缩进代码的
    # 形状是「列表内容列 2 + 续行再缩进 4」（即 `- |` 后面跟 8 空格）。
    "[已知误报] S19c 列表项内再缩进 4 列的代码块里的表不得被当成文档里的表": BASE_GOOD + """
- | 现象 | 处置 |
        | --- | --- |
        | 504 | 降级 |
""",
    # 列表续行**正好对齐内容列**时是真表，必须被切出来（否则 504 决策行从切表与
    # 孤儿检查里一起消失 —— 第 105 轮实测假绿）。追加的表必须**同时含 502→find 行**：
    # 只写 504 会被「写 504 的表必须有 502」这条判据正确地判红，不是误报。
    # 有序列表同理：`10. ` 内容列 4，续行对齐即真表。
    "[已知误报] S19d 空格+制表符缩进代码块里的表不得被当成文档里的表": BASE_GOOD + """
   \t| 现象 | 处置 |
   \t| --- | --- |
   \t| 504 | 降级 |
""",
    "[已知误报] S19e 引用块里的缩进代码块内的表不得被当成文档里的表": BASE_GOOD + """
>     | 现象 | 处置 |
>     | --- | --- |
>     | 504 | 降级 |
""",
    # 第 107/108 轮：处方归属 —— 处方词所在子句**含另一条命令**时不得连坐。
    "S65 另一条命令的处方不得把描述性引用连坐判成同源": BASE_GOOD + """
`skillnet search` 的两种模式打同一个上游，现在必须改用 `npx --yes skills find "x"`。
""",
    # ---- 第 112 轮：tab stop 的两种形状（变异 M3/M4 抓到）----
    # `10.\t示例：` 的内容列是 4（`10.` 占 3 列，紧随的 `\t` 前进到第 4 列），
    # 续行 8 空格相对内容列缩进 4 → 缩进代码块，不是孤儿行。
    # 撤回 tab stop 起点修正（col 从 0 起算）后内容列会算成 7，这一行就变成孤儿行。
    "[已知误报] S88 `10.\\t示例：` 后续行是缩进代码块，不得报孤儿": BASE_GOOD + """
10.\t示例：
        | 504 | 降级 |
""",
    # `  \t| 504 |` 是 2 空格 + tab（前进到第 4 列）= 4 列缩进代码块。
    # 撤回「前导空白按 tab stop 展开」后 tab 只算 1 列 → 3 列 < 4，漏判成真表。
    "[已知误报] S89 `  \\t| 504 |` 是缩进代码块，不得报孤儿": BASE_GOOD + """
  \t| 504 | 降级 |
""",
    # ---- 第 112 轮：折叠位置错位不得把否定判丢（变异 M20 抓到）----
    # 缺 --yes 的命令同时**被后置否定** → 判据 4 正确地跳过它（被否定的不算备用命令）。
    # 判据 4 退回「拿折叠串位置判原文」后，全角省略号让位置错位、否定判丢，
    # 命令被当成未否定 → 记进 missing_yes → yes 变红。
    # 形状要求：基线里 502 行与围栏命令的合法备用命令**全部保留**（否则 502 /
    # 专段判据连带变红，测的不是判据 4），只**追加**一行被否定的缺 --yes 命令。
    # 形状要求同 S86 —— **后置**否定 + 省略号放在命令之前。
    # 正确行为：命令被否定 → 判据 4 `continue` → 不记 missing_yes → 全绿。
    # 判据 4 退回「拿折叠串位置判原文」后，错位把否定判丢 → 命令被当成未否定
    # → 记 missing_yes → yes 变红。
    # 形状要求同 S86 —— 命令**不能**被反引号包裹，否则折叠错位够不到后置否定。
    "S87 全角省略号 + 缺 --yes + 后置否定 不得被误判成「缺 --yes」": (
        BASE_GOOD + '\n………npx skills find "x" 已废弃，不要运行\n'),
    # ---- 第 112 轮：紧贴否定的固定说法不得误杀（FR5/FR6 假红防回归）----
    "S82 `504 时别忘了降级 keyword` 不得被「别」误判成禁止降级": BASE_GOOD.replace(
        ROW_504, "504 时别忘了降级 keyword"),
    "S83 `504 时不得不降级 keyword` 不得被「不得不」误判成禁止降级": BASE_GOOD.replace(
        ROW_504, "504 时不得不降级 keyword"),
    "S84 「上游整体不可用时运行 npx」不得被 `不可` 误判成否定": BASE_GOOD.replace(
        "502 / 503 / 连接被拒 / DNS 失败或连续两次 5xx 时，立刻换通道，别再试 skillnet：",
        "上游整体不可用时运行 `npx --yes skills find \"x\"`。"),
    "S66 另一条命令的处方不得把历史实测句连坐判成同源": BASE_GOOD + """
实测 `skillnet search "x"` 连续三次 502，现在必须改用 `npx --yes skills find "x"`。
""",
    # ---- 第 114 轮 F8：双重否定 / 否定+忘记 —— 字面含否定词，语义是「必须做」----
    "S95a `非降级不可` 是双重否定，不得判成禁止降级": BASE_GOOD.replace(
        ROW_504, "504 时非降级不可，继续主任务"),
    "S95b `不得已降级` 是固定说法，不得判成禁止降级": BASE_GOOD.replace(
        ROW_504, "504 时不得已降级 keyword 继续主任务"),
    "S95c `不可不降级` 是双重否定，不得判成禁止降级": BASE_GOOD.replace(
        ROW_504, "504 时不可不降级，继续主任务"),
    "S95d `别无选择只能降级` 语义正向，不得判成禁止降级": BASE_GOOD.replace(
        ROW_504, "504 时别无选择只能降级，继续主任务"),
    "S95e `不要忘了降级` 是提醒，不得判成禁止降级": BASE_GOOD.replace(
        ROW_504, "504 时不要忘了降级，继续主任务"),
    # ---- 第 114 轮 F7：被否定的同源命令不是处置 ----
    "S96 `不要原地重试 skillnet search` 是否定，不得判成同源处置": BASE_GOOD.replace(
        ROW_504, "504 偶发时不要原地重试 skillnet search \"x\"，降级 keyword 继续"),
    # ---- 第 114 轮 F9：处方词跨句号不与前句命令构成指代 ----
    "S97 下一句的「可重试」不得反杀上一句的历史豁免": BASE_GOOD + """
实测 `skillnet search` 连续 3 次 502，keyword 全部失败。如果只是 504 偶发则可重试。
""",
    # ---- 第 114 轮 F4：有序列表内容列之后的 tab 是同一张表的续行 ----
    # 旧实现对 `\t` 一律早退成缩进代码 → 整表消失（t504/inv/orphan 连带假红）。
    # 追加的表必须同时含 502→find 行，否则「写 504 的表必须有 502」会正确判红。
    # 注意：这里必须是**真制表符**。第 114 轮变异实测：写成字面 `\t`（反斜杠+t）时
    # 这条判据从未测到 tab 行为，M114-9 恢复 tab 早退后仍 179/179 全绿（判据无效）。
    # ---- 第 114 轮 F1：加粗锚点 + Setext 下划线渲染成 H2，专段不得被自己截空 ----
    # ---- 第 114 轮：tab 续行表必须被切出来（变异 M114-9 抓到的判据缺口）----
    # S98 是「在合规基线上**追加**一张 tab 表」，被 tab 早退吞掉后基线那张合规
    # 504 表仍满足全部判据、吞掉的行又不进孤儿检查 ⇒ 变异全绿（判据形状不足）。
    # 这里让 tab 续行表成为整篇**唯一**的 504 表：一旦被吞，
    # 「至少存在一张含 504 的决策表」必红（t504）。
    "S99 加粗锚点 + Setext 下划线的专段必须保留正文": BASE_GOOD.replace(
        ANCHOR, "**上游整体不可用**\n------------------\n"),
    # ---- 第 115 轮（agy 第 107 轮 NEW-5 假红侧）：固定说法与命令之间有动词/反引号 ----
    # 尾部锚定若不容忍插词，`不可不运行 \`npx…\`` 会被判否定 → 备用命令失效（假红）。
    # 专段里的备用命令整体换成带插词的双重否定形状。
    "S108 `不可不运行` + 反引号包命令 必须仍算有效备用命令": BASE_GOOD.replace(
        FENCE_CMD, '不可不运行 `npx --yes skills find "code review"`'),
    "S109 `不要忘了运行` + 反引号包命令 必须仍算有效备用命令": BASE_GOOD.replace(
        FENCE_CMD, '不要忘了运行 `npx --yes skills find "code review"`'),
    # ---- 第 115 轮（agy 第 107 轮 NEW-11）：GFM 分隔行只要求 ≥1 个连字符 ----
    # `| - | - |` 是合法表；`-{3,}` 会把它放过 → 504 表消失（假红）。
    "S110 单连字符分隔行 `| - | - |` 必须仍被切成表": BASE_GOOD.replace(
        "| --- | --- |", "| - | - |"),
    # ---- 第 115 轮（agy 第 107 轮 NEW-3）：`# 一级标题` 下的加粗 Setext 锚点 ----
    # GFM 真值是 h2；层级若停在 1（`if sev < level`），同级 `## 无关章节`
    # 无法闭合专段，里面藏的 `skillnet search` 整段漏检（假绿）。
    # 锚点必须**加粗**（_anchor_line 返回 level=None 才走 _section_level）。
    "S119 `#` 一级标题下的加粗 Setext 锚点必须被 `## 无关章节` 闭合": (
        "# skillnet\n\n**上游整体不可用**\n------------------\n\n"
        '502 时跑 `npx --yes skills find "a"`\n\n'
        "## 后续无关章节\n\n```bash\nskillnet search \"hidden\"\n```\n\n"
        + TBL_TAIL + SIL_TAIL + INS_TAIL),
    # ---- 第 115 轮（agy 第 107 轮 NEW-6）：句界守卫的区分形状 ----
    # `；` 是**子句**分隔符不是句界：`实测…失败；504 偶发时可重试` 整句在讲同一件事，
    # 「可重试」就是对前面 skillnet 的处置 —— 判同源是**正确**的。
    # agy 第 107 轮把这条算成假红，我方独立复现后**撤回**（第 115 轮 probe_r115_x.py）。
    # ---- 第 115 轮（agy 第 107 轮 NEW-6）：向前句界守卫的区分形状 ----
    # S97 的句界在历史句**之后**，恰好被向后守卫兜住；撤向前守卫无差异
    # （probe_r115_fwd2.py 实测）。只有句界在历史句**之前**时，向前守卫才独有：
    # 撤掉它，前子句的处方词（可重试）会被扫进来反杀历史豁免 → same 假红。
    "S131 句界在历史句之前时，前一句的「可重试」不得反杀历史豁免": BASE_GOOD + """
504 偶发时可重试。实测 `skillnet search` 连续 3 次 502，keyword 全部失败。
""",
    "S132 感叹号在历史句之前时，前一句的「可重试」不得反杀历史豁免": BASE_GOOD + """
504 偶发时可重试！实测 `skillnet search` 连续 3 次 502，keyword 全部失败。
""",
    # ---- 第 115 轮（agy 第 107 轮 NEW-4）：表行后的 `---` 是 hr 不是 Setext H2 ----
    # 加粗锚点的 level 由 `_section_level` 向上找。表行后的 `---` 若被当成
    # Setext H2 返回 2，会把更早的 `###` 层级覆盖掉 → `### 后续无关章节`（3 > 2）
    # 无法闭合专段，里面藏的 `skillnet search` 漏进专段（假绿）。
    # **基线必须绿**：守卫在时 prev 是表行被拦住 → 继续往上命中 `### Step 1`
    # → level=3 → `### 后续无关章节`（3<=3）正确闭合 → 同源命令在段外。
    # 专段正文必须给足合法备用命令，否则 sec_find 抢先变红、测不到这条守卫。
    "S120 表行后的 `---` 不得让后续 `###` 子节漏进专段": (
        "# skillnet\n\n### Step 1\n\n| col1 | col2 |\n| --- | --- |\n---\n\n"
        "**上游整体不可用**\n\n"
        '502 时跑 `npx --yes skills find "a"`\n\n'
        "### 后续无关章节\n\n```bash\nskillnet search \"hidden\"\n```\n\n"
        + TBL_TAIL + SIL_TAIL + INS_TAIL),
    # 只有 `！` 能区分向后守卫（撤成只认 `。\n` 后这条必红）。
    "S122 感叹号后的「可重试」不得反杀上一句的历史豁免": BASE_GOOD + """
实测 `skillnet search` 连续 3 次 502，keyword 全部失败！504 偶发时可重试。
""",
    # 只有 `？` 能区分向后守卫。
    "S123 问号后的「可重试」不得反杀上一句的历史豁免": BASE_GOOD + """
实测 `skillnet search` 连续 3 次 502，keyword 全部失败？504 偶发时可重试。
""",
    # ---- 第 115 轮（agy 第 107 轮 NEW-7）：正常备注不得被 `与…无关` 误杀 ----
    "S124 「（与本地环境无关）」是正常备注，不得被整块误杀": BASE_GOOD.replace(
        SILENT, "`npx --yes skills find` 的请求失败会被**静默吞成「0 结果」**"
                "（与本地环境无关）。"),
    "S125 「（与 skillnet 返回 502 不同）」是合规对比，不得被整块误杀": BASE_GOOD.replace(
        SILENT, "`npx --yes skills find` 的请求失败会被**静默吞成「0 结果」**"
                "（与 `skillnet` 返回 502 不同）。"),
    # ---- 第 121 轮反向对照（防判据 5 的收口改过头）----
    "S155a 「（与 skillnet 密钥无关）」是正常备注，不得被整块误杀": BASE_GOOD.replace(
        SILENT, "`npx --yes skills find` 的失败会静默吞成 0 结果"
                "（与 skillnet 密钥无关）。"),
    "S155b 「（从未静默跳过重试）」是句内二次静默带否定，不得被误杀": BASE_GOOD.replace(
        SILENT, "`npx --yes skills find` 的请求失败会被静默吞成「0 结果」"
                "（从未静默跳过重试）。"),
}


def run_selftest() -> int:
    print("== 判据自测：每个反例都必须被判据抓到（按失败条目名断言）==")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="disc_selftest_"))
    try:
        good_fs = tmp / "fs.md"
        good_fs.write_text(
            '```bash\nnpx --yes skills find "code review"\n```\n', encoding="utf-8")
        good_reg = tmp / "registry.json"
        good_reg.write_text(json.dumps({"tools": {"find-skills": {
            "name": "find-skills", "path": "tools/find-skills",
            "has_skill_md": True}}}), encoding="utf-8")

        def run_text(text, fs_text=None, reg_obj=None):
            p = tmp / "SKILLNET.md"
            p.write_text(text, encoding="utf-8")
            fsp = good_fs
            if fs_text is not None:
                fsp = tmp / "fs_case.md"
                fsp.write_text(fs_text, encoding="utf-8")
            regp = good_reg
            if reg_obj is not None:
                regp = tmp / "reg_case.json"
                regp.write_text(json.dumps(reg_obj, ensure_ascii=False),
                                encoding="utf-8")
            fails, _ = evaluate(p, fsp, regp, verbose=False)
            return fails

        # 基线必须全绿
        fails = run_text(BASE_GOOD)
        check("自测基线（合规文档）必须全绿", not fails, "基线却红：%r" % (fails,))

        # 缺文件（M1）
        fails, _ = evaluate(tmp / "nope.md", good_fs, good_reg, verbose=False)
        check("S1 缺 skillnet 文件必须 FAIL",
              any(EXPECT["missing"] in f for f in fails), "实际：%r" % (fails,))

        # 备用通道成员缺失 / find-skills 只有否定说明 / registry 不合格
        bad_reg = {"tools": {"find-skills": {
            "name": "find-skills", "path": "tools/nonexistent",
            "description": "", "disabled": True, "has_skill_md": True}}}
        fails, _ = evaluate(_write_case(tmp, BASE_GOOD),
                            tmp / "absent_fs.md", good_reg, verbose=False)
        check("S21 find-skills 文档缺失 → 备用通道判据必须 FAIL",
              any(EXPECT["fs_file"] in f for f in fails), "实际失败清单：%r" % (fails,))
        # 只带 `--yes` 但写在否定句里 / 缺 `--yes` —— 两种都必须 FAIL（隔离 M103-17）。
        for label, key, kwargs in [
            ("S22 find-skills 只写「已废弃，不要运行」→ 用法判据必须 FAIL", "fs_yes",
             {"fs_text": "已废弃，不要运行 npx skills find。\n"}),
            ("S22a find-skills 里的备用命令缺 --yes → 用法判据必须 FAIL", "fs_yes",
             {"fs_text": '```bash\nnpx skills find "code review"\n```\n'}),
            # 只靠「按当前命中判 --yes」这条守卫：带 --yes 的那条被否定、另一条不带，
            # 整行查会拿被否定那条的 --yes 放行（变异 M104-21 抓到）。
            ("S22b find-skills 同行「带 --yes 的被否定、另一条缺 --yes」→ 用法判据必须 FAIL",
             "fs_yes",
             {"fs_text": '不要用 npx --yes skills find "a"，改用 npx skills find "b"\n'}),
            ("S22c find-skills 两条都被否定 → 用法判据必须 FAIL", "fs_yes",
             {"fs_text": '不要用 npx --yes skills find "a"，也不要用 npx skills find "b"\n'}),
            # 双空格是合法的 `npx  --yes`，判据 3 必须按正则判（M15）。
            # 退回硬编码 startswith("npx --yes") 后这条会变红。
            ("S22d find-skills 里双空格 `npx  --yes skills find` 必须算带 --yes（防假红）",
             "fs_ok",
             {"fs_text": '```bash\nnpx  --yes skills find "code review"\n```\n'}),
            ("S23 registry 里 find-skills 被 disabled 且 path 错 → 判据必须 FAIL", "reg",
             {"reg_obj": bad_reg}),
            ("S23a registry 里 find-skills 只 path 错（未 disabled）→ 判据必须 FAIL", "reg",
             {"reg_obj": {"tools": {"find-skills": {
                 "name": "find-skills", "path": "tools/nonexistent",
                 "has_skill_md": True}}}}),
            ("S23b registry 里 find-skills 只 disabled（path 对）→ 判据必须 FAIL", "reg",
             {"reg_obj": {"tools": {"find-skills": {
                 "name": "find-skills", "path": "tools/find-skills",
                 "disabled": True, "has_skill_md": True}}}}),
        ]:
            fails = run_text(BASE_GOOD, **kwargs)
            if key == "fs_ok":
                check(label, not fails, "不该红却红了：%r" % (fails,))
                continue
            check(label, any(EXPECT[key] in f for f in fails),
                  "实际失败清单：%r" % (fails,))

        # 负向用例：每条都要按**名字**命中。
        # 「该段给出备用命令」这条判据在整表被否定时会被全局判据先命中，
        # 所以 S25 直接对 find_section 的返回断言（专段判据本身）。
        for label, key, text in _cases():
            fails = run_text(text)
            if key == "valid_direct":
                check(label, section_has_valid_find(find_section(text)[0]),
                      "这句「的用法是直接运行」必须算有效备用命令（_descriptive 误杀）")
                continue
            if key is None:
                check(label, not fails, "不该红却红了：%r" % (fails,))
                continue
            want = EXPECT[key]
            # C01（第 75 轮 codex 评审）：必须走 named_hit 而不是裸 any()。
            # 功能等价，但让「按失败条目名断言」成为**唯一入口** —— 否则把
            # 这里的 any() 改成恒真，401 条自测照样全绿（元级判据缺口）。
            hit = named_hit(fails, want)
            check(label, hit,
                  "期望判据「%s」变红，实际失败清单＝%r" % (want, fails))

        # 「按名字断言」这条守卫本身的元用例：这份文档**确实有缺陷**，但缺陷在
        # 锚点（锚点没了 → 段落类判据全红），而「502 行缺备用命令」这条并不成立。
        # 只看 `bool(fails)` 的自测会把它算成「S16b 通过」，掩盖掉「某个用例红了
        # 但红得不是它该红的判据」这种错位 —— 变异 M103-23 靠它才被抓到。
        wrong = _mut(ANCHOR, "### 换通道的说明\n")
        fails = run_text(wrong)
        check("S26 「红错判据」必须被识别（named_hit 不得只看有没有红）",
              bool(fails) and not named_hit(fails, EXPECT["inv"]),
              "这份文档本应「红但不是逐表不变式红」，实际失败清单＝%r" % (fails,))
        # named_hit 的正向元用例：目标判据确实红时必须返回 True。
        good_inv = _mut("| **502 / 503 / 连接失败**（上游整体挂） | "
                        + ROW_FALLBACK + " |\n", "")
        check("S27 目标判据确实红时 named_hit 必须为真（否则 S26 是恒真）",
              named_hit(run_text(good_inv), EXPECT["inv"]),
              "删掉 502 行后逐表不变式必须变红，实际没有")

        # ---- 第 112 轮函数级断言：守卫本身的性质（不经 evaluate 的连带掩护）----
        # B12c：被否定的命令不算「处方给了另一条命令」。这条必须直接断言函数 ——
        # 经 `_historical_at` 走的话，句子形状一变结论就翻转（`别用` 不在处方词表）。
        check("S77a `_has_command` 不得把**被否定**的命令算成处方给了别的命令",
              not _has_command('别用 `npx --yes skills find "x"`'),
              "被否定的命令被当成了有效命令")
        check("S77b `_has_command` 必须认未被否定的命令（否则 S77a 恒真）",
              _has_command('改用 `npx --yes skills find "x"`'),
              "未被否定的命令没被认出来")
        # B9：`不可用` 不得被 `不可` 当成否定。
        _b9 = '上游整体不可用时运行 npx --yes skills find "code review"'
        _b9m = NPX_FIND_RE.search(_b9)
        check("S77c 「不可用」不得被 `不可` 误判成否定（否则整句备用命令失效）",
              not _negated_at(_b9, _b9m.start(), _b9m.end()),
              "「不可用」被判成了否定")
        # B13b：双空格是合法的 `npx  --yes`，必须按正则判而不是硬编码单空格。
        _b13 = 'npx  --yes skills find "x"'
        _b13m = NPX_FIND_RE.search(_b13)
        check("S77d 双空格 `npx  --yes` 必须判为「带 --yes」",
              bool(_b13m) and bool(_NPX_YES_RE.match(_b13m.group(0))),
              "双空格被判成缺 --yes：%r" % (_b13m.group(0) if _b13m else None,))
        # B12a/B12b：括号短插注与后子句处方必须让历史/描述豁免失效。
        check("S77e 括号短插注不得把处方子句挤出 `_clauses_near` 窗口",
              not _historical_at("实测 `skillnet search` 可用（见上），502 时就跑它",
                                 "实测 `skillnet search` 可用（见上），502 时就跑它".index("skillnet")),
              "处方子句被括号插注挤出了窗口，历史豁免照旧生效")
        _b12b = "`skillnet search` 的命令，502 时请运行"
        check("S77f 后子句有处方词时 `_descriptive` 必须返回 False",
              not _descriptive(_b12b, SAME_ORIGIN_RE.search(_b12b)),
              "后子句的处方词没被查到，仍判成纯描述")
        # B4：行尾行内反引号（闭合符）不是 PowerShell 续行。
        check("S77g 行尾行内反引号（闭合符）不得判续行",
              not _continues("502 时别再试 `skillnet`"),
              "闭合反引号被当成了 PowerShell 续行")
        check("S77h 真 PowerShell 续行必须判续行（否则 S77g 恒真）",
              _continues("skillnet `"),
              "未闭合反引号没被判成续行")

        # 防假红：这些形状不该被误判；同时断言表数不变（证明围栏过滤真的在起作用）
        n_good = len(parse_tables(BASE_GOOD)[0])
        _OV = "文档不得有嵌套表（缩进或引用内写表）"
        for label, text in POSITIVES.items():
            fails = run_text(text)
            if label.startswith(OVER_PREFIX):
                # 已知误报：必须恰好由 G1 单点报出。变绿说明 G1 被收窄了（18 条静默
                # 漏过会复活）；多报说明别的守卫越界了 —— 两种都要立刻发现。
                check(label, fails == [_OV],
                      "应只由 G1 单点报出，实际：%r" % (fails,))
                continue
            check(label, not fails, "误报：%r" % (fails,))
        s17 = POSITIVES["S17 围栏内的表（带分隔行）不得被当成文档里的表"]
        check("S17a 围栏内那张假表必须真的没被计入（表数不变）",
              fence_counts_equal(s17, n_good),
              "基线 %d 张表，加围栏假表后变成 %d 张（围栏过滤失效）"
              % (n_good, len(parse_tables(s17)[0])))
        # S17a 自己的元用例：把围栏**标记行整行删掉**（这才是「围栏过滤失效」的
        # 忠实模拟 —— 只把 ``` 换成 ~~~ 围栏仍在），此时围栏里那张假表必须暴露成
        # 真正的表，表数必须变化；否则 S17a 是恒真断言（变异 M103-24）。
        nofence = "\n".join(ln for ln in s17.splitlines()
                            if not ln.startswith("```"))
        n_if_no_fence = len(parse_tables(nofence)[0])
        check("S17b 移除围栏后必须读到额外的表", n_if_no_fence > n_good,
              "无围栏 %d 张表，基线 %d 张" % (n_if_no_fence, n_good))

        # ---- 第 114 轮函数级断言 ----
        # 这些形状经 evaluate() 会被「专段里另一条合法命令」掩护，必须直接打函数。

        # B8/N1：位置取自折叠串、否定判定传原文 —— NFKC 把 `…` 折成 `...` 后折叠串
        # 更长，pos 越过原文长度，`_clause_around` 返回空串 → 被否定的命令被放行。
        _n1 = ("…" * 20) + '禁止运行 npx --yes skills find "x"'
        check("S100 折叠后位置错位时，被否定的命令不得算有效备用命令",
              not section_has_valid_find([(_n1, False)]),
              "被否定的命令被当成了有效备用命令（折叠错位）")
        check("S100-ctl 同形状未被否定时必须算有效（否则 S100 恒真）",
              section_has_valid_find([(("…" * 20) + '立刻运行 npx --yes skills find "x"', False)]),
              "未被否定的命令没被认出来")

        # B1/N8：状语（擅自/未确认/私自）修饰的是处方动词本身，不是「另一个被否定的动作」。
        for _tag, _frag in (
            ("S101a", '禁止擅自直接运行 npx --yes skills find "x"'),
            ("S101b", '严禁未确认直接运行 npx --yes skills find "x"'),
            ("S101c", '切勿私自直接跑 npx --yes skills find "x"'),
        ):
            check("%s 状语不得解除否定（%s）" % (_tag, _frag[:14]),
                  not section_has_valid_find([(_frag, False)]),
                  "否定被状语解除了")
        check("S101-ctl 无状语时 `禁止直接跑` 必须仍判否定（否则 S101 恒真）",
              not section_has_valid_find([('禁止直接跑 npx --yes skills find "x"', False)]),
              "无状语时否定被解除了")

        # B3/N5：Setext 下划线必须紧跟**段落**行；紧跟 ATX 标题或表行时不构成边界。
        _n5 = ("### 上游整体不可用时必须换通道\n"
               '502 时跑 npx --yes skills find "a"\n'
               "#### 子节\n"
               "=====\n"
               '同源：skillnet search "b"\n')
        check("S102a ATX 标题后的 `=====` 不构成 Setext 边界（同源命令必须被抓）",
              bool(same_origin_hits(find_section(_n5)[0])),
              "专段被非法的 Setext 边界提前截断，同源命令漏检")
        _n5b = ("### 上游整体不可用时必须换通道\n"
                '502 时跑 npx --yes skills find "a"\n'
                "| 现象 | 处置 |\n| --- | --- |\n"
                "-------\n"
                '同源：skillnet search "b"\n')
        check("S102b 表行后的 `-------` 不构成 Setext 边界（同源命令必须被抓）",
              bool(same_origin_hits(find_section(_n5b)[0])),
              "专段被非法的 Setext 边界提前截断，同源命令漏检")
        _n5c = ("### 上游整体不可用时必须换通道\n"
                '502 时跑 npx --yes skills find "a"\n'
                "后续章节\n"
                "=====\n"
                '同源：skillnet search "b"\n')
        check("S102-ctl 段落后的 `=====` 必须仍是边界（否则 S102 恒真）",
              not same_origin_hits(find_section(_n5c)[0]),
              "真 Setext 边界失效，无关章节被算进专段")

        # F8 反向对照：真否定必须仍然成立（防双重否定守卫过宽）。
        for _tag, _row in (
            ("S103a", "| 504 | 不降级，继续主任务 |"),
            ("S103b", "| 504 | 别降级，继续主任务 |"),
            ("S103c", "| 504 | 禁止降级，继续主任务 |"),
            ("S103d", "| 504 | 不要降级，继续主任务 |"),
            # M114-7 变异实测：去掉 `非…不可` 的配对要求后没有任何用例能区分，
            # 因为缺一条「裸 `非` 后面没有 `不可` 时必须判否定」的对照。
            # 裸 `非` + after 无「不可」→ 必须判否定（`非降级` 是真否定）。
            # 注意不能写 `非要降级`：裸 `非` 从来不在 NEG_WORDS 里（只有 `并非`），
            # NEG_ADJACENT_RE 又要求 `非` 紧贴关键词结尾，before=' 非要' 两者都不命中
            # ⇒ 补丁前即判正向，与双重否定守卫无关（第 114 轮探针实测，曾误写成判据）。
            ("S103e", "| 504 | 非降级，继续主任务 |"),
        ):
            check("%s 真否定必须仍判否定（%s）" % (_tag, _row[8:14]),
                  not _has_positive(_row, "降级"),
                  "真否定被双重否定守卫误救活")

        # F4 反向对照：真缩进代码块不得成表（防 tab 早退撤回后过宽）。
        # 必须带**分隔行**：单行竖线本来就不成表，`len(tables)==0` 会恒真。
        check("S104a 列表内 2 个 tab 的缩进代码不得成表",
              len(parse_tables("- \t\t| 现象 | 处置 |\n"
                               "- \t\t| --- | --- |\n"
                               "- \t\t| 504 | 降级 |\n")[0]) == 0,
              "列表内缩进代码被当成了表")
        check("S104b 列表内 5 空格的缩进代码不得成表",
              len(parse_tables("-     | 现象 | 处置 |\n"
                               "-     | --- | --- |\n"
                               "-     | 504 | 降级 |\n")[0]) == 0,
              "列表内缩进代码被当成了表")
        check("S104c 顶格 4 空格缩进代码不得成表",
              len(parse_tables("    | 504 | 降级 |\n    | --- | --- |\n")[0]) == 0,
              "顶格缩进代码被当成了表")

        # F9 反向对照：同句处方必须让历史豁免失效（防句界守卫过宽）。
        _f9b = "实测 `skillnet search` 可用，502 时就跑它"
        check("S105-ctl 同句处方必须让历史豁免失效（否则 S97 恒真）",
              not _historical_at(_f9b, _f9b.index("skillnet")),
              "同句处方没能让历史豁免失效")

        # ---- 第 116 轮函数级断言（agy 第 107 轮 N10）----
        # 正向：5 种同源写法必须命中 SAME_ORIGIN_RE。
        for _tag, _cmd in (
            ("S138a", 'python.exe -m skillnet_ai search "x"'),
            ("S138b", 'py -m skillnet_ai search "x"'),
            ("S138c", 'py -3.11 -m skillnet_ai evaluate "x"'),
            ("S138d", '`skillnet` --config a.yaml search'),
            ("S138e", '`skillnet` `--config a.yaml` `search`'),
            ("S138f", 'python --check-hash-based-pycs -m skillnet_ai search "x"'),
            ("S138g", 'python -X utf8 -m skillnet_ai search "x"'),
            ("S138h", 'skillnet.exe search "x"'),
        ):
            check("%s 同源写法必须命中 SAME_ORIGIN_RE（%s）" % (_tag, _cmd[:30]),
                  bool(SAME_ORIGIN_RE.search(_cmd)),
                  "同源写法漏判（N10）")
        # 反向对照：非同源形状必须仍**不**命中（防正则过宽）。
        for _tag, _cmd in (
            ("S139a", "skillnet 是本仓的技能检索工具"),
            ("S139b", "用 skillnetcli 搜索"),
            ("S139c", "python -m pip install skillnet"),
            ("S139d", "python -m pytest"),
            ("S139e", "skillnet_search 文档"),
            ("S139f", 'npx --yes skills find "x"'),
            ("S139g", "python scripts/auto_router.py install-skill <目录>"),
        ):
            check("%s 非同源形状不得命中（%s）" % (_tag, _cmd[:26]),
                  not SAME_ORIGIN_RE.search(_cmd),
                  "SAME_ORIGIN_RE 过宽，误判成同源")

        # ---- 第 118 轮函数级断言（agy 第 108 轮 N10x）----
        # 正向：7 种同源写法必须命中（探针 v1 曾因支1 末尾 `\b` 卡在字母与反引号之间
        # 而回归既有形状，此处一并把既有形状钉住）。
        for _tag, _cmd in (
            ("S152a", '`skillnet` `--config` `a.yaml` `search` "x"'),
            ("S152b", '`skillnet` `--config="a b c"` `search` "x"'),
            ("S152c", 'skillnet --config="a b c" search "x"'),
            ("S152d", '`skillnet.exe` `search` "x"'),
            ("S152e", '`python` -m skillnet_ai search "x"'),
            ("S152f", 'py -3.11-64 -m skillnet_ai search "x"'),
            ("S152g", 'python --foo "a b" -m skillnet_ai search "x"'),
            # 既有形状（防 v1 那类回归）：
            ("S152h", '`skillnet` --config a.yaml search "x"'),
            ("S152i", '`skillnet` `--config a.yaml` `search`'),
            ("S152j", '`skillnet` search "x"'),
            ("S152k", '`skillnet.exe` search "x"'),
            ("S152l", 'skillnet --config "my file.yaml" search "x"'),
            ("S152m", '`skillnet search` 的命令，502 时请运行'),
        ):
            check("%s 同源写法必须命中 SAME_ORIGIN_RE（%s）" % (_tag, _cmd[:30]),
                  bool(SAME_ORIGIN_RE.search(_cmd)),
                  "同源写法漏判（N10x）")
        # 反向对照：新增的宽松度不得把非同源形状拉进来。
        for _tag, _cmd in (
            ("S153a", "python -m skillnet_helper search"),
            ("S153b", "py -m myskillnet search"),
            ("S153c", "skillnetx search"),
            ("S153d", "myskillnet search"),
            ("S153e", "skillnetx.exe search"),
            ("S153f", "python -m skillnet_ai_wrapper search"),
            ("S153g", "`skillnet_cli` search"),
            ("S153h", "python --foo bar -m myskillnet search"),
        ):
            check("%s 非同源形状不得命中（%s）" % (_tag, _cmd[:28]),
                  not SAME_ORIGIN_RE.search(_cmd),
                  "SAME_ORIGIN_RE 过宽（N10x 修过头）")

        # ================= 第 119–121 轮函数级断言 =================
        # ---- B4：_continues 的行内代码形状 ----
        for _tag, _s, _want in (
            ("S156a", "502 时说明 ``a`b``", False),
            ("S156b", "502 时别再试 `\\`", False),
            ("S156c", "502 时别再试 `a\\`", False),
            ("S156d", "502 时别再试 `skillnet`", False),
            ("S156e", "skillnet `", True),
            ("S156f", "npx --yes \\\\", False),
            ("S156g", "文字 ```", True),
        ):
            check("%s _continues(%r) 必须为 %s" % (_tag, _s, _want),
                  _continues(_s) is _want,
                  "行内代码 span 与回斜杠转义判定错（B4）")
        # ---- A：决非 ----
        for _tag, _cell, _want in (
            ("S156h", "504 时决非做降级", False),
            ("S156i", "504 时决非非降级不可", False),
            ("S156j", "504 时绝非做降级", False),
            ("S156k", "504 时并非做降级", False),
            ("S156l", "504 时决不做降级", False),
            ("S156m", "504 时降级 keyword", True),
        ):
            check("%s _has_positive(%r) 必须为 %s" % (_tag, _cell, _want),
                  _has_positive(_cell, "降级") is _want,
                  "「决非」漏词或否定被误救活（A）")
        # ---- D：SAME_ORIGIN_RE 词边界 / 不吞开反引号 / arm64 ----
        for _tag, _cmd, _want in (
            ("S156n", "copy -m skillnet_ai", False),
            ("S156o", "mypython -m skillnet_ai", False),
            ("S156p", "skillnetx search", False),
            ("S156q", "py -3.11-arm64 -m skillnet_ai", True),
            ("S156r", "py -3.11-64 -m skillnet_ai", True),
            ("S156s", "python -m skillnet_ai", True),
        ):
            check("%s SAME_ORIGIN_RE(%r) 命中必须为 %s" % (_tag, _cmd, _want),
                  bool(SAME_ORIGIN_RE.search(_cmd)) is _want,
                  "词边界 / 架构标签判定错（D）")
        _frag4 = "`python -m skillnet_ai` 的两种模式打同一个上游。"
        _m4 = SAME_ORIGIN_RE.search(_frag4)
        check("S156t 开反引号不得被吞（否则 _descriptive 失效）",
              _m4 is not None and _descriptive(_frag4, _m4) is True,
              "匹配吞掉了开反引号（D）")
        # ---- D：ReDoS 防护（每个选项前必须有空白）----
        _t0 = time.time()
        SAME_ORIGIN_RE.search("skillnet " + "-a" * 60 + " x")
        _dt = time.time() - _t0
        check("S156u SAME_ORIGIN_RE 不得指数回溯（60 组选项须 <0.2s）",
              _dt < 0.2, "耗时 %.3fs —— 选项前缺空白导致回溯爆炸（D）" % _dt)
        # S156u2（第 75 轮 agy F1 + 我方 verify_r135/probe_r146 实测）：
        # 原 S156u 只测**无空白**路径，三条真实指数路径一条都没测 ——
        # 这正是 ReDoS 长期没被自测拦住的原因。旧版实测 n=30 达 289s。
        # 三条路径都必须线性返回（n=30 < 0.2s）。
        for _tag, _mk in (
            ("S156u2a", lambda: "skillnet" + " `-a`" * 30 + " x"),
            ("S156u2b", lambda: "python" + " `-a`" * 30 + " x"),
            ("S156u2c", lambda: "python" + " -a=b" * 30 + " x"),
        ):
            _s = _mk()
            _t0 = time.time()
            SAME_ORIGIN_RE.search(_s)
            _dt = time.time() - _t0
            check("%s SAME_ORIGIN_RE 不得指数回溯（反引号/带值选项 30 组须 <0.2s）"
                  % _tag, _dt < 0.2,
                  "耗时 %.3fs —— 连续可选反引号导致回溯爆炸（F1）" % _dt)
        # ---- C：_descriptive 强制闭合反引号（双向）----
        for _tag, _frag, _want_desc, _want_same in (
            ("S156v", "502 时执行：`skillnet search 推荐的技能`", False, True),
            ("S156w", "502 时用 `skillnet search --query 你的项目`", False, True),
            ("S156x", "502 时跑 `skillnet search --limit 5 查合适的技能", False, True),
            ("S156y", '``skillnet search "code review"`` 的两种模式打同一个上游。',
             True, False),
        ):
            _mm = SAME_ORIGIN_RE.search(_frag)
            _dd = _descriptive(_frag, _mm) if _mm else None
            _hh = same_origin_hits([(_frag, False)])
            check("%s _descriptive=%s 且 same_hits=%s" % (_tag, _want_desc, _want_same),
                  (_dd is _want_desc) and (bool(_hh) is _want_same),
                  "闭合反引号判定错（C 双向）")
        for _tag, _frag, _want in (
            ("S156z", "502 时：`npx --yes skills find <你的关键词>`", True),
            ("S156aa", '`npx --yes skills find "x"` 的两种模式打同一个上游。', False),
        ):
            check("%s section_has_valid_find 必须为 %s" % (_tag, _want),
                  section_has_valid_find([(_frag, False)]) is _want,
                  "描述性 / 有效备用命令判定错（C）")
        # ---- C2（第 124 轮变异验证 M123-15）：闭合反引号后**隔一个空格**再出现反引号 ----
        # 变异「把闭合反引号后又吃一个反引号的分支加回来」会让下面三条从
        # _descriptive=False 翻成 True；形状是「闭合反引号 + 空格 + 反引号」，
        # 紧邻的 `` `` ``（S156v）打不到它。
        for _tag, _frag in (
            ("S156ab", "`skillnet search x` ` 的"),
            ("S156ac", "``skillnet search x`` ` 的"),
            ("S156ad", '`skillnet search "a"` ` 的'),
        ):
            _mm = SAME_ORIGIN_RE.search(_frag)
            check("%s 闭合反引号后隔空格的反引号不得让 _descriptive 变 True" % _tag,
                  (_mm is not None and _descriptive(_frag, _mm) is False
                   and bool(same_origin_hits([(_frag, False)])) is True),
                  "多吃了闭合反引号后的反引号（C2）")
        # ---- E：4 空格缩进的引用符不剥 ----
        check("S157a `    > | A | B |` 是缩进代码，不得剥 `>`",
              ">" in strip_prefix("    > | A | B |"),
              "strip_prefix 剥掉了 4 空格缩进后的引用符（E）")
        # ---- E2（第 124/125 轮变异验证 M123-18）：制表符缩进与缩进代码里的列表标记 ----
        # probe_r127 实测：变异「恢复无条件剥 `>`」丢的是 4 空格早退分支
        # （`if s[:4].strip() == "" and s[:4].count(" ") == 4: return s.strip()`）
        # 与列表标记分支，于是缩进代码里的列表标记被剥：
        #     `    - 项目`  基线 `- 项目` / 变异 `项目`
        #     `\t- 项目`    基线 `\t- 项目` / 变异 `项目`
        # **不要**断言 `">" in ...`：基线 `\t> | A | B |` 与变异 `> | A | B |`
        # 都含 `>`，恒真（patch_r124 那样写是自伤判据，M123-18 变异下照样 PASS）。
        # 判据必须落在「制表符 / 列表标记有没有被保留」上。
        for _tag, _line, _want in (
            ("S157a2 `\\t> | A | B |` 是缩进代码，不得剥 `>`", "\t> | A | B |",
             "\t> | A | B |"),
            ("S157a3 `\\t- 项目` 是缩进代码，不得剥列表标记", "\t- 项目", "\t- 项目"),
            ("S157a4 `    - 项目` 是缩进代码，不得剥列表标记", "    - 项目", "- 项目"),
            ("S157a5 `    1. 项目` 是缩进代码，不得剥列表标记", "    1. 项目", "1. 项目"),
            ("S157a6 `    * 项目` 是缩进代码，不得剥列表标记", "    * 项目", "* 项目"),
        ):
            _got = strip_prefix(_line)
            check(_tag, _got == _want,
                  "strip_prefix 返回 %r，期望 %r —— 缩进代码被当成容器前缀剥掉了（E2）"
                  % (_got, _want))
        check("S157b 4 空格缩进引用表不得成表",
              len(parse_tables("    > | A | B |\n    > | - | - |\n"
                               "    > | 504 | 降级 |\n")[0]) == 0,
              "缩进代码里的引用表被当成真表（E）")

        # ---- 第 83 轮：lazy continuation 与「深层引用」表（markdown-it 4.3.0 定值）----
        # 同一机制的两个方向必须成对覆盖：段落未闭合时表行会被折进段落 inline
        # （漏表＝假红），而带 `>` 的深层缩进行在容器开着时仍成表（漏判＝假绿）。
        # 前 4 条该成表，后 4 条不该成表；S189g/S189h 是「引用块内同列 vs 顶层同列」
        # 的对照 —— blockquote 的 terminatorRules 不含 table，顶层 paragraph 含。
        # S189g 的期望在第 85 轮由 0 修正为 1：markdown-it 4.3.0 实测该形状给出
        # blockquote_open → paragraph_open → table_open（1 张表）。原期望 0 与真值
        # 相反，是 lazy 判据里 `== _prev_para_col` 分支的自证 —— 假红掩盖了假绿。
        _r83_shapes = (
            ("S189f", "10. 列表项\n    > - 子项\n    > | 现象 | 处置 |\n"
                      "    > | --- | --- |\n    > | 504 | 降级 |\n", 0),
            ("S189h", "段落\n| 现象 | 处置 |\n| --- | --- |\n| 504 | 降级 |\n", 1),
            # S189i 是「缩进代码行不得被记成 _prev_para_col」的诱饵（变异 M83-6）：
            # 上一行是缩进代码里的引用表，紧接着的**顶格**真表必须照常切出。
            # 少了 record_para 里的 `not _is_indented_code(...)`，那行缩进代码会被
            # 当成段落内容列 6，顶格表行 0 < 6 被 lazy 误拦（实测 1 张 → 0 张）。
            ("S189i", "    > | A | B |\n| 现象 | 处置 |\n| --- | --- |\n"
                      "| 504 | 降级 |\n", 1),
        )
        for _rn, _rt, _rwant in _r83_shapes:
            check(f"{_rn} lazy/深层引用真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"lazy continuation 判据失效（{_rn}，md 真值 {_rwant} 张）")
        # ---- 第 85 轮：列表项懒续写 + 引用块被缩进块级构造终止（markdown-it 定值）----
        # 两处守卫各有一组只受它保护的诱饵：前 3 条只有「列表项内段落可被缩进不足的行
        # 续写」这一条能拦下；后 3 条只有「缩进 1~3 空格的块级构造也终止引用块」能拦下。
        _r85_shapes = (
            ("S190c", "10. 外层\n  段落\n  | 现象 | 处置 |\n  | --- | --- |\n  | 504 | 降级 |\n", 0),
            ("S190d", "> 段落\n  ---\n    > | A | B |\n    > | - | - |\n    > | 504 | 降级 |\n", 0),
            ("S190e", "> 段落\n  # 标题\n    > | A | B |\n    > | - | - |\n    > | 504 | 降级 |\n", 0),
            ("S190f", "> 段落\n  <div>x</div>\n    > | A | B |\n    > | - | - |\n    > | 504 | 降级 |\n", 0),
            # 下面 3 条各自只受一处保护：S190g 只测「零缩进行不关闭引用态」，
            # S190h/S190i 只测「列表项终止引用块」。
            ("S190h", "> 段落\n  - x\n        > | A | B |\n        > | - | - |\n        > | 504 | 降级 |\n", 0),
            ("S190i", "- item\n  > 段落\n  - item2\n        > | A | B |\n        > | - | - |\n        > | 504 | 降级 |\n", 0),
            # 以下 5 条来自 agy 第 34 轮给的 7 个最小反例（我逐个复现确认），
            # 每条只受一处保护：j/k 测「HTML 终止引用块」的缩进与标签类型，
            # l 测「列表列必须记绝对列」，m/n 测「零缩进行仅在无活跃段落时关闭引用态」。
            ("S190l", "> 10. 外层\n>   段落\n>   | A | B |\n>   | --- | --- |\n>   | 504 | 降级 |\n", 0),
            ("S190m", "> # 标题\n普通文字\n    > | A | B |\n    > | - | - |\n    > | 504 | 降级 |\n", 0),
            ("S190n", "> ---\n普通文字\n    > | A | B |\n    > | - | - |\n    > | 504 | 降级 |\n", 0),
        )
        # 第 86 轮：**引用深度真下降**（行首第 0 列就是 `>`）必须按掉出引用块处理。
        # 旧守卫用 `not raw.lstrip().startswith(">")` 把所有带 `>` 的行排除在外，
        # 于是 `> > 段落` + `> | 表 |` 这种「外层段落 + 少一层引用符」被放行成表
        # （markdown-it 把它当段落的懒续写，md 真值 0 张）。半径：
        #   * a/b/c 只受这一条保护（md 全 0）；
        #   * d/e 是「缩进 >=4 才是 `>`」的深层引用行，md 真值 1 张，
        #     用来证明本次收窄没有越界把深层引用表一起拦掉（CT4/C2 家族）。
        _r86_shapes = (
            ("S191a", "> > 段落\n> | 现象 | 处置 |\n> | --- | --- |\n> | 504 | 降级 |\n", 0),
            ("S191b", "> > 段落\n>   | 现象 | 处置 |\n>   | --- | --- |\n>   | 504 | 降级 |\n", 0),
            ("S191c", "> > > 段落\n> > | 现象 | 处置 |\n> > | --- | --- |\n> > | 504 | 降级 |\n", 0),
        )
        for _rn, _rt, _rwant in _r86_shapes:
            check(f"{_rn} 引用深度下降真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"引用深度下降判据失效（{_rn}，md 真值 {_rwant} 张）")
        # 第 87 轮：**有效引用总深度**是判「真掉出引用块」的正确量。
        # 第 86 轮只看行首缩进（`_indent_cols(raw) == 0`），于是 1~3 空格 `>` 与
        # 4 空格单 `>` 的降深都逃逸，实测 md 真值 0 张而当时判成 1 张（假绿）。
        # 半径：a~d 只受这一条保护；e 是「有效深度恰好等于 `_prev_bq`」的对照，
        # 用来证明本次改动没有把深层引用表一起拦掉。
        _r87_shapes = (
            ("S192a", "> > 段落\n > | 现象 | 处置 |\n > | --- | --- |\n > | 504 | 降级 |\n", 0),
            ("S192b", "> > 段落\n   > | 现象 | 处置 |\n   > | --- | --- |\n   > | 504 | 降级 |\n", 0),
            ("S192c", "> > 段落\n    > | 现象 | 处置 |\n    > | --- | --- |\n    > | 504 | 降级 |\n", 0),
            ("S192d", "- 外层\n  > > 段落\n  >   | 现象 | 处置 |\n  >   | --- | --- |\n  >   | 504 | 降级 |\n", 0),
        )
        for _rn, _rt, _rwant in _r87_shapes:
            check(f"{_rn} 有效引用深度真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"有效引用深度判据失效（{_rn}，md 真值 {_rwant} 张）")
        # 第 87 轮（grok 复核）：**幽灵 `10.`** —— 段落开着时起始号 != 1 的有序列表
        # 不能打断段落，于是 `    10. 列表项` 之后那 8 空格表行是**缩进代码**（0 张），
        # 而不是「新容器里的表」。旧实现无条件把 (0, 8) 压栈，判成 1 张 = 假绿。
        # c 是对照：同一段文字后面**顶格**的表行，真值仍是 0（段落懒续写），别把
        # 这条改动理解成「10. 后面一律不出表」。
        _r87b_shapes = (
            ("S193a", "10. 外层\n    10. 列表项\n        | 现象 | 处置 |\n        | --- | --- |\n        | 504 | 降级 |\n", 0),
        )
        for _rn, _rt, _rwant in _r87b_shapes:
            check(f"{_rn} 幽灵有序列表真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"幽灵有序列表判据失效（{_rn}，md 真值 {_rwant} 张）")

        # 第 88 轮（codex 复核，191 矩阵里剩下的 8 处漏判）：两处容器判定
        #   (1) 被拒绝入栈的嵌套 `10.` 仍是**活跃段落的正文**，它的内容列不能被
        #       `_abs_content_col` 当成列表标记剥到 8（那会让段落列凭空变深）；
        #   (2) 退到父层的表头要能开表，但必须「向前看一行」确认分隔行真的能让
        #       子项段落停下（分隔行达到子项内容列），且表头/分隔行在父层都落在
        #       p..p+3 内。只看表头列会连 8 空格那种缩进代码一起放成假表。
        # e/f 是**回归对照**而不是本守卫的隔离控制：分隔行缩进到 8/4 空格时，
        # 表头的列范围检查（`_icol < min(_child, _parent+4)`）已先把它挡住，
        # 所以「去掉向前看一行」（变异 M88-4）它们照样绿——那次过度放宽由
        # 既有 S189f 抓到（658/659）。留这两条是为了钉住「深缩进仍是缩进代码」。
        _r88_shapes = (
            ("S194e", "10. 外层\n    10. 列表项\n    | 现象 | 处置 |\n"
                      "        | --- | --- |\n        | 504 | 降级 |\n", 0),
            ("S194f", "> 10. 列表项\n> - 子项\n> | 现象 | 处置 |\n"
                      ">     | --- | --- |\n>     | 504 | 降级 |\n", 0),
        )
        for _rn, _rt, _rwant in _r88_shapes:
            check(f"{_rn} 父层表头真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"父层表头前瞻判据失效（{_rn}，md 真值 {_rwant} 张）")

        # 第 88 轮复检（我方独立宽矩阵）：`_no_list` 只该拒绝**真嵌套**的有序项。
        # `* 外层` / `- 外层` + 顶格 `10. 列表项` 时该项比父项更浅，应结束父列表，
        # 而 2 空格表行仍在「新列表项」的段落里（md 真值 0 张）；旧条件把它也拒绝
        # 入栈，于是段落后「不再有容器」，表行被当成顶格表（1 张 = 假绿）。
        _r88b_shapes = (
            ("S195a", "* 外层\n10. 列表项\n  | 现象 | 处置 |\n"
                      "  | --- | --- |\n  | 504 | 降级 |\n", 0),
            ("S195b", "- 外层\n10. 列表项\n  | 现象 | 处置 |\n"
                      "  | --- | --- |\n  | 504 | 降级 |\n", 0),
        )
        for _rn, _rt, _rwant in _r88b_shapes:
            check(f"{_rn} 浅层有序项真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"浅层有序项判据失效（{_rn}，md 真值 {_rwant} 张）")

        # 第 90 轮（grok 第 88 轮复核 + 我方 probe_r89_pt / probe_r90_pt2 对拍）：
        # 引用块里「起始号 != 1 的有序项不能打断段落」这条规则，起始号必须先剥掉
        # `>` 前缀才读得到；`_no_list` 的列基准也必须用标记起始列（见 `_marker_col`）。
        _r90_shapes = (
            ("S197b", "> 先有一段话\n> 10. 条目文字\n>     | 甲 | 乙 |\n"
                      ">     | -- | -- |\n>     | 1 | 2 |\n", 0),
            ("S197d", "> 10. 外层条目\n>     10. 内层\n>         | 甲 | 乙 |\n"
                      ">         | -- | -- |\n>         | 1 | 2 |\n", 0),
            ("S197e", "| 甲 | 乙 |\n| -- | -- |\n| 1 | 2 |\n"
                      "| 假 | 头 |\n| -- | -- |\n| 9 | 9 |\n", 1),
            ("S197f", "> 先有一段话\n> 1. 条目文字\n> | 甲 | 乙 |\n"
                      "> | -- | -- |\n> | 1 | 2 |\n", 0),
        )
        for _rn, _rt, _rwant in _r90_shapes:
            check(f"{_rn} 引用块序号真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"引用块序号判据失效（{_rn}，md 真值 {_rwant} 张）")

        # 第 91 轮（probe_r90_text 对拍）：GFM 的表体吞掉所有非空、非缩进代码、
        # 非块级起始的行 —— 「表 → 普通文本 → 表头+分隔行」在没有空行时是**同一张表**；
        # 标题 / 列表项 / 空行才真正结束表（md=2 张）。
        _r91_shapes = (
            ("S198b", "| 甲 | 乙 |\n| -- | -- |\n| 1 | 2 |\n### 标题\n"
                      "| 假 | 头 |\n| -- | -- |\n", 2),
            # 反直觉但 md 真值就是 1 张：`- 列表项` 之后顶格的表头行只是列表项段落
            # 的懒续写（0 张新表），加上前面那张仍是 1 张。空行分隔后才是 2 张（S198c2）。
            ("S198c2", "| 甲 | 乙 |\n| -- | -- |\n| 1 | 2 |\n- 列表项\n\n"
                       "| 假 | 头 |\n| -- | -- |\n", 2),
            # 缩进 1~3 空格的行仍是表体的一行（4 空格起才是缩进代码 → 结束表）。
            ("S198d", "| 甲 | 乙 |\n| -- | -- |\n| 1 | 2 |\n\n"
                      "| 假 | 头 |\n| -- | -- |\n", 2),
        )
        for _rn, _rt, _rwant in _r91_shapes:
            _tabs = parse_tables(_rt)[0]
            check(f"{_rn} 表体吸收真值 {_rwant} 张",
                  len(_tabs) == _rwant,
                  f"表体吸收判据失效（{_rn}，md 真值 {_rwant} 张，实得 {len(_tabs)} 张）")
            if _rn == "S198a":
                check("S198a 普通文本行必须并入表体（不是新块）",
                      bool(_tabs) and "正文一行" in _tabs[0],
                      "S198a 文本行没进表体：absorb 分支失效")
        # 第 92 轮（我方 markdown-it 4.3.0 随机 4000 组对拍，17 组不一致）：
        # 引用块里**未闭合的段落**会吃掉后续的惰性续写行，使「零缩进的表头 + 分隔行」
        # 根本开不了表（md 真值 0 张）。旧实现把该状态记在「当行带不带 >」上，
        # 任何一条续写行都会把它清掉 —— 于是凭空多判一张表（假红，比漏判危险）。
        # 反向三条（d/e/f）守「别把这个守卫放大」：空行、块级标题、HTML 块都真正
        # 终止段落，其后的顶层表必须照旧成表；S200f 还覆盖 walk 把 `> <!--` 截成 `> `
        # 之后「引用符后没有段落文字」的边界。
        _r92_shapes = (
            ("S200d", "> 段落\n\n| 甲 | 乙 |\n| -- | -- |\n| 1 | 2 |\n", 1),
            ("S200e", "> 段落\n## 标题\n| 甲 | 乙 |\n| -- | -- |\n| 1 | 2 |\n", 1),
        )
        for _rn, _rt, _rwant in _r92_shapes:
            _rn_get = len(parse_tables(_rt)[0])
            check(f"{_rn} 引用块惰性续写真值 {_rwant} 张", _rn_get == _rwant,
                  f"引用块惰性续写判据失效（{_rn}，md 真值 {_rwant} 张，实得 {_rn_get} 张）")
        # 第 92 轮（agy 复核 A1a/A1b/A4a/A4c，逐条复现确认）：三处真缺陷已修，
        # 下面每条都对应一个被改掉的旧行为，且 md 真值已实测。
        #   a/b：「容器基准」——列表项内 4 空格对齐的 `---` / `# H` 仍是块级终止符，
        #        表体不能把它们吞掉（旧实现只按 `^ {0,3}` 匹配带缩进的原行）。
        #   c  ：惰性续写不止一行——丢掉首行后不能清段落态，否则第二行起咬出假表。
        #   d  ：`>     code` 是引用块里的缩进代码，不是活跃段落，不得挡住顶格真表。
        _r92b_shapes = (
            ("S201c", "- item\n| A | B |\n| C | D |\n| - | - |\n", 0),
            ("S201d", ">     code\n| A | B |\n| - | - |\n", 1),
        )
        for _rn, _rt, _rwant in _r92b_shapes:
            _rn_get = len(parse_tables(_rt)[0])
            check(f"{_rn} 容器基准/惰性续写真值 {_rwant} 张", _rn_get == _rwant,
                  f"容器基准判据失效（{_rn}，md 真值 {_rwant} 张，实得 {_rn_get} 张）")
        for _rn, _rt, _rwant in _r85_shapes:
            check(f"{_rn} 容器终止真值 {_rwant} 张",
                  len(parse_tables(_rt)[0]) == _rwant,
                  f"容器/懒续判据失效（{_rn}，md 真值 {_rwant} 张）")
        # ---- F / B7：GFM 真值矩阵 ----
        _matrix = (
            ("S157c", "| A | B |\n| - | - |\n| 504 | 降级 |\n", 1),
            ("S157h", "<!--\n\n| A | B |\n| - | - |\n| 504 | 降级 |\n", 0),
            ("S157i", "| A | B |\n| - |\n| 504 | 降级 |\n", 0),
            ("S157j", "A | B\n- | -\n504 | 降级\n", 0),
        )
        for _tag, _txt, _want in _matrix:
            check("%s parse_tables 期望 %d 张表" % (_tag, _want),
                  len(parse_tables(_txt)[0]) == _want,
                  "GFM 真值不一致（F/B7/NEW-12）")
        # ---- N2：列表内缩进注释三行全 hidden ----
        _n2 = ("10. item\n    <!--\n    npx --yes skills find \"x\"\n    -->\n")
        _recs = walk(_n2)
        check("S157k 列表内缩进注释三行必须全 hidden",
              all(_h for _i, _r, _f, _h in _recs if _i >= 1),
              "缩进注释内容泄漏成可见行（N2）")

        # ====================================================================
        # 第 75 轮：三路独立评审（agy 17 / grok 10 / codex 16）指出的判据缺口
        # 所有断言形状均由 probe_r146 在**已修代码**上实测成立，不是凭预期写的。
        # ====================================================================

        # ---- G1（我方独立发现）：_code_mask 必须按 CommonMark 游程等长配对 ----
        # CM-6 的原 bug 是「逐字符配对」：`` ``<!--`` `` 的双反引号跨被当成两个空跨，
        # 跨内的 `<!--` 未被遮罩 -> 后续 504 表被吞成 hidden、判据却全绿。
        # 第 124 轮变异验证只测了 8/47 个函数，这个守卫从未被变异碰过。
        # **必须断言在 strip_comment 层**：端到端表数断言在基线与变异下都成立
        # （probe_r134 实测「恒真」），是自伤判据。
        for _tag, _line in (
            ("S175a", "说明：判断标记用 ``<!--`` 表示注释起点。"),
            ("S175b", "``<!--`` 前后都有反引号"),
            ("S175c", "说明：判断标记用 `<!--` 表示注释起点。"),
            ("S175d", "说明：\\<!-- 转义"),
        ):
            _vis, _in = strip_comment(_line, False)
            check("%s strip_comment(%r) 不得把行内代码里的 `<!--` 当注释起点"
                  % (_tag, _line[:26]),
                  _vis == _line and _in is False,
                  "可见文本=%r in_comment=%s（CM-6 游程配对失效）" % (_vis, _in))

        # ---- G4（我方独立发现 + agy F11#1 交叉确认）：_BULLET_RE 引用前缀分支 ----
        # 穷举 9408 组输入，2352 组能改变 _table_start 结果 -> **不是等价变异**。
        # 现有 S154l/S157j 被「列数相等检查」遮蔽（表头 2 列 vs 剥后 1 列）。
        for _tag, _sep in (
            ("S175e", ">- | --- | --- |"),
            ("S175f", ">- | - | - |"),
            ("S175g", "> > - | --- | --- |"),
            ("S175h", "> 1. | A | B |"),
        ):
            check("%s _starts_list_item(%r) 必须为 True（引用块内的列表项）"
                  % (_tag, _sep),
                  _starts_list_item(_sep) is True,
                  "引用前缀分支丢失 -> 引用块里的 `- | -` 被当成合法分隔行")
        check("S175i _table_start('| A | B |', '>- | --- | --- |') 必须为 False",
              _table_start("| A | B |", ">- | --- | --- |") is False,
              "引用块内的列表项被当成 GFM 分隔行（NEW-12）")
        # S175j 的输入在第 77 轮**改正**（AGY-13，agy 第 76 轮复审 + 我方
        # probe_r177_selfharm 复现）：旧输入首行无 `>`、次行有 `>`，被 C05c/
        # R76-02a/AGY-09b 的容器切分直接 `_flush()`，**根本不会调用 `_table_start`**
        # —— 实测 `_table_start` 调用次数为 0，整段删掉 `_table_start` 里的
        # `if _starts_list_item(sep): return False` 它照样 PASS（恒真自伤判据）。
        # 改为**两行同在引用块内**，这样表头与分隔行落在同一容器，`_table_start`
        # 是唯一守卫（实测调用次数 1）。
        check("S175j parse_tables(引用块内列表分隔行) 必须切出 0 张",
              len(parse_tables("> | A | B |\n> - | --- | --- |\n"
                               "> | 504 | 降级 |\n")[0]) == 0,
              "引用块内的列表项冒充分隔行，假表被切成真表")

        # ---- F11#1：等列输入（agy 指出 S154l/S157j 被列数检查遮蔽）----
        check("S175k 等列 `- | - | -` 不得成表（只靠 _starts_list_item 才能拒）",
              len(parse_tables("| A | B |\n- | - | -\n| 504 | 降级 |\n")[0]) == 0,
              "列数相等时 `_starts_list_item` 是唯一守卫，删掉即漏检")
        check("S175l 单列 `- | -` 不得成表",
              len(parse_tables("| A |\n- | -\n| 504 |\n")[0]) == 0,
              "单列表的列表项分隔行被当成 GFM 分隔行")

        # ---- F11#3：walk 的 `if _bq < c_bq`（无空行退出引用块）----

        # ---- F11#4 / C11-1：_fence_open 的反引号 info 守卫 ----

        # ---- F11#5 / C12-2：_is_indented_code 的 `if own: base = 0` ----
        check("S175o _is_indented_code('-     | 504 | 降级 |') 必须为 True",
              _is_indented_code("-     | 504 | 降级 |") is True,
              "列表项自带标记时 base 未归零 -> 超宽缩进被判成表行")
        check("S175p parse_tables(超宽列表缩进) 必须切出 0 张",
              len(parse_tables("-     | 现象 | 处置 |\n  | - | - |\n"
                               "  | 504 | 降级 |\n")[0]) == 0,
              "列表内超宽缩进被当成真表")

        # ---- F11#6：_DOUBLE_NEG_TAIL_RE 的「决」前视排除 ----
        for _tag, _cell in (("S175q", "504 时决非降级不可"),
                            ("S175r", "504 时绝非降级不可")):
            check("%s _has_positive(%r) 必须为 False" % (_tag, _cell),
                  _has_positive(_cell, "降级") is False,
                  "「决/绝」前视排除丢失 -> 真否定被判正向（假绿）")

        # ---- C11-2/3/4：_fence_close 三条守卫 ----
        check("S175t 异字符不得关围栏（0 张）",
              len(parse_tables("```\n~~~\n| 现象 | 处置 |\n| --- | --- |\n"
                               "| 504 | 降级 |\n```\n")[0]) == 0,
              "字符匹配丢失 -> `~~~` 关掉了反引号围栏（假红）")

        # ---- C12-3：_section_level 找不到标题时的默认级别 3 ----
        _t175 = "**上游整体不可用**\n#### 子节\nskillnet search x\n"
        try:
            _sp = find_section_spans(_t175)
            _j = "\n".join(_r for _s in _sp for _r, _f in _s)
        except Exception as _e:  # noqa: BLE001
            _sp, _j = [], ""
        check("S175v 粗体锚点默认级别 3，`#### 子节` 不关闭专段",
              "skillnet search" in _j,
              "默认级别变成 4 -> 同级 #### 子节关掉了专段（假绿）")

        # ---- C13：registry 的 has_skill_md 守卫与坏 JSON 路径 ----
        _c13_fs = tmp / "c13_fs.md"
        _c13_fs.write_text('```bash\nnpx --yes skills find "x"\n```\n',
                           encoding="utf-8")
        _c13_case = _write_case(tmp, BASE_GOOD)
        _c13_false = tmp / "c13_reg_false.json"
        _c13_false.write_text(json.dumps({"tools": {"find-skills": {
            "name": "find-skills", "path": "tools/find-skills",
            "has_skill_md": False}}}), encoding="utf-8")
        try:
            _f13, _ = evaluate(_c13_case, _c13_fs, _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _f13 = []
        check("S175w registry 里 has_skill_md=false 必须报 reg",
              any(EXPECT["reg"] in _f for _f in _f13),
              "has_skill_md 守卫丢失 -> 不含 SKILL.md 的成员被登记为可用")
        _c13_bad = tmp / "c13_reg_bad.json"
        _c13_bad.write_text("{", encoding="utf-8")
        try:
            _f13b, _ = evaluate(_c13_case, _c13_fs, _c13_bad, verbose=False)
            _ok13b = any(EXPECT["reg"] in _f for _f in _f13b)
            _d13b = ""
        except Exception as _e:  # noqa: BLE001
            _ok13b, _d13b = False, "抛异常 %s" % _e
        check("S175x registry 是坏 JSON 时必须返回 reg 失败而不是抛异常",
              _ok13b, "坏 JSON 分支不可达或被吞：%s" % _d13b)

        # ---- C10：S154u 的隔离输入（去掉空行，让否定标题直接挨着有效提醒）----
        _t175c = ("### 上游不存在缓存\n"
                  "请求失败会被静默吞成「0 结果」（见 `npx --yes skills find`）。\n")
        # S175y 在第 77 轮**修正**（AGY-13）：旧实现 `except Exception: _f175c = []`
        # 会把「evaluate 抛异常」伪装成 PASS —— 断言是 `not any(...)`，空清单恒真。
        # 异常必须显式记成一条失败，判据才真的在检验「不该红」。
        _exc175y = None
        try:
            _f175c, _ = evaluate(_write_case(tmp, _t175c), _c13_fs,
                                 tmp / "c13_good.json"
                                 if (tmp / "c13_good.json").is_file()
                                 else _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _exc175y, _f175c = _e, ["__EVAL_EXCEPTION__:%r" % (_e,)]
        check("S175y 无空行的否定标题不得让有效提醒变红（_pre 标题守卫）",
              _exc175y is None
              and not any(EXPECT["silent"] in _f for _f in _f175c),
              "标题里的否定词被算成本句的否定 -> 真提醒被判红（假红）；"
              "或 evaluate 抛异常（异常不得当成 PASS）")

        # ====================================================================
        # 第 75 轮变异验证（mut_r152）漏抓的 10 条 —— 逐条补判据
        # 断言形状均由 probe_r155 / verify_r159 在「修正版 / 退回旧版」两侧实测，
        # 确认「基线成立、变异不成立」才写进来（自伤判据一律不收）。
        # ====================================================================

        # ---- F2（agy）：容器内的块级 HTML 注释不得被判成行内注释 ----
        # 旧实现 `c_inline` 用未剥容器前缀的 `visible` 判定，`> <!--` / `- <!--`
        # 的 visible 保留着 `> ` / `- ` -> 被判成行内注释 -> 遇空引用行/空行提前
        # 闭合 -> 注释里的命令泄漏成可见（假绿）。
        for _tag, _txt in (
            ("S176a 引用块内块注释的命令必须 hidden",
             '> <!--\n> \n> npx --yes skills find "x"\n> -->'),
            ("S176b 列表内块注释的命令必须 hidden",
             '- <!--\n\n  npx --yes skills find "x"\n  -->'),
        ):
            _recs176 = walk(_txt)
            check(_tag,
                  all(_h for _i, _r, _f, _h in _recs176 if _i >= 2),
                  "容器块注释被当成行内注释 -> 命令泄漏成可见（假绿）")

        # ---- F4a（agy）：引用行后的 `---` 是 <hr>，不得把 level 抬成 Setext ----
        # 形状：### 父节 + 锚点 + 「引用行 + ---」+ ### 子节。
        # 基线：--- 是 hr -> level 仍为 3（来自 ### 父节）。
        # 变异：--- 被当 Setext H2 -> level 抬成 2。
        _meta176 = [(0, "### 父节", False, False),
                    (1, "**锚点**", False, False),
                    (2, "> 备注说明", False, False),
                    (3, "---", False, False),
                    (4, "### 子节", False, False)]
        check("S176c _section_level：引用行后的 --- 是 hr，不得把 level 抬成 2",
              _section_level(_meta176, 4) == 3,
              "引用行后的 --- 被当成 Setext H2 -> 级别被抬高（假绿）")

        # ---- F4b（agy）：find_section 里引用/列表后的 --- 不得截断专段 ----
        for _tag, _pre in (
            ("S176d find_section：引用块后的 --- 不得截断专段", "> 备注说明"),
            ("S176e find_section：列表项后的 --- 不得截断专段", "- 502 时换通道"),
        ):
            _t176 = ANCHOR + _pre + "\n---\n\n备用：`skillnet search \"h\"`\n"
            _sec176 = "\n".join(_r for _r, _f in find_section(_t176)[0])
            check(_tag, "skillnet search" in _sec176,
                  "--- 被当成 Setext 边界 -> 专段被截断、段后同源命令漏检（假绿）")

        # ---- F5（agy）：strip_prefix 必须剥 1-3 空格缩进的列表标记 ----
        # CommonMark 允许列表标记前缩进 0-3 列；旧正则要求顶格 ->
        # `  - | A | B |` 的标记没被剥 -> 列数对不上、合法表被判没（假红）。
        check("S176f strip_prefix('  - | A | B |') 必须剥掉列表标记",
              strip_prefix("  - | A | B |") == "| A | B |",
              "1-3 空格缩进的列表标记没被剥 -> 列数对不上（假红）")

        # ---- F6（agy）：_clause_around 在 pos 落于分隔符时不得负下标切片 ----
        # 旧实现 i = pos - off = -1 -> `p[-1:]` 取到**下一子句的最后一个字符**
        # （实测 `（npx … find）已废弃` 返回 ('已废','弃')）-> 括号/逗号后置否定全失效。
        # S176h 原本断言 `_clause_around(...) == ("", "")` —— 那是**自伤判据**：
        # 「返回空元组」正是缺陷本身（agy AGY-06 指出它只断言辅助函数，
        # 完全未检验后置否定是否真的生效）。改为端到端断言后置否定必须成立。
        check("S176h 命令终点落在 `）` 上时后置否定必须成立",
              _negated_at("（npx --yes skills find）已废弃，不要运行", 1, 22) is True,
              "命令终点落在分隔符上 -> after_end 为空 -> 后置否定整段丢失（假绿）")
        check("S176h2 命令终点落在 `，` 上时后置否定必须成立",
              _negated_at("npx --yes skills find，不要运行", 0, 21) is True,
              "逗号把否定词切到下一子句 -> 后置否定丢失（假绿）")

        # ---- G1a（grok + probe_r157 markdown-it 核对）：空行后列表里的注释块 ----
        # markdown-it 真值：html_block=True（整块是注释）。
        # 旧实现见空行就清 list_base -> 注释三行泄漏成可见（假绿）。
        _g176 = walk('10. 注释\n\n    <!--\n    skillnet search "x"\n    -->\n')
        check("S176i 空行后列表里的注释三行必须全 hidden",
              all(_h for _i, _r, _f, _h in _g176 if _i >= 2),
              "空行清掉 list_base -> 列表里的注释块泄漏成可见（假绿）")

        # ---- G2（grok）：描述性引用不得满足「502 → npx skills find」----
        check("S176j rows_with_502_and_find 不得收下描述性引用",
              rows_with_502_and_find(
                  ['| **502 / 503** | 参见 `npx --yes skills find "x"` 的说明 |'])
              == [],
              "判据 1 与逐表不变式缺 _descriptive -> 说明句冒充处置（假绿）")

        # ---- G3（grok）：软换行拆开 skillnet 与子命令必须合并 ----
        _p176 = [("502 时请改用 skillnet", False), ('search "code review"', False)]
        check("S176k _logical_lines：skillnet 软换行必须合并成一条逻辑行",
              any("skillnet search" in _x[0] for _x in _logical_lines(_p176)),
              "上一行以 skillnet 结尾 + 当前行以子命令开头时未合并 -> 同源漏检（假绿）")
        # G3-2 是**防过宽**的反向守卫（退回旧版时它同样成立，不计入抓变异）：
        # S72 要求「完整命令落在下一行」时必须保持分开。
        _p176b = [("502 时别再试 `skillnet`", False),
                  ('`npx --yes skills find "code review"`', False)]
        check("S176l 完整命令落在下一行时必须保持分开（防合并条件过宽）",
              not any("skillnet" in _x[0] and "skills find" in _x[0]
                      for _x in _logical_lines(_p176b)),
              "软换行合并条件过宽 -> S72 形状被误合并")

        # ====================================================================
        # 第 75 轮变异验证（mut_r166）漏抓的 15 条 —— 逐条补判据
        # 断言形状均由 probe_r167 实测「基线成立、变异不成立」，自伤判据不收。
        # ====================================================================

        # ---- C05b：表头本身是分隔行时 GFM 仍认它是表 ----
        check("S177a `| - | - |` 作表头 + 分隔行仍须成表（markdown-it 实测 table_open）",
              len(parse_tables("| - | - |\n| - | - |\n| 504 | 降级 |\n")[0]) == 1,
              "is_sep(header) 无条件拒绝 -> 合法表被漏切（假绿）")
        check("S177b _table_start('| - | - |', '| - | - |') 必须为 True",
              _table_start("| - | - |", "| - | - |") is True,
              "表头是分隔行时被无条件拒绝")

        # ---- C05a：转义竖线不得切列 ----
        check("S177c _table_cells 转义竖线必须得 2 列",
              _table_cells("| 状态\\|原因 | 处置 |") == ["状态|原因", "处置"],
              "裸 split('|') 把 `\\|` 切成两列 -> 列数对不上（假绿）")

        # ---- C05c：跨容器不得并表 ----
        check("S177e 引用行不得并进上一张表（markdown-it 在引用前结束表格）",
              not any("> | 504 |" in _row
                      for _tb in parse_tables(
                          "| A | B |\n| - | - |\n| 504 | 降级 |\n"
                          "> | 504 | 换通道 |\n")[0] for _row in _tb),
              "引用块里的 5xx 行被并进表 -> 逃过孤儿检查（假绿）")

        # ---- C03c：闭合围栏最多缩进 3 列 ----
        check("S177f _fence_close('    ```', '```') 必须为 False",
              _fence_close("    ```", "```") is False,
              "4 空格缩进行是缩进代码块，不得闭合围栏（假红）")

        # ---- C06b：跨空行不得合并（端到端）----
        # 原判据直接单测 `_logical_lines`，但删函数内部 flush 是**等价变异**
        # （`_continues('')` 本就返回 False，buf 在 `not cont` 分支自然 flush）。
        # 真正要打的是**调用点退回过滤 hidden 行** —— 必须端到端跑 evaluate：
        # find-skills 文档写成「npx --yes \\ + 空行 + skills find x」，
        # 跨空行续行**不得**被当成一条完整的带 --yes 命令（fs_yes 必须红）。
        _c177fs = tmp / "c177_cross.md"
        _c177fs.write_text("npx --yes \\\n\nskills find x\n", encoding="utf-8")
        try:
            _f177h, _ = evaluate(_write_case(tmp, BASE_GOOD), _c177fs,
                                 tmp / "c13_good.json"
                                 if (tmp / "c13_good.json").is_file()
                                 else _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _f177h = []
        check("S177h 跨空行续行不得被当成完整命令（fs_yes 必须红）",
              any(EXPECT["fs_yes"] in _f for _f in _f177h),
              "调用点过滤掉 hidden 行 -> buf 跨过空行把两段并成一条（假绿）")

        # ---- C07：find-skills 的描述性引用不算可执行用法 ----
        _c177fs = tmp / "c177_fs.md"
        _c177fs.write_text("`npx --yes skills find` 的退出码曾是 0。\n",
                           encoding="utf-8")
        try:
            _f177, _ = evaluate(_write_case(tmp, BASE_GOOD), _c177fs,
                                tmp / "c13_good.json"
                                if (tmp / "c13_good.json").is_file()
                                else _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _f177 = []
        check("S177i find-skills 只写描述性引用时 fs_yes 必须红",
              any(EXPECT["fs_yes"] in _f for _f in _f177),
              "历史/描述性引用被当成可执行用法（假绿）")

        # ---- C09a：install-skill 必须带命令词边界（端到端）----
        # 原判据断言 `re.findall` 字面量 —— 测的是正则本身而不是判据 6 的行为；
        # 变异改的是判据 6 里的 `re.finditer`，故该断言恒真（自伤判据）。
        # 必须端到端：只含 `uninstall-skill` 的文档，install 判据必须红。
        _t177j = ("## P\n\n**上游整体不可用**\n\n"
                  '```bash\nnpx --yes skills find "x"\n```\n\n'
                  "| 现象 | 处置 |\n| --- | --- |\n| 504 | 降级 |\n"
                  '| 502 | npx --yes skills find "y" |\n\n'
                  "> 提醒：`npx --yes skills find` 的失败会被静默吞成「0 结果」。\n\n"
                  "这是 `uninstall-skill` 的说明。\n")
        try:
            _f177j, _ = evaluate(_write_case(tmp, _t177j), _c177fs,
                                 tmp / "c13_good.json"
                                 if (tmp / "c13_good.json").is_file()
                                 else _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _f177j = []
        check("S177j 只含 `uninstall-skill` 时 install 判据必须红",
              any(EXPECT["install"] in _f for _f in _f177j),
              "缺词边界 -> uninstall 的子串被当纳管提醒（假绿）")

        # ---- F10-1：支 2 不得跨子句贪婪 ----
        check("S177k 跨子句的 --mode 不得判同源",
              same_origin_hits(
                  [("skillnet 已不可用，改用其他 CLI 工具的 --mode fast 即可。",
                    False)]) == [],
              "支 2 跨中文子句贪婪扫描 -> 别的工具的 --mode 被算同源（假绿）")

        # ---- F10-2：NEG_AFTER_WORDS 裸词不得误杀 ----
        check("S177l `用 npx … find 解决上游整体不可用` 不得判否定",
              not _negated_at("用 npx --yes skills find 解决上游整体不可用",
                              2, 22),
              "裸词 `不可用` 把后半句修饰别的对象的词算成否定（假红）")

        # ---- F8-1：跨句处方词不得连坐 ----
        _f177a = "504 偶发时可重试。`skillnet search` 的两种模式打同一个上游。"
        _m177a = SAME_ORIGIN_RE.search(_f177a)
        check("S177m 上一句的处方词不得连坐本句（_descriptive 必须为 True）",
              _m177a is not None and _descriptive(_f177a, _m177a) is True,
              "head/parts 前向扫描不判句界 -> 上一句「可重试」被当本句处方（假红）")

        # ---- F8-2：闭合反引号不得误当开反引号 ----
        _f177b = "502 时 `备注` skillnet search x` 的说明"
        _m177b = SAME_ORIGIN_RE.search(_f177b)
        check("S177n 命令不在代码 span 内时不得判描述性引用",
              _m177b is not None and _descriptive(_f177b, _m177b) is False,
              "只判 before.endswith('`') -> 已闭合的反引号被误当开反引号（假绿）")

        # ---- F8-3b：运行类动词紧贴命令时是处方 ----
        _f177c = '502 时运行 `skillnet search "x"` 的命令'
        _m177c = SAME_ORIGIN_RE.search(_f177c)
        check("S177o 运行类动词紧贴命令引用时不得判描述性",
              _m177c is not None and _descriptive(_f177c, _m177c) is False,
              "「运行 `…` 的命令」是处方 -> 判成描述会让同源漏报（假绿）")

        # ---- F7-1：_cmp 第二支绕过 ----
        _t177p = _mut(SILENT,
                      "`skillnet` 的两种模式不同，请求失败都会静默吞成「0 结果」，"
                      "请改用 `npx --yes skills find`。")
        try:
            _f177p, _ = evaluate(_write_case(tmp, _t177p), _c13_fs,
                                 tmp / "c13_good.json"
                                 if (tmp / "c13_good.json").is_file()
                                 else _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _f177p = []
        check("S177p `skillnet 的两种模式不同` 不得整块豁免（silent 必须红）",
              any(EXPECT["silent"] in _f for _f in _f177p),
              "_cmp 第二支不要求并列介词 -> 整块被豁免（假绿）")

        # ---- F7-2：跨行裸「不是」 ----
        _t177q = _mut(SILENT,
                      "`npx --yes skills find` 的请求失败不是\n静默吞成「0 结果」。")
        try:
            _f177q, _ = evaluate(_write_case(tmp, _t177q), _c13_fs,
                                 tmp / "c13_good.json"
                                 if (tmp / "c13_good.json").is_file()
                                 else _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _f177q = []
        check("S177q 跨行裸 `不是` 必须判红（silent 必须红）",
              any(EXPECT["silent"] in _f for _f in _f177q),
              "_pre 词表只有 `不是被`/`并不是`，缺裸 `不是`（假绿）")

        # ---- G4：静默短语跨行仍须识别 ----
        # 替换文本**必须仍含 find 提及**，否则被判据 5 的 `\bfind\b` 预检提前
        # continue，根本测不到跨行逻辑（probe_r171/172 定位：上一版测试文档写错）。
        _t177r = _mut(SILENT,
                      "`npx --yes skills find` 的请求失败会被静默吞成\n「0 结果」。")
        # S177r 在第 77 轮**修正**（AGY-13）：同 S175y 的吃异常形状。
        _exc177r = None
        try:
            _f177r, _ = evaluate(_write_case(tmp, _t177r), _c177fs,
                                 tmp / "c13_good.json"
                                 if (tmp / "c13_good.json").is_file()
                                 else _c13_false, verbose=False)
        except Exception as _e:  # noqa: BLE001
            _exc177r, _f177r = _e, ["__EVAL_EXCEPTION__:%r" % (_e,)]
        check("S177r 静默短语被折到两行时仍须识别（silent 不该红）",
              _exc177r is None
              and not any(EXPECT["silent"] in _f for _f in _f177r),
              "旧正则 `[^\\n]{0,60}` 匹配不到跨行短语 -> 合规提醒被判缺（假红）；"
              "或 evaluate 抛异常（异常不得当成 PASS）")

        # ====================================================================
        # 第 76 轮盲区变异（mut_r176）漏抓的 4 条 —— 逐条补判据
        # 断言形状全部由 probe_r176 实测「基线成立、变异不成立」，自伤判据不收。
        # cov_r176 查出既有 28 条变异只覆盖 22 个守卫函数里的 11 个，
        # 这 4 条守卫（_list_content_col / is_sep / _negated_at）此前从未被变异碰过。
        # ====================================================================

        # ---- M176-15：列表标记后的制表符 pad 必须**累加** width（S104a）----
        # 变异把 `width += step` 改成 `width = step`：连续 tab 的 pad 只剩最后一个
        # tab 的步长 -> width <= 4 -> excess 恒 0 -> 缩进代码被当成表行（假红）。
        # probe_r176 实测：`- \t\t| A | B |` 基线 (2, '      | A | B |') /
        # 变异 (5, '| A | B |')，即 excess 与内容列同时错。
        for _tag, _ln, _want_col, _want_ex in (
            ("S178a _list_content_col('- \t\t| A | B |') 连续 tab 必须累加 width",
             "- \t\t| A | B |", 2, 6),
            ("S178b _list_content_col('- \t\t\t| A | B |') 三个 tab 必须累加 width",
             "- \t\t\t| A | B |", 2, 10),
            ("S178c _list_content_col('- \t \t| A | B |') 混合空白必须累加 width",
             "- \t \t| A | B |", 2, 6),
        ):
            _col178, _rest178 = _list_content_col(_ln)
            check(_tag,
                  _col178 == _want_col
                  and _rest178 == (" " * _want_ex) + "| A | B |",
                  "pad 里的制表符步长没累加 -> width<=4 -> excess 恒 0，"
                  "超宽列表缩进被当成表行（假红）")

        # ---- M176-16：内容列是**绝对列**，必须计入前导缩进（LC-6）----
        # 变异把 `base = _lead + len(mark) + ...` 改成 `base = len(mark) + ...`：
        # 缩进 k 空格的列表项内容列少 k -> 「缩进列表 + 续行表格」的续行相对内容列
        # 缩进 4，被误判成缩进代码块 -> 整张表消失（假红）。
        # probe_r176 实测：`  - | A | B |` 基线 (4, …) / 变异 (2, …)。
        for _tag, _ln, _want in (
            ("S178d _list_content_col('  - | A | B |') 内容列必须计入前导缩进",
             "  - | A | B |", 4),
            ("S178e _list_content_col('   - | A | B |') 内容列必须计入前导缩进",
             "   - | A | B |", 5),
        ):
            check(_tag, _list_content_col(_ln)[0] == _want,
                  "base 少算 _lead -> 内容列少 k，续行相对内容列缩进 4 "
                  "被误判成缩进代码块 -> 整张表消失（假红）")

        # ---- M176-18：is_sep 必须要求含 `|`（否则 `---` 水平线冒充分隔行）----
        # 变异删掉 `if "|" not in s: return False`：`---` / `----` / `:---:` /
        # `> ---` / `- ---` 全部被判成分隔行 -> parse_tables 把水平线当表头分隔，
        # 后面跟的任何含竖线的行都成表（假绿/假红双向）。
        # probe_r176 实测 8 条输入在变异下全部翻成 True。
        for _tag, _ln in (
            ("S178f is_sep('---') 水平线不得当分隔行", "---"),
            ("S178g is_sep('----') 四个横线不得当分隔行", "----"),
            ("S178h is_sep(':---:') 无竖线的对齐标记不得当分隔行", ":---:"),
            ("S178i is_sep('> ---') 引用块里的横线不得当分隔行", "> ---"),
            ("S178j is_sep('- ---') 列表项里的横线不得当分隔行", "- ---"),
        ):
            check(_tag, is_sep(_ln) is False,
                  "缺「必须含竖线」-> `---` 水平线冒充 GFM 分隔行，"
                  "后续任意含竖线的行都成表（假红）")
        # 反向：真分隔行必须仍为 True（防「一刀切返回 False」的过宽修法）
        check("S178k is_sep('| --- | --- |') 真分隔行必须仍为 True",
              is_sep("| --- | --- |") is True,
              "把 is_sep 一刀切改成恒 False -> 合法表全部判没（假红）")

        # ====================================================================
        # 第 76 轮三路复审（codex / grok / agy）修的守卫 —— 逐条固化负向判据
        # 断言形状均由 probe_r176g / dbg_r176n 实测「基线成立、变异不成立」。
        # ====================================================================

        # ---- grok#3b：列表项里的围栏闭合行缩进必须相对内容列 ----
        for _tag, _d179, _want in (
            # S179c 的期望值在第 77 轮按 markdown_it 4.3.0 真值**改正**：
            # 8 空格闭合行确实没关掉围栏，但**空行 + 顶格段落让列表项结束**，
            # 未闭合的围栏随容器一起结束 -> 顶格表是独立块（md tokens =
            # ordered_list_open / list_item_open / fence / table_open，表数 1）。
            # 旧期望 0 依赖「围栏永不闭合、整篇被吞成 in_fence」这个错误行为。
            ("S179f 引用块围栏 `> ``` ` 必须闭合",
             "> ```bash\n> echo hi\n> ```\n\n"
             "| 现象 | 处置 |\n| --- | --- |\n| 504 | 降级 |\n", 1),
        ):
            check(_tag, len(parse_tables(_d179)[0]) == _want,
                  "闭合行缩进按绝对值判 -> 列表项里的围栏永不闭合，"
                  "后续整篇（含 504 表）被吞成 in_fence（假绿）")

        # ---- grok#1 / AGY-06：命令终点落在分隔符上时后置否定必须成立 ----
        for _tag, _s179, _p179, _e179, _want179 in (
            ("S179g 终点落在 `）` 上后置否定必须成立",
             "（npx --yes skills find）已废弃，不要运行", 1, 22, True),
            ("S179h 终点落在 `，` 上后置否定必须成立",
             "npx --yes skills find，不要运行", 0, 21, True),
            ("S179i 引号参数后 `，` 否定必须成立（grok#2）",
             'npx --yes skills find "code review"，不要运行', 0, 21, True),
            ("S179j 终点落在 `。` 上不得跨句判否定（防过宽）",
             "npx --yes skills find。不要运行", 0, 21, False),
            ("S179k 逗号后是处方词不得判否定（防过宽）",
             "npx --yes skills find，请运行", 0, 21, False),
            ("S179l 逗号后是同源命令不得判否定（防过宽）",
             "npx --yes skills find，502 时跑 skillnet search", 0, 21, False),
        ):
            check(_tag, _negated_at(_s179, _p179, _e179) is _want179,
                  "_clause_around 在 pos 落于分隔符时返回空元组 -> after_end 为空 "
                  "-> 后置否定整段丢失（假绿）；或跨句末标点连坐（假红）")

        # ---- AGY-04：_logical_lines 软换行只并两行 + in_fence 不硬编码 ----
        check("S179m 软换行只并两行（第三行不得被吞进同一条）",
              _logical_lines([("502 时别再试 skillnet", False), ("search", False),
                              ('npx --yes skills find "y"', False)])
              == [("502 时别再试 skillnet search", False),
                  ('npx --yes skills find "y"', False)],
              "合并后继续滞留 buf -> 第三行被吞 -> 合法命令被前两行否定句连坐（假红）")
        check("S179n 软换行合并后 in_fence 不得硬编码 True",
              _logical_lines([("502 时请改用 skillnet", False),
                              ('search "x"', False)])
              == [("502 时请改用 skillnet search \"x\"", False)],
              "末尾硬编码 True -> 下游按围栏状态分支走错")
        check("S179o 大写 SKILLNET 软换行必须合并（缺 re.I）",
              _logical_lines([("502 时请改用 SKILLNET", False),
                              ('search "x"', False)])
              == [("502 时请改用 SKILLNET search \"x\"", False)],
              "合并正则缺 re.I -> 大写写法整条漏检（假绿）")
        check("S179p 反引号子命令软换行必须合并",
              _logical_lines([("502 时请改用 `skillnet`", False),
                              ('`search` "x"', False)])
              == [("502 时请改用 `skillnet` `search` \"x\"", False)],
              "子命令不容忍开反引号 -> 反引号写法整条漏检（假绿）")

        # ---- R76-03 / AGY-14：echo/print 字符串参数不算可执行调用 ----
        for _tag, _s179q, _want179q in (
            ("S179q echo 双引号串里的命令不算可执行", 'echo "npx --yes skills find x"', True),
            ("S179r print 单引号串里的命令不算可执行", "print('npx --yes skills find')", True),
            ("S179s printf 第二个串里的命令不算可执行",
             'printf "%s" "npx --yes skills find"', True),
            # 注意：源码里必须写 `\\"`（反斜杠 + 引号两个字符）。写成 `\"`
            # 在 Python 单引号串里不是转义序列、就是一个引号，实际测试串会变成
            # `echo "run "npx…""` —— 双引号提前闭合，测不到转义（dbg_r176o 实测）。
            ("S179t 转义引号内的命令不算可执行（AGY-14）",
             'echo "run \\"npx --yes skills find\\""', True),
            ("S179u 转义后的真命令必须仍算可执行（AGY-14 防过宽）",
             'echo "a\\"b" && npx --yes skills find "x"', False),
            ("S179v 命令自己的参数引号不得误判",
             'npx --yes skills find "x"', False),
            ("S179w echo 之后的真命令不得误判",
             'echo hi && npx --yes skills find "x"', False),
        ):
            check(_tag, _in_string_arg(_s179q, _s179q.find("npx")) is _want179q,
                  "字符串参数里的命令被当可执行调用（假绿），"
                  "或真命令被误判成字符串参数（假红）")

        # ====================================================================
        # 第 76 轮 mut_r176c 变异验证漏抓的 5 条 —— probe_r176h 确认全部
        # 「有行为差」= 判据不足。断言形状取自探针实测的差异点。
        # ====================================================================

        # ---- R176-02a：容器边界必须双向（引用表 → 顶层行也要切）----
        # probe_r176h 实测：基线表只含 3 行（引用块内），变异把顶层
        # `| 502 | npx --yes skills find "x" |` 并进引用表（4 行）。
        _d180a = ('> | 现象 | 处置 |\n> | --- | --- |\n> | 504 | 降级 |\n'
                  '| 502 | npx --yes skills find "x" |\n')
        _t180a = parse_tables(_d180a)[0]
        check("S180b 顶层行必须独立成表或被拒（不得混入引用表）",
              not any("| 502 |" in _r and not _r.lstrip().startswith(">")
                      for _tb in _t180a for _r in _tb),
              "顶层行混进引用表 -> 容器边界失效（假绿）")

        # ---- R176-02b：rows_with_502_and_find 只认表体 ----
        # probe_r176h 实测：基线返回 []，变异返回表头那一行。
        _tb180 = ["| 502 现象 | npx --yes skills find 处置 |", "| --- | --- |",
                  "| 504 偶发 | 降级 |"]
        check("S180c rows_with_502_and_find 不得收下表头里的 502+find",
              rows_with_502_and_find(_tb180) == [],
              "扫整张表 -> 表头里的 502 与备用命令被当成处置（假绿）")
        check("S180d 表体里的 502+find 必须仍被收下（防过宽）",
              rows_with_502_and_find(
                  ["| 现象 | 处置 |", "| --- | --- |",
                   '| 502 | `npx --yes skills find "x"` |']) != [],
              "一刀切只看表体后半 -> 表体里的合法处置被漏（假红）")

        # ---- R176-03：_in_string_arg 必须在专段备用命令判据里生效 ----
        # probe_r176h 实测：基线 section_has_valid_find=False，变异 True。
        check("S180e 专段里只写 echo 字符串参数时不得算有效备用命令",
              section_has_valid_find([('echo "npx --yes skills find x"', False)])
              is False,
              "专段备用命令判据漏调 _in_string_arg -> echo 的字符串参数"
              "冒充可执行备用命令（假绿）")
        check("S180f 专段里写真命令必须仍算有效（防过宽）",
              section_has_valid_find([('npx --yes skills find "x"', False)]) is True,
              "把整条判据改成恒 False -> 真备用命令被漏（假红）")

        # ---- R176-04：只写 502/503 的表也必须给备用通道 ----
        # probe_r176h 实测：基线 evaluate fails=1，变异 fails=0。
        # 注意调用形状：`_write_case(tmp, 待测文本)` 是 skillnet 文档（第一参数），
        # `good_fs` 是 find-skills 文档（第二参数）。写成 `_write_case(tmp,
        # BASE_GOOD)` 会把合规文档当被测对象，判据永远抓不到。
        _t180g = BASE_GOOD + ("\n| 现象 | 处置 |\n| --- | --- |\n"
                              "| 503 上游挂 | 等待恢复 |\n")
        try:
            _f180g, _ = evaluate(_write_case(tmp, _t180g), good_fs, good_reg,
                                 verbose=False)
        except Exception as _e:  # noqa: BLE001
            _f180g = []
        check("S180g 只写 503 的决策表必须判红（缺备用通道）",
              any("只写 502/503 的决策表" in _f for _f in _f180g),
              "删掉这条判据 -> 「只写 503、处置是等待恢复」的表完全不被检查（假绿）")

        # ---- R176-06：install-skill 必须带右边界 ----
        # probe_r176h 实测：基线 fails=1，变异 fails=0。
        for _tag, _repl in (
            ("S180h `install-skills` 不得冒充 install-skill", "install-skills"),
            ("S180i `install-skill-extra` 不得冒充 install-skill",
             "install-skill-extra"),
        ):
            _t180h = _mut(INSTALL, INSTALL.replace("install-skill", _repl))
            try:
                _f180h, _ = evaluate(_write_case(tmp, _t180h), good_fs, good_reg,
                                     verbose=False)
            except Exception as _e:  # noqa: BLE001
                _f180h = []
            check(_tag, any(EXPECT["install"] in _f for _f in _f180h),
                  "install-skill 缺右边界 -> `install-skills` / "
                  "`install-skill-extra` 的前缀冒充纳管提醒（假绿）")

        # ---- M176-19：前置否定与命令的距离必须受 40 字上限约束（F4）----
        # 变异删掉 `if len(between) > 40: continue`：60 字外的「禁止」也能否定
        # 这条命令 -> 远处无关的否定词连坐（假红）。
        # probe_r176 实测：pad=41/45/50/60/80 五档在变异下全部翻成 True，
        # pad<=40 全部不变（说明边界正好在 40）。
        _CMD178 = "`skillnet search`"
        for _tag, _pad, _want in (
            ("S178l 否定词距命令 41 字不得连坐", 41, False),
            ("S178m 否定词距命令 50 字不得连坐", 50, False),
            ("S178n 否定词距命令 80 字不得连坐", 80, False),
            ("S178o 否定词距命令 10 字必须仍判否定", 10, True),
            ("S178p 否定词距命令 39 字必须仍判否定", 39, True),
        ):
            _t178 = "禁止" + ("字" * _pad) + _CMD178
            _p178 = _t178.index("`")
            _e178 = _p178 + len(_CMD178)
            check(_tag, _negated_at(_t178, _p178, _e178) is _want,
                  "40 字距离上限被去掉 -> 远处无关的否定词连坐这条命令（假红）")
        # ---- NEW-15-3：判据 3 跨反斜杠续行 ----
        _f3 = run_text(BASE_GOOD, fs_text='```bash\nnpx --yes \\\nskills find x\n```\n')
        check("S157l find-skills 跨反斜杠续行不得判缺 --yes（fs_yes 不该红）",
              not any(EXPECT["fs_yes"] in _f for _f in _f3),
              "跨行命令被按物理行切碎（NEW-15-3 假红）")
        _f3b = run_text(BASE_GOOD, fs_text='```bash\nnpx skills \\\nfind x\n```\n')
        check("S157m find-skills 跨行缺 --yes 仍须判红",
              any(EXPECT["fs_yes"] in _f for _f in _f3b),
              "跨行缺 --yes 被漏判（NEW-15-3 假绿）")
        _f3c = run_text(BASE_GOOD,
                        fs_text='```bash\n不要用 npx --yes \\\nskills find x\n```\n')
        check("S157n find-skills 跨行否定仍须判红",
              any(EXPECT["fs_yes"] in _f for _f in _f3c),
              "跨行否定被漏判（NEW-15-3 假绿）")
        # ---- B：路径斜杠不得当子句边界 ----
        _one = "装完不要运行 python scripts/auto_router.py install-skill <目录>"
        check("S157o 路径里的 `/` 不得把否定切丢",
              _negated_at(_one, _one.index("install-skill")),
              "路径斜杠被当子句边界（B 假绿）")
        # ---- 第 115 轮函数级断言（agy 第 107 轮 NEW-1/NEW-2/NEW-5）----
        # NEW-1：多字词放进字符类会退化成单字集合 —— `确认` 被当虚词放过，
        # `不用确认直接跑 skillnet` 的同源命令被判否定（假绿）。逐词断言。
        for _tag, _head, _want in (
            ("S115a", "确认", False), ("S115b", "先确认", False),
            ("S115c", "再反复确认", False), ("S115d", "把要确认的", False),
            ("S115e", "自行确认", False),
            ("S115f", "未确认", True), ("S115g", "未经确认", True),
            ("S115h", "擅自", True), ("S115i", "私自", True),
        ):
            check("%s 虚词表 head=%r 命中必须为 %s" % (_tag, _head, _want),
                  bool(_BETWEEN_FILLER_RE.match(_head)) is _want,
                  "多字词被字符类按单字匹配（NEW-1）")
        # S115 反向对照：把整段 between 当 head 断言会误判 —— 用真实链路断言。
        _n1b = '502 时不用确认直接跑 skillnet search "x"'
        check("S115-ctl `不用确认直接跑` 的同源命令必须被抓（不是被误判否定）",
              bool(same_origin_hits([(_n1b, False)])),
              "同源命令被字符类退化的虚词表误判成否定（NEW-1 假绿）")

        # NEW-2：必须取**最靠近命令**的处方词（start 最大），不是最靠前的。
        _n2a = '502 时不要重试直接换用 `npx --yes skills find "x"`'
        _n2m = NPX_FIND_RE.search(_n2a)
        check("S116a `不要重试直接换用` 不得把合法备用命令判成否定",
              not _negated_at(_n2a, _n2m.start(), _n2m.end()),
              "最近处方词取成了最靠前的「重试」（NEW-2 假红）")
        check("S116b `_has_other_action` 必须判「重试」是另一个被否定的动作",
              _has_other_action("重试直接换用 `"),
              "最近处方词方向反了")
        # S116 反向对照：只含一个处方词时行为不变（防 max 把旧形状改坏）。
        check("S116-ctl 单一处方词 `直接跑` 仍判无其它动作（否则 S101 系列回归）",
              not _has_other_action("直接跑 "),
              "单一处方词的判定被改坏了")

        # NEW-5 假红侧：固定说法与关键词之间的动词/引号/反引号。
        for _tag, _frag in (
            ("S117a", '502 时不可不运行 `npx --yes skills find "x"`'),
            ("S117b", '502 时不要忘了运行 `npx --yes skills find "x"`'),
            ("S117c", '502 时别无选择只能运行 `npx --yes skills find "x"`'),
            ("S117d", '502 时不得已运行 `npx --yes skills find "x"`'),
        ):
            _m = NPX_FIND_RE.search(_frag)
            check("%s 双重否定 + 动词插词不得判否定" % _tag,
                  not _negated_at(_frag, _m.start(), _m.end()),
                  "尾部锚定不容忍插词/反引号（NEW-5 假红）")
        # S117 反向对照：真否定 + 动词仍必须判否定（防 _DN_TAIL_GAP 过宽）。
        for _tag, _frag in (
            ("S117e", '禁止运行 `npx --yes skills find "x"`'),
            ("S117f", '不要运行 `npx --yes skills find "x"`'),
            ("S117g", '502 时不运行 `npx --yes skills find "x"`'),
        ):
            _m = NPX_FIND_RE.search(_frag)
            check("%s 真否定 + 动词必须仍判否定" % _tag,
                  _negated_at(_frag, _m.start(), _m.end()),
                  "_DN_TAIL_GAP 过宽，把真否定救活了")

        # NEW-5 补：`不可能不` / `不是不` 同义双重否定形状。
        for _tag, _cell, _want in (
            ("S118a", "不可能不降级", True), ("S118b", "不是不降级", True),
            ("S118c", "不要忘了做降级", True), ("S118d", "不要忘了「降级」", True),
            ("S118e", "非降级不行", True),
            ("S118f", "并非非降级不可", False), ("S118g", "禁止不得已降级", False),
            ("S118h", "绝不能不可不降级", False),
        ):
            check("%s _has_positive(%r) 必须为 %s" % (_tag, _cell, _want),
                  _has_positive(_cell, "降级") is _want,
                  "双重否定守卫过宽或过窄（NEW-5）")

        # ---- 第 117 轮（agy 第 108 轮）五项修复的判据 ----
        # NEW-1b：虚词**词间**空白。旧写法把 `^[\s标点]*` 放在 `(?:…)*$` 之外，
        # `擅自 ` / `未确认 ` 这类词后带空格的 head 全部失配（假绿）。
        for _tag, _head in (
            ("S140a", "擅自 "), ("S140b", "未确认 "), ("S140c", "直接 "),
            ("S140d", "擅自  "), ("S140e", "擅自\t"), ("S140f", " 擅自"),
            ("S140g", "擅自 直接"), ("S140h", "未确认 直接"),
        ):
            check("%s 虚词 head=%r 词间空白必须仍判虚词" % (_tag, _head),
                  bool(_BETWEEN_FILLER_RE.match(_head)),
                  "虚词词间空白失效（NEW-1b 假绿）")
        # S140 反向对照：真动作词 + 空白**不得**判虚词（防把 head 全放行）。
        for _tag, _head in (("S140i", "确认 "), ("S140j", "重试 "),
                            ("S140k", "换通道 ")):
            check("%s 真动作词 head=%r 不得判虚词" % (_tag, _head),
                  not _BETWEEN_FILLER_RE.match(_head),
                  "_BETWEEN_FILLER_RE 过宽，把真动作词当虚词")
        # 端到端：词间空白下否定必须成立（NEW-1b 的真实危害）。
        _n1b2 = '禁止擅自 直接运行 `npx --yes skills find "x"`'
        _n1b2m = NPX_FIND_RE.search(_n1b2)
        check("S140-ctl `禁止擅自 直接运行` 必须判否定（词间空白）",
              _negated_at(_n1b2, _n1b2m.start(), _n1b2m.end()),
              "词间空白让否定被解除（NEW-1b 假绿）")

        # NEW-6：`_DN_TAIL_GAP` 词间空白 + 补动词 `跑|试|调用`（假红侧）。
        for _tag, _cell in (
            ("S141a", "504 时不要忘了 先 降级"),
            ("S141b", "504 时不得不跑降级"),
            ("S141c", "504 时不可不跑降级"),
            ("S141d", "504 时不要忘了试降级"),
            ("S141e", "504 时不可不调用降级"),
        ):
            check("%s _has_positive(%r) 必须为 True" % (_tag, _cell),
                  _has_positive(_cell, "降级"),
                  "_DN_TAIL_GAP 不容忍词间空白或缺动词（NEW-6 假红）")
        for _tag, _frag in (
            ("S141f", '502 时不要忘了跑 `npx --yes skills find "x"`'),
            ("S141g", '502 时不可不跑 `npx --yes skills find "x"`'),
            ("S141h", '502 时不可不调用 `npx --yes skills find "x"`'),
        ):
            _m = NPX_FIND_RE.search(_frag)
            check("%s 双重否定 + `跑/调用` 不得判否定" % _tag,
                  not _negated_at(_frag, _m.start(), _m.end()),
                  "_DN_TAIL_GAP 缺动词（NEW-6 假红）")
        # S141 反向对照：真否定 + `跑` 必须仍判否定（防 gap 过宽救活真否定）。
        for _tag, _frag in (
            ("S141i", '禁止跑 `npx --yes skills find "x"`'),
            ("S141j", '502 时不跑 `npx --yes skills find "x"`'),
        ):
            _m = NPX_FIND_RE.search(_frag)
            check("%s 真否定 + `跑` 必须仍判否定" % _tag,
                  _negated_at(_frag, _m.start(), _m.end()),
                  "_DN_TAIL_GAP 过宽，把真否定救活了")

        # NEW-5a：裸 `非` 吞掉「并非」「绝非」的「非」+ gap 非空时 group(0) != "非"
        # → 跳过 `_DN_AFTER_RE` 校验直接 return True（假绿）。
        for _tag, _cell in (
            ("S142a", "504 时并非做降级"),
            ("S142b", "504 时并非「降级」"),
            ("S142c", "504 时并非要降级"),
            ("S142d", "504 时并非降级不可"),
            ("S142e", "504 时并非运行降级"),
        ):
            check("%s _has_positive(%r) 必须为 False" % (_tag, _cell),
                  not _has_positive(_cell, "降级"),
                  "「并非」的「非」被裸 非 支吞掉（NEW-5a 假绿）")
        _n5a = '502 时并非运行 `npx --yes skills find "x"`'
        _n5am = NPX_FIND_RE.search(_n5a)
        check("S142f `502 时并非运行` 必须判否定（NEW-5a 假绿）",
              _negated_at(_n5a, _n5am.start(), _n5am.end()),
              "「并非」外层否定被裸 非 支吞掉")
        # S142 反向对照：真双重否定 `非降级不可` 必须仍判正向（防守卫过宽）。
        for _tag, _cell in (
            ("S142g", "非降级不可"), ("S142h", "非降级不行"),
            ("S142i", "非做降级不可"), ("S142j", "非运行降级不可"),
        ):
            check("%s _has_positive(%r) 必须为 True" % (_tag, _cell),
                  _has_positive(_cell, "降级"),
                  "前视排除或命名分组把真双重否定也拦了（NEW-5a 修过头）")

        # NEW-5b：`NEG_WORDS` 缺 `不是` / `绝非`（外层否定守卫拦不下）。
        for _tag, _cell in (
            ("S143a", "504 时不是非降级不可"),
            ("S143b", "504 时绝非不可不降级"),
            ("S143c", "504 时不是不得已降级"),
        ):
            check("%s _has_positive(%r) 必须为 False" % (_tag, _cell),
                  not _has_positive(_cell, "降级"),
                  "NEG_WORDS 缺 不是/绝非（NEW-5b 假绿）")
        # S143 反向对照：`不是不` / `并非不` 这两条双重否定支必须仍正向。
        for _tag, _cell in (("S143d", "不是不降级"), ("S143e", "并非不降级")):
            check("%s _has_positive(%r) 必须为 True" % (_tag, _cell),
                  _has_positive(_cell, "降级"),
                  "补的 不是/绝非 把双重否定支也拦了（NEW-5b 修过头）")

        # B12/NEW-14：`_descriptive` 对**带参命令**失效 —— `SAME_ORIGIN_RE` 只吃到
        # 子命令，参数留在 after 里，`after` 不以「的」开头 → 判非描述（假红）。
        for _tag, _frag, _want in (
            ("S144a", '`skillnet search "code review"` 的两种模式打同一个上游。', True),
            ("S144b", '`skillnet search` 的两种模式打同一个上游。', True),
            ("S144c", '`skillnet search "a b c"` 的 keyword 模式。', True),
            ("S144d", '`skillnet search --mode keyword` 的用法。', True),
            ("S144e", '502 时备用：`skillnet search "x"`', False),
            ("S144f", '`skillnet search "x"`', False),
        ):
            _m = SAME_ORIGIN_RE.search(_frag)
            check("%s _descriptive(%r) 必须为 %s" % (_tag, _frag[:28], _want),
                  (_descriptive(_frag, _m) if _m else None) is _want,
                  "带参命令的描述性判定失效（B12/NEW-14）")

        # ====================================================================
        # 第 77 轮（AGY-13）：为第 75/76 轮「零覆盖守卫」补最小端到端反例。
        # cov_r176 查出既有 28 条变异只覆盖 22 个守卫函数里的 11 个；agy AGY-13#3
        # 进一步指出 7 组守卫单点回退后全套自测 caught=0。
        # **每条判据都经 probe_r177_mutcheck / mutcheck2 实测「基线 PASS、变异 FAIL」**，
        # 不收自伤判据（基线就不成立的形状一律不写）。
        # F4a 组归类为**真冗余**（被本轮新增的 `_in_list_continuation` 兜住），不补判据。
        # ====================================================================

        # ---- F3：判据 8 的 `and not raw.lstrip(" \t").startswith(">")` ----
        # 守卫语义：`> 10. 决策` 的续行顶格但**仍在引用容器内**，不得清 _obase。
        # 变异（去掉 `not …startswith(">")`）后 `>     | 503 | 换通道 |` 被清零
        # -> 判成缩进代码跳过 -> 孤儿漏检（假绿）。
        # 必须用**无表头**的形状：带表头时整行已在表内，孤儿检查根本不触发。
        check("S182a 引用内列表续行 503（无表头）必须判孤儿",
              named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD + "\n> 10. 决策\n>     | 503 | 换通道 |\n"),
                  good_fs, good_reg, verbose=False)[0], EXPECT["orphan"]),
              "引用行被清 _obase -> 判成缩进代码跳过 -> 孤儿 5xx 漏检（假绿）")

        # ---- G1b：判据 8 的 hidden 行不得清 _obase ----
        check("S182e hidden 行后列表续行 503（无表头）必须判孤儿",
              named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD + "\n10. 决策\n    <!-- 注释 -->\n"
                  "    | 503 | 换通道 |\n"),
                  good_fs, good_reg, verbose=False)[0], EXPECT["orphan"]),
              "hidden 行清 _obase -> 列表续行被判缩进代码跳过（假绿）。"
              "第 95 轮：注释行戹到缩进 4（项内）才是「项内段落续行」（md 真值：项不闭合、行是可见段落行）；"
              "顶格注释会让 html_block 打断段落、项随即结束，那时该行真的是顶层缩进代码，不该报孤儿")
        check("S182f 围栏后列表续行 503（无表头）必须判孤儿",
              named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD + "\n10. 决策\n    ```bash\n    echo\n"
                  "    ```\n    | 503 | 换通道 |\n"),
                  good_fs, good_reg, verbose=False)[0], EXPECT["orphan"]),
              "围栏行清 _obase -> 列表续行被判缩进代码跳过（假绿）")

        # ---- G1a：parse_tables 的 hidden 行不得清 list_base ----

        # 第 95 轮补充：引用块段落被 HTML 块打断、以及「项内表头 + 顶层分隔行」两个边界。
        for _k, _txt, _want in (
            ("S206k 顶格注释打断引用块内段落：其后顶格两行成顶层表（1 张）",
             "> 引用\n<!-- c -->\n| 1 | 2 |\n| --- | --- |\n", 1),
            ("S206l 项内表头（缩进 4）配顶层分隔行不得成表（0 张）",
             "1. 项\n\n    | 1 | 2 |\n| --- | --- |\n", 0),
            ("S206m 同上但表头前有项内注释（0 张）",
             "1. 项\n    <!-- c -->\n    | 1 | 2 |\n| --- | --- |\n", 0),
        ):
            check(_k, len(parse_tables(_txt)[0]) == _want,
                  "第 95 轮 md 真值对拍；S206k 守 `_bq_para_depth` 的清零，"
                  "S206l/m 守「分隔行不得比容器基准浅」这一道条件")
        check("S206n hidden 块级起始必须清掉引用块段落深度（_bq_para_depth）",
              len(parse_tables("> 引用\n<!-- c -->\n| --- | --- |\n| --- | --- |\n")[0]) == 1,
              "注释在顶层、引用内段落仍开着 -> `_bq_para_depth > 0` 守卫把顶格表行丢掉（0 张）")

        # =================================================================
        # 第 96 轮（用 fuzz 的 3 个唯一最小形状逐条对拍 markdown-it 4.3.0）：
        # ① 段落归属改成「它在哪个容器里开的」（`_prev_para_base`）——空行会清
        #    `_prev_list_col`，但列表项还开着，项内段落的惰性续写照样成立；
        # ② 新列表项开在同一深度且 marker 更浅时，栈里那个旧帧是**过期兄弟项**，
        #    必须先弹掉，否则后续缩进行按旧 base 算相对缩进；
        # ③ `_pair_close` 的分隔行深度门槛要用容器基准（空行后 `_prev_list_col` 是 0）。
        for _k, _txt, _want in (
            ("S207h 项内段落的 2 空格续行仍属 lazy（0 张）",
             "1. item\n| 1 | 2 |\n  | 1 | 2 |\n  | --- | --- |\n", 0),
        ):
            check(_k, len(parse_tables(_txt)[0]) == _want,
                  "第 96 轮 md 真值对拍；S207a/b 守「段落归属=容器基准」，S207b/e 守"
                  "「兄弟项弹帧 vs 真嵌套」，S207d/g 守顶层段落可被表打断")

        # =================================================================
        # 第 97 轮（probe_r97a 逐类型对拍 markdown-it 4.3.0）：CommonMark 的多行
        # HTML 块。1/3/4/5 类吞到各自闭合记号、6 类（块级标签）吞到**空行**，块内
        # 的 markdown 一律不解析（GFM 把整块原样输出）。旧实现只把注释当隐藏，于是
        # `<script>` / `<?php` / `<![CDATA[` / `<div>` 包住的表行被切成真表。
        # 边界：Type 7（行内标签 `span`）不能打断段落；4 空格缩进的 `<div>` 是缩进代码。
        for _k, _txt, _want in (
            ("S208e `<!DOCTYPE>` 是单行块，其后表照旧成立（1 张）",
             "<!DOCTYPE html>\n| 1 | 2 |\n| --- | --- |\n", 1),
            ("S208h `<span>` 是行内标签、不能打断段落（1 张）",
             "段落\n<span>\n| 1 | 2 |\n| --- | --- |\n", 1),
            ("S208j 缩进 2 的块级标签 `<div>` 仍开 HTML 块（0 张）",
             "> 段落\n  <div>x</div>\n    > | A | B |\n    > | - | - |\n", 0),
        ):
            check(_k, len(parse_tables(_txt)[0]) == _want,
                  "第 97 轮 md 真值对拍；S208i/j 是「缩进 >=4 是缩进代码 vs <=3 是块」"
                  "的隔离反例，S208h 守 Type 7 不得打断段落")
        check("S208k `_html_block_kind` 只认 1~6 类（`<span>` 必须 None）",
              _html_block_kind("<div>") == ("blank", None)
              and _html_block_kind("<script>") == ("closer", "</script>")
              and _html_block_kind("<?php") == ("closer", "?>")
              and _html_block_kind("<![CDATA[") == ("closer", "]]>")
              and _html_block_kind("<!DOCTYPE html>")[0] == "single"
              and _html_block_kind("<span>hi</span>") is None
              and _html_block_kind("    <div>") is None,
              "Type 7 行内标签与 4 空格缩进行都不得进 HTML 块状态机")

        # ---- S209（第 98 轮）：引用块内空行结束表 + 单列无竖线分隔行 ----
        # 两组都是「md 真值与脚本相反」的实测形状（probe_r98a / probe_r98b 各 11、16 组对拍）：
        #   * `>` / `> ` 是**空行**，它结束表（旧实现被 `_absorb_ok` 吞进表体 → 少判一张）；
        #   * GFM 的单列表允许分隔行**不带竖线**（`| A |` + `---`），但表头必须自带竖线
        #     （`A` + `---` 是 Setext H2，不得成表）。
        for _k209, _t209, _w209 in (
            ("S209d `A` + `---` 是 Setext H2、不得成表（md=0）",
             "A\n---\n| 1 |\n", 0),
            ("S209e 单列分隔行与两列表头列数不等（md=0）",
             "| A | B |\n---\n| 1 | 2 |\n", 0),
            ("S209j 单独的 `-` 是空列表项、不得成表（md=0）",
             "| A |\n-\n| 1 |\n", 0),
        ):
            check(_k209, len(parse_tables(_t209)[0]) == _w209,
                  "第 98 轮 md 真值对拍；S209d/e 是隔离反例——S209d 当下由"
                  "上游 is_table_row 闸门拦下（表头无竖线进不了块），S209e 由"
                  "「列数必须相等」拦下")
        check("S209i `is_sep` 只有显式 allow_bare 才认裸分隔行",
              is_sep("---") is False
              and is_sep("---", 0, allow_bare=True) is True
              and is_sep(":---:", 0, allow_bare=True) is True
              and is_sep("--", 0, allow_bare=True) is True
              and is_sep("-", 0, allow_bare=True) is False
              and is_sep("    > ---", 0, allow_bare=True) is False,
              "默认调用必须仍把 `---` 当水平线；allow_bare 只放行单个对齐标记"
              "（`--` 合法、单独的 `-` 是空列表项必须拒、引用符残留同样拒）")

        # ---- S210（第 99 轮）：Type 7 的开块位置 + 有序列表后的引用表 ----
        # `fuzz_r99`（6 seed × 4000，与 markdown-it 对拍）把原始语料残留从 4 条压到 0：
        # Type 7（`<span>` 这类整行一个完整标签）**不能打断段落**，但标题 / 分隔线 /
        # 注释块结束 / 缩进代码 / 围栏行之后并没有段落，它照样开块并吞到空行。
        # 旧实现只认「上一行是空行」，下面 a~d、g 四种形状都把表行当成真表。
        for _k210, _t210, _w210 in (
            ("S210e 段落续行后 `<span>` 不得开块（md=1，防过宽）",
             "正文\n<span>\n| a | b |\n| --- | --- |\n| 1 | 2 |\n", 1),
            ("S210f 表行后 `<span>` 不得开块（md=1，防过宽）",
             "| a | b |\n<span>\n| a | b |\n| --- | --- |\n| 1 | 2 |\n", 1),
            ("S210i 引用块内段落 + 同层表行仍是惰性续写（md=0，防过宽）",
             "> 10. 外层\n> 段落\n> | 现象 |\n> | --- |\n", 0),
        ):
            check(_k210, len(parse_tables(_t210)[0]) == _w210,
                  "第 99 轮 md 真值对拍（probe_r99t7 / probe_r99t7b / probe_r99lazy）；"
                  "S210e/f 是「段落与表行」的反向用例（md 仍 1 张），"
                  "S210i 是惰性续写的反向用例（引用块内段落 + 同层表行 md 仍 0 张），"
                  "三者都不得被 Type 7 闸门或引用块打断守卫一并放开")

        # ---- F4b：find_section_spans 的 Setext 前驱守卫（此前只测 find_section）----
        # 形状必须让 `---` 成为**唯一**可能边界：锚点用 ATX 标题（level 已知），
        # 且 `---` 之后没有同/更高级标题（否则 `### 子节` 自己就是合法边界）。
        for _tag182, _d182 in (
            ("S181d find_section_spans 列表项后的 --- 不得截断专段",
             "### 上游整体不可用时必须换通道\n\n正文\n\n- 列表项\n---\n\n"
             'skillnet search "x"\n'),
            ("S181d2 find_section_spans 引用行后的 --- 不得截断专段",
             "### 上游整体不可用时必须换通道\n\n正文\n\n> 引用备注\n---\n\n"
             'skillnet search "x"\n'),
            ("S181d3 find_section_spans 列表续行后的 --- 不得截断专段",
             "### 上游整体不可用时必须换通道\n\n正文\n\n- 列表项\n  续行\n---\n\n"
             'skillnet search "x"\n'),
        ):
            _sp182 = find_section_spans(_d182)
            _txt182 = "\n".join(_r or "" for _s in _sp182 for _r, _f in _s)
            check(_tag182, "skillnet search" in _txt182,
                  "spans 侧前驱守卫缺失 -> `---` 被当 Setext H2 提前截断专段（假绿）")

        # ---- C06b：判据 4 / 判据 6 / _logical_lines 的 hidden 过滤与围栏 flush ----
        _fs182 = tmp / "fs182.md"
        _fs182.write_text("npx --yes \\\n\nskills find x\n", encoding="utf-8")
        check("S182g find-skills 跨空行续行不得算带 --yes 的用法（fs_yes 须红）",
              named_hit(evaluate(_write_case(tmp, BASE_GOOD), _fs182,
                                 good_reg, verbose=False)[0], EXPECT["fs_yes"]),
              "hidden 行被 `if not hidden` 过滤掉 -> _logical_lines 看不到空行 -> "
              "跨空行续行被硬拼成完整命令（假绿）")
        # S182h 的断言形状在第 77 轮**改正**（probe_r177_s182h / s182h2 实测）：
        # 初版把命令词拆到两行想让基线不命中，但 `_logical_lines` 用 `" ".join(buf)`
        # 拼接，`install-` + `skill` 变成 `install- skill` 永远拼不回完整词 ——
        # 变异也不命中，不可分；「命令单独成行」则基线就已命中（自伤判据）。
        # 可分形状是**后置否定跨空行**：基线两行分离、否定不连坐（install 不该红）；
        # 变异（判据 6 用 `if not h` 过滤掉空行）把两行并成一条 -> 后置否定生效
        # -> install 假红。
        check("S182h 跨空行后置否定不得连坐 install-skill（install 不该红）",
              not named_hit(evaluate(_write_case(
                  tmp, _mut(INSTALL, "装完还要纳管：`python scripts/auto_router.py "
                                     "install-skill <目录>`\\\n"
                                     "\n已废弃，不要运行。\n")),
                  good_fs, good_reg, verbose=False)[0], EXPECT["install"]),
              "判据 6 过滤 hidden 行 -> 跨空行两行被并成一条 -> 后置否定连坐（假红）")
        check("S182i 围栏内续行不得把围栏外命令并进同一逻辑行",
              len(_logical_lines([("npx --yes \\", True),
                                  ("skills find x", False)])) == 2,
              "in_fence 切换时不 flush -> 围栏内的续行把围栏外的命令并进同一条（假绿）")

        # ---- R76-06：判据 6 的 install-skill 右边界 ----
        check("S181h install-skill-guide.md 不得当纳管提醒（install 须红）",
              named_hit(evaluate(_write_case(
                  tmp, _mut(INSTALL, "参考 install-skill-guide.md 说明。\n")),
                  good_fs, good_reg, verbose=False)[0], EXPECT["install"]),
              "右边界 `(?![A-Za-z0-9_-])` 缺失 -> 前缀词冒充纳管提醒（假绿）")

        # ====================================================================
        # 第 77 轮（S183 系列）：为本轮修的守卫补判据。
        # **每条都经 probe_r177_s183 实测「基线 PASS、对应变异 FAIL」**；
        # dbg_r177_cls / cls2 把抓不到变异的形状重新分类：
        #   * 换形状后有差 → 补该形状（07a / 10c / 05a）
        #   * 穷举仍零差 → 归为防御性冗余，在源码注释里写明（08d / 02b）
        # ====================================================================

        # ---- AGY-01：NEG_AFTER_WORDS 裸 禁止/严禁/禁用 ----
        for _tag183, _s183 in (
            ("S183a 裸「禁止」不得否定前一条命令",
             "502 时改用 npx --yes skills find 禁止原地重试"),
            ("S183b 裸「严禁」不得否定前一条命令",
             "502 时改用 npx --yes skills find 严禁原地重试"),
            ("S183c 裸「禁用」不得否定前一条命令",
             "502 时改用 npx --yes skills find 禁用旧通道"),
        ):
            _m183 = NPX_FIND_RE.search(_s183)
            check(_tag183,
                  _m183 is not None
                  and _negated_at(_s183, _m183.start(), _m183.end()) is False,
                  "裸词把后半句修饰别的对象的词算作对前一条命令的否定（假红）")

        # ---- AGY-03：判据 1 不得收下描述性引用 / echo 字符串参数 ----
        check("S183d 判据1 不得收下描述性引用（502 须红）",
              named_hit(evaluate(_write_case(
                  tmp, _mut(ROW_FALLBACK, '参见 `npx --yes skills find "x"` 的说明')),
                  good_fs, good_reg, verbose=False)[0], EXPECT["502"]),
              "判据 1 漏 `_descriptive` -> 说明句冒充处置（假绿）")
        check("S183e 判据1 不得收下 echo 字符串参数（502 须红）",
              named_hit(evaluate(_write_case(
                  tmp, _mut(ROW_FALLBACK, 'echo "npx --yes skills find"')),
                  good_fs, good_reg, verbose=False)[0], EXPECT["502"]),
              "判据 1 漏 `_in_string_arg` -> echo 的字符串参数冒充处置（假绿）")

        # ---- AGY-05：find_section / find_section_spans / _visible_pairs 空行占位 ----
        # S183f 用 same_origin 侧（find_section 只喂判据 3）—— spans 侧由 S183g 覆盖。
        _d183f = ("# skillnet\n\n### 上游整体不可用时必须换通道\n\n"
                  "502 时说明 skillnet\n\nsearch 是一种概念\n\n"
                  + TBL_TAIL + SIL_TAIL + INS_TAIL)
        check("S183f find_section 丢空行会让跨空行两段被误并成同源",
              same_origin_hits(find_section(_d183f)[0]) == [],
              "find_section 丢掉 hidden 空行 -> `_logical_lines` 跨空行硬拼（假红）")
        _d183g = ("# skillnet\n\n### 上游整体不可用时必须换通道\n\n"
                  'npx --yes \\\n\nskills find "x"\n\n## 后续\n\n'
                  + TBL_TAIL + SIL_TAIL + INS_TAIL)
        check("S183g spans 侧跨空行续行不得冒充有效备用命令（sec_find 须红）",
              named_hit(evaluate(_write_case(tmp, _d183g), good_fs, good_reg,
                                 verbose=False)[0], EXPECT["sec_find"]),
              "find_section_spans 丢掉 hidden 空行 -> 跨空行续行硬拼（假绿）")
        check("S183h _visible_pairs 必须保留空行占位",
              _visible_pairs([("a", False), ("", False), ("b", False)])
              == [("a", False), ("", False), ("b", False)],
              "_visible_pairs 过滤空行 -> `_logical_lines` 永远 flush 不掉（假绿）")

        # ---- AGY-07：制表符按 tab stop / 嵌套列表剥尽容器前缀 ----
        # 「列表内 `>` + 制表符」是 dbg_r177_cls2 实测唯一有差的形状：
        # 基线 hidden=[F,F,T,T]，变异 hidden=[F,F,F,F]（注释内容泄漏成可见）。
        check("S183i 列表内 `>` + 制表符的注释块必须全 hidden",
              all(_h for _i, _r, _f, _h in
                  walk("10. x\n\t> <!--\n\t> y\n\t> -->\n") if _i >= 2),
              "`>` 剥层的缩进按字符数判 -> 制表符对齐的注释提前闭合（假绿）")
        check("S183j 嵌套列表块注释不得泄漏成可见",
              walk("- - <!--\n\n    npx --yes skills find \"x\"\n    -->\n")[2][3]
              is True,
              "c_inline 只剥一层容器前缀 -> 遇空行提前闭合（假绿）")

        # ---- AGY-08：判据 5 ----
        check("S183k 围栏内代码注释不得满足判据 5（silent 须红）",
              named_hit(evaluate(_write_case(
                  tmp, _mut("> " + SILENT,
                            "```bash\n# npx --yes skills find 静默吞成 0 结果\n```")),
                  good_fs, good_reg, verbose=False)[0], EXPECT["silent"]),
              "判据 5 未跳围栏行 -> 围栏注释冒充正文提醒（假绿）")
        for _tag183, _repl183 in (
            ("S183m 跨行前置否定「绝不」必须判红（silent 须红）",
             "`npx --yes skills find` 的请求失败绝不\n静默吞成「0 结果」。"),
            ("S183n 跨行前置否定「不可能」必须判红（silent 须红）",
             "`npx --yes skills find` 的请求失败不可能\n静默吞成「0 结果」。"),
            ("S183o 跨行后置否定「不会发生」必须判红（silent 须红）",
             "`npx --yes skills find` 的请求失败会被静默吞成「0 结果」\n不会发生。"),
        ):
            check(_tag183,
                  named_hit(evaluate(_write_case(
                      tmp, _mut("> " + SILENT, _repl183)),
                      good_fs, good_reg, verbose=False)[0], EXPECT["silent"]),
                  "局部否定词表缺词或后置片段坐标系错（假绿）")

        # ---- AGY-09：_BULLET_RE / 容器切分 ----
        check("S183q `>` 后多空格的列表分隔行不得成表",
              len(parse_tables("> | A | B |\n>  - | --- | --- |\n"
                               "> | 504 | 降级 |\n")[0]) == 0,
              "`_BULLET_RE` 只容忍 `>` 后 1 空白 -> 引用内列表项被当分隔行（假红）")
        check("S183s 表格后紧跟列表项不得并入上一张表",
              len(parse_tables("| 现象 | 处置 |\n| --- | --- |\n"
                               "| 504 偶发 | 降级 |\n- | 502 | x |\n")[0][0]) == 3,
              "新行以列表标记起头时未切表（假绿）")

        # ---- AGY-10：Setext 前驱 ----
        check("S183t 4 空格 `----` 不得抬高 level（sec_find 须红）",
              named_hit(evaluate(_write_case(
                  tmp, "# skillnet\n\n### Step 1\n\n普通段落\n    ----\n\n"
                       "**上游整体不可用**\n\n暂无处置。\n\n### 后续无关章节\n\n"
                       "```bash\nnpx --yes skills find \"a\"\n```\n\n"
                       + TBL_TAIL + SIL_TAIL + INS_TAIL),
                  good_fs, good_reg, verbose=False)[0], EXPECT["sec_find"]),
              "_section_level 缺缩进代码检查 -> 4 空格 ---- 抬成 Setext H2（假绿）")
        for _tag183, _pre183 in (
            ("S183u 相邻 hr（***/---）不得截断专段", "***\n---\n"),
            ("S183v 相邻 hr（---/---）不得截断专段", "---\n---\n"),
        ):
            _d183 = ("### 上游整体不可用时必须换通道\n\n502 时跑 x\n\n"
                     + _pre183 + '\n备用：skillnet search "hidden"\n')
            _sec183 = "\n".join(_r or "" for _r, _f in find_section(_d183)[0])
            check(_tag183, "skillnet search" in _sec183,
                  "find_section 缺 thematic break 前驱守卫（假绿）")
        # dbg_r177_cls2 实测：列表续行 / 列表 + 顶格段落（lazy continuation）
        # 两种形状在「删 `_in_list_continuation`」的变异下 level 由 3 变 2。
        for _tag183, _meta183 in (
            ("S183w 列表续行后的 --- 不得抬高 _section_level",
             [(0, "### 父节", False, False), (1, "**锚点**", False, False),
              (2, "- 备注", False, False), (3, "  续行", False, False),
              (4, "---", False, False), (5, "### 子节", False, False)]),
            ("S183w2 列表后顶格段落（lazy continuation）后的 --- 不得抬高 level",
             [(0, "### 父节", False, False), (1, "**锚点**", False, False),
              (2, "- 备注", False, False), (3, "顶格", False, False),
              (4, "---", False, False), (5, "### 子节", False, False)]),
        ):
            check(_tag183, _section_level(_meta183, len(_meta183) - 1) == 3,
                  "`_in_list_continuation` 缺失 -> `---` 被当 Setext H2（假绿）")

        # ---- AGY-11：_descriptive ----
        for _tag183, _frag183, _want183 in (
            ("S183x 双反引号 + 运行动词不得判描述性",
             '502 时运行 ``skillnet search "x"`` 的命令', False),
            ("S183y 冒号 + 运行动词不得判描述性",
             '502 时运行：`skillnet search "x"` 的命令', False),
            ("S183z 另一条命令的处方不得解除本条描述豁免",
             '现在必须改用 `npx --yes skills find "x"`，因为 `skillnet search` '
             "的两种模式打同一个上游。", True),
            ("S183aa 双反引号嵌套单反引号必须判描述性",
             "`` `skillnet search` `` 的两种模式打同一个上游。", True),
        ):
            _m183 = SAME_ORIGIN_RE.search(_frag183)
            check(_tag183,
                  _m183 is not None and _descriptive(_frag183, _m183) is _want183,
                  "运行动词窗口 / 前向扫描 / 游程配对之一失效（假绿/假红）")

        # ---- AGY-12：围栏内部行不清 list_base ----

        # ---- AGY-16 / AGY-17 ----
        check("S183ac my_install-skill 不得当纳管提醒（install 须红）",
              named_hit(evaluate(_write_case(
                  tmp, _mut(INSTALL, "参考 my_install-skill 说明。\n")),
                  good_fs, good_reg, verbose=False)[0], EXPECT["install"]),
              "install-skill 左边界漏 `_`（假绿）")
        _t183ad = _mut("> " + SILENT,
                       '```bash\n# 504 降级\n# 502 npx --yes skills find "x"\n```')
        _t183ad = _t183ad.replace(
            "| 504 Gateway Timeout（偶发） | 降级 keyword + 英文关键词继续主任务，不重试 |",
            "| 现象 | 处置 |")
        _t183ad = _t183ad.replace(
            '| **502 / 503 / 连接失败**（上游整体挂） | **立刻换通道** '
            '`npx --yes skills find "<英文关键词>"` |\n', "")
        _f183ad = evaluate(_write_case(tmp, _t183ad), good_fs, good_reg,
                           verbose=False)[0]
        check("S183ad 围栏注释不得满足判据 1（502 须红）",
              named_hit(_f183ad, EXPECT["502"]),
              "body 未排围栏行 -> 围栏注释冒充 502 处置（假绿）")
        check("S183ae 围栏注释不得满足判据 2（504 须红）",
              named_hit(_f183ad, EXPECT["504"]),
              "body 未排围栏行 -> 围栏注释冒充 504 处置（假绿）")
        check("S183af 正文转义竖线不得判孤儿",
              not named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD + "\n504 \\| 降级\n"),
                  good_fs, good_reg, verbose=False)[0], EXPECT["orphan"]),
              "判据 8 只查 `\"|\" not in …` -> `\\|` 被误报成孤儿（假红）")

        # ---- AGY-02：围栏闭合按 bq 层剥 `>` ----
        check("S183ag 顶层围栏不得被内部 `> ``` ` 提前闭合",
              len(parse_tables("```markdown\n> ```\n| 现象 | 处置 |\n"
                               "| --- | --- |\n| 504 | 降级 |\n```\n")[0]) == 0,
              "_fence_close 无条件剥 `>` -> 顶层围栏被内部引用行闭合（假红）")
        check("S183ah 引用内 4 空格 `>     ``` ` 不得闭合围栏",
              len(parse_tables("> ```markdown\n>     ```\n> | 现象 | 处置 |\n"
                               "> | --- | --- |\n> | 504 | 降级 |\n> ```\n")[0]) == 0,
              "剥 `>` 时 `lstrip(\" \")` 抹平缩进 -> C03c 形同虚设（假红）")

        # =================================================================
        # 第 78 轮（agy 第 78 轮复审 + 我方 repro_r78 / repro_r78b / dbg_r78d
        # 独立复现，markdown_it 4.3.0 对拍）：8 条确认成立的问题各固化成判据。
        # AGY-9（_in_string_arg 误杀英文撇号）：第 78 轮曾判「证伪」——
        # 当时理由是「替换 ROW_FALLBACK 破坏了 502 行格式」，**该判断错误**。
        # 第 79 轮 dbg_r79c/d 决定性实测：该行确实在 4 行表内（格式没坏），
        # 红由 `_in_string_arg` 造成（换成恒 False 立刻转绿），且同格式的
        # `does not` 对照是绿的 —— 唯一差别就是撇号。codex 独立核验同结论。
        # 现已按「词内撇号不是引号边界」修复，判据见 S186f-S186k。
        # =================================================================
        _S78_A = ("10. 列表项\n    续行\n```bash\necho hi\n```\n"
                  "    | 现象 | 处置 |\n    | --- | --- |\n    | 504 | 降级 |\n")
        _S78_B = ("10. 列表项\n>     | 现象 | 处置 |\n>     | --- | --- |\n"
                  ">     | 504 | 降级 |\n")
        _S78_C = ("> 10. 列表项\n\n    | 现象 | 处置 |\n    | --- | --- |\n"
                  "    | 504 | 降级 |\n")
        _S78_D = ("> 10. 列表项\n>\n> 普通段落\n>\n>     | 504 | 降级 |\n")

        # ---- AGY-01：顶层围栏/引用退出列表后，4 空格代码块不得切出假表 ----
        for _tag78, _s78 in (("A 顶层围栏", _S78_A), ("B 顶格引用", _S78_B),
                             ("C 引用内列表被空行退出", _S78_C),
                             ("D 引用内列表被 > 段落退出", _S78_D)):
            check("S184a%s %s 不得切出假表（md_tables=0）" % (_tag78[0], _tag78[2:]),
                  len(parse_tables(_s78)[0]) == 0,
                  "list_base/_obase 与 bq 上下文口径分裂 -> 4 空格代码块被判成列表续行（假红）")
        # 附在基线后：A/B/C 里的竖线行在 md 里是**缩进代码块**，不该新增任何红。
        # 形状 D 例外 —— md 真值是 code_block 里只有一行 `| 504 | 降级 |`，
        # 它是**表外的 5xx 竖线行**，孤儿检查报红是**正确行为**（不是假红），
        # 因此只断言它不被切成假表（上面 S184aD），不断言 evaluate 全绿。
        for _tag78, _s78 in (("A 顶层围栏", _S78_A), ("B 顶格引用", _S78_B),
                             ("C 引用内列表被空行退出", _S78_C)):
            # 第 105 轮：退出列表后的缩进代码块与「项内真表」逐字同形，广覆盖下
            # 一律报 G1。断言「恰好只报 G1」——既固定代价，也防止 G1 被悄悄收窄。
            _f8 = evaluate(_write_case(tmp, BASE_GOOD + "\n" + _s78),
                           good_fs, good_reg, verbose=False)[0]
            check("S184b%s %s 附在基线后只能由 G1（嵌套表）单点报出"
                  % (_tag78[0], _tag78[2:]), _f8 == ["文档不得有嵌套表（缩进或引用内写表）"],
                  "应为 G1 单点报出，实际：%r" % (_f8,))

        # ---- AGY-02：列表内表格紧跟顶格管道行必须切表（假绿）----
        _S78_2 = ("# skillnet\n\n### 上游整体不可用时必须换通道\n\n"
                  "502 时请立刻换通道：`npx --yes skills find \"<英文关键词>\"`\n\n"
                  "`npx --yes skills find` 的请求失败会被**静默吞成「0 结果」**"
                  "（退出码仍是 0）。\n\n"
                  "装完之后还要纳管进本仓路由："
                  "`python scripts/auto_router.py install-skill <目录>`。\n\n"
                  "- | 现象 | 处置 |\n    | --- | --- |\n    | 504 偶发 | 降级 keyword |\n"
                  "| **502 / 503** | **立刻换通道** `npx --yes skills find \"x\"` |\n")
        check("S184d 列表内表格漏掉的 502 处置行必须判孤儿",
              named_hit(evaluate(_write_case(tmp, _S78_2), good_fs, good_reg,
                                 verbose=False)[0], EXPECT["orphan"]),
              "顶格管道行被并进列表内表格 -> 502 处置行逃过孤儿检查（假绿）")

        # ---- AGY-03：`>` 后紧跟 \t 按 4 列 tab stop 扣 1 列 ----
        check("S184e `>\t``` ` 必须闭合引用块里的围栏",
              _fence_close(">\t```", "```", bq=1) is True,
              "`>` 后只剥 1 个空格 -> 制表符被当 4 列缩进，围栏永不闭合（假绿）")
        check("S184g `_bq_depth('>\t> …')` 必须是 2",
              _bq_depth(">\t> | 504 | 降级 |") == 2,
              "`>\t` 少剥 1 列 -> 嵌套引用深度少算一层（假绿）")
        check("S184h `>\t> | 504 |` 孤儿必须被抓",
              named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD + "\n>\t> | 504 | 降级 |\n"),
                  good_fs, good_reg, verbose=False)[0], EXPECT["orphan"]),
              "嵌套引用深度少算 -> 孤儿 5xx 漏检（假绿）")

        # ---- AGY-04：列表项内缩进 >=4 的子容器 ----
        check("S184i `10. x` 内的子列表围栏必须开得出来（不得切出假表）",
              len(parse_tables("10. 列表项\n    - ```markdown\n"
                               "      | 现象 | 处置 |\n      | --- | --- |\n"
                               "      | 504 | 降级 |\n      ```\n")[0]) == 0,
              "按绝对列 >=4 拒子容器 -> 子围栏开不出，围栏里的表被当正文表（假红）")
        check("S184j `10. x` 内的子引用围栏必须开得出来",
              len(parse_tables("10. 列表项\n    > ```markdown\n"
                               "    > | 504 | 降级 |\n    > ```\n")[0]) == 0,
              "按绝对列 >=4 拒子容器 -> 子引用围栏开不出（假红）")
        _S78_4c = ("10. item\n    - <!--\n\n      | 504 | x |\n      -->\n")
        check("S184k 列表项内子列表的块注释内容不得泄漏成可见行",
              all(not (r.strip() and "504" in r) or inf or hid
                  for _i, r, inf, hid in walk(_S78_4c)),
              "strip_prefix 丢尾空白 -> c_inline 误判，注释内容泄漏（假绿）")

        # ---- AGY-05：Setext 前驱三类 ----
        _S78_5a = ("# skillnet\n\n### 上游整体不可用时必须换通道\n\n"
                   "`npx --yes skills find \"x\"`\n\n"
                   "- item\nlazy1\nlazy2\n---\n\n`skillnet search \"x\"`\n\n"
                   + TBL_TAIL + SIL_TAIL + INS_TAIL)
        check("S184l 多行 lazy continuation 后的 `---` 是 hr（专段不得被截断）",
              named_hit(evaluate(_write_case(tmp, _S78_5a), good_fs, good_reg,
                                 verbose=False)[0], EXPECT["same"]),
              "_in_list_continuation 遇首个顶格续行即 return False（假绿）")
        for _tag78b, _body78 in (
            ("引用块之后", "- 列表备注\n\n> 引用备注\n\n  后续无关章节\n---\n\n"
                            "`skillnet search \"x\"`"),
            ("围栏之后", " ```markdown\n- list inside fence\n ```\n\n"
                         "  后续无关章节\n---\n\n`skillnet search \"x\"`"),
            ("缩进代码之后", "    - 缩进代码里的假列表项\n\n"
                             "  后续无关章节\n---\n\n`skillnet search \"x\"`"),
        ):
            _s78b = ("# skillnet\n\n### 上游整体不可用时必须换通道\n\n"
                     "`npx --yes skills find \"x\"`\n\n" + _body78 + "\n\n"
                     + TBL_TAIL + SIL_TAIL + INS_TAIL)
            check("S184m 非列表块%s的独立缩进段落仍是 Setext H2（专段必须闭合）" % _tag78b,
                  not evaluate(_write_case(tmp, _s78b), good_fs, good_reg,
                               verbose=False)[0],
                  "_in_list_continuation 不跳 in_fence/不停在 `>` 行（假红）")
        _S78_5c = ("# skillnet\n\n标题\n====\n---\n\n**上游整体不可用**\n\n"
                   "`npx --yes skills find \"x\"`\n\n## 同级无关章节\n\n"
                   "`skillnet search \"x\"`\n\n" + TBL_TAIL + SIL_TAIL + INS_TAIL)
        check("S184n `====\n---` 的 `---` 是 hr（level 必须是 1 而非 2）",
              named_hit(evaluate(_write_case(tmp, _S78_5c), good_fs, good_reg,
                                 verbose=False)[0], EXPECT["same"]),
              "_section_level 未排除 _SETEXT_RE -> `## 同级无关章节` 提前闭合专段（假绿）")

        # ---- AGY-06：_descriptive / _opening_run_len 三处边界 ----
        for _frag78, _want78, _why78 in (
            ('502 时可先查 `npx --yes skills find "x"`：改用：'
             '`skillnet search` 的两种模式', False, "前向切分漏 `：:`（同源假绿）"),
            ('502 时可先查 `npx --yes skills find "x"`——改用：'
             '`skillnet search` 的两种模式', False, "前向切分漏 `—`（同源假绿）"),
            ('502 时运行 `` `skillnet search "x"` `` 的命令', False,
             "运行动词窗口不认双层反引号（假绿）"),
        ):
            _m78 = SAME_ORIGIN_RE.search(_frag78)
            check("S184o %s" % _why78,
                  _m78 is not None and _descriptive(_frag78, _m78) is _want78,
                  "_descriptive 边界失效")
        _frag78b = "\\```skillnet search`` 的两种模式"
        _m78b = SAME_ORIGIN_RE.search(_frag78b)
        check("S184p _opening_run_len 必须处理反斜杠转义（2 反引号跨）",
              _m78b is not None and _descriptive(_frag78b, _m78b) is True,
              "未处理转义 -> 算成未闭合 3 反引号跨（假红）")

        # ---- AGY-07：判据 5 局部否定过宽/过窄 ----
        check("S184q 「并不会报错」不得误杀合法提醒",
              not named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD.replace(
                      "> " + SILENT,
                      "> `npx --yes skills find` 的请求失败会被"
                      "**静默吞成「0 结果」**，并不会报错。")),
                  good_fs, good_reg, verbose=False)[0], EXPECT["silent"]),
              "后置否定收进裸 `并不会` -> 否定的是「报错」不是「静默」（假红）")
        check("S184r 「不能下结论」不得误杀合法提醒（读者动作）",
              not named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD.replace(
                      "> " + SILENT,
                      "> 看到 0 结果时不能下结论 —— `npx --yes skills find` "
                      "的请求失败会被**静默吞成「0 结果」**。")),
                  good_fs, good_reg, verbose=False)[0], EXPECT["silent"]),
              "裸 `不能` 被当成本句否定（假红）")
        check("S184s 「绝不会」必须判红（后置否定漏放）",
              named_hit(evaluate(_write_case(
                  tmp, BASE_GOOD.replace(
                      "> " + SILENT,
                      "> `npx --yes skills find` 的请求失败会被静默吞成"
                      "「0 结果」，绝不会。")),
                  good_fs, good_reg, verbose=False)[0], EXPECT["silent"]),
              "后置否定词表漏裸 `绝不会`（假绿）")

        # ---- AGY-08：判据 1/2/5 必须排除 4 空格缩进代码块 ----
        _S78_8a = BASE_GOOD.replace("> " + SILENT,
                                     "    # npx --yes skills find 静默吞成 0 结果")
        check("S184t 缩进代码块不得满足判据 5（silent 必须红）",
              named_hit(evaluate(_write_case(tmp, _S78_8a), good_fs, good_reg,
                                 verbose=False)[0], EXPECT["silent"]),
              "判据 5 只排 in_fence 未排缩进代码块（假绿）")
        _S78_8b = BASE_GOOD.replace("> " + SILENT,
                                     '    # 504 降级\n    # 502 npx --yes skills find "x"')
        _S78_8b = _S78_8b.replace(
            "| 504 Gateway Timeout（偶发） | " + ROW_504 + " |", "| 现象 | 处置 |")
        _S78_8b = _S78_8b.replace(
            '| **502 / 503 / 连接失败**（上游整体挂） | ' + ROW_FALLBACK + ' |\n', "")
        _f78b = evaluate(_write_case(tmp, _S78_8b), good_fs, good_reg,
                         verbose=False)[0]
        for _k78 in ("502", "504", "t504"):
            check("S184u 缩进代码块不得满足判据（%s 必须红）" % _k78,
                  named_hit(_f78b, EXPECT[_k78]),
                  "判据 1/2 只排 in_fence 未排缩进代码块（假绿）")

        # ---- 建议 1：NEG_AFTER_WORDS 的「禁用」搭配对称 ----
        for _t78 in ('502 时使用 `npx --yes skills find "x"` 遭到禁用',
                     '502 时使用 `npx --yes skills find "x"` 予以禁用'):
            _mm78 = NPX_FIND_RE.search(_t78)
            check("S184v 「%s」必须判否定" % _t78[-4:],
                  _negated_at(_t78, _mm78.start(), _mm78.end()) is True,
                  "NEG_AFTER_WORDS 的「禁用」只认 已/被（假绿）")

        # ---- 建议 2：判据 3/4 补 _in_string_arg ----
        _fs78 = tmp / "fs78.md"
        _fs78.write_text('```bash\necho "npx --yes skills find x"\n```\n',
                         encoding="utf-8")
        check("S184w find-skills 只写 echo 字符串参数时判据 3 必须红",
              named_hit(evaluate(_write_case(tmp, BASE_GOOD), _fs78, good_reg,
                                 verbose=False)[0], EXPECT["fs_yes"]),
              "判据 3 未调 _in_string_arg -> 字符串参数冒充可执行用法（假绿）")
        _t78_4 = BASE_GOOD.replace(
            FENCE_CMD, 'echo "npx skills find x"')
        check("S184x 正文里 echo 字符串参数不得算「缺 --yes」",
              not named_hit(evaluate(_write_case(tmp, _t78_4), good_fs, good_reg,
                                     verbose=False)[0], EXPECT["yes"]),
              "判据 4 未调 _in_string_arg -> 合法文档被判红（假红）")

        # ---- 建议 3：_BULLET_RE 位数收成 \d{1,9} ----
        _S78_3 = ("现象 | 处置\n--- | ---\n504 | 降级\n"
                  '1000000000. 502 | `npx --yes skills find "x"`\n')

        # =================================================================
        # 第 79 轮补判据：让 M79-10 / M79-11 两条变异变红。
        #
        # 第 78 轮 17 条变异没碰到 `_list_content_col` / `strip_prefix` 的
        # base 传参；第 79 轮 mut_r79b 补上后两条都 MISSED，dbg_r79f/g/h/i/j
        # 逐层定位得到：
        #   * M79-10（_list_content_col 不传 base）：own 有差的形状只有
        #     `    > - 项目`（基线 own=base+2 / 变异 own=0）。own 变 0 后
        #     walk 不更新 list_base，后续续行被当缩进代码。
        #     区分形状（L1/L2/L4，dbg_r79h 实测）：表数 1->0、keys inv->[]、
        #     orphan->[]。
        #   * M79-11（strip_prefix 不传 base）：walk 的 in_fence/hidden 全变、
        #     parse_tables 的 `skipped` 从 3 变 0，但 `skipped` 从不参与判定
        #     => 必须直接断言返回值（弱变异：下游判据输出相同）。
        # =================================================================
        # 第 81 轮（agy / codex / grok 三方独立复核 + 我方 repro_r81_all 复现）：
        # 旧 S186a 的 `_S79_L1`（`> - 子项` 后紧跟 8 空格竖线）在 markdown_it 里是
        # **0 张表**（引用内列表的一个段落），源码却切出 1 张 —— 判据把**错误行为**
        # 锁成了期望。真合法形状是「列表项内的引用表」，md_tables=1。
        _S79_L1 = ("10. 列表项\n    > | 现象 | 处置 |\n"
                   "    > | --- | --- |\n"
                   "    > | 504 偶发 | 降级 keyword |\n")
        # 已知未修缺陷（本轮记录，不作判据）：`    > - 子项` 后 8 空格的竖线行在
        # markdown_it 里仍是子项那个段落（md_tables=0），源码却切出 1 张表 ——
        # 需要引用块内容列参与缩进计算才能对齐，属独立议题，见本轮报告。
        check("S186b `_list_content_col('    > - 项目', base)` 的内容列必须是 base+2",
              _list_content_col("    > - 项目", 4)[0] == 6
              and _list_content_col("    > - 项目", 1)[0] == 3,
              "M79-10 弱变异：own 差 4 列（下游表数相同，故必须直接断言返回值）")
        _S79_L4 = "10. 列表项\n    > - 子项\n\n      | 504 | 降级 |\n"
        # 第 81 轮（agy / codex 第 80 轮 + 我方 repro_r81_all 复现）：旧断言只查
        # `len(parse_tables(_S79_L4)[0]) == 0`（在该文本上**逻辑恒真**），
        # 从没调用 evaluate()、也没查 `EXPECT["orphan"]` —— 判据名承诺的行为
        # 一次都没被测到。改为端到端断言孤儿判据确实命中。
        check("S186c 子引用内子列表后的 5xx 竖线行必须报孤儿（端到端）",
              any(EXPECT["orphan"] in f for f in evaluate(
                  _write_case(tmp, BASE_GOOD + "\n" + _S79_L4),
                  good_fs, good_reg, verbose=False)[0]),
              "agy/codex：旧断言恒真；orphans 被禁用时它照样 PASS")
        _S79_P1 = ("10. 列表项\n    > ```markdown\n"
                   "    > | 现象 | 处置 |\n    > | --- | --- |\n"
                   "    > | 504 | 降级 |\n    > ```\n")
        # 第 81 轮（grok 第 80 轮复审 + 我方 repro_r81_codex 复现）：**不带引用符**
        # 的列表内围栏同样必须开得出来，否则 3 行竖线被切成 1 张假表。
        _S79_P2 = ("10. 列表项\n    ```markdown\n"
                   "    | 现象 | 处置 |\n    | --- | --- |\n"
                   "    | 504 | 降级 |\n    ```\n")
        check("S186e `strip_prefix('    > | A | B |', base=4)` 必须剥掉 `>`",
              strip_prefix("    > | A | B |", 4) == "| A | B |"
              and strip_prefix("    > | A | B |", 0) == "> | A | B |",
              "M79-11 弱变异：base=4 时剥 / base=0 时不剥（下游输出相同，"
              "故必须直接断言返回值）")

        # ---- M79-05（第 81 轮）：find_section / find_section_spans 的
        # 「前驱不是 Setext 下划线」守卫**不是**等价变异（推翻第 79 轮结论）。
        # 退回两处守卫后自测仍全绿，但 repro_r81_m79_05 实测 5/10 组形状有行为差：
        # `# H1` 下「子标题 + `--` + `====`」的 md 真值是 h1 + 一个段落（`====` 不是
        # 下划线），退回后专段被截成 2 行，段后的同源命令整段漏检（假绿）。
        # 判据必须**直接断言 spans 长度**（下游 evaluate 的失败名会掩盖差异）。
        _S81_M05_A = ('# 上游整体不可用\n\n子标题\n--\n====\n\n'
                      '`skillnet search "x"`\n')
        check("S188a 前驱是 Setext 下划线时 `====` 不是新标题（专段不得被截短）",
              [len(x) for x in find_section_spans(_S81_M05_A)] == [6],
              "M81-08：退回两处守卫后 spans 从 [6] 变 [2]，段后同源命令漏检（假绿）")
        _S81_M05_B = ('# skillnet\n\n**上游整体不可用**\n--\n====\n\n'
                      '`skillnet search "x"`\n')
        check("S188b 加粗锚点自带 `--` 下划线时后续 `====` 不得截空专段",
              [len(x) for x in find_section_spans(_S81_M05_B)] == [3],
              "M81-08：退回后 spans 从 [3] 变 [0]，专段被截成空段（假绿）")
        check("S188c 同形状下 find_section 行数必须与 spans 一致（防双接口分裂）",
              len(find_section(_S81_M05_A)[0]) == 6
              and len(find_section(_S81_M05_B)[0]) == 3,
              "M81-08：两个提取接口必须同口径")

        # ---- AGY-9（第 79 轮）：词内撇号不得当开引号 ----
        for _tag185j, _row185j, _want185j in (
            ("S186f `doesn't` 的词内撇号不得当开引号",
             '502: print a warning if skillnet doesn\'t respond, and run '
             '`npx --yes skills find "x"`', False),
            ("S186g `does not` 对照必须同样可执行",
             '502: print a warning if skillnet does not respond, and run '
             '`npx --yes skills find "x"`', False),
            ("S186h 紧贴写法 `print'npx …'` 仍算字符串参数",
             "print'npx --yes skills find'", True),
            ("S186i `print it's fine && npx …` 不得误判",
             "print it's fine && npx --yes skills find \"x\"", False),
        ):
            _pos185j = _row185j.find("npx")
            check(_tag185j,
                  _in_string_arg(_row185j, _pos185j) is _want185j,
                  "词内撇号被当开引号 -> 同行真命令被整段判成字符串参数（假红）")
        # 端到端必须用 `_mut(ROW_FALLBACK, …)`（agy 原样构造）——
        # 第 79 轮首版自造文档 `_S79_9` 缺静默提醒与 install 提醒，
        # dbg_r79k 实测红的是 `silent`/`install`（与 AGY-9 无关），
        # 属**自伤判据**。正确形状下 dbg_r79k E 段实测修复后 fails=0。
        _S79_9 = _mut(ROW_FALLBACK,
                      '502: print a warning if skillnet doesn\'t respond, '
                      'and run `npx --yes skills find "x"`')
        check("S186j 含 `doesn't` 的 502 处置行必须仍算有效备用命令（端到端）",
              not evaluate(_write_case(tmp, _S79_9), good_fs, good_reg,
                           verbose=False)[0],
              "AGY-9 端到端：`_in_string_arg` 误判 -> 502 + inv 双红（假红）")
        check("S186k 同形状 `does not` 对照必须同样全绿（防判据自伤）",
              not evaluate(_write_case(
                  tmp, _mut(ROW_FALLBACK,
                            '502: print a warning if skillnet does not respond, '
                            'and run `npx --yes skills find "x"`')),
                  good_fs, good_reg, verbose=False)[0],
              "对照也红说明这条判据红的是别的判据（自伤），不是 AGY-9")

        # =================================================================
        # 第 80 轮补判据：M80-02 —— `rows_with_502_and_find` 漏调
        # `_in_string_arg`（L2364）后 606/606 仍全绿，但 dbg_r80_m02 实测
        # 纯函数层有 4 条行为差（基线 [] / 变异收下该行），端到端也有差
        # （基线 keys=['502','inv'] / 变异 keys=['502']）。
        # => **判据不足**（不是冗余）：「502 行处置写成 echo 字符串参数」
        #    这种假绿从来没被判据覆盖过。
        #
        # `rows_with_502_and_find` 是逐表不变式（判据 7）与「只写 502/503 的表」
        # （判据 7b）的唯一入口，漏调后这两条判据都收下字符串参数。
        # =================================================================
        for _tag187a, _row187a in (
            ("S187a1 `echo \"…\"` 包裹的 502 处置不得被收下",
             '| 502 / 503 | echo "npx --yes skills find x" |'),
            ("S187a2 `print('…')` 包裹的 502 处置不得被收下",
             "| 502 / 503 | print('npx --yes skills find') |"),
            ("S187a3 `printf \"%s\" \"…\"` 包裹的 502 处置不得被收下",
             '| 502 / 503 | printf "%s" "npx --yes skills find" |'),
            ("S187a4 转义引号包裹的 502 处置不得被收下",
             '| 502 / 503 | echo "run \\"npx --yes skills find\\"" |'),
        ):
            check(_tag187a,
                  rows_with_502_and_find(
                      ["| 现象 | 处置 |", "| --- | --- |", _row187a]) == [],
                  "M80-02：`rows_with_502_and_find` 漏调 `_in_string_arg` -> "
                  "echo/print 的字符串参数冒充逐表不变式里的可执行处置（假绿）")
        for _tag187b, _row187b in (
            ("S187b1 表体里的真命令必须仍被收下（防过宽）",
             '| 502 / 503 | `npx --yes skills find "x"` |'),
            ("S187b2 echo 之后的真命令必须仍被收下（防过宽）",
             '| 502 / 503 | echo hi && npx --yes skills find "x" |'),
        ):
            check(_tag187b,
                  rows_with_502_and_find(
                      ["| 现象 | 处置 |", "| --- | --- |", _row187b]) != [],
                  "M80-02 防过宽：一刀切拒掉含 echo 的行会漏掉合法处置（假红）")
        check("S187c 502 处置写成 echo 字符串参数必须红逐表不变式（端到端）",
              named_hit(evaluate(_write_case(
                  tmp, _mut(ROW_FALLBACK,
                            'echo "npx --yes skills find \"code review\""')),
                  good_fs, good_reg, verbose=False)[0], EXPECT["inv"]),
              "M80-02 端到端：漏调 `_in_string_arg` -> 逐表不变式收下字符串参数（假绿）")
        check("S187d 同形状换成真命令必须全绿（防判据自伤）",
              not evaluate(_write_case(
                  tmp, _mut(ROW_FALLBACK,
                            '`npx --yes skills find "code review"`')),
                  good_fs, good_reg, verbose=False)[0],
              "对照也红说明这条判据红的是别的判据（自伤），不是 M80-02")


        # =================================================================
        # 第 78 轮补判据二：让两条「弱变异」（M78-03 / M78-04）变红。
        #
        # 弱变异 = 只改了内部数值、行为输出完全相同，整套自测照样全绿。
        # 这类守卫必须**直接断言被测函数的返回值**，不能只看最终判据结果 ——
        # dbg_r78k/r78l 探针实测：
        #   * M78-03 `_bq_peel_one('>\t```')`：基线 ('  ```', True) vs 变异 ('```', True)
        #     —— 剥完剩 2 列 vs 0 列，但 `_fence_close` / `_bq_depth` / `parse_tables`
        #     三个下游输出完全一致（都是闭合 / 深度 2 / 0 张表）。
        #   * M78-04 `_list_content_col('      - x', base=4)`：基线 (12, 'x') vs
        #     变异 (0, '      - x') —— 子列表内容列算对算错，`parse_tables` 与 `walk`
        #     的输出同样一致（都是 0 张表 / 同样 hidden 序列）。
        # =================================================================
        check("S185a `>\t` 剥完必须剩 2 列缩进（tab stop 扣掉 `>` 自身 1 列）",
              _bq_peel_one(">\t```") == ("  ```", True),
              "M78-03 弱变异：整颗 tab 被当 4 列 -> 剥完剩 0 列（下游输出相同，故必须直接断言）")
        check("S185b `>\t` 剥完的缩进列必须是 2",
              _indent_cols(_bq_peel_one(">\t```")[0]) == 2,
              "M78-03 弱变异：`_indent_cols` 结果差 2 列")
        check("S185c `> \t`（空格 + tab）的 tab 按列展开成 2 空格、不得当第二分隔符吃掉",
              _bq_peel_one("> \t```") == ("  ```", True),
              "M78-03 的守卫仍成立：把 tab 当第二分隔符会得到 0 空格；第 93 轮把期望"
              "从 `\\t``` ` 改为 `  ``` ` —— tab 从第 2 列起只前进 2 列，原样保留会让"
              " `_indent_cols` 从 0 列起算得 4，把合法围栏/表行判成缩进代码")
        check("S185d `      - x`（相对 base=4 缩进 2）是子列表，内容列必须是 12",
              _list_content_col("      - x", 4) == (12, "x"),
              "M78-04 弱变异：按绝对列 >=4 拒子容器 -> 返回 (0, 原行)（下游输出相同）")
        check("S185e `    - x`（相对 base=4 缩进 0）是子列表，内容列必须是 10",
              _list_content_col("    - x", 4) == (10, "x"),
              "M78-04 弱变异：子列表内容列算成 0")
        check("S185f `    - x`（base=0）是缩进代码，必须返回 (0, 原行)",
              _list_content_col("    - x", 0) == (0, "    - x"),
              "M78-04 反向：顶层 4 空格仍不得当列表项（防收得过头）")
        # =================================================================
        # 第 93 轮（agy 第 92 轮 A6 五形状 + grok H3 + probe_r93_tab 14 形状对拍）：
        # 制表符当列宽。core 口径：tab 一律按 4 列 tab stop **从它所在列**展开，
        # 不能从 0 列起算 —— `> \t` 里 tab 在第 2 列只前进 2 列，按 0 列算会得 4，
        # 于是合法表行/围栏被判成缩进代码（整表消失）；反之列表标记宽度按字符数算，
        # 会让子列表的填充宽度少算，把缩进代码误开成表。
        check("S203a `> \t|` 剥完必须恰好 2 列缩进",
              _bq_peel_one("> \t| A | B |") == ("  | A | B |", True),
              "A6-1：tab 从第 2 列起 → 2 列；按 0 列起算得 4 → 判成缩进代码")
        check("S203b `> \t|` 的缩进列必须是 2",
              _indent_cols(_bq_peel_one("> \t| A | B |")[0]) == 2,
              "与 S185b 的 `>\t` 并列：两个引用+tab 形状都要按列")
        check("S203c `\t| A | B |` 的绝对内容列是 4",
              _abs_content_col("\t| A | B |") == 4,
              "A6-2a：旧实现 lstrip(' ') 只认空格 → 返回 0，表行被当惰性续写")
        check("S203d ` \t-\t  |` 的列表填充按列算（内容列 10、剩余缩进 4）",
              _list_content_col(" \t-\t  | A | B |", 4) == (10, "    | A | B |"),
              "A6-3：旧实现 width/col 用 len() → 内容列 12、剩余 0，缩进代码被误开成表")
        check("S203e `\t> | A | B |` 必须能剥出深层引用",
              _deep_bq_span("\t> | A | B |", 0) is not None,
              "A6-5：旧实现 lstrip(' ') 只剥空格 → None，深层引用表整体丢失")
        check("S203f `    -     | A | B |`（父内容列 4 内填充 5）是缩进代码",
              _is_indented_code("    -     | A | B |", 4) is True,
              "A6-4：`_is_indented_code` 内部的 `_list_content_col` 必须传 base，"
              "否则 `_lead - 0 >= 4` 早退成「本行无标记」，整表误开")
        for _k, _txt, _want in (
            ("S203i `10. a` + ` \t- b` 后 4 空格表是缩进代码",
             "10. a\n \t- b\n    | A | B |\n    | - | - |\n", 0),
            ("S203j `10. outer` + ` \t-\t  ` 的填充按列算（缩进代码）",
             "10. outer\n \t-\t  | A | B |\n\t\t  | - | - |\n", 0),
            ("S203m 顶层 `\t| A | B |` 仍是缩进代码",
             "\t| A | B |\n\t| - | - |\n", 0),
        ):
            check(_k, len(parse_tables(_txt)[0]) == _want,
                  "第 93 轮 md 真值（markdown-it gfm-like 的 table_open 计数）对拍")

        # =================================================================
        # 第 94 轮（backlog 1/2 + 我方 24 形状矩阵逐条对拍 markdown-it 4.3.0）：
        # 列表项的 **lazy continuation** 口径。CommonMark 只对**段落**允许 lazy：
        #   段落还开着 → 顶格行是它的续行，列表项**不闭合**，后续缩进行仍归该项
        #                （项内 tab 续行因此能成表，B2/C1/C2/D2/L2/Q1 六形状）；
        #   段落已闭合 → 顶格行真的退出列表，后续 tab 行就是顶层缩进代码
        #                （S204i/j/l 三个反向边界，标题/分隔线/围栏各一条）。
        # 另一侧（S204b）：行首像表行、但 cur 里还凑不出表起点（分隔行在前）时，
        # 它仍是上面那个段落的续行，段落态不得清 —— 清了会让紧随的顶格三行被误判
        # 成顶层新表（md 真值 0 张 / 旧脚本 1 张）。
        for _k, _txt, _want in (
            ("S204h 2 空格续行仍属 lazy（比内容列浅不得成表）",
             "1. item\n| 1 | 2 |\n  | 1 | 2 |\n  | --- | --- |\n", 0),
            ("S204i 顶格标题关列表项（其后 tab 行是缩进代码）",
             "1. item\n# head\n\t| 1 | 2 |\n\t| --- | --- |\n", 0),
            ("S204j 顶格分隔线关列表项（其后 tab 行是缩进代码）",
             "1. item\n---\n\t| 1 | 2 |\n\t| --- | --- |\n", 0),
            ("S204k 顶格围栏关列表项（围栏内表行不得成表）",
             "1. item\n```\n\t| 1 | 2 |\n```\n", 0),
        ):
            check(_k, len(parse_tables(_txt)[0]) == _want,
                  "第 94 轮 md 真值（markdown-it gfm-like 的 table_open 计数）对拍；"
                  "本组同时保证 `_ctx_step(keep_lazy=...)` 与「表行不清段落态」两个守卫"
                  "各自有独立反例（S204a/h 与 S204b）")
        check("S204m `_starts_block_any` 只认块级起始构造（表行/普通段落不算）",
              all(_starts_block_any(_x) for _x in
                  ("# h", "---", "- x", "1. x", "```", "~~~", "<div>", "<!-- c"))
              and not any(_starts_block_any(_x) for _x in
                          ("| A | B |", "plain text", "\t| A | B |")),
              "第 94 轮：列表项的 lazy 判据就靠这张表；把表行算成块级起始构造会让 S204a "
              "重回假绿，漏掉围栏/HTML 会让 S204i/l 反向漏放")

        # -----------------------------------------------------------------
        # 第 94 轮（markdown-it rules_block/table.py 的 silent 分支 + list 规则实测）：
        # 「lazy 行 + 下一行在项内是分隔行」会让段落**在 lazy 行**就终止、列表项随之
        # 结束（项内再放不下块），余下行按顶层解析 —— 顶层那颗缩进 4 的分隔行是缩进
        # 代码，于是 0 张表。反之下一行不是分隔行时，lazy 行照旧被吞进段落、项内表
        # 继续成立（S205b）。两个方向各配正例，另配「两行同在顶层不得触发」与
        # 「缩进 1..base-1 的行也关项」两个边界。
        for _k, _txt, _want in (
            ("S205a lazy 表头 + 项内分隔行：项当场结束、顶层成缩进代码（0 张）",
             "1. item\n| 1 | 2 |\n\t| --- | --- |\n\t| --- | --- |\n", 0),
            ("S205a2 同上但只有一个项内分隔行", 
             "1. item\n| 1 | 2 |\n\t| --- | --- |\n", 0),
            ("S205c 项结束后，顶层两颗同缩进分隔行自成一张表",
             "1. item\n| --- | --- |\n\t| --- | --- |\n| --- | --- |\n| --- | --- |\n", 1),
            ("S205e 缩进 1..base-1 的行同样关列表项（0 张）",
             "1. item\n\n  | 1 | 2 |\n\t| --- | --- |\n", 0),
            ("S205e2 同上（`10.` 内容列 4）",
             "10. item\n\n  | 1 | 2 |\n\t| --- | --- |\n", 0),
            ("S205f 项内两行比内容列浅：仍是 lazy、不成表",
             "1. item\n| 1 | 2 |\n  | 1 | 2 |\n  | --- | --- |\n", 0),
            ("S205g 无序项同样适用 lazy 表头规则（0 张）",
             "- item\n| a | b |\n\t| --- | --- |\n", 0),
        ):
            check(_k, len(parse_tables(_txt)[0]) == _want,
                  "第 94 轮 md 真值（markdown-it 4.3.0 gfm-like 的 table_open 计数）对拍；"
                  "S205a/e 与 S205b/d 分别是「项关闭」与「项内继续」两个方向的隔离反例")

        # =================================================================
        # 第 95 轮（backlog 1/2 收尾；probe_r95a-e 逐形状对拍 markdown-it 4.3.0）：
        # hidden 行（整行注释 / 围栏分隔行）与「表头缩进 1..3」两类容器判定。
        #   * 顶格注释是 **html_block**，它会打断段落并让列表项结束 —— 项内 tab 行
        #     随即掉成顶层缩进代码（0 张表）；注释若缩进 >= 内容列则在项内，项不结束。
        #   * hidden 行即使没退出列表项，段落也已闭合：其后的顶格表行不得被 lazy
        #     守卫当成续行吞掉（`- item` + 缩进 2 注释 + 顶格两行 → md 1 张）。
        #   * 表头缩进 1..3 + 顶格分隔行仍是同一张表（markdown-it 只要求分隔行不比
        #     容器基准浅）；旧实现见「顶格行跟缩进行」就 flush，表被切没。
        for _k, _txt, _want in (
            ("S206a 顶格注释打断段落：列表项结束、项内 tab 行成缩进代码（0 张）",
             "1. item\n<!-- c -->\n\t| 1 | 2 |\n\t| --- | --- |\n", 0),
            ("S206b 顶格多行注释同样让项结束（0 张）",
             "1. item\n<!--\nc\n-->\n\t| 1 | 2 |\n\t| --- | --- |\n", 0),
            ("S206d 缩进 2 的项内注释结束后，顶格两行在顶层成表（1 张）",
             "- item\n  <!-- c -->\n| 1 | 2 |\n| --- | --- |\n", 1),
            ("S206e 顶格注释后 4 空格表行属顶层缩进代码（0 张）",
             "10. 决策\n<!-- 注释 -->\n    | 503 | 换通道 |\n", 0),
        ):
            check(_k, len(parse_tables(_txt)[0]) == _want,
                  "第 95 轮 md 真值（markdown-it 4.3.0 gfm-like 的 table_open 计数）对拍；"
                  "S206a/b 与 S206c 是「顶格注释关项」与「项内注释不关项」的隔离反例")
        check("S206i 顶格注释后 `walk` 必须把原始行带给下游（否则容器判据拿不到缩进）",
              [(_r, _h) for _i, _r, _f, _h in walk("1. item\n<!-- c -->\n")] [1]
              == ("<!-- c -->", True),
              "hidden 记录给 `\"\"` -> parse_tables 的 hidden 分支判不出「顶格块级起始」，"
              "项不结束（第 95 轮修的就是这条；块内续行仍须给 `\"\"` 防注释正文泄漏）")
        check("S206j 注释块**续行**的 raw 仍必须是空串（防注释正文泄漏成可见文本）",
              all(_r == "" for _i, _r, _f, _h in walk("<!--\nc\n-->\n") if _i >= 1),
              "续行带原文 -> 下游可能把注释正文当可见文本（S154h/S157k 一族的红线）")

        # =================================================================
        # 第 89 轮（codex 第 4 轮报，probe_r89 逐条独立复现）：evaluate() 的 5 处
        # 假绿 / 假红缺口。每条缺口只由一处守卫修复，因此各自配一条**隔离**用例。
        # =================================================================
        check("S196a 单引号包住的可执行名 `& 'skillnet.exe' search` 必须判同源",
              named_hit(run_text(_mut(
                  INSTALL, INSTALL + "\n备用：& 'skillnet.exe' search \"x\"\n")),
                  EXPECT["same"]),
              "F1a：闭合引号挡住 `_SO_OPTS` 的空白要求 -> 同源命令整条漏判")
        check("S196b 双引号包住的可执行名 `\"skillnet\" search` 必须判同源",
              named_hit(run_text(_mut(
                  INSTALL, INSTALL + "\n备用：\"skillnet\" search \"x\"\n")),
                  EXPECT["same"]),
              "F1b：同上（双引号形态）")
        check("S196c 决策表处置写成 `echo npx …` 必须判无有效处置",
              named_hit(run_text(_mut(ROW_FALLBACK, 'echo npx --yes skills find "x"')),
                        EXPECT["502"]),
              "F2b：echo 的**裸参数**不是可执行处置（`_in_string_arg` 只管引号串）")
        _ROW89 = "| **502 / 503 / 连接失败**（上游整体挂） | " + ROW_FALLBACK + " |"
        check("S196d 同一张表里另起一行「503 → 继续原地重试」必须判红",
              named_hit(run_text(_mut(
                  _ROW89, _ROW89 + "\n| 503 | 等待上游恢复，继续原地重试 |")),
                  EXPECT["row502"]),
              "F3a：旧判据只要求表里**存在**一条满足的行，矛盾处置被掩护")
        check("S196e 502 标签落在超出表头列数的第三格时不得算「写明 502」",
              rows_with_502_and_find(
                  ["| 现象 | 处置 |", "| --- | --- |",
                   '| **立刻换通道** npx --yes skills find "x" | 上游整体挂 | 502 |']) == [],
              "F3b：标签在渲染时被丢弃的列里，读者看不到 502，旧实现照样计为满足")
        check("S196f find-skills 文档里只有被注释掉的命令必须判无用法",
              named_hit(run_text(
                  BASE_GOOD, fs_text='```bash\n# npx --yes skills find "x"\n```\n'),
                  EXPECT["fs_yes"]),
              "F4a：围栏里的 shell 注释不是「这样运行」，与判据 2 口径不对称")
        check("S196g 专段围栏里的 `# skillnet search` 不得判同源（防假红）",
              not named_hit(run_text(_mut(FENCE_CMD, '# skillnet search "x"')), EXPECT["same"]),
              "F4b：同一条「注释不是命令」的口径必须两边一致")
        check("S196h `install-skill` 只作为词形出现（描述）必须判无纳管提醒",
              named_hit(run_text(_mut(INSTALL, "`install-skill` 是一个子命令名。\n")),
                        EXPECT["install"]),
              "F5：判据要的是「照着能跑」，不是「词出现过」")
        check("S196i `echo hi && npx … find` 仍必须算可执行处置（防过宽）",
              _row_fallback_ok('| 502 / 503 | echo hi && npx --yes skills find "x" |'),
              "F2 修过头：一刀切拒掉含打印词的行会漏掉合法处置（S187b2/S179w 是正文侧对照）")
        check("S196j 引号同源必须仍被 `_descriptive` 豁免（防修 F1 时打穿 B12/NEW-14）",
              _descriptive('`skillnet search "code review"` 的两种模式打同一个上游。',
                           SAME_ORIGIN_RE.search(
                               '`skillnet search "code review"` 的两种模式打同一个上游。')),
              "吞掉开引号会让所有行内代码里的描述性引用判成非描述（S3e/S144a-d 会红）")

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    total = len(PASS) + len(FAIL)
    print("RESULT: %s (%d/%d)" % ("ALL_PASS" if not FAIL else "HAS_FAIL",
                                  len(PASS), total))
    return 1 if FAIL else 0


def _write_case(tmp: pathlib.Path, text: str) -> pathlib.Path:
    p = tmp / "skillnet_case.md"
    p.write_text(text, encoding="utf-8")
    return p


def main() -> int:
    if "--selftest" in sys.argv:
        return run_selftest()
    fails, _ = evaluate(SKILLNET, FIND_SKILLS, REGISTRY, verbose=True)
    print()
    total = len(PASS) + len(FAIL)
    print("RESULT: %s (%d/%d)" % ("ALL_PASS" if not FAIL else "HAS_FAIL",
                                  len(PASS), total))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
