# coding: utf-8
"""与 markdown-it 对拍：路线 A 的可执行契约。

契约两条：
  ① **静默漏过必须为 0** —— md 切出表、我方 parse_tables 切出 0 张、且守卫全空。
     这是「决策表静默消失」的唯一形态，出现任何一条即失败。
  ② **幽灵表必须被报出** —— md 0 张、我方却切出 >=1 张、且守卫全空。第 129 轮
     agy 复核暴露的缺口：原脚本对 `n_md == 0 and n_our >= 1 and n_fire == 0`
     完全不计（既非 silent 也非 over），幻觉表就这么漏过去了。它比漏切更危险：
     读者会照着一张渲染结果里根本不存在的表行动。
  ③ **误报加表（noise）与误报（over）都要记账** —— noise 是「md 有我方也切对了、
     守卫却报警」（守卫在哭着狼），over 是「md 无表但守卫报」（路线 A 接受）。
  ④ 四类一律**按名字**记账，不按数量：数量相等会掩盖「修了一个、坏了另一个」。
     清单只能缩小——缩小后要人工从 KNOWN_* 删除，否则本脚本打印 NOTE 提示。

真值工具是 markdown_it 4.3.0（与 _test_discovery_fallback.py 一致）：
`MarkdownIt("commonmark").enable("table")`。它只用于对拍，不进生产代码。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import _doc_tables as dt  # noqa: E402

try:
    from markdown_it import MarkdownIt
except ImportError:  # 没有真值工具时跳过，但**必须用非零退出码**
    # 第 154 轮改：原先是 sys.exit(0)，CI 只看退出码时会把「一条对拍都没跑」
    # 当成通过（假绿）。3 = 「因缺可选依赖未执行」，与 1 = 「跑了但有失败」区分。
    print("SKIP: 缺 markdown_it，无法对拍（pip install markdown-it-py）；退出码 3 = 未执行")
    sys.exit(3)

md = MarkdownIt("commonmark").enable("table")
GUARDS = {
    "nest": dt.nested_table_lines,
    "html": dt.html_leading_lines,
    "miss": dt.missing_leading_pipe_lines,
    "lazy": dt.lazy_table_lines,
    "unclosed": dt.unclosed_html_block_lines,
    # 第 6 个守卫此前一直没接进来：今天没有只由它命中的形状（接上后零改判），
    # 但一旦有，「守卫全空」就是假话——判据会把它判成 silent/ghost 而它其实报了。
    "bare": dt.bare_sep_table_lines,
}

# 守卫清单以生产门禁实际调用为准（_test_discovery_fallback.py 逐个调这六个）。
# 少接一个就等于对拍比生产门禁宽松，是"判据比实现更好说话"的典型漏法，
# 所以在这里钉死，删掉任何一个立刻红。
_GUARD_NAMES = {"nested_table_lines", "html_leading_lines", "missing_leading_pipe_lines",
                "lazy_table_lines", "unclosed_html_block_lines", "bare_sep_table_lines"}
if set(fn.__name__ for fn in GUARDS.values()) != _GUARD_NAMES:
    raise SystemExit("GUARDS 接线不全：%s" % sorted(_GUARD_NAMES ^ set(
        fn.__name__ for fn in GUARDS.values())))

# 路线 A 的四类已知缺口（第 129 轮 agy 复核固化）。全部按名字记账，
# 只允许缩小；新增即失败。缩小后人工删除条目，脚本会打印 NOTE 提醒。
#
# 为什么 over 里既有中文名又有 F*：中文名是第 103-128 轮就登记在册的
# 「缩进代码/项内真表逐字同形」形状（容器状态机是被否掉的路线 B，故一律
# 报出，用户侧把样例放进围栏即可豁免）；F18*/F19b 是第 129 轮新发现的同类。
KNOWN_SILENT = frozenset([
    # 第 145 轮 agy 复核新报的同族静默（md=1 / 我方 0 / 六守卫全空）。这两条要判
    # 「上方是不是活跃段落」：`> - a` + `>   =` 是引用内列表项里的 Setext 标题，
    # `> a` + `>     b` + `> =` 是缩进续行不能打断段落、下划线给整段加标题 ——
    # 都需要跨行状态，本轮未修，修好后必须从这里删除（该清单只许缩小）。
])
# 第 130 轮的改动①（Type 1 块随容器退出而结束）修好 F1a/F1b/F2a/F2b，第 131 轮实测
# 又顺带修好 R131g（`p` + `2. <pre>` 后接顶格注释）。这一条保留。
#
# 同一轮的改动②（把「非 1 起始有序列表不得打断段落」直接挂到列表上下文更新处）当场撤回：
# 第 131 轮 A/B 实测它修好 F3a/F3b 两条幽灵表，却让 5 个形状变坏（R131a/R131c/R131d/
# R131e/R131f），其中 R131d/R131e/R131f 是**静默漏表**。根因：那种写法只有布尔
# `para_open`，分不清「段落在顶层」与「段落开在内层项/引用里」，后者第 0 列标记本就该
# 开新列表。
#
# 第 139 轮按「段落所属容器」这一维重做了这道闸，F3a/F3b/R131a 三条幽灵表全部修好，
# 五条护栏原样保持：闸只认「段落开着 + 无活跃列表列 + 段落不属于引用 + 上一可见行不是
# Setext 下划线」四条件同时成立（`_doc_tables._list_marker_is_para_cont`）。同时把
# 「列表标记同行的 `<pre>`」也挂到同一判据上（R131g：段落续行里的 `<pre>` 是行内 HTML，
# 不许开 Type 1 块）。故三条已从 KNOWN_GHOST 移出、留在主矩阵里当护栏：若有人撤掉闸，
# 它们会立刻变成「新增 ghost」判 FAIL。
KNOWN_GHOST = frozenset([
    'R149a',
    'R149b',
    'R149c',
    'R149d',
    'R149h',
    'F4a',
    'F4b',
    'F4c',
    'F5a',
    'F5b',
    'F5c',
    'F6a',
    'F6b',
    'F7a',
    'F7b',
    'F8a',
    'F8b',
    'F9a',
    'F9b',
    'F9c',
    'F9d',
    'F9e',
    'F9f',
    # 第 145 轮：`> q` + `>     ===`（`>` 后 5 个空格 = 4 列缩进代码，md 里不是
    # Setext 下划线，紧随的三行块只是引用段落）——我方仍切出 1 张幽灵表。它紧贴
    # 本轮放宽的 3 列边界，留在这里锁住「不许再多吃一格空格」。
])
KNOWN_NOISE = frozenset([
    'R149j',
    'F14c',
    'F15a',
    'F15b',
    'F16a',
    'F16b',
    'F16d',
    'F16e',
    'F16f',
    'F16g',
    'F16h',
    'F16i',
    'F16j',
    'F17a',
    'F17b',
    'F17c',
    'F17d',
    'F17e',
    'F17f',
    'F17g',
    'F17h',
    'F17i',
    'F17j',
    'F17k',
    'F19a',
    # 第 134 轮：以下形状的表已能被正确切出（md=1 our=1），但 lazy/html
    # 守卫仍误报成「疑似被吞的表」。误报是次一级缺陷（不同于静默漏过），
    # 记入基线待下一轮收敛守卫；F15d/F15f 是本轮改动带出的新误报。
    'F15d',
    'F15f',
    'R134f',
    'R134g',
    'R134h',
    'R134i',
])
KNOWN_OVER = frozenset([
    'R149i',
    '顶层 4 空格缩进',
    '列表后顶格表',
    '列表项内 1 空格',
    '列表项内 8 空格',
    '有序列表 3 空格',
    '顶格 4 空格引用',
    '引用内非表文本',
    '行首 div',
    '项内代码块再引用',
    'F18d',
    'F18e',
    'F19b',
])

R138_CASES = [
    ('R138-type6-sibling', '- <div>\n- next\n  | a |\n  | --- |\n'),
    ('R138-agy-1', '10. item\n    <pre>\n    ```\n    </pre>\n    | a | b |\n    | --- | --- |\n'),
    ('R138-agy-2', '- <div>\n  ```\n\n  | a | b |\n  | --- | --- |\n'),
    ('R138-agy-3', '- <!--\n  ```\n  -->\n  | a |\n  | --- |\n'),
    ('R138-agy-4', '- a\n  1. sub\n     ```\n  | a | b |\n  | --- | --- |\n'),
    ('R138-agy-5', '> a\n> 2.\n> <span>\n> a | b\n> --- | ---\n'),
    ('R138-agy-6', '> a\n>     b\n> <span>\n> | a |\n> ---\n'),
    ('R138-agy-8', '- > q\n  > <span>\n  > | a |\n  > | --- |\n'),
    ('R138-agy-9', '> - item\n>   <?\n> a | b\n> --- | ---\n'),
    ('R138-agy-10', '> q\n> ===\n| not |\n| a | b |\n| --- | --- |\n'),
    ('R138-c3', '- > <pre>\n  > </pre>\n  > | a |\n  > --\n  > | c |\n'),
]


# 第 141 轮：自闭合注释（`<!-->` / `<!--->`）之后接项内围栏。
# 修复前是**静默漏表**：markdown-it 把 `<!-->` 当独立 HTML 块、打断上方段落，
# 于是 `2. item` 会真的开列表、项内围栏的基准是内容列 3；而我们把该行当普通
# 文本、段落态没清，非 1 起始有序项被判成段落续行 → 列表不开 → 围栏基准算成 0
# → 围栏一路吞到 EOF，把项后那张真表整张漏掉（md=1 / 我方 0 / 六守卫全空）。
# 修法见 `_doc_tables._masked_lines` 里「自闭合注释清段落态」那一处。
R141_CASES = [
    ('R141a', 'p\n<!-->\n2. item\n   ```\n| a | b |\n| --- | --- |\n'),
    ('R141b', 'p\n<!--->\n2. item\n   ```\n| a | b |\n| --- | --- |\n'),
]
# 第 143 轮固化（codex + agy 双复核报出、我逐条按 markdown-it 4.3.0 复现）：
# ① 同行闭合注释 `<!-- ok -->` / `<!-- c -->` 是独立 HTML 块，必须清段落态，否则
#    其后的非 1 起始有序项被判段落续行、项内围栏基准算成 0 → 项后真表整张漏掉
#    （8 条，md=1 / 我方 0 / 六守卫全空）；
# ② 引用块内的 Setext 下划线（`> ===`）会闭合引用内标题，紧随的顶格表是真表，
#    断首重试必须放行——原例外只认「文档开头/空行后的单层引用」（3 条静默）；
# ③ 深缩进的 `<!-->` / `<!-- c -->`（≥ 内容列+4）在 CommonMark 里是**段落续行**，
#    只屏蔽、不清段落态；无条件清理会把项内围栏的 floor 打成 0 → 吞到 EOF
#    （agy 报出、我按 pre141/r142snap/current 三分位归因确认后修）。
R143_CASES = [
    ('R143a', 'p\n<!-- ok -->\n2. item\n   ```\n| a | b |\n| --- | --- |\n'),
    ('R143b', '- lead\n<!-- ok -->\n2. item\n   ```\n| lead |\n| a | b |\n| --- | --- |\n'),
    ('R143c', 'p\n<!-- ok -->\n2. item\n   ```\n\n| a | b |\n| --- | --- |\n'),
    ('R143d', '- item\n      <!-->\nz\n  ```\n| a | b |\n| --- | --- |\n'),
    ('R143e', '- item\n      <!-- c -->\nz\n  ```\n| a | b |\n| --- | --- |\n'),
    ('R143f', 'p\n> q\n> ===\n| lead |\n| a | b |\n| --- | --- |\n'),
    ('R143g', '> a\n> b\n> ===\n| lead |\n| a | b |\n| --- | --- |\n'),
    ('R143h', '> > q\n> > ===\n| lead |\n| a | b |\n| --- | --- |\n'),
]
R144_CASES = [
    # 第 144 轮：嵌套列表标记 + 引用里的省略行首竖线表（`- - > a|` + `    > --`）。
    # 修复前 md=1 / 我方 0 / 六守卫全空 = 静默漏过；a/b 必须被 nested 守卫报出，
    # c/d/e 是同一族的 md=0 形状（两列 setext、无引用的 setext），必须保持零误报。
    ('R144a', '- - > a|\n    > --\n'),
    ('R144b', '- - > | a |\n    > | --- |\n'),
    ('R144c', '- - a | b\n    > ---\n'),
    ('R144d', '- - > a | b\n    > ---\n'),
    ('R144e', '- - a|\n    > --\n'),
    # 引用内 Setext 下划线的三处漏判（第 144 轮 codex 复核：md=1 / 我方 0 / 六守卫全空）：
    # 下划线与 `>` 之间夹空白、以及「首字符是 < 或 [ 就算块起始」的粗判。
    ('R144f', '> q\n>  ===\n|x\n|a\n|-\n'),
    ('R144g', '> <3\n> ===\n|x\n|a\n|-\n'),
    ('R144h', '> [x]\n> ===\n|x\n|a\n|-\n'),
    ('R144i', '> >```\n|x\n|a\n|-\n'),
]

# 第 145 轮：`_quote_depth_leaf` 的「标记空白只吃一个 + TAB 按 4 列制表位展开」。
# 原来既不展 TAB、又在「≥2 个空格」时不吃标记空白，叶子缩进被算大 1~2 列，
# `>\t===` / `>    ===` 被当成缩进代码 → Setext 谓词 False → 断首重试被禁 →
# 紧随的三行块（`|x` / `|a` / `|-`）整张静默丢失（六条实测 md=1 / 我方 0 / 守卫全空）。
R145_CASES = [
    ('R145a', '> q\n>\t===\n|x\n|a\n|-\n'),          # TAB 当下划线与 `>` 的空白
    ('R145b', '>\t> q\n> > ===\n|x\n|a\n|-\n'),      # 一层标记后 TAB + 二层引用
    ('R145c', '> \t> q\n> > ===\n|x\n|a\n|-\n'),     # 空格作标记空白后接 TAB
    ('R145d', '>    > q\n> > ===\n|x\n|a\n|-\n'),    # 4 空格只吃 1，余 3 列仍算引用
    ('R145e', '> q\n>    ===\n|x\n|a\n|-\n'),        # 4 空格下划线（余 3 列，非代码）
    ('R145f', '> q\n>\t--\n|x\n|a\n|-\n'),           # TAB + `--`（Setext h2）
    ('R145g', '> q\n>     ===\n|x\n|a\n|-\n'),       # 反面：5 空格=4 列缩进代码
    # 第 145 轮 agy 复核按「最小静默复现串」另报的 5 条同族形状，根因都不在
    # `_quote_depth_leaf` 的空白口径上。已修 3 条：Setext 下划线必须全 `=` 或
    # 全 `-`（`-=` 混排不是下划线）、`<!` 后必须跟 ASCII 字母（`<!-` 不是 Type 4）、
    # 链接引用定义要有非空标签与目的（`[ ]:` / `[a]: b c` 都不是）。剩
    # `R145k`/`R145l` 曾因需要「上方是不是活跃段落」的跨行状态登记在 KNOWN_SILENT，
    # 第 146 轮由 `_quote_para_open`（同深度回扫）修好并已从该清单删除。
    ('R145h', '> -=\n> =\n|x\n|a\n|-\n'),
    ('R145i', '> <!-\n> =\n|x\n|a\n|-\n'),
    ('R145j', '> [ ]:\n> =\n|x\n|a\n|-\n'),
    ('R145k', '> - a\n>   =\n|x\n|a\n|-\n'),
    ('R145l', '> a\n>     b\n> =\n|x\n|a\n|-\n'),
    # 9 条**护栏**（agy 第 145 轮实测：把 `_quote_depth_leaf` 改成严格口径会让它们
    # 从 ok 退化成幽灵表）。它们必须保持 md=0 / our=0：谁再把这口径往
    # `_prev_opens_lazy_container` 或 `_quote_setext_above` 之外的调用链上扩，
    # 这里立刻变红。`>    >     ``` ` 是「缩进代码不能打断段落」、`> [x]: /u` +
    # `"t"` 是「链接引用定义的第二行」。
    ('R145m', '>    > q\n>    >     ```\n|x\n|a\n|-\n'),
    ('R145n', '>\t> q\n>\t>     ```\n|x\n|a\n|-\n'),
    ('R145o', '> \t> q\n> \t>     # h\n|x\n|a\n|-\n'),
    ('R145p', '>    > q\n>    >     ---\n|x\n|a\n|-\n'),
    ('R145q', '>    > q\n>    >     <!--\n|x\n|a\n|-\n'),
    ('R145r', '> <!--\n> -->\n>\t===\n|x\n|a\n|-\n'),
    ('R145s', '> <?\n> ?>\n>\t===\n|x\n|a\n|-\n'),
    ('R145t', '> <pre>\n> a</pre>\n>    ===\n|x\n|a\n|-\n'),
    ('R145u', '> [x]: /u\n> "t"\n>\t===\n|x\n|a\n|-\n'),
    # 引用内 HTML 块（Type 4/5）开块之后，下划线行本身不是段落：紧随的顶格表是
    # 真表，但闸只看到「上一行是 `=`」就判成活跃段落 —— 需要跨行状态才能修。
    ('R145v', '> <!DOCTYPE x\n> =\n|x\n|a\n|-\n'),
    ('R145w', '> <![CDATA[\n> =\n|x\n|a\n|-\n'),
    # 第 145 轮 grok 静态评审报「三条拒绝会误杀合法 Setext」，实测全部是真的
    # （md=1 / 我方 0 / 守卫全空）。拒绝对了 G2 族，但这几种「闭合符只是段落文字」
    # 的形状必须放行；判据是「对应块真的开着」——扫描时必须跳过上一行本身，
    # 否则 `> <!--` + `> -->` 会被判成「已闭合」而反过来放过 G2 族。
    ('R145x', '> -->\n> ===\n|x\n|a\n|-\n'),
    ('R145y', '> ?>\n> ===\n|x\n|a\n|-\n'),
    ('R145z', '> a </ b\n> ===\n|x\n|a\n|-\n'),
    ('R146a', '> a</pre>\n> ===\n|x\n|a\n|-\n'),
    ('R146b', '> [x]: /u "done"\n> "para"\n> ===\n|x\n|a\n|-\n'),
    ('R146c', '> [x]: /url\n> "title" extra\n> ===\n|x\n|a\n|-\n'),
    # 反面：`[x]:` 只写标签时下一行整行就是它的目的地址，`===` 不是下划线，
    # 顶格表是那段文字的懒续写（md=0）。这条锁住「标签式 LRD」不许漏。
    ('R146d', '> [x]:\n> "t"\n> ===\n|x\n|a\n|-\n'),
    # 第 146 轮：`_quote_para_open` 收窄后，「下划线上方一行」这一族逐形状钉住。
    # A146b/c 必须 md=0（表行是段落懒续写）。
    # A146e/f（`> ``` ` / `> ===` 作下划线上方）是**既有缺口**、本轮未修：md=1 而
    # 我方 0，但 G5 会报「第 3 行起第 2 行不是分隔行」，因此不进 silent 桶（silent
    # 的定义是守卫全空），只作为误报存在。两条保留在矩阵里当护栏，修的时候把它们
    # 移进正向断言。
    # 「空白行 / 分隔线」两条会触发守卫误报（over 桶），改在 _test_doc_tables 里
    # 只断言「不得切出表」，不进 over 预算。
    ('A146b', '> - a\n> =\n|x\n|a\n|-\n'),
    ('A146c', '> - \n> =\n|x\n|a\n|-\n'),
    ('A146e', '> ```\n> =\n|x\n|a\n|-\n'),
    ('A146f', '> ===\n> =\n|x\n|a\n|-\n'),
    # `>` + TAB + 空格 + `===`：md 里仍是 Setext 下划线（实测 md=1），
    # 锁住「TAB 也算标记空白」这一侧，防止把 eat_ws 收回去。
    ('R146e', '> q\n>\t ===\n|x\n|a\n|-\n'),
]

# === 第 149 轮 codex 复核（4,979 个去重形状）固化的边界形状 ===
# 上一轮 260 形状网格只有「围栏开启行」，从未生成「围栏成对闭合 / 非 1 起始有序项 /
# 缩进 4 列的伪围栏」，于是三条改动各造出 67 / 18 个幽灵表而网格全绿。这批形状就是
# 补上那一维。第 151 轮口径变更后：R149a–R149d 退回「只认围栏形态、不判开闭」，
# 因此这 4 条是**已知幽灵**（进 KNOWN_GHOST，代价换回 11 类六守卫全空静默）；
# R149g（未闭合档）仍与真值一致；R149h 是既有幽灵。
R149_CASES = [
    # 围栏**成对闭合**后 `=` 开新段落，顶格表被懒续写吞掉（md=0）。
    ('R149a', '> ```\n> ```\n> =\n|x\n|a\n|-\n'),
    ('R149b', '> > ```\n> > ```\n> > =\n|x\n|a\n|-\n'),
    ('R149c', '>\t```\n>\t```\n>\t=\n|x\n|a\n|-\n'),
    # 引用内缩进 ≥4 的伪围栏是缩进代码，不是围栏开启行（md=0）。
    ('R149d', '>\n>     ```\n> =\n|x\n|a\n|-\n'),
    # 附注：`> p` + `> 2.`（起始号 2）与 `> p` + `> 01.` 都不适合当本文件的正向
    # 用例——前者 md=0/我方 0 但 G4 会报懒续写（属 over 桶口径），后者 md=0/我方 1
    # 是**新发现的既有缺陷**（空有序项之后顶格表被吞，机制未定），已记入债务清单
    # 而未在此钉住。保住「围栏开闭」这一维即可，避免把未查清的行为写进对拍。
    # 对照：未闭合围栏后 `=` 落在围栏内容里、无段落，顶格表是真表（md=1）。
    ('R149g', '> ```\n> =\n|x\n|a\n|-\n'),
    # 空有序项的两向（第 151 轮）：有段落 → 段落续行（md=0）；无段落 → 开空列表（md=1）。
    ('R149i', '> p\n> 01.\n|x\n|a\n|-\n'),
    ('R149j', '> 01.\n|x\n|a\n|-\n'),
    # 既有幽灵（与本轮无关）：围栏成对 + 单列表，md=0 而我方切 1 张。
    ('R149h', '> ```\n> ```\n> =\n|a\n|-\n'),
]

CASES = R138_CASES + R141_CASES + R143_CASES + R144_CASES + R145_CASES + R149_CASES + [
    # === 第 129 轮 agy F1–F19 复核固化的 69 个形状（勿删，见 KNOWN_* 清单）===
    ('F1a', '- <pre>\n <!--\n| a | b |\n| --- | --- |\n'),
    ('F1b', '10. <pre>\n   <!--\n| a | b |\n| --- | --- |\n'),
    ('F2a', '- <pre>\n ```\n| a | b |\n| --- | --- |\n'),
    ('F2b', '- <pre>\n ~~~\n| a | b |\n| --- | --- |\n'),
    ('F3a', 'para\n2. item\n   <!--\n| a | b |\n| --- | --- |\n'),
    ('F3b', 'para\n2. item\n   ```\n| a | b |\n| --- | --- |\n'),
    ('F4a', 'para\n===\n2. item\n| a | b |\n| --- | --- |\n'),
    ('F4b', '<!-->\n2. item\n| a | b |\n| --- | --- |\n'),
    ('F4c', '<!--\nc\n-->\n2. item\n| a | b |\n| --- | --- |\n'),
    ('F5a', '-     item\n  z\n| a | b |\n| --- | --- |\n'),
    ('F5b', '-     item\n2. item\n| a | b |\n| --- | --- |\n'),
    ('F5c', '-     item\n    > q\n| a | b |\n| --- | --- |\n'),
    ('F6a', '- item\n  ```\n  c\n  ```\n  z\n| a | b |\n| --- | --- |\n'),
    ('F6b', '1.\n   ~~~\n   ~~~\n   z\n| a | b |\n| --- | --- |\n'),
    ('F7a', '- item\n  ---\n   z\n| a | b |\n| --- | --- |\n'),
    ('F7b', '- item\n  ---\n    z\n| a | b |\n| --- | --- |\n'),
    ('F8a', '-\n    -->\n| a | b |\n| --- | --- |\n'),
    ('F8b', '- item\n  <!-- c -->\n  -->\n| a | b |\n| --- | --- |\n'),
    ('F9a', '> > q\n> ===\n| a | b |\n| --- | --- |\n'),
    ('F9b', '> q\n> > ===\n| a | b |\n| --- | --- |\n'),
    ('F9c', '>     q\n> ===\n| a | b |\n| --- | --- |\n'),
    ('F9d', '> -\n> ===\n| a | b |\n| --- | --- |\n'),
    ('F9e', '>\n    > q\n| a | b |\n| --- | --- |\n'),
    ('F9f', '- item\n> q\n    <!--\n| a | b |\n| --- | --- |\n'),
    ('F10a', '1. item\n  ===\n   <!--\n| a | b |\n| --- | --- |\n'),
    ('F10b', '1. item\n  z\n   <!--\n| a | b |\n| --- | --- |\n'),
    ('F11a', '- item\n  <!--\n> | a | b |\n> | --- | --- |\n'),
    ('F12a', '> > q\n> <span>\n> > | a | b |\n> > | --- | --- |\n'),
    ('F12b', '> > q\n> </pre>\n> > | a | b |\n> > | --- | --- |\n'),
    ('F13a', '- item\n  ```\n      ```\n  ```\n  | a | b |\n  | --- | --- |\n'),
    ('F13b', '- item\n   ```\n  x\n  ```\n  | a | b |\n  | --- | --- |\n'),
    ('F13c', '- item\n```x```\n  ```\n| a | b |\n| --- | --- |\n'),
    ('F14a', '<precursor\n| a | b |\n| --- | --- |\n'),
    ('F14b', '<scriptx\n| a | b |\n| --- | --- |\n'),
    ('F14c', '<precursor> x\n| a | b |\n| --- | --- |\n'),
    ('F15a', '<span>x\n| a | b |\n| --- | --- |\n'),
    ('F15b', '<pre>x</pre>\n| a | b |\n| --- | --- |\n'),
    ('F15c', '\xa0\n<span>\n| a | b |\n| --- | --- |\n'),
    ('F15d', '- item\n  <div>\n| a | b |\n| --- | --- |\n'),
    ('F15e', '- item\n  <?php\n| a | b |\n| --- | --- |\n'),
    ('F15f', '- item\n  <div>\n  z\n| a | b |\n| --- | --- |\n'),
    ('F16a', '- <pre>\n  foo\n| a | b |\n| --- | --- |\n'),
    ('F16b', '10. <pre>\n    foo\n| a | b |\n| --- | --- |\n'),
    ('F16c', '- <!--\n  foo\n| a | b |\n| --- | --- |\n'),
    ('F16d', '- item\n  ===\n| a | b |\n| --- | --- |\n'),
    ('F16e', '10. item\n    ---\n| a | b |\n| --- | --- |\n'),
    ('F16f', '1.\n    ---\n| a | b |\n| --- | --- |\n'),
    ('F16g', '- item\n```\n```\n| a | b |\n| --- | --- |\n'),
    ('F16h', '> q\n```\n```\n| a | b |\n| --- | --- |\n'),
    ('F16i', 'para\n2. item\n   z\n| a | b |\n| --- | --- |\n'),
    ('F16j', '- item\n    <script>\n| a | b |\n| --- | --- |\n'),
    ('F17a', '> ---\n| a | b |\n| --- | --- |\n'),
    ('F17b', '> q\n> </div>\n| a | b |\n| --- | --- |\n'),
    ('F17c', '> q\n> <!--\n> c\n> -->\n| a | b |\n| --- | --- |\n'),
    ('F17d', '> ```\n> z\n| a | b |\n| --- | --- |\n'),
    ('F17e', '> <!--\n> z\n| a | b |\n| --- | --- |\n'),
    ('F17f', '> <span>\n> z\n| a | b |\n| --- | --- |\n'),
    ('F17g', '> <!-->\n| a | b |\n| --- | --- |\n'),
    ('F17h', '> =\n> ---\n| a | b |\n| --- | --- |\n'),
    ('F17i', '> > -\n| a | b |\n| --- | --- |\n'),
    ('F17j', '> - <pre>\n| a | b |\n| --- | --- |\n'),
    ('F17k', '- > q\n  > ===\n| a | b |\n| --- | --- |\n'),
    ('F18a', '- item\n   ```\n  | a | b |\n  | --- | --- |\n'),
    ('F18b', '- item\n\t```\n  | a | b |\n  | --- | --- |\n'),
    ('F18c', '- <!--\n  | a | b |\n  | --- | --- |\n'),
    ('F18d', '> q\n> > <!--\n> > | a | b |\n> > | --- | --- |\n> > -->\n'),
    ('F18e', '- | a | b |\n  ---\n'),
    ('F19a', '| a |\n| --- |\n<!--\n'),
    ('F19b', '| a |\n    ---\n'),
    # 顶层与围栏（必须一致）
    ("顶层表", "| a | b |\n| --- | --- |\n"),
    ("围栏内的表", "```\n| a | b |\n| --- | --- |\n```\n"),
    ("顶层 3 空格缩进", "   | a | b |\n   | --- | --- |\n"),
    ("顶层 4 空格缩进", "    | a | b |\n    | --- | --- |\n"),
    ("围栏内 4 空格", "```\n    | a | b |\n    | --- | --- |\n```\n"),
    # 列表容器
    ("列表后顶格表", "- item\n| a | b |\n| --- | --- |\n"),
    ("列表项内 4 空格", "- item\n    | a | b |\n    | --- | --- |\n"),
    ("列表项内 1 空格", "- item\n | a | b |\n | --- | --- |\n"),
    ("列表项内 8 空格", "- item\n        | a | b |\n        | --- | --- |\n"),
    ("列表项后 tab 缩进", "- item\n\t| a | b |\n\t| --- | --- |\n"),
    ("列表后空行再 4 空格", "- item\n\n    | a | b |\n    | --- | --- |\n"),
    ("列表项内先一段再表", "- item\n  para\n    | a | b |\n    | --- | --- |\n"),
    ("嵌套列表祖先", "- item\n  10. sub\n    | a | b |\n    | --- | --- |\n"),
    ("有序列表 4 空格", "1. item\n    | a | b |\n    | --- | --- |\n"),
    ("有序列表 3 空格", "10. item\n   | a | b |\n   | --- | --- |\n"),
    ("空列表标记后表", "-\n| a | b |\n| --- | --- |\n"),
    # 引用容器
    ("顶格 4 空格引用", "    > | a | b |\n    > | --- | --- |\n"),
    ("项内 4 空格引用", "10. item\n    > | a | b |\n    > | --- | --- |\n"),
    ("引用块后 4 空格引用", "> quote\n    > | a | b |\n    > | --- | --- |\n"),
    ("引用内列表 4 空格", "> - item\n>     | a | b |\n>     | --- | --- |\n"),
    ("引用后 tab", ">\t| a | b |\n>\t| --- | --- |\n"),
    ("多层引用", "> > | a | b |\n> > | --- | --- |\n"),
    # 引用标记之间的空白：GFM 允许多个空格，markdown-it 仍判 1 张表。
    # 原 `[ \t]?` 只吃一个空格时这三种形状四个守卫全空（第 106 轮 codex 复核）。
    ("多层引用 2 空格", ">  > | a | b |\n>  > | --- | --- |\n"),
    ("多层引用 3 空格", ">   > | a | b |\n>   > | --- | --- |\n"),
    ("多层引用 tab", ">\t> | a | b |\n>\t> | --- | --- |\n"),
    ("引用正文含竖线", "> foo | bar\n> baz\n"),
    ("引用内非表文本", "> | not a table |\n> just text\n"),
    # 分隔行与 setext
    ("裸分隔两行单列", "| a |\n---\n"),
    ("无行首竖线单列裸分隔", "a |\n---\n"),
    ("setext 标题", "foo | bar\n---\n"),
    ("thematic 后顶层表", "- - -\n| a | b |\n| --- | --- |\n"),
    # 引用块 / 分隔行 / 注释边界
    ("引用内表", "> | a | b |\n> | --- | --- |\n"),
    ("引用内省略行首竖线", "> a | b\n> --- | ---\n"),
    ("表后 4 空格数字", "| a | b |\n| --- | --- |\n    503\n"),
    ("表头前有注释", "<!-- c --> | a | b |\n| --- | --- |\n"),
    ("4 空格缩进注释", "    <!--\n\n| a | b |\n| --- | --- |\n\n-->\n"),
    ("3 空格缩进注释", "   <!--\n| a | b |\n| --- | --- |\n-->\n"),
    # 行首 HTML
    ("行首 div", "<div>\n| a | b |\n| --- | --- |\n"),
    ("自动链接", "<https://a.com>\n\n| a | b |\n| --- | --- |\n"),
    ("email 自动链接", "<user@example.com>\n\n| a | b |\n| --- | --- |\n"),
    # 项内代码块再引用
    ("项内代码块再引用", "10. item\n        | code |\n        > | a | b |\n        > | --- | --- |\n"),
    # 第 0 列形状：广覆盖后的 G1 不管它们，静默漏过的剩余面全在这里
    ("段落紧跟顶格表", "para\n| a | b |\n| --- | --- |\n"),
    ("无行首尾竖线两列", "a | b\n--- | ---\n"),
    ("对齐语法", "| a | b |\n| :-- | --: |\n"),
    ("单列表格", "| a |\n| --- |\n| x |\n"),
    ("表体多行", "| a | b |\n| --- | --- |\n| 1 | 2 |\n| 3 | 4 |\n"),
    ("标题后顶格表", "# h\n| a | b |\n| --- | --- |\n"),
    ("引用后空行顶格表", "> q\n\n| a | b |\n| --- | --- |\n"),
    ("两张相邻顶格表", "| a |\n| --- |\n\n| b |\n| --- |\n"),
    ("列表空行后顶格表", "- item\n\n| a | b |\n| --- | --- |\n"),
    ("紧凑管道", "|a|b|\n|-|-|\n"),
    ("空单元格", "| a | b |\n| --- | --- |\n|null |  |\n"),
    ("转义竖线", "| a \\| b | c |\n| --- | --- |\n"),
    ("波浪围栏内的表", "~~~\n| a | b |\n| --- | --- |\n~~~\n"),
    # === 第 131 轮 codex 复核固化（勿删）：2 条已知问题 + 5 条回归护栏 ===
    # R131a 第 139 轮已修好（段落归属闸）：标记在顶层段落里时不再压 list_cols，缩进围栏
    # 按顶层基准吞到 EOF。留在矩阵里当护栏——撤闸即变回幽灵表。
    ("R131a", "p\n2. x\n2. x\n   ```\n| a | b |\n| --- | --- |\n"),
    # R131b 既有静默漏表：引用块内 Type 1 块结束后的表行没被识别（下面 3 条是它的护栏）。
    ("R131b", "> <pre>\n> - x\n>  ```\n> </pre>\n> | a | b |\n> | --- | --- |\n"),
    # R131c..f 是撤回「列表闸」的直接证据：加回那道闸它们会从 OK 变成幽灵/静默。
    ("R131c", "- a\n  z\n2.\n  ```\n| a | b |\n| --- | --- |\n"),
    ("R131d", "p\n=\n2.\n   ```\n| a | b |\n| --- | --- |\n"),
    ("R131e", "> a\n  z\n2.\n   ```\n| a | b |\n| --- | --- |\n"),
    ("R131f", "10. a\n  z\n2.\n   ```\n| a | b |\n| --- | --- |\n"),
    # R131g 由改动① 修好现在应为 OK：若回退改动① 它会变回幽灵表。
    ("R131g", "p\n2. <pre>\n <!--\n| a | b |\n| --- | --- |\n"),
    # === 第 134 轮：grok(Grok 4.7) + codex(gpt-6.2-sol) 复核实测出的 28 条真实静默 ===
    # 判定口径：markdown-it 出表、我方 parse_tables=0、五个守卫全空。原始复现串与
    # 五组根因（A 懒续行退层 / B Type6 无容器退出 / C 项内围栏无列上限 / D 引用重扫与
    # 注释回扫不看 mask / E 跨深度 Type7）见 %TEMP%\r134_cases_grok.txt、r134_cases_codex.txt。
    ('R134a', '- item\n z\n  <!--\n| a | b |\n| --- | --- |\n'),  # grok1 懒续行退层+顶层注释
    ('R134b', '- item\n z\n  ```\n| a | b |\n| --- | --- |\n'),  # grok2 懒续行退层+顶层围栏
    ('R134c', '- item\n===\n  <!--\n| a | b |\n| --- | --- |\n'),  # grok3 惰性 setext+顶层注释
    ('R134d', '1) item\n  z\n   <!--\n| a | b |\n| --- | --- |\n'),  # grok4 1)标记+懒续行
    ('R134e', '1. item\n  z\n   ```\n| a | b |\n| --- | --- |\n'),  # grok5 1.标记+懒续行+围栏
    ('R134f', '- item\n  <div\n| a | b |\n| --- | --- |\n'),  # grok6 Type6 无>出容器
    ('R134g', '- item\n  <div class="x"\n| a | b |\n| --- | --- |\n'),  # grok7 Type6 带属性无>
    ('R134h', '- item\n  </div\n| a | b |\n| --- | --- |\n'),  # grok8 Type6 闭合标签无>
    ('R134i', '1. item\n   <div\n| a | b |\n| --- | --- |\n'),  # grok9 Type6 内容列3
    ('R134j', '1. item\n   ```\n       ```\n   ```\n   | a | b |\n   | --- | --- |\n'),  # grok10 项内围栏无列上限
    ('R134k', '- item\n  ~~~\n      ~~~\n  ~~~\n  | a | b |\n  | --- | --- |\n'),  # grok11 项内~~~无列上限
    ('R134l', '> - item\n>   ```\n>       ```\n>   ```\n>   | a | b |\n>   | --- | --- |\n'),  # grok12 引用内围栏无列上限
    ('R134m', '    <!--\n> | a | b |\n> | --- | --- |\n'),  # grok13 缩进代码被当注释
    ('R134n', ' ```\n<!--\n```\n> | a | b |\n> | --- | --- |\n'),  # grok14 围栏内注释被回扫
    ('R134o', '- item\n      <!--\n> | a | b |\n> | --- | --- |\n'),  # grok15 项内缩进代码被当注释
    ('R134p', '> > q\n> <br/>\n> > | a | b |\n> > | --- | --- |\n'),  # grok16 跨深度Type7误开
    ('R134q', '> > > q\n> > <em>\n> > > | a | b |\n> > > | --- | --- |\n'),  # grok18 三层引用Type7
    ('R134r', '- x\n  <!--\n|a-->|\n|-|\n'),  # codex1 注释内-->同行表
    ('R134s', '- > a\n  > ```\n> |a|\n> |-|\n'),  # codex2 引用围栏跨项退出
    ('R134t', '> - >|a|\n>   >---\n'),  # codex3 引用内嵌引用裸分隔
    ('R134u', '> - x\n>   <div>\n> |a|\n> |-|\n'),  # codex4 引用内Type6出容器
    ('R134v', '> - x\n>   <?\n> |a|\n> |-|\n'),  # codex5 引用内Type3出容器
    ('R134w', '- ```\n\xa0\n  |a|\n  |-|\n'),  # codex6 NBSP非空行未出容器
    ('R134x', '- -\n|x|\n|a|b|\n|-|-|\n'),  # codex7 空列表项懒续
    ('R134y', '|-\n---\n'),  # codex8 单横线当setext
    ('R134z', '|-|-\n|-|\n|a|\n---\n'),  # codex9 表头分隔列数不一致
    ('R134aa', '\ufeff|a|\n|-|-\n'),  # codex10 行首BOM算第一列
    ('R134ab', '|a|\ufeff\n|-|-\n'),  # codex11 行尾BOM被裁

]

KNOWN = {
    "silent": KNOWN_SILENT,   # md 有表、我方 0 张、守卫全空
    "ghost": KNOWN_GHOST,     # md 0 张、我方 >=1 张、守卫全空
    "noise": KNOWN_NOISE,     # md 有表、我方也切出，守卫却报行号
    "over": KNOWN_OVER,       # md 无表但守卫报（路线 A 接受）
}


def _kind(n_md, n_our, n_fire):
    if n_md > n_our and n_fire == 0:
        return "silent"
    if n_md == 0 and n_our >= 1 and n_fire == 0:
        return "ghost"
    if n_md >= 1 and n_our >= 1 and n_fire > 0:
        return "noise"
    if n_md == 0 and n_fire > 0:
        return "over"
    return ""


# 第 144 轮 codex 复核 ④：只比「表数/守卫是否开火」时，把行号注入成 {999} 也能过，
# 说明判据不认身份。这里对第 144 轮修复的形状钉住**行身份**：nested 守卫必须报出
# 确切行号（1 起），切出的表必须落在确切行上（0 起，与 parse_tables 的 table_idxs 同源）。
IDENT = {
    'R144a': ('nested', {1, 2}),   # `- - > a|` + `    > --`
    'R144b': ('nested', {1, 2}),   # `- - > | a |` + `    > | --- |`
    'R144f': ('table', {3, 4}),    # `> q` + `>  ===` 后面接真表
    'R144g': ('table', {3, 4}),    # `> <3` + `> ===`
    'R144h': ('table', {3, 4}),    # `> [x]` + `> ===`
    'R144i': ('table', {2, 3}),    # `> >``` ` 后面的顶格表
    'R145a': ('table', {3, 4}),    # `> q` + `>\t===` 后面接三行真表
    'R145b': ('table', {3, 4}),    # `>\t> q` + `> > ===`
    'R145c': ('table', {3, 4}),    # `> \t> q` + `> > ===`
    'R145d': ('table', {3, 4}),    # `>    > q` + `> > ===`
    'R145e': ('table', {3, 4}),    # `> q` + `>    ===`
    'R145f': ('table', {3, 4}),    # `> q` + `>\t--`
}


def _run(cases, known):
    """跑一批形状，返回 (新问题, 已复现名单, 不再复现名单)。"""
    fails = []
    found = {k: [] for k in known}
    crashed = []
    for name, text in cases:
        try:
            starts = [t.map for t in md.parse(text) if t.type == "table_open"]
            n_md = len(starts)
            n_our = len(dt.parse_tables(text)[0])
            fired = {k: fn(text) for k, fn in GUARDS.items()}
        except Exception as e:  # 崩溃也算不合格，且必须可归因
            crashed.append("%s: CRASH %s: %s" % (name, type(e).__name__, e))
            continue
        n_fire = sum(len(v) for v in fired.values())
        _id = IDENT.get(name)
        if _id:
            _ik, _want = _id
            _got = (set(dt.nested_table_lines(text)) if _ik == "nested"
                    else set(dt.parse_tables(text)[1]))
            if _got != _want:
                fails.append("行身份不符：%s（%s 期望 %s 实际 %s）"
                             % (name, _ik, sorted(_want), sorted(_got)))
                continue
        # 「漏切真表、却被无关守卫开火盖住」必须单独判死。正常情形是嵌套表被守卫
        # 拦下 —— 守卫必然命中表头（start/start+1/start+2 之一）；命中不到就不是
        # 「报出来了」，而是「报错了地方 + 表丢了」，两者在 _kind 里同属 ""，
        # 会被静默放过（第 138 轮 agy 复核指出，实测当前 0 条，故断言为空而非登记）。
        if n_md > n_our and n_fire > 0:
            _hdr = set()
            for _s, _e in starts:
                _hdr |= {_s, _s + 1, _s + 2}
            if not any(set(v) & _hdr for v in fired.values()):
                fires = ",".join("%s=%s" % (k, v) for k, v in fired.items() if v)
                fails.append("新增 mask：%s（漏切真表却被无关守卫盖住 md=%d our=%d %s）"
                             % (name, n_md, n_our, fires))
                continue
        kind = _kind(n_md, n_our, n_fire)
        if not kind:
            continue
        fires = ",".join("%s=%s" % (k, v) for k, v in fired.items() if v)
        if name in known[kind]:
            found[kind].append(name)
        else:
            fails.append("新增 %s：%s（md=%d our=%d %s）"
                         % (kind, name, n_md, n_our, fires or "守卫全空"))
    fails.extend(crashed)
    gone = []
    for kind in known:
        for n in known[kind]:
            if n not in found[kind]:
                gone.append("%s/%s" % (kind, n))
    return fails, found, gone


def _r138_errors():
    errors = []
    for name, text in R138_CASES:
        starts = [t.map for t in md.parse(text) if t.type == "table_open"]
        _, table_idxs, _ = dt.parse_tables(text)
        if len(starts) != 1:
            errors.append(f"{name}: expected one oracle table, got {starts}")
            continue
        start, end = starts[0]
        if name == "R138-agy-10":
            ok = table_idxs == set(range(start, end)) and not any(f(text) for f in GUARDS.values())
        else:
            ok = not table_idxs and start + 1 in dt.nested_table_lines(text)
        if not ok:
            errors.append(f"{name}: wrong table lines or diagnostic (oracle {starts})")
    return errors


# ── 交叉网格普查（第 140 轮新增）────────────────────────────────────────────
# 为什么要有它：第 140 轮我用「前导形状 × 表型」的网格扫出 36 条所谓的幽灵表，
# 结论是「守卫全空」——错的。那份网格只调了三个守卫（nested/html/bare），漏接
# lazy_table_lines，于是 55 条 route A 明确接受的 over 被误判成静默幽灵，整轮
# 的判断前提都建立在这个假阴性上。
#
# 因此这里的硬规则：网格**直接复用上面的 GUARDS**，不另建清单——重写一份就等于
# 又给下一次误判埋了入口（与「对拍必须与门禁同源」是同一条纪律）。
#
# 它兜住的第二件事：手工矩阵只覆盖想得到的形状，交叉网格能成规模地暴露
# 「真值 0 / 我方切出 1 / 无人报」这一族。当前该族只有 Setext 标题后接非 1 起始
# 有序项（`p\n=\n2. item\n| a | b |\n| --- | --- |`，即 F4a），已登记在
# KNOWN_GHOST；上限 5 就是 F4a 的 5 个表型变体，只允许缩小。
_GRID_LEADS = {
    "none": "",
    "para": "p\n",
    "para_ind3": "   text\n",
    "quote": "> q\n",
    "quote_ind3": "> q\n   text\n",
    "quote_ind4": "> q\n    text\n",
    "quote_code": ">     code\n",
    "dash_item": "- item\n",
    "dash_empty": "- \n",
    "dash_dash": "- -\n",
    "num1": "1. item\n",
    "num2": "2. item\n",
    "num10": "10. item\n",
    "num2_text": "2. item\n   text\n",
    "num2_text4": "2. item\n    text\n",
    "num2_code": "2. item\n       code\n",
    "nested_list": "- a\n  - b\n",
    "thematic": "---\n",
    "atx": "# h\n",
    "comment": "<!-- c -->\n",
    "indent_code": "    code\n",
    "pre_inline": "2. <pre>\n",
    "fence": "```\n",
    "setext_item": "p\n=\n2. item\n",
}
_GRID_TABLES = {
    "t2": "| a | b |\n| --- | --- |\n",
    "t2align": "| a | b |\n| :-- | --: |\n",
    "t1": "| a |\n| --- |\n",
    "tsq": "|a|b|\n|-|-|\n",
    "t3": "| a | b | c |\n| --- | --- | --- |\n",
}
_GRID_GHOST_FAMILY = "setext_item"
_GRID_GHOST_MAX = 5


def _grid_cases():
    for lname, lead in _GRID_LEADS.items():
        for tname, tbl in _GRID_TABLES.items():
            for sname, sep in (("adj", ""), ("blank", "\n")):
                yield ("grid:%s/%s/%s" % (lname, tname, sname), lead + sep + tbl)


def _grid_errors():
    """返回 (错误列表, 统计)。silent 必须为 0；ghost 只能落在已登记的那一族。"""
    errors = []
    silent = []
    ghosts = []
    masked = []
    over = 0
    n = 0
    for name, text in _grid_cases():
        n += 1
        starts = [t.map for t in md.parse(text) if t.type == "table_open"]
        n_our = len(dt.parse_tables(text)[0])
        n_fire = sum(len(fn(text)) for fn in GUARDS.values())
        # 与 _run 同源的 mask 判据：漏切真表时，命中的守卫必须落在真表的表头行上，
        # 否则是「报错了地方 + 表丢了」。网格原先没有这一条 —— 注入一个无关命中
        # （如 [99]）就能让漏表静默过关（第 143 轮 codex 复核 R③ 实测）。
        if len(starts) > n_our and n_fire > 0:
            _hdr = set()
            for _s, _e in starts:
                _hdr |= {_s, _s + 1, _s + 2}
            _hits = set()
            for _fn in GUARDS.values():
                _hits |= set(_fn(text))
            if not (_hits & _hdr):
                masked.append("%s(md=%d our=%d hits=%s)"
                              % (name, len(starts), n_our, sorted(_hits)[:4]))
                continue
        kind = _kind(len(starts), n_our, n_fire)
        if kind == "silent":
            silent.append("%s(md=%d our=%d)" % (name, len(starts), n_our))
        elif kind == "ghost":
            ghosts.append(name)
        elif kind == "over":
            over += 1
    if silent:
        errors.append("网格静默漏表 %d 条（真值有表、我方 0、守卫全空；绝对不允许）：%s"
                      % (len(silent), ", ".join(silent[:8])))
    strange = [g for g in ghosts if not g.startswith("grid:%s/" % _GRID_GHOST_FAMILY)]
    if strange:
        errors.append("网格出现新幽灵族 %d 条（不在 %s 族）：%s"
                      % (len(strange), _GRID_GHOST_FAMILY, ", ".join(strange[:8])))
    if masked:
        errors.append("网格 mask %d 条（漏切真表、命中的守卫不在表头行；"
                      "注入无关命中即可蒙混）：%s" % (len(masked), ", ".join(masked[:8])))
    if len(ghosts) > _GRID_GHOST_MAX:
        errors.append("网格幽灵 %d 条超过上限 %d（只允许缩小）"
                      % (len(ghosts), _GRID_GHOST_MAX))
    return errors, {"n": n, "silent": len(silent), "ghost": len(ghosts),
                    "over": over, "mask": len(masked)}


def _main():
    fails, found, gone = _run(CASES, KNOWN)
    fails.extend(_r138_errors())
    _grid_err, _grid_stat = _grid_errors()
    fails.extend(_grid_err)
    print("对拍 %d 个形状" % len(CASES))
    print("网格 %d 个形状：silent %d（必须 0）/ mask %d（必须 0）/ ghost %d"
          "（限 %s 族，上限 %d）/ over %d"
          % (_grid_stat["n"], _grid_stat["silent"], _grid_stat["mask"],
             _grid_stat["ghost"], _GRID_GHOST_FAMILY, _GRID_GHOST_MAX,
             _grid_stat["over"]))
    for kind in ("silent", "ghost", "noise", "over"):
        print("  %-6s 已知 %2d/%2d  仍复现"
              % (kind, len(found[kind]), len(KNOWN[kind])))
    # 「不再复现」也判失败：删掉 _kind 里的 ghost 分支后，24 条已知幽灵表只会
    # 变成一行 NOTE、套件照样 ALL_PASS —— 判据从红变绿同样是守卫失效
    # （第 110 轮教训）。收敛基线必须人工删名单，脚本负责把名字列全。
    if gone:
        print("\n[NOTE] 有 %d 条已知问题不再复现：%s"
              % (len(gone), ", ".join(gone)))
        fails.append("已知问题不再复现 %d 条（确认是改进后，从对应 KNOWN_* 删除：%s）"
                     % (len(gone), ", ".join(gone)))
    print()
    if fails:
        for f in fails:
            print("[FAIL] " + f)
        print("RESULT: FAIL %d" % len(fails))
        return 1
    print("RESULT: ALL_PASS（新增问题 0；已知 silent %d / ghost %d / noise %d / over %d）"
          % (len(found["silent"]), len(found["ghost"]),
             len(found["noise"]), len(found["over"])))
    return 0


# Exercise the added-problem path with an actual ghost and a deterministic
# injected silent fault. A repaired Markdown shape must not break this probe.
if "--selftest" in sys.argv:
    from unittest.mock import patch

    _ghost = [("__selftest_ghost__", "para\n===\n2. item\n| a | b |\n| --- | --- |\n")]
    _silent = [("__selftest_silent__", "| a | b |\n| --- | --- |\n")]
    _f, _, _ = _run(_ghost, KNOWN)
    with patch.object(dt, "parse_tables", return_value=([], set(), [])), \
            patch.dict(GUARDS, {name: lambda _text: [] for name in GUARDS}):
        _faults, _, _ = _run(_silent, KNOWN)
    _f += _faults
    _kinds = sorted({f.split("：")[0].replace("新增 ", "") for f in _f})
    if _kinds != ["ghost", "silent"]:
        print("SELFTEST FAIL: 注入 2 条未登记问题，只判出 %d 条：%s" % (len(_f), _f))
        sys.exit(1)
    print("SELFTEST OK: 注入的 2 条被判为新增（%s）" % ", ".join(_kinds))
    sys.exit(0)

sys.exit(_main())