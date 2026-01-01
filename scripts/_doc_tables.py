# -*- coding: utf-8 -*-
"""_doc_tables.py — 只读「顶层决策表」的最小扫描器。

为什么不再做完整 GFM：判据只读本仓 SKILL.md 里的决策表，实测全部是顶层表
（skillnet 46 行、find-skills 9 行、SKILL.md 49 行，嵌套 0 行）。手写容器状态机
（引用/列表/段落/HTML 块）在 11 个形状上与 markdown-it 不一致，而判据并不需要
这些语义；改成「只认顶层表 + 明确禁止嵌套」后，正确性可以穷举验证。

契约（与旧 parse_tables 保持同签名，便于替换）：
    tables, table_idxs, skipped = parse_tables(text)
      tables      每张表 = 原始行列表（与旧实现一致）
      table_idxs  属表的所有行号（0 起）——孤儿行判据依赖它
      skipped     被跳过（不完整/未闭合）的候选块说明

只做四件事：
  1. 屏蔽围栏代码块（``` / ~~~，同类闭合）与 HTML 注释（含跨行）。
  2. 聚拢「行首第 0 列就是 |」的连续行（顶层；缩进或引用前缀的一律不算表，
     由 nested_table_lines 报出来 —— 本扫描器不接受缩进表）。
  3. 校验：至少 2 行、第 2 行是分隔行、表头与分隔行列数一致；表体行列数
     不参与校验（GFM：少列补空、多列截断），保证「决策行不会因表体少写一列
     就从表里消失」。
  4. 顺手提供 nested_table_lines()：给出「被缩进或引用前缀包着的表格行」，
     供判据报「决策表禁止嵌套」。

第 102 轮按 GFM 修掉的实测缺陷（每处都有对应判据，见 _test_doc_tables.py）：
  · 转义竖线 `\\|` 被当列分隔 → 列数算错，整张表被判「列数不一致」而丢弃；
  · 反引号错误屏蔽未转义的列分隔符（GFM 先切列后解析行内，`| `a|b` | c |`
    在表头会切成 3 列、与 2 列分隔行不符 → 不成表。第 103 轮经 markdown-it
    4.3.0 对拍改正：原实现「不切列」才是缺陷，T16b 也随之翻正）；
  · `| |`（空单元格）被当成合法分隔行 → 凭空造出 1 列表；
  · 表体少列/多列被整表拒绝（GFM 允许）；
  · UTF-8 BOM 让首行表头不再以 `|` 开头 → 整表消失；
  · 围栏开启/关闭边界（```cmd``` / 过短关闭 / 带尾文字关闭 / 4 空格缩进关闭）；
  · 表体中间夹一行无竖线的行 → 就地断表，其后的决策行静默消失。

第 103 轮（codex + agy 交叉裁决，markdown-it 4.3.0 逐条对拍）：
  · 围栏允许 1–3 空格缩进（旧正则不许缩进，那条 indent<=3 检查是死代码）；
  · 关闭围栏只认空格/制表符，NBSP 不再能关闭围栏；
  · 块注释只认行首的 `<!--`，段落中段的内联 `<!--` 不再吞掉后面的表；
  · 两张表之间隔一个空行不再被当成「夹心行」误报；
  · 表体末尾的无竖线行必须报出（原先静默消失）；
  · 引用标记后带空格的表（`>  | a | b |`）必须报出；
  · 引用标记**之间**夹空格的表（`>  > | a | b |`）必须报出 —— 原前缀正则只吃
    一个空格，剩下的 `  > |` 既不 startswith 行首竖线、下一行也匹配不上分隔行，
    四个守卫全空，整张表静默消失（第 106 轮 codex 复核实测，6 条形状）；
  · 列表项内开启的围栏/注释必须在「容器结束（第 0 列非空行）」处结束，否则会跨容器
    吞掉后面的顶层真表（agy Q21/Q26）；
  · `<!-->` / `<!--->` 不是合法注释，不得当未闭合注释吞掉后续表（agy Q24/Q25）；
  · `<?php` 是 Type 3 HTML 块、行首邮箱自动链接不是标签（agy B6/Q20）；
  · 懒续写可能跨多行，幽灵表回溯到段落首行再判（agy B5）；
  · 表体之后的裸 `---` 是 thematic、引用内 `> ---` 是 setext，都不是分隔行（agy B8/Q07）。
  · 列表项内 4 空格缩进的表必须报出；
  · 自动链接 `<https://…>` 不再被当成行首 HTML 标签误报。
"""

from __future__ import annotations

import re

# 围栏可出现在任意缩进：≥4 列在顶层是缩进代码（md=0），在列表项内仍是围栏
# （md=0）—— 两种情况下「屏蔽」都与真值一致，所以不必先判容器。
_FENCE_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})")
_LIST_START_RE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)")
_LIST_MARK_RE = re.compile(
    # 空白不再限制 1-4 列：`-     item`（>=5 列）仍是合法列表项，内容列由
    # _list_content_col 按 CommonMark 折回「标记宽 + 1」。限制 1-4 会让它返回
    # None、list_cols 记成 0，围栏被误记项内、第 0 列表被错切（agy A3a 幽灵表）。
    r"^( {0,3})([-*+]|\d{1,9}[.)])(?:([ \t]+)(?=[^ \t]|$)|$)")


def _list_content_col(line: str):
    """列表项的**内容列**（标记与其后空白之后的列号）；不是列表行返回 None。

    只需要这一个数字就够判「这行还在不在项内」：`10. item` 的内容列是 4，其后缩进 3
    的行已出项（`10. item\\n\\n   ``` ` 里那颗围栏是顶层围栏，会吞掉后面的表 ——
    第 108 轮 BLK-3b）。不建模容器栈、不建模嵌套宽度，仍属路线 A 的最小增量。
    """
    m = _LIST_MARK_RE.match(line)
    if not m:
        return None
    spaces = m.group(3) or ""
    # 内容列 = 标记前缩进 + 标记宽度 + 其后空白的**列宽**。空白里的 tab 必须按
    # tab stop 从当前列展开：`-\titem` 的内容列是 4 而不是 2（按字符数算会把
    # 顶层围栏判成项内围栏，本该被围栏吞掉的表被切成真表 —— 第 109 轮 N-GT2f）。
    # 注意不能拿 `_indent_width(line[:m.end()])` 量前缀：它只统计**行首缩进**，
    # `"- "` 会得到 0，所有列表项的内容列都塌成 0（第 109 轮实测）。
    col = _indent_width(m.group(1)) + len(m.group(2))
    if not spaces:
        # `-`（标记后什么都没有）同样是空列表项，内容列必须是「标记宽 + 1」：
        # 返回 1 会让 `-\n ``` ` 里的 1 空格围栏被当成项内围栏、切出幽灵表
        # （agy 第二轮窄范围复核 #3：md=0 / 我方 1 张、四守卫全空）。
        return col + 1
    # 空列表项（标记后只有空白）的内容列固定为「标记宽 + 1」，尾随空白**不计入**：
    # `-  ` / `-<TAB>` / `1.<TAB>` 的真值是 2 / 2 / 3 列。按空白列宽算成 3 / 4 / 4
    # 会让次行缩进围栏误判出项、围栏吞掉本该成立的表（agy 第 111 轮 A2）。
    if not line[m.end():]:
        return _indent_width(m.group(1)) + len(m.group(2)) + 1
    for ch in spaces:
        col += 4 - (col % 4) if ch == chr(9) else 1
    # CommonMark：标记后的空白折算成 >=5 列时按「一个空格」处理，内容列回到
    # 标记宽度 + 1。`-\t  c` 的空白折算 5 列，内容列必须是 2 而不是 6 ——
    # 否则其后 `  ``` ` 被判出项、顶层围栏吞掉本应成立的表（第 110 轮 agy M4）。
    _mk = _indent_width(m.group(1)) + len(m.group(2))
    if col - _mk >= 5:
        col = _mk + 1
    return col



def _indent_width(s: str) -> int:
    """前导空白折算成列宽（tab 按 4 列 tab stop，从当前列起算）。"""
    w = 0
    for ch in s:
        if ch == " ":
            w += 1
        elif ch == "\t":
            w += 4 - (w % 4)
        else:
            break
    return w
_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_ROW_RE = re.compile(r"^\|")
_QUOTE_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]*)+")
# 屏蔽路径专用的**严格版**：前导只认 <=3 个空格。4 空格缩进的 `    > ``` ` 是
# 顶层缩进代码而不是引用，用宽版去剥会把它压成第 0 列围栏、屏蔽掉后面真正的
# 引用表（agy 第 111 轮 A6a）。守卫仍用宽版（列表项内的引用表要靠它报出）。
_QUOTE_PREFIX_STRICT_RE = re.compile(r"^ {0,3}(?:>[ \t]*)+")
# 逐层剥引用时只吃 `>` 后**至多一个**空格：`>     ``` ` 里多出来的 3 个空格
# 是引用块内的缩进代码，压平会把缩进代码错认成围栏（第 110 轮 agy M8）。
# 逐层剥 `>` 时前导只认 <=3 个空格：`>     > ``` ` 里第一个 `>` 之后是 4 空格
# 缩进代码，深度只有 1，不该再剥出第 2 层（agy 第二轮 #5：md=1 / 我方 0 张）。
_DQ_ONE_RE = re.compile(r"^ {0,3}>[ \t]?")
_DQ_HEAD_RE = re.compile(r"^ {0,3}>")


def _norm(text: str) -> str:
    """去 BOM + 统一换行。CRLF 不归一会在返回行里留下 \\r（第 102 轮实测）。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _split_cells(s: str) -> list[str]:
    """按未转义的 `|` 切格。

    GFM 是**先按 `|` 切列、再做行内解析**，所以行内代码里的 `|` 同样切列 ——
    要在单元格里保留竖线必须写 `\\|`。早期版本用「行内代码里的 `|` 不切列」
    的屏蔽，会把 `| `a|b` | c |`（表头 3 列、分隔行 2 列，GFM 实际不成表）
    误收成表（第 103 轮 markdown_it 4.3.0 对拍实测：md 0 张 / 原实现 1 张）。
    """
    # 判定「这个 `|` 是否被转义」必须与 markdown-it 一致：**前一个字符是反斜杠**
    # 即算转义，不看反斜杠个数的奇偶。实测 markdown_it 4.3.0 的 escapedSplit 就是
    # `isEscaped = (ch === "\\")` 的开关语义，所以 `| a\\\\| b |`（两个反斜杠）
    # 在 GFM 里仍只有 1 格、不成表（md=0），原实现按奇偶算成 2 格 → 幽灵表
    # （第 108 轮 agy BLK-9b）。
    cells: list[str] = []
    cur: list[str] = []
    i, n = 0, len(s)
    esc = False
    last = 0
    while i < n:
        ch = s[i]
        if ch == "|":
            if not esc:
                cells.append("".join(cur) + s[last:i])
                cur = []
                last = i + 1
            else:
                cur.append(s[last:i - 1])   # 去掉转义用的反斜杠，保留竖线本身
                last = i
        esc = ch == "\\"
        i += 1
    cells.append("".join(cur) + s[last:])
    # 单元格自身的裁剪只认 ASCII 空白：分隔行语法要求 :?-+:? 两侧只能是空格/制表符，
    # NBSP 不算（T39）。整行的 JS trim 已在 _cells 入口做过。
    return [c.strip(" \t") for c in cells]


# JS `trim()` 的字符集（WhiteSpace + LineTerminator）：Python 的 `str.strip()`
# 比它多剥 `\x1c`-`\x1f` 与 `\x85`（`'\x1c'.isspace()` 为真），而 markdown-it
# 用 JS trim 不剥 —— 于是 `| a | b |\x1c` + `| - | - |` 的列数在真值里是 3 对 2
# （md=0），我方却因为把 `\x1c` 剥掉而切出一张幽灵表（第 125 轮 agy A-6 实测）。
_JS_TRIM_CHARS = (" \t\n\r\v\f\u00a0\u1680\u2000\u2001\u2002\u2003\u2004"
                  "\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029"
                  "\u202f\u205f\u3000\ufeff")


def _cells(line: str) -> list[str]:
    # 行尾空白必须按 JS `trim()` 口径裁：markdown-it 先用 trim 再去竖线，
    # 所以 `| a |\u00a0`（尾随 NBSP/VT/FF）仍是 1 列合法表头；只裁 " \t" 会把
    # 尾随竖线当成内容、切出 2 列 → 整表判掉（第 109 轮 agy N-SM3a/b）。
    s = line.strip(_JS_TRIM_CHARS)
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        # 结尾的 `|` 若被反斜杠转义，则它是单元格内容，不是收尾竖线
        bs = 0
        k = len(s) - 2
        while k >= 0 and s[k] == "\\":
            bs += 1
            k -= 1
        if bs % 2 == 0:
            s = s[:-1]
    # 整行只有**一颗**竖线（`|`、`|:|`）时没有表头：markdown-it 实测 md=0
    # （第 107 轮 agy BLK-9）。但 `||` 与 `| |` 是**一个空单元格**的合法表头
    # （md=1），所以判据是竖线个数而不是「去掉竖线后是否为空」——
    # 后者会把 `||` + `|-` 这张真表整张判掉（第 108 轮 codex S1/S4）。
    if not s.strip(" \t|") and line.count("|") < 2:
        return []
    return _split_cells(s)


def is_table_row(line: str) -> bool:
    """顶层表行：行首 ≤3 空格后就是 `|`（GFM 允许 0–3 空格缩进）。"""
    return bool(_ROW_RE.match(line))


def is_sep(line: str) -> bool:
    # GFM 分隔行只允许 ASCII 空格/制表符做尾部空白：`| - |\xa0` 在 markdown-it 里
    # **不是**分隔行（0 张表），但 `_cells` 里的 strip() 会把 NBSP/VT/FF 一并裁掉，
    # 于是非法分隔行通过校验、切出幽灵表（agy 第 111 轮 A9）。
    if re.search(r"[\xa0\x0b\x0c]", line):
        return False
    # 任何**非 ASCII 空白**（U+2003 EM SPACE、U+3000 IDEOGRAPHIC SPACE…）都不算
    # GFM 分隔行的尾随空白：`_cells` 的 strip() 会把它裁掉，于是 `| - |<U+2003>`
    # 通过校验、切出渲染时不存在的幽灵表（codex 第二轮实测 md=0 / 我方 1 张）。
    if any(ord(_ch) > 127 and _ch.isspace() for _ch in line):
        return False
    # 白名单收口：分隔行只允许 ASCII 空格 / TAB / `|` / `:` / `-`。黑名单永远堵不全
    # —— `str.strip()` 会裁掉的控制字符（如 \x1c）和各类 Unicode 空白都能漏过去，
    # 让 `| a |\n| - |\x1c` 这种非法分隔行通过校验、切出幽灵表
    # （codex 第三轮实测 md=0 / 我方 1 张）。
    if set(line) - set(" \t|:-"):
        return False
    """分隔行：每个单元格都必须是 `:?-+:?`（空单元格不算，杜绝 `| |` 成表）。"""
    if not is_table_row(line):
        return False
    cells = _cells(line)
    if not cells:
        return False
    return all(_SEP_CELL_RE.match(c) for c in cells)


def _sep_completes_table_above(lines, idx: int) -> bool:
    """上方**连续表行**里是否存在「已配好表头」的分隔行（= 那里已是一张完整的表）。

    旧实现向上一路回扫所有表行，只要任何位置出现过分隔行就压制本行报错；跨过
    非表行（段落/空行）也算，于是 `| - |\n| a |\n---` 里的 `---` 被前面那张
    根本不成立的 `| - |` 挡住、整张表静默消失（第 110 轮 agy M2：md=1 / dt=0）。
    判据必须是「该分隔行自己也有表头」，孤零零的分隔行不构成任何表。
    """
    k = idx - 1
    while k >= 0 and is_table_row(lines[k]):
        # 「上一行也是分隔行」说明它自己都没有表头：`|-|-` / `|-|` / `|a|` / `---`
        # 四行里，`|-|-` 与 `|-|` 是列数不一致的段落，不是一张表。原判据只要求
        # `is_table_row`，于是把后面那张真表的裸分隔行挡掉（第 135 轮 R134z）。
        if (is_sep(lines[k]) and k >= 1 and is_table_row(lines[k - 1])
                and not is_sep(lines[k - 1])):
            return True
        k -= 1
    return False


def _comment_open(raw: str) -> int:
    """<!-- 的位置；落在行内代码里或带反斜杠转义的返回 -1（第 102 轮 T32）。"""
    code = 0
    i, n = 0, len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and raw[j] == "`":
                j += 1
            run = j - i
            if code == 0:
                code = run
            elif code == run:
                code = 0
            i = j
            continue
        if code == 0 and raw.startswith("<!--", i):
            return i
        i += 1
    return -1


# 第 0 列的块级起始（不含列表标记：那是另一个分支）。
_BLOCK_BREAK_RE = re.compile(
    r"^ {0,3}(?:#{1,6}(?:\s|$)|(?:[-*_][ \t]*){3,}$|`{3,}|~{3,}|<[A-Za-z/!?])")


# Type 1 HTML 块（CommonMark）：其内容到闭合标签为止都是原始文本，块内不开围栏/
# 注释。只列这 4 个标签——Type 7（单个行内标签）不在此列，它不吞后续行。
_HTML1_RE = re.compile(r"^ {0,3}<(pre|script|style|textarea)(?:[\s>]|$)", re.I)

# Type 6 HTML 块（CommonMark 的块级标签清单）：开到**空行**为止。块内的 `<!--`
# 与 ``` 都是字面量，不参与 Markdown 块解析。只认这些块级标签——行内标签走
# Type 7 分支（且不能打断段落）。
_HTML_BLOCK_TAG_RE = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center"
    r"|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure"
    r"|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li"
    r"|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|section"
    r"|source|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t>]|/?>|$)",
    re.I)
# Type 3（`<?…?>`）与 Type 5（`<![CDATA[…]]>`）：开到显式终止串为止。
_HTML_PI_RE = re.compile(r"^ {0,3}<\?")
_HTML_CDATA_RE = re.compile(r"^ {0,3}<!\[CDATA\[")

# 整行只有一个 HTML 标签（`<div>` / `</span>` / `<hr>`）：在引用里这是 Type 6/7
# HTML 块，没有活跃段落可被懒续写，其后的顶格表是**真表**（md 实测 1 张）。
# 只认「整行就是标签」，带任何其它文字（`x <div>`）仍是段落。
_HTML_TAG_ONLY_RE = re.compile(
    r"^</?[A-Za-z][A-Za-z0-9-]*(?:[ \t][^<>]*)?/?>[ \t]*$")

def _list_cannot_interrupt(line: str, para_open: bool) -> bool:
    """非 1 起始的有序列表不能打断段落（CommonMark）。

    `para` + `2. item` 里那行只是**段落续行**：既不开启列表，也不建立新的容器。
    漏掉这条会让其后缩进的 `<!--` / 围栏被当成「项内开块」，随后又被第 0 列的
    表行按「容器已退出」中断 —— 于是把本该整段被注释/围栏吞掉的表切了出来
    （第 130 轮 F3a/F3b：md=0 / 我方 1 张的幽灵表）。
    只在段落仍开着时成立：空行之后 `2. item` 是正常列表（md=1）。

    **挂到「列表上下文更新处」时必须再加「段落所属容器」这一维**（第 139 轮
    定案，取代第 131 轮的「只用在围栏同行一处」）：第 131 轮直接把它加到
    `elif _LIST_START_RE.match(raw)` 上，5 个形状变坏、其中 3 条是静默漏表
    （`p\n2. <pre>`、`- a\n  z\n2.`、`p\n=\n2.`、`> a\n  z\n2.`、
    `10. a\n  z\n2.` 各接缩进开块 + 顶格表）。根因是那种写法只有布尔
    `para_open`，无法区分「段落在顶层」与「段落开在内层项/引用里」——后者的
    第 0 列标记本就会退出该容器、理应开列表。因此闸的正确形状是
    `_list_marker_is_para_cont()`：只有「段落开着 + 没有任何活跃列表列 +
    不在引用运行里」三者同时成立，才把该标记判为顶层段落续行。
    """
    if not para_open:
        return False
    _m = re.match(r"^ {0,3}(\d{1,9})[.)]", line)
    return bool(_m) and int(_m.group(1)) != 1

def _list_marker_is_para_cont(line: str, para_open: bool, list_cols,
                              quote_run: bool, para_quote: bool = False,
                              prev_vis: str | None = None) -> bool:
    """顶层段落里的非 1 起始有序标记只是段落续行，绝不建立容器。

    第 139 轮 F3a/F3b/R131a 三条幽灵表的共同根因：`para` + `2. item` 之后跟着
    缩进的 `<!--` / 围栏时，那行标记若仍被压进 `list_cols`（内容列 3），后续开块
    就会按「一个并不存在的列表项」取基准 —— 围栏以 3 为 `_floor`，下一行顶格表
    立刻触发「退层结束围栏」；注释块的 `comment_ctx` 变成 `(3, True)`，一遇顶格
    非空行就中断。两者都让 md 真值 0 张的段落被切出表。

    **四个条件缺一不可**（第 131 轮只判 `para_open` 时坏掉 5 个形状）：

    1. 段落开着 —— 空行之后 `2. item` 是真列表；
    2. 没有任何活跃列表列 —— 否则段落属于某个项（`- a\n  z\n2.`、`10. a\n  z\n2.`），
       第 0 列标记本就退出该容器、理应开列表；
    3. 段落不属于引用（`para_quote`）—— `> a\n  z\n2.` 里第 0 列标记同样退出引用，
       md 真值 1 张表（R131e）。注意不能用「本行是否带 `>`」现算：续写行本身没有
       `>` 前缀，必须由段落开启时记下并在段落关闭时清掉；
    4. 上一可见行不是 Setext 下划线 —— `p\n=\n2.` 里 `=` 已把上文收成标题、
       段落不再是「未结束的段落」，标记应正常开列表（R131d，md 真值 1 张表）。

    满足末条才回落到 `_list_cannot_interrupt`（非 1 起始的有序标记）。
    """
    if not (para_open and not list_cols and not quote_run and not para_quote):
        return False
    if prev_vis is not None and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", prev_vis):
        return False
    return _list_cannot_interrupt(line, True)

def _masked_lines(text: str, type7: bool = True, *, quote_run: bool = False) -> list[tuple[int, str, bool]]:
    """返回 (行号, 可见文本, 是否被屏蔽)。屏蔽 = 围栏代码块 / HTML 注释。

    围栏与注释要在**容器结束处**一并结束，否则会跨容器吞掉后面的顶层表：
    `- item\n  ```\n| a | b |` 里那颗围栏开在列表项内、项随第 0 列行结束，
    markdown-it 因此在第 0 列切出 1 张真表，而我们一路屏蔽到 EOF —— 整张表静默
    消失、门禁退出 0（第 106 轮 agy B2/B4 实测 Q21/Q26）。

    quote_run 只用于 nested_table_lines 剥前缀后的重扫；列表列宽只服务于屏蔽边界。
    """
    text = _norm(text)
    _ls = text.split("\n")
    out: list[tuple[int, str, bool]] = []
    fence = None            # (字符, 长度, 所属列表项内容列；顶层为 0)
    in_comment = False
    comment_ctx = (0, False)  # (开启位置的前导宽度, 是否列表上下文)
    in_list = False
    # 活动列表项内容列的栈。旧列表上下文检查仍用最外层；围栏另存开启时的所属列。
    # 单标量会被内层列表覆盖（`- a` 内容列 2、内层 `10. b` 覆盖成 6），于是围栏
    # 自己那一行看起来像「退层」，容器被误判结束、围栏记成顶层围栏而一路屏蔽
    # 到 EOF（第 110 轮 agy M5：md=1 / 我方 dt=0 静默漏过）。
    list_cols: list[int] = []
    pending_blank = False
    # 正在其中的 Type 1 HTML 块标签名（pre/script/style/textarea）。块内是原始
    # 文本，``` 与 <!-- 都不开新块（第 110 轮 agy M10）。
    html1 = None
    # 上一可见行是否留下**未结束的段落**（用于「非 1 起始有序列表不能打断段落」）。
    para_open = False
    # 该段落是否开在引用块里；以及上一可见行（判 Setext 下划线用）。
    # 段落态只有一个布尔，用它判「标记能否开容器」会漏掉容器归属这一维
    # （第 139 轮 R131d/R131e：同一形状在段落属于引用/标题时必须开列表）。
    para_quote = False
    prev_vis = None
    # 处在「到空行为止」的 HTML 块（Type 6 块级标签 / Type 7 整行标签）里。
    html_blank = False
    html_blank_floor = 0
    # 处在「到指定串为止」的 HTML 块里（Type 3 的 `?>`、Type 5 的 `]]>`）。
    html_until = None
    html_until_floor = 0
    for idx, raw in enumerate(_ls):
        lead = raw[:1]
        # 本行是否已退出当前容器（缩进比最外层列表项的内容列更浅）。**必须在下
        # 面更新 list_cols 之前算**：` <!--` 这类行会把 in_list / list_cols 就地
        # 清掉，之后再问就永远问不到「刚才退出过容器」这件事。
        _exit_container = bool(
            raw.strip() and list_cols
            and _indent_width(raw) < min(list_cols)
            and not _LIST_START_RE.match(raw))
        if html_blank:
            if not raw.strip(" \t"):
                html_blank = False          # 空行结束 Type 6/7 块
                para_open = False
                out.append((idx, raw, False))
                continue
            if _exit_container or (html_blank_floor and
                                   _indent_width(raw) < html_blank_floor):
                # Type 6/7 块**没有**跨容器能力：列表项已结束（本行缩进比内容列
                # 更浅）时块随之结束，本行照常参与判定。原实现只在空行结束，于是
                # 「列表项内 `<div>` / `<div class="x">` / `</div>` + 顶格表」整张
                # 表被当成块内容吞掉（第 134 轮 grok B 组 6-9、codex 4）。
                html_blank = False
            else:
                out.append((idx, "", True))  # 块内整行：``` 与 <!-- 都是字面量
                continue
        if html_until is not None:
            if quote_run and raw.strip(" \t") and _indent_width(raw) < html_until_floor:
                html_until = None
                while list_cols and _indent_width(raw) < list_cols[-1]:
                    list_cols.pop()
                in_list = bool(list_cols)
            else:
                out.append((idx, "", True))
                if html_until in raw:
                    html_until = None
                continue
        if fence is not None:
            fch, flen, _fbase = fence
            body = raw.lstrip(" \t")
            ind = _indent_width(raw)
            # 开启、闭合与退层使用同一个所属项内容列；顶层为 0。
            closed = (
                body.startswith(fch * flen)
                and not body.lstrip(fch).strip(" \t")
                and _fbase <= ind <= _fbase + 3
            )
            if closed:
                fence = None
                para_open = False      # 围栏闭合后不恢复旧段落
                out.append((idx, "", True))
                continue
            # 退层行不属于围栏；先退栈，再让同一行重新参与判定。
            if raw.strip(" \t") and ind < _fbase:
                fence = None
                while list_cols and ind < list_cols[-1]:
                    list_cols.pop()
                in_list = bool(list_cols)
            else:
                out.append((idx, "", True))
                continue
        if in_comment:
            if "-->" in raw:
                in_comment = False
                para_open = False       # 注释块闭合，段落不恢复
                _cc_ind, _cc_inlist = comment_ctx
                _pre = raw[:raw.index("-->")]
                _left_container = (_cc_inlist and raw.strip(" \t") and (
                    lead not in (" ", "\t") or _indent_width(raw) < _cc_ind))
                if _left_container and _pre.strip() and \
                        not set(_pre.strip()) - set("| \t"):
                    # 注释开在列表项内、闭合行掉回第 0 列 => 容器已退出，本行不再是
                    # HTML 块的一部分，`|` 前缀是真的表头（T108e，md=1）。
                    out.append((idx, raw, False))
                    continue
                # 顶层注释（comment_ctx 前导 0 / 非列表）的闭合行整行属块：
                # 放行 `|-->` 当表头会与下一行分隔行拼出幽灵表（agy G11 md=0）。
                # CommonMark Type 2 以「含 `-->` 的整行」结束：该行 `-->` 之后的内容
                # 仍属这个 HTML 块、不参与 Markdown 块解析。原实现把尾部放行，让
                # `<!-- d -->| --- | --- |` 去当分隔行，切出渲染时不存在的表
                # （第 107 轮 agy BLK-6）。
                out.append((idx, "", True))
                continue
            cind, cinlist = comment_ctx
            if cind > 0 and cinlist and raw.strip(" \t") and (
                    lead not in (" ", "\t") or _indent_width(raw) < cind):
                in_comment = False
                para_open = False       # 容器退出，注释块随之中断
            else:
                out.append((idx, "", True))
                continue
        # —— 以下只处理可见行：先更新列表上下文（只影响上面两条提前结束规则）——
        if not raw.strip():
            # 空行既结束段落（para_open 清零），又不立即结束列表
            # （`- a\n\n  b` 仍是同一项）——两件事分开记。
            para_open = False
            pending_blank = True
        elif (quote_run and para_open and not list_cols
              and re.fullmatch(r" {0,3}\d{1,9}[.)][ \t]*", raw)):
            out.append((idx, raw, False))
            continue
        elif _LIST_START_RE.match(raw) and not _list_marker_is_para_cont(
                raw, para_open, list_cols, quote_run, para_quote, prev_vis):
            in_list = True
            pending_blank = False
            _lc = _list_content_col(raw) or 0
            _lind = _indent_width(raw)
            if not list_cols:
                list_cols.append(_lc)
            elif _lind >= list_cols[-1]:
                list_cols.append(_lc)      # 嵌套项：压栈，外层内容列仍有效
            else:
                # 逐层退栈再入栈：原来 `list_cols[:] = [_lc]` 会把外层内容列
                # 一起抹掉，随后同级重入子列表时外层消失、缩进围栏被误判成
                # 顶层围栏吞到 EOF（agy 第 111 轮 A1：md=1 / 我方 0 张）。
                while list_cols and _lind < list_cols[-1]:
                    list_cols.pop()
                list_cols.append(_lc)
            # 列表项的内容行留下**活跃段落**：`- item` 之后那条段落在项内是开着的，
            # 因此下一条缩进更浅的普通行是它的惰性续写、而不是容器结束（R134a-e）。
            # 这里只更新 list_cols；段落态统一由循环末尾的可见行归宿计算
            # （`_body_para`），否则同一行会被后面的赋值覆盖掉。
        elif lead not in (" ", "\t") and pending_blank:
            # 空行之后出现第 0 列的非列表行：容器已结束。
            in_list = False
            pending_blank = False
            list_cols.clear()
        elif raw.strip() and list_cols and _indent_width(raw) < min(list_cols) \
                and not _LIST_START_RE.match(raw) \
                and not (para_open and not _opens_block(raw)):
            # 末一条是 CommonMark 的 lazy continuation：项内段落还开着、这行又不是
            # 块级起始时，它只是续写行，容器不结束（第 135 轮 R134a-e）。
            # 缩进小于当前项的内容列 = 已出项（`10. item` 的内容列 4，缩进 3 的行出项）。
            # 不清的话，出项后的顶层围栏会被当成「项内围栏」，遇第 0 列行就提前掐断，
            # 把本该被它吞掉的表切出来（第 108 轮 BLK-3b）。
            in_list = False
            list_cols.clear()
            pending_blank = False
        elif (lead not in (" ", "\t") and _BLOCK_BREAK_RE.match(raw)
              # 反引号围栏的 info 里若还有反引号（````x``` `），它根本不是围栏、
              # 而是段落续行里的行内代码：不能拿它当第 0 列的块级起始去清容器
              # （第 136 轮 F13c：`- item` 后的段落被判结束，项内围栏与项内表全乱）。
              and not (_FENCE_RE.match(raw) and not _is_fence_opener(raw))):
            list_cols.clear()
            # 第 0 列的块级起始（标题/分隔线/围栏/HTML）即使没有前置空行也结束列表项。
            # 注意：这一条在本轮是**防御性**的——变异检查（M107-4 把本分支改成 elif False）
            # 下 150 条判据全绿，因为「第 0 列非空行结束容器」与「退层结束容器」两条
            # 规则已经先把它覆盖了。保留的理由是它表达的是「容器边界」这个事实本身，
            # 而不是某条具体形状的补丁；若将来那两条规则被收窄，这里仍能兜住
            # `- item\n# Heading` 之后 4 空格注释吞表那一类（agy BLK-2c）。
            in_list = False
            pending_blank = False
        elif lead not in (" ", "\t"):
            pending_blank = False
        if html1 is not None and _exit_container:
            # Type 1 块随容器结束：`- <pre>` 的内容列是 2，其后 1 空格的 `<!--`
            # 已经退出列表项 —— markdown-it 在那里结束 html 块，`<!--` 变成顶格
            # 注释块、把后面的顶格表整段吞掉（md=0）。原实现把它当 `<pre>` 的
            # 内容，于是切出了渲染时并不存在的表（第 130 轮 F1a/F2a/F2b 同族）。
            # 退出容器的那一行必须**重新按顶层处理**，所以这里不能 append+continue，
            # 也不能只清状态就 continue（那样这一行仍然不会被当成开块行）。
            html1 = None
            para_open = False
        if html1 is not None:
            # Type 1 HTML 块的内容是原始文本，块内的 ``` / <!-- 一律不开新块。
            # 不屏蔽这两行本身（它们是块边界，G2 仍要报行首 HTML）。
            out.append((idx, raw, False))
            if re.search(r"</%s>" % re.escape(html1), raw, re.I):
                html1 = None
                para_open = False       # Type 1 块闭合，段落不恢复
            continue
        _raw_ind = _indent_width(raw)
        _floor = max((col for col in list_cols if col <= _raw_ind), default=0)
        _html_line = " " * (_raw_ind - _floor) + raw.lstrip(" \t")
        _h1 = _HTML1_RE.match(_html_line)
        if _h1:
            out.append((idx, raw, False))
            if not re.search(r"</%s>" % re.escape(_h1.group(1)), raw, re.I):
                html1 = _h1.group(1).lower()
            continue
        # 列表标记与围栏同行（`- ``` `）：GFM 里这是**项内围栏开启行**。不认它，
        # 次行 `  ``` ` 就会被当成开启行、把项内真正的表一路屏蔽到 EOF
        # （第 110 轮 agy M7：md=1 / 我方 dt=0 静默漏过）。
        _lmf = _LIST_MARKER_RE.match(raw)
        if _lmf:
            _tail_f = raw[_lmf.end():]
            # 列表标记后同行就是 Type 1 HTML 开标签（`- <pre>`）：项内是 HTML 块，
            # 其后到闭合标签的 ``` 都是字面量（agy 第 111 轮 A5：md=1 / 我方 0 张）。
            _h1l = _HTML1_RE.match(_tail_f)
            # 段落续行里的 `<pre>` 是行内 HTML：`p` + `2. <pre>` 的 md 只有
            # 顶格注释块所开的那一段被吞，`<pre>` 本身不开 Type 1 块，更不许
            # 带着 html1 跨过注释（第 139 轮 R131g：旧路径靠「退层结束容器」
            # 顺带清掉 html1 才碰巧正确，闸一生效就暴露成幽灵表）。
            if _h1l and not _list_marker_is_para_cont(
                    raw, para_open, list_cols, quote_run, para_quote, prev_vis):
                out.append((idx, raw, False))
                if not re.search(r"</%s>" % re.escape(_h1l.group(1)), _tail_f, re.I):
                    html1 = _h1l.group(1).lower()
                continue
            _lm = _LIST_MARK_RE.match(raw)
            _ws = (_lm.group(3) or "") if _lm else ""
            _tail_pad = _tail_f
            if _ws:
                _mk = _indent_width(_lm.group(1)) + len(_lm.group(2))
                _wc = _mk
                for _ch in _ws:
                    _wc += 4 - (_wc % 4) if _ch == chr(9) else 1
                if _wc - _mk >= 5:
                    # 空白折算 >=5 列时内容列钉回「标记宽 + 1」，余量是**缩进**：
                    # 标记后 TAB+空格的 ``` 实际落在 4-5 列上，是项内缩进代码而不是
                    # 围栏。按字符数判会误开围栏、吞掉项内真表（agy A3b）。
                    _tail_pad = " " * (_wc - _mk - 1) + _tail_f
            if not _list_cannot_interrupt(raw, para_open):
                if _HTML_BLOCK_TAG_RE.match(_tail_pad):
                    html_blank = True
                    html_blank_floor = _lc
                    para_open = False
                    out.append((idx, raw, False))
                    continue
                if _is_comment_block_opener(_tail_pad):
                    _c_tail = _tail_pad.lstrip(" \t")[4:]
                    if "-->" not in _c_tail:
                        in_comment = True
                        comment_ctx = (_list_content_col(raw) or 0, True)
                    para_open = False
                    out.append((idx, "", True))
                    continue
            if _list_cannot_interrupt(raw, para_open):
                # 非 1 起始的有序列表不能打断上方段落：它只是段落续行，
                # 既不开启列表也不开启围栏（agy A4：para + `0. ``` ` 后的表是真表）。
                pass
            elif _is_fence_opener(_tail_pad):
                _fm = _FENCE_RE.match(_tail_pad)
                _r = _fm.group(2)
                fence = (_r[0], len(_r), _lc)
                out.append((idx, "", True))
                continue
        m = _FENCE_RE.match(raw)
        if m:
            run = m.group(2)
            ch, ln = run[0], len(run)
            # ≥4 列缩进在顶层是缩进代码块（md=0 但不是围栏，其后同缩进的表行
            # 仍属该代码块）；只有在列表项内它才是真围栏（T37 实测）。
            _find0 = _indent_width(m.group(1))
            # 项内的围栏同样有「相对内容列缩进 ≤3」的上限：`- item`（内容列 2）
            # 之后缩进 6 的 ` ``` ` 是项内**缩进代码**而不是围栏，md 因此把后面
            # 的表并进段落（md=0），而我们会把表切出来 —— 幽灵表
            # （第 109 轮 grok fence6/tilde6）。
            if _find0 > _floor + 3:
                m = None
                run = ""
        if m:
            info = raw[m.end():]
            # CommonMark：反引号围栏的 info string 不许再出现反引号
            # （```cmd``` 是行内代码，不是围栏 —— 第 102 轮 codex 复核实测）。
            if ch != "`" or "`" not in info:
                fence = (ch, ln, _floor)
                # 围栏开启：上方段落已被代码块打断。
                # 变异检查 M119-2 证实这行**功能上冗余**——围栏开启后其内各行都被
                # 屏蔽，`<span>` 到不了 Type 7 判定；真正生效的是「围栏闭合」与
                # 「空行」两处清零。保留它表达状态机事实，也防将来收窄那两处。
                para_open = False
                out.append((idx, "", True))
                continue
        _cpos = _comment_open(raw)
        # CommonMark Type 2（HTML 块注释）只认行首（≤3 空格后）的 `<!--`；
        # 段落中段的 `<!--` 是内联 HTML，不打开块注释、后面各行照常解析。
        # 原实现按「行内任意位置」开块，`x <!--` 会把后面的表整段吞掉
        # （第 103 轮 agy 交叉裁决 g10 实测：md=1 张，原实现 0 张）。
        # 列表上下文里放宽到任意缩进：`10. item\n    <!--` 是项内的注释块，
        # 不屏蔽会让项内示例被 G1 误报（第 106 轮 agy Q22 类形状）。
        if _cpos >= 0 and (
            re.match(r"^ {0,3}$", raw[:_cpos])
            # 列表上下文里放宽到任意缩进（不再设「相对内容列 ≤3」上限）：
            # 注释块与围栏不同——它在「出项那一行」就结束（见 in_comment 的退层规则），
            # 不会吞掉后面的顶层表；而缩进 ≥ 内容列+4 的 `<!--` 在 md 里本身就是
            # 项内缩进代码，其后的缩进表行同样不是表。加上限反而让这些字面文本
            # 被 G1 当「嵌套表」报出（纯噪声）。围栏那一档的上限仍然必要
            # （fence6：围栏会吞到 EOF，md=0 而我们会切出表）。
            or (in_list and not raw[:_cpos].strip(" \t"))
        ):
            head, rest = raw[:_cpos], raw[_cpos + 4:]
            # `<!-->` / `<!--->` 不是合法注释（CommonMark 要求 `-->` 收尾且内容
            # 不得以 `>`/`->` 开头），markdown-it 把整行当普通文本、后面的表照常
            # 成表（md=1）；原实现把它当未闭合注释，吞掉后续全部顶层表 —— 静默
            # 漏过（第 106 轮 agy B3 实测 Q24/Q25）。
            if rest.startswith(">") or rest.startswith("->"):
                # 这一行是**独立 HTML 块**（markdown-it 把它原样输出，不并进上方
                # 段落），因此必须清段落态。否则紧随其后的非 1 起始有序项会被
                # `_list_cannot_interrupt` 当成段落续行：列表不开 → `_floor` 仍为 0
                # → 项内围栏的基准算成 0 → 围栏一路吞到 EOF，把项后那张真表整张
                # 静默漏掉（第 141 轮 agy + codex 复核共同报出、我本地复现：
                # `p\n<!-->\n2. item\n   ```\n| a | b |\n| --- | --- |` 的
                # md 真值是 1 张表，修复前我方 0 张且六守卫全空）。
                # 只在「真能成 HTML 块」的缩进下清段落态：CommonMark 的 HTML 块
                # 只认行首 ≤3 空格（相对容器则 ≤ 内容列+3）；缩进更深的 `<!-->`
                # 是段落续行，清段落态会把列表状态清掉、让后面的项内围栏以 floor=0
                # 一路吞到 EOF（第 143 轮 agy 复核报出、我按版本三分位归因：
                # pre141 切出 1 张 → R141 后 0 张，形状
                # `- item\n      <!-->\nz\n  ```\n| a | b |\n| --- | --- |`）。
                # 屏蔽行为保持不变（仍按注释行屏蔽），只把「清状态」这一步收窄。
                if _indent_width(raw[:_cpos]) <= _floor + 3:
                    para_open = False
                out.append((idx, raw, False))
                continue
            if "-->" in rest:
                # 同行闭合的注释块：整行都属 HTML 块（同上 BLK-6），会打断段落；
                # 但只在「真能成 HTML 块」的缩进下清段落态——深缩进的同行闭合注释
                # 是段落续行，清状态会让项内围栏以 floor=0 吞到 EOF（第 143 轮实测：
                # `- item\n      <!-- c -->\nz\n  ```\n| a | b |\n| --- | --- |`
                # 从 1 张掉到 0 张）。屏蔽保持不变，只收窄清状态。
                if _indent_width(raw[:_cpos]) <= _floor + 3:
                    para_open = False
                out.append((idx, "", True))
            else:
                in_comment = True
                para_open = False      # 注释块开启
                comment_ctx = (_indent_width(raw[:_cpos]), in_list)
                out.append((idx, head, False))
            continue
        # Type 3 / Type 5：到显式终止串为止，块内不再开围栏/注释。
        # 开块行本身保持**可见**：G2(html_leading_lines) 要靠它报出「行首 HTML
        # 块」，屏蔽掉就没人报了（T59/T65c/T65d）。块内后续行才屏蔽。
        if _HTML_PI_RE.match(_html_line if quote_run else raw):
            out.append((idx, raw, False))
            if "?>" not in raw:
                html_until = "?>"
                html_until_floor = _floor
            para_open = False
            continue
        if _HTML_CDATA_RE.match(raw):
            out.append((idx, raw, False))
            if "]]>" not in raw:
                html_until = "]]>"
                html_until_floor = 0
            para_open = False
            continue
        # Type 6：块级标签开头，开到空行为止（不要求整行只有标签）。
        if _HTML_BLOCK_TAG_RE.match(raw):
            out.append((idx, raw, False))
            html_blank = True
            html_blank_floor = _floor
            para_open = False
            continue
        # Type 7：整行只有一个标签，且**上方没有活跃段落**才开块（Type 7 不能
        # 打断段落）。`段落后 <span> + 表` 的真值是 1 张真表（实测）。
        if type7 and _HTML_TAG_ONLY_RE.match(raw) and not para_open:
            out.append((idx, raw, False))
            html_blank = True
            html_blank_floor = _floor
            para_open = False
            continue
        out.append((idx, raw, False))
        # `para_open` 要回答的是「这里是否留着**一个未结束的段落**」，而不是
        # 「这行是不是块级行」。一行 `| a | b |` 若下一行不是分隔行，它只是**段落**
        # （Type 7 行内标签不能打断它）；只有真正成表（本行或下一行是分隔行）时
        # 表行才不留段落。用 `_opens_block` 一刀切会让 `| a | b |` + `<span>` 被
        # 误判成开块、吞掉后面合法的表（S210f：md=1 / 我方 0 张）。
        if is_table_row(raw):
            _nxt = _ls[idx + 1] if idx + 1 < len(_ls) else ""
            para_open = not (is_sep(raw) or is_sep(_nxt))
        else:
            # 容器行（列表项 / 引用行）的**内容部分**如果是一段文字，容器内部就留着
            # 一个活跃段落：`- item` 后面缩进更浅的 ` z`、`> > > q` 后面更浅的
            # `> > <em>` 都只是它的惰性续写（R134a-e / R134p-q），容器不结束、
            # 整行标签也不能当 Type 7 开块。原来用 `_opens_block` 一刀切（列表/引用
            # 都算「开块」⇒ 段落已关），两类静默漏过都由此而来。
            _qm = _QUOTE_PREFIX_RE.match(raw)
            _qbody = raw[_qm.end():].strip(" \t") if _qm else ""
            _lmq = _LIST_MARK_RE.match(raw)
            _lbody = raw[_lmq.end():].strip(" \t") if _lmq else ""
            _body = _qbody or _lbody
            _body_para = bool(_body) and not (
                _is_fence_opener(_body)
                or _THEMATIC_RE.match(_body)
                or re.match(r"^#{1,6}(?:[ \t]|$)", _body)
                or _html_block_start(_body)
                or _is_comment_block_opener(_body))
            para_open = (bool(raw.strip()) and
                         (not _opens_block(raw) or _body_para
                          or (quote_run and para_open and not list_cols
                              and _indent_width(raw) >= 4)))
        # 段落归属与「上一可见行」只在段落仍开着时滚动；段落关闭即清零。
        if not para_open or not raw.strip():
            para_quote = False
        elif raw.lstrip(" \t").startswith(">"):
            para_quote = True
        if raw.strip():
            prev_vis = raw
    return out


def _columns_consistent(lines: list[str]) -> bool:
    """表头与分隔行列数是否一致。单独成函数，便于变异检查单独阉割它。

    只比前两行：GFM 对表体行是「少列补空、多列截断」，不整表拒绝。
    """
    return len(_cells(lines[0])) == len(_cells(lines[1]))


def parse_tables(text: str):
    text = _norm(text)
    all_lines = text.split("\n")
    tables: list[list[str]] = []
    table_idxs: set[int] = set()
    skipped: list[str] = []
    block: list[tuple[int, str]] = []
    # 屏蔽结果只算一次：原实现在每个块 flush 时都调一次 _masked_lines(text)，
    # 空行隔开的 N 张小表就是 N 次全文重扫（300/600/1200 张实测 0.32/1.28/5.14 秒，
    # 平方增长 —— codex 第 111 轮复核指出）。下面循环与 _prev_masked 共用这一份。
    _mask_info = _masked_lines(text)
    _masked_set = {_i for _i, _l, _m in _mask_info if _m}

    def flush() -> None:
        # 连续 `|` 行不一定是同一张表：首行可能只是上一张表的表体、或是被 GFM 拒绝
        # 的单行块。GFM 的真值是「从某一行起 表头+分隔行 就成表、表体一路吞到不再
        # 有竖线」，所以整块被拒时要**丢掉首行重试**，不能整块丢弃——否则
        # `| not a table |` 后面那张真表整张静默消失（第 107 轮 agy BLK-8b/8c）。
        if not block:
            return
        lines_all = [ln for _, ln in block]
        # 在整块里找「最早能成表的位置」：表头可能不是块的第一行（第一行可能是
        # 上一张表的表体、或只是一行普通文字）。找不到就把诊断挂在块的开头——
        # 注意此时**不能**把首行丢掉再看，否则「表头与分隔行列数不一致」会被
        # 改写成误导性的「第 2 行不是分隔行」（T14/T15）。
        # 断首重试只能在「块本身是独立一段」时做。块紧跟在列表/引用行之后（无空行）
        # 说明这些竖线行是那段文字的惰性续写，md 不会在其中另起一张表 —— 从块内
        # 第 2 行重试会凭空切出表（S201c：`- item\n| A | B |\n| C | D |\n| - | - |`
        # md 真值 0 张）。注意这里**不能**去问 G4（lazy_table_lines）：G4 自带已知误报，
        # 用它当解析闸会把 `>     code\n| A | B |\n| - | - |`（md 真值 1 张）判成 0 张。
        _prev_i = block[0][0] - 1
        _prev = all_lines[_prev_i] if _prev_i >= 0 else ""
        # 上一行若在屏蔽区（注释/围栏内部），它不是任何容器的一部分：
        # `<!--\n- hidden -->\n| not |\n| a | b |\n| --- | --- |` 的真值是 1 张表
        # （第 109 轮 agy N-SM4e）。
        _prev_masked = _prev_i >= 0 and _prev_i in _masked_set
        _prev_setext = _quote_setext_above(all_lines, _prev_i, _masked_set)
        allow_rescan = bool(_prev_masked or _prev_setext) or not (
            _prev and _prev_opens_lazy_container(_prev, all_lines, _prev_i, _masked_set))
        start = None
        for k in (range(len(lines_all) - 1) if allow_rescan else range(1)):
            sub = lines_all[k:]
            if len(sub) < 2:
                break
            if is_sep(sub[1]) and _columns_consistent(sub):
                start = k
                break
        if start is None:
            lines = lines_all
            if len(lines) < 2:
                _nxt_bare = all_lines[block[0][0] + 1] if block[0][0] + 1 < len(all_lines) else ""
                # 只有表头**恰好 1 列**时 `| x |` + `---` 才是 GFM 单列表；
                # 2 列表头 + 裸 `---` 的真值是 0 张表，说成「认作单列表」是错的
                # （codex 第四轮实测 `| a | b |\n---` md=0）。
                if len(_cells(lines[0])) == 1 and _BARE_SEP_RE.match(_nxt_bare.strip(" \t")):
                    # `| - |` + `---`：GFM 认作一张单列表（裸分隔行省略了行首竖线），
                    # 本扫描器只认行首竖线，因此切不出表。诊断必须说清这一点，
                    # 含糊的「只有 1 行」会让人以为文档写错（codex 第三轮实测）。
                    skipped.append(
                        "第 %d 行起的分隔行缺少行首竖线（GFM 认作单列表，本扫描器不支持）"
                        % (block[0][0] + 1))
                else:
                    skipped.append("第 %d 行起只有 1 行，无分隔行" % (block[0][0] + 1))
            elif not is_sep(lines[1]):
                skipped.append("第 %d 行起第 2 行不是分隔行" % (block[0][0] + 1))
            else:
                skipped.append(
                    "第 %d 行起表头与分隔行列数不一致（表头 %d 列、分隔行 %d 列）"
                    % (block[0][0] + 1, len(_cells(lines[0])), len(_cells(lines[1])))
                )
        else:
            tables.append(lines_all[start:])
            table_idxs.update(idx for idx, _ in block[start:])
        del block[:]

    for idx, line, masked in _mask_info:
        if masked or not is_table_row(line):
            flush()
            continue
        block.append((idx, line))
    flush()
    return tables, table_idxs, skipped


def _list_marker_before(lines: list[str], idx: int):
    """向上找「开启本块」的列表标记行，返回 (标记行, match) 或 None。

    不能只看「紧邻上一非空行」：一个块可以是多行（表体、多行引用），第 2 行起的
    上一行就是块内行而不是列表标记，只看一行会把整块的后续行判到列表之外
    （第 104 轮 T44b 实测：`10. item` + 4 空格引用表只报了第 1 行）。
    跳过连续的表行/引用行后遇到的第一个普通行才是块的开头。
    """
    j = idx - 1
    while j >= 0:
        s = lines[j]
        if not s.strip():
            return None
        st = s.strip()
        if st.startswith("|") or st.startswith(">"):
            j -= 1
            continue
        m = _LIST_MARKER_RE.match(s)
        return (s, m) if m else None
    return None


def _peel_containers(s: str) -> str:
    """逐层剥掉「一个引用标记」或「一个列表标记」（交替），到不再变化为止。

    单次剥一层对 `> - >|a|`（引用→列表→引用）只能得到 `- >|a|`，而
    `_strip_marks` 再剥一层列表标记得到 `>|a|` —— 仍不以 `|` 开头，于是
    这张三层容器里的单列表四个分支全空、静默漏过（第 136 轮 R134t）。
    """
    for _ in range(8):
        _m = _DQ_ONE_RE.match(s)
        if _m:
            s = s[_m.end():]
            continue
        _m2 = _LIST_MARK_RE.match(s)
        if _m2 and _m2.end() < len(s):
            s = s[_m2.end():].lstrip(" \t")
            continue
        break
    return s


# 「引用→列表标记→再来一层引用」的三层前缀（`> - >|a|`）。
_QUOTE_LIST_QUOTE_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)+[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+(?:>[ \t]*)+")

# 「列表标记 + 引用前缀 + 围栏开启」：`- > ``` `。这一行**不是**严格引用行
# （`^ {0,3}>` 要求行首就是 `>`），所以进不了引用段 `_run`；段内就只剩它的
# 闭合行，_masked_lines 会把闭合行当成开启、整段把自己屏蔽掉。第 137 轮实测：
# `- > ``` ` + `  > ``` ` + `  > | a | b |` 在 md 里是 1 张引用表，我方 0 张、
# 六守卫全空（codex 32 例 / agy 第 7 条）。
_LIST_QUOTE_FENCE_RE = re.compile(
    r"^ {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+(?:>[ \t]*)+(`{3,}|~{3,})")


def _container_floor(lines: list[str], idx: int, ind: int) -> int:
    """开块行的容器下界列：开在列表项内取 min(缩进, 内容列)，否则 0。

    「是不是开在项内」只看缩进是不是 ≥ 该项的内容列 —— 比内容列还浅的行
    已经出项，那里的 `<!--` 属于顶层，不能挂在列表项下。
    """
    if ind <= 0:
        return 0
    _mk = _list_marker_before(lines, idx)
    if _mk is None:
        return 0
    _col = _list_content_col(_mk[0]) or 0
    if _col <= 0 or ind < _col:
        return 0
    return min(ind, _col)


def nested_table_lines(text: str) -> list[int]:
    """被缩进或引用前缀包着的表格行（1 起行号）。决策表禁止嵌套。

    `（:?>\\s*)+` 而不是单层 `>`：多层引用（`> > | a |`）与「列表项里的引用表」
    （`    > | a |`）都算嵌套 —— 单层正则对这两种形状返回空，等于静默漏过
    （第 102 轮 agy 复核 D2 实测）。
    """
    text = _norm(text)
    lines = text.split("\n")
    out: list[int] = []
    # 引用前缀里的围栏/注释同样是屏蔽区：把每行的 `>` 链剥掉后再算一次屏蔽，
    # 下标一一对应（只剥前缀、不删行），两组屏蔽直接并集。`> ```  … > ``` ` 与
    # `> <!-- … > --> ` 里的示例表在 md 里只是代码/注释内容（table_open=0），
    # 不屏蔽就会把合法文档判红（第 109 轮 agy N-NFP1a/b）。
    def _dq_depth(s: str) -> int:
        # 必须**逐层**剥：用带 `+` 量词的 `_QUOTE_PREFIX_RE` 一次就吞尽所有 `>`，
        # `_dq_depth` 对任意多层引用恒返回 1，`_k = min(...)` 也跟着恒为 1，
        # 深层引用里的围栏/注释从不屏蔽内层（agy 第 111 轮 A6c）。
        _t, _d = s, 0
        while _d < 8:
            _m = _DQ_ONE_RE.match(_t)
            if not _m:
                break
            _t = _t[_m.end():]
            _d += 1
        return _d

    def _dq_line(s: str, k: int) -> str:
        _t = s
        for _ in range(k):
            _m = _DQ_HEAD_RE.match(_t)
            if not _m:
                break
            _rest = _t[_m.end():]
            # `>` 后跟 tab：按制表位展开到下一档（`>` 占第 1 列），再吃掉「可选的
            # 一个空格」。直接删 `>`+TAB 会把缩进从 5 列压成 2 列、误开围栏吞掉
            # 引用表（agy 第 111 轮 A6b）。
            if _rest[:1] == chr(9):
                # 制表位展开后还要扣掉 `>` 自带的**一个可选空格**：`>` 占第 1 列、
                # TAB 展到第 4 列（3 格），扣 1 格后余 2 格。少减这 1 格会让
                # `>TAB ``` ` 变成 4 列缩进代码、围栏不闭合、把后面的引用表整段
                # 屏蔽（agy 第二轮 #4：md=1 / 我方 0 张、四守卫全空）。
                _rest = " " * (3 - (_m.end() % 4)) + _rest[1:]
            elif _rest[:1] == " ":
                _rest = _rest[1:]
            _t = _rest
        return _t

    # 逐段（连续的引用行）算屏蔽：引用里的围栏只吞**同一段引用**里的行，
    # 全局剥前缀再算会让它吞掉顶层内容（第 109 轮 fuzz 实测 3 例静默漏过）。
    def _strip_marks(s: str) -> str:
        # 列表标记可以**连续多颗**（`- - |x`）。只剥一颗时项体仍是 `- |x`，
        # 既不 startswith("|")、`_cells` 又是 2 格，嵌套列表里的表整张
        # 静默消失（第 121 轮 codex S1）。剥到不再匹配为止。
        for _ in range(8):
            _m = _LIST_MARK_RE.match(s)
            if not _m or _m.end() >= len(s):
                break
            s = s[_m.end():].lstrip(" \t")
        return s

    def _comment_open_before(stop: int):
        """`lines[:stop]` 里未闭合注释块的下界列（int），没有则 None。

        三件事必须一起判，只判「整行是 `<!--`」会在容器边界上全错（第 136 轮
        F11a/R134m/R134n/R134o 四条静默漏过）：
        1. **围栏内的 `<!--` 不是注释开头**：` ``` ` + `<!--` + ` ``` ` 里那行是
           围栏内容（md 的 table_open 来自围栏之后），把它当注释会让后面的引用表
           整段被屏蔽；
        2. **缩进 ≥4 的不是注释开头**：`    <!--` 是缩进代码，块解析根本不认它；
           只有「顶层 0..3 列」或「列表项内相对内容列 0..3 列」才是 Type 2 开头；
        3. 返回值是**这条注释还能活到哪一列**（容器下界）：注释开在列表项内时，
           后续行缩进跌破项内容列就说明容器结束、注释也随之结束 —— 调用方拿它
           和引用段首行的内容缩进比较，决定要不要把这颗注释带进段里。
        """
        _open = None
        _fence = None
        for _j in range(stop):
            _raw = lines[_j]
            _s = _raw.strip()
            if _fence is not None:
                _b = _raw.lstrip(" \t")
                if _b.startswith(_fence[0] * _fence[1]) and \
                        not _b.lstrip(_fence[0]).strip(" \t"):
                    _fence = None
                continue
            if _open is not None:
                if "-->" in _s:
                    _open = None
                continue
            _m = _FENCE_RE.match(_raw)
            if _m and _is_fence_opener(_raw):
                _run = _m.group(2)
                _fence = (_run[0], len(_run))
                continue
            _ind = _indent_width(_raw)
            _floor = _container_floor(lines, _j, _ind)
            if _s == "<!--" and _ind - _floor <= 3:
                _open = _floor if _floor else _ind
        return _open

    masked_q: set[int] = set()
    # 探针开关：段重建时是否允许整行标签（Type 7）开块。段落态在重建后是丢的，
    # 深层引用里的懒续写标签会被误当 Type 7 开块、把该段剩余行整段屏蔽
    # （R134p/R134q）。改为 False 会让引用段内的 `<!--` 也不再被 Type 7 块吞掉，
    # 与既有 T114b/T119c 的期望冲突 —— 取舍见下方 _type7_run 的最终值。
    _type7_run = True
    _run: list[int] = []

    def _fix_local_mask(ml, base, off, rawi, _pre_leaf):
        """把段内局部屏蔽里「其实已被容器结束」的部分去掉（第 136 轮）。

        两个真值事实，只靠全局屏蔽算不出来：
        1. **Type 1 原始块**（`<pre>`）：块内那颗 ``` 不是围栏、`<!--` 不是注释，
           屏蔽只该覆盖 opener..closer，其后各行照常参与判定。原实现让那颗假围栏
           一直吃到段尾（R131b：md=1 / 我方 0 张 / 守卫全空）。
        2. **开块没在本段内闭合**时，它就是被「容器结束」掐断的：段内一旦出现
           缩进比 opener 更浅的非空行，说明容器（列表项）已经结束，本行起不再是
           块内容（R134s 的项内围栏、R134v 的项内 `<?`）。真正闭合在本段内的
           围栏/注释不受影响（T109y/T109z 的示例表仍被正确屏蔽）。
        """
        _i0 = off if off else 0
        _h1_start = off - 1 if _pre_leaf and _HTML1_RE.match(_pre_leaf) else _i0
        _m1 = _HTML1_RE.match(base[_h1_start]) if _h1_start < len(base) else None
        if _m1:
            _tag = _m1.group(1).lower()
            for _j in range(_h1_start, len(base)):
                if re.search(r"</%s>" % re.escape(_tag), base[_j], re.I):
                    return list(range(_i0, _j + 1)) if _j >= _i0 else ml
            if _h1_start < _i0:
                return list(range(_i0, len(base)))
        _out = []
        _i = 0
        while _i < len(ml):
            _j = _i
            while _j + 1 < len(ml) and ml[_j + 1] == ml[_j] + 1:
                _j += 1
            _grp = ml[_i:_j + 1]
            # 开块行**自己通常不被屏蔽**（`<?`/`<pre>`/`<!--` 行可见，内容才屏蔽），
            # 所以先看组首、再往上看一行，谁像开块就算谁（R134v 的组首是 `|a|`，
            # 真正的开块是上一行的 `<?`）。
            _op = base[_grp[0]] if _grp[0] < len(base) else ""
            if _grp[0] > 0 and _grp[0] - 1 < len(base):
                _pv = base[_grp[0] - 1]
                if (_FENCE_RE.match(_pv) and _is_fence_opener(_pv)) or \
                        _HTML1_RE.match(_pv) or _HTML_PI_RE.match(_pv) or \
                        _HTML_CDATA_RE.match(_pv) or _comment_open(_pv) >= 0:
                    _op = _pv
            _b = _op.lstrip(" \t")
            _closed = True
            _fm = _FENCE_RE.match(_op)
            if _fm and _is_fence_opener(_op):
                _r = _fm.group(2)
                _closed = any(
                    base[_x].lstrip(" \t").startswith(_r[0] * len(_r))
                    and not base[_x].lstrip(" \t").lstrip(_r[0]).strip(" \t")
                    for _x in _grp[1:])
            elif _HTML_PI_RE.match(_op):
                _closed = any("?>" in base[_x] for _x in _grp[1:])
            elif _HTML_CDATA_RE.match(_op):
                _closed = any("]]>" in base[_x] for _x in _grp[1:])
            elif _comment_open(_op) >= 0:
                _closed = any("-->" in base[_x] for _x in _grp[1:])
            if not _closed:
                _oi = _indent_width(_op)
                _ori = rawi[_grp[0]] if _grp[0] < len(rawi) else 0
                for _x in _grp[1:]:
                    _xi = _indent_width(base[_x])
                    _xr = rawi[_x] if _x < len(rawi) else 0
                    if base[_x].strip() and (_xi < _oi or (_ori > 0 and _xr < _ori)):
                        _out.extend(_grp[:_x - _grp[0]])
                        break
                else:
                    _out.extend(_grp)
                _i = _j + 1
                continue
            _out.extend(_grp)
            _i = _j + 1
        return _out

    def _flush_run() -> None:
        if not _run:
            return
        # 只剥到**本段最小引用深度**：`> > ``` ` 开在内层引用里，深度 1 的行
        # 不在那颗围栏内；一律剥到 0 会让内层围栏吞掉本该成立的表
        # （第 110 轮 agy M9：md=1 / dt=0）。
        _k = min(_dq_depth(lines[i]) for i in _run)
        _txt = "\n".join(_dq_line(lines[i], _k) for i in _run)
        # 段前缀处在**未闭合注释**里时，段内的 ``` 不是围栏开启（注释内容不参与
        # 块解析）：`<!--\n> ```\n> -->\n> |x\n> |-` 里那颗围栏会把后面的
        # 引用表一路屏蔽成静默漏过（第 121 轮 codex S3）。补一颗注释开头再算，
        # 让局部屏蔽与全局口径一致（下标相应右移 1）。
        _cb = _comment_open_before(_run[0])
        # 段首内容缩进跌破注释的下界 ⇒ 注释所在的容器（列表项）已经结束，
        # 这颗注释不能带进本段（`- item` + 2 列 `<!--` + 顶格引用表）。
        _carry = _cb is not None and _indent_width(_dq_line(lines[_run[0]], _k)) >= _cb
        # 段首前一行若是「列表标记 + 引用 + 围栏开启」，且段内首行正是它的闭合行，
        # 就把这条开启行补回段首：只看到闭合行时它会被当成开启，整段屏蔽、引用表
        # 静默消失（第 137 轮 codex 32 例 / agy 第 7 条）。
        _pre_fence = ""
        _pre_leaf = ""
        if _run[0] > 0:
            _pm = _LIST_QUOTE_FENCE_RE.match(lines[_run[0] - 1])
            if _pm:
                _pch = _pm.group(1)[0]
                _plen = len(_pm.group(1))
                _first = _dq_line(lines[_run[0]], _k).lstrip(" \t")
                if _first.startswith(_pch * _plen) and \
                        not _first.lstrip(_pch).strip(" \t"):
                    _pre_fence = _pch * _plen
            _prev = lines[_run[0] - 1]
            _lm = _LIST_MARK_RE.match(_prev)
            if _lm and not (_carry or _pre_fence):
                _tail = _prev[_lm.end():]
                if (_indent_width(lines[_run[0]]) == _list_content_col(_prev)
                        and _dq_depth(_tail) == _k
                        and _dq_depth(lines[_run[0]]) == _k):
                    _leaf = _dq_line(_tail, _k)
                    if _HTML1_RE.match(_leaf) or _HTML_TAG_ONLY_RE.match(_leaf) or (
                        not _opens_block(_leaf) and not _html_block_start(_leaf)):
                        _pre_leaf = _leaf
        _scan = (("<!--\n" if _carry else "")
                 + (_pre_fence + "\n" if _pre_fence else "")
                 + (_pre_leaf + "\n" if _pre_leaf else "") + _txt)
        _off = bool(_carry) + bool(_pre_fence) + bool(_pre_leaf)
        _ml = [_li for _li, _l, m in _masked_lines(_scan, type7=_type7_run, quote_run=True)
               if m and _li >= _off]
        _base = _scan.split("\n")
        # 原始缩进（含 `>` 前面的空格）：项内围栏常写成 `  > ````，剥掉引用前缀后
        # 内容缩进是 0，只有原始缩进能看出「下一行已经出项」。
        _rawi = [0] * len(_base)
        for _i2, _ri in enumerate(_run):
            _rawi[_i2 + _off] = _indent_width(lines[_ri])
        for _li in _fix_local_mask(_ml, _base, _off, _rawi, _pre_leaf):
            masked_q.add(_run[_li - _off])
        _run.clear()

    for _i, _l in enumerate(lines):
        # 严格版：4 空格缩进的引用行不是引用（是缩进代码），必须断开这一段，
        # 否则它里面的围栏会把段外真表一起屏蔽（agy 第 111 轮 A6a）。
        if _QUOTE_PREFIX_STRICT_RE.match(_l):
            _run.append(_i)
        else:
            _flush_run()
    _flush_run()
    for idx, _line, masked in _masked_lines(text):
        if masked or idx in masked_q:
            continue
        raw = lines[idx]
        # 路线 A 的唯一口径：本扫描器只认**第 0 列**的表行，所以「不在第 0 列的含竖线
        # 行」我们一律看不见 —— 不论缩进 1 格还是 8 格、是空格还是 tab，全部必须报。
        #
        # 早先按「列表项内容列 band」精确判 1–3 空格是否属惰性续行，只能覆盖「紧邻列表
        # 标记」一种上下文：空行夹层、嵌套列表、tab、引用容器整批漏成静默漏过
        # （第 105 轮 65 例与 markdown-it 对拍实测 18 条）。精确建模这些正是被否掉的
        # 路线 B，所以改成正向定义。代价是少数 md=0 的形状会多报（缩进代码块里的示例
        # 表），按路线 A「宁误报、不漏过」接受；真实文档实测 0 例（53 个文档 7 处命中
        # 全部位于围栏内，屏蔽层照旧豁免）。
        if re.match(r"^[ \t]+[|]", raw):
            out.append(idx + 1)
            continue
        # 引用前缀：`>` 后可跟任意空白。GFM 的引用标记只吃一个空格，其余空白算内容，
        # 但 `>  > | a | b |` 仍被 markdown-it 判成 1 张引用表（第 106 轮 codex 复核
        # 实测）：原 `[ \t]?` 只吃一个空格，剩下的 `  > |` 既不 startswith("|")、
        # 下一行也匹配不上分隔行，四个守卫全空 → 整张表静默消失、门禁退出 0。
        # 故按 `[ \t]*` 放开：前缀一路吃完，`rest` 直接以 `|` 开头即报。
        # `>     |`（引用里的缩进代码）因此也被报 —— 按路线 A 宁多报。
        m = _QUOTE_PREFIX_RE.match(raw)
        if m:
            rest = raw[m.end():]
            # 先剥掉引用标记后的前导空白再判行首竖线：`>  | a | b |`（> 后两个空格）
            # 与 `>\t| a |` 在 GFM 里仍是引用表（md=1），拿 `rest` 直接 startswith("|")
            # 会因为首个字符是空白而漏报（第 103 轮 agy g6 / 第 105 轮 N5 实测）。
            # 广覆盖：剥完前缀以 `|` 开头就报，不再区分「几列缩进是不是代码」——
            # `>     | a |`（项内缩进代码，md=0）也报，按路线 A 宁多报。
            body_q = rest.lstrip(" \t")
            # 引用里先来一颗列表标记再给表头（`> - |x`）：只剥引用前缀时 body_q
            # 是 `- |x`，既不 startswith("|")、`_cells` 又是 2 格，整张表静默
            # 消失（第 121 轮 codex S2）。再剥一层列表标记。
            body_q2 = _strip_marks(body_q)
            if body_q.startswith("|") or body_q2.startswith("|"):
                out.append(idx + 1)
                continue
            # 引用块里省略行首竖线的表：`> a | b` + `> --- | ---` 在 GFM 里**是**一张
            # 引用表（markdown_it 实测 1 张），但本扫描器只认行首 `|`，什么都不返回，
            # 三个守卫也全空 → 整张表静默消失、门禁退出 0（第 103 轮实测 c09）。
            # 判据形状固定为「带竖线的引用行 + 紧跟一行引用分隔行」，避免把引用里
            # 普通的含竖线文字误报。
            # 分隔行必须**自带竖线**才算「省略行首竖线的引用表」：`> foo | bar`
            # 紧跟 `> ---` 在 GFM 里是引用内的 setext 标题（md=0），原实现把它
            # 报成表（第 106 轮 agy Q07 假红）。
            if "|" in rest:
                nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
                nm = _QUOTE_PREFIX_RE.match(nxt)
                if nm:
                    body_n = nxt[nm.end():].strip(" \t")
                    # 分隔行自带竖线 = 省略行首竖线的多列引用表；不带竖线时只有
                    # **1 列表**仍是表（`> a |` + `> ---`，md=1 张）——2 列以上是
                    # setext 标题（`> foo | bar` + `> ---`，md=0）。原实现一律要求
                    # 带竖线，1 列引用表就整张静默消失（第 107 轮 agy BLK-1）。
                    if (_SEP_LINE_RE.match(body_n)
                            or _bare_sep_ok(nxt[nm.end():])) and (
                            "|" in body_n or len(_cells(body_q2)) == 1):
                        out.append(idx + 1)
                        out.append(idx + 2)
        # 列表项**首行**就是表头（`- |a|` + 缩进分隔行）：上面的 `^[ \t]+[|]`
        # 只覆盖「本行以缩进 + 竖线开头」，列表标记先行时整张表静默消失
        # （第 108 轮 codex S2）。项内引用表（`- > a|b` + `  > -|-`）同理（S3）。
        lm2 = _LIST_MARK_RE.match(raw)
        if lm2:
            body2 = raw[lm2.end():].lstrip(" \t")
            nxt2 = lines[idx + 1] if idx + 1 < len(lines) else ""
            nxt_body = nxt2.lstrip(" \t")
            qm2 = _QUOTE_PREFIX_RE.match(nxt_body)
            if body2.startswith(">") and qm2 and "|" in body2:
                core = nxt_body[qm2.end():].strip(" \t")
                # 1 列引用表的分隔行可以没有竖线（`- > a |` + `  > ---`），
                # `_SEP_LINE_RE` 要求有竖线会整条漏报（第 109 轮 agy N-SM6c）。
                if "|" in body2 and (_SEP_LINE_RE.match(core) or _BARE_SEP_RE.match(core)):
                    out.append(idx + 1)
                    out.append(idx + 2)
                    continue
            body2b = _strip_marks(body2)
            if (body2.startswith("|") or body2b.startswith("|")) and (
                    _SEP_LINE_RE.match(nxt_body)
                    or _bare_sep_ok(nxt2, _list_content_col(raw) or 0)):
                out.append(idx + 1)
                out.append(idx + 2)
            # 「列表（可多颗）+ 引用 + 省略行首竖线的表头」：`- - > a|` + `    > --`
            # 剥完列表标记后 body2b 是 `> a|`，既不以 `|` 开头（上一支不认），也不满足
            # 上面 `body2.startswith(">")`（那颗 `-` 挡着）⇒ 三个分支全空、整张引用表
            # 静默消失（第 144 轮 codex/agy 复核实测 md=1 / 我方 0 / 六守卫全空）。
            # 分隔行判据沿用「1 列表可省竖线」的既有口径（line 1269）：`> --` 仍是
            # 分隔行，而 `- - a | b` + `> ---`（md=0 的 setext 两列）不得误报。
            _qm3 = _QUOTE_PREFIX_RE.match(body2b)
            if _qm3:
                _rest3 = body2b[_qm3.end():].strip(" \t")
                _nm3 = _QUOTE_PREFIX_RE.match(nxt_body)
                _core3 = nxt_body[_nm3.end():].strip(" \t") if _nm3 else ""
                if "|" in _rest3 and (
                        _SEP_LINE_RE.match(_core3)
                        or _BARE_SEP_RE.match(_core3)
                        or is_sep(_core3)) and (
                        "|" in _core3 or len(_cells(_rest3)) == 1):
                    out.append(idx + 1)
                    out.append(idx + 2)

    # Pass B：屏蔽层之外的两类形状（屏蔽层会把它们整行藏掉，走不到上面的分支）。
    # ① 多层容器里以竖线开头的行（`> - >|a|`）：剥掉一层 `>` 再剥列表标记后仍以
    #    `>` 开头，四个分支都不认，整张引用表静默消失（第 136 轮 R134t）。
    # ② 行内注释在同一行闭合、该行本身仍是表头（`|a-->|` + `|-|`）：_masked_lines
    #    把整行记成注释内容，其后单独一行分隔行凑不出表（第 136 轮 R134r）。
    for _i2, _raw2 in enumerate(lines):
        # 只认「引用→列表→引用」三层交替前缀：更宽的「剥壳后以 | 开头」会把
        # `- | a | b |`（已有 lm2 分支，第 1 行会被重复记）一起收进来，
        # T49b 实测从 [2] 变成 [1, 2]。
        if _QUOTE_LIST_QUOTE_RE.match(_raw2):
            out.append(_i2 + 1)
        if "-->" in _raw2 and "|" in _raw2:
            _nxt2 = lines[_i2 + 1] if _i2 + 1 < len(lines) else ""
            _nb = _nxt2.strip()
            # 分隔行判据必须用 `is_sep`：`_SEP_LINE_RE` 是「单元格列表」形态
            # （`--- | ---`，不带到行首竖线），拿它判 `|---|` 恒为假（第 136 轮
            # R134r 首次实现实测）。
            if (is_sep(_nb) or _BARE_SEP_RE.match(_nb)) \
                    and _comment_open_before(_i2) is not None:
                out.append(_i2 + 1)
    return sorted(set(out))


# 前导只认**空格**：tab 在 CommonMark 里按列展开，`\t- item` 是缩进代码而不是列表
# （`\s{0,3}` 把 tab 当一个字符，会让 `\t- item` 假装是列表项 —— 第 107 轮 agy FR-5）。
_LIST_MARKER_RE = re.compile(
    r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]{1,4}(?=[^ \t]|$)|$)")
# thematic break：整行只有 3 个以上 `-`/`*`/`_`（可带空格）。`- - -` 会被
# _LIST_MARKER_RE 当成「`- ` + 列表内容」，但它不开启列表、也不产生懒续写。
_THEMATIC_RE = re.compile(r"^\s{0,3}(?:[-*_][ \t]*){3,}$")
_QUOTE_RE = re.compile(r"^ {0,3}>")


def _is_fence_opener(line: str) -> bool:
    """该行是否真的开一个围栏代码块（缩进 ≤3；反引号围栏的 info 里不许再有反引号）。"""
    m = _FENCE_RE.match(line)
    if not m:
        return False
    if _indent_width(m.group(1)) > 3:
        return False
    run = m.group(2)
    if run[0] == "`" and "`" in line[m.end():]:
        return False
    return True


def _is_comment_block_opener(line: str) -> bool:
    """该行是否开一个 HTML 注释块（≤3 空格后的行首 `<!--`，不是行内 `<!--`）。

    `<!-->` / `<!--->` 不是合法注释（CommonMark 要求以 `-->` 收尾且内容不得以
    `>`/`->` 开头），markdown-it 把它们当 html_block 但**不吞后续行**——所以它们
    也不能当 G4 回溯的块边界，否则其后的懒续写幽灵表会漏报（第 108 轮 GHOST-c）。
    """
    pos = _comment_open(line)
    if pos < 0:
        return False
    if not line[:pos].strip(" \t") and _indent_width(line[:pos]) <= 3:
        rest = line[pos + 4:]
        if rest.startswith(">") or rest.startswith("->"):
            return False
        return True
    return False


def _opens_block(line: str) -> bool:
    """该行是否**自己开启一个块**（因此其后没有「活跃段落」可被懒续写）。

    `2. item` 这类有序标记只有在段落还开着时才不能打断段落（CommonMark）；
    上方是标题/分隔线/围栏/注释/缩进代码/列表项时没有段落，它就是正常容器。
    （第 109 轮 agy N-GT4/GT5：原实现无条件按「非 1 起始号不能打断段落」处理，
    `# h` 与 `---` 之后的 `2. item` 全部漏判成非容器 → 幽灵表。）
    """
    if not line.strip(" \t"):
        return True
    if _LIST_MARKER_RE.match(line) or _QUOTE_RE.match(line):
        return True
    if _THEMATIC_RE.match(line) and _indent_width(line) <= 3:
        return True
    if re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", line):
        return True
    if _is_fence_opener(line) or _is_comment_block_opener(line):
        return True
    if _indent_width(line) >= 4:
        return True
    return bool(is_table_row(line))


def _html_block_start(tail: str) -> bool:
    """列表项内容是否**只由 HTML 块起点构成**（因此没有活跃段落可懒续写）。

    `- <pre>` / `- <script>` / `- <span>` / `- <pre>x</pre>` 这些项的段落被 HTML
    块取代，紧随其后的顶格表是真表（markdown-it 实测 md=1，第 127 轮 A1/A2/A4/A13）。
    但 `<span>text` 这类带尾随文字的 Type 7 不算块起点（md=0，表行仍是惰性续写）。
    """
    s = tail
    if not s:
        return False
    if _HTML_TAG_ONLY_RE.match(s):
        return True
    if _is_comment_block_opener(s):
        return True
    if s.startswith("<?") or s.startswith("<![CDATA["):
        return True
    if s.startswith("<!"):
        # CommonMark Type 4 要求 `<!` 后紧跟 ASCII 字母（`<!DOCTYPE x>`）。原来
        # 一刀切把所有 `<!` 当块起点，于是 `<!-` / `<!1` 这种普通段落被当成 HTML
        # 块，`> <!-` + `> =` 后面那张真表整张静默丢失（第 145 轮 agy 实测
        # md=1 / 我方 0 / 六守卫全空）。
        return bool(re.match(r"<![A-Za-z]", s))
    if re.match(r"(?i)<(?:pre|script|style|textarea)(?=[\s/>]|$)", s):
        return True
    return False


def _indented_para_after_item(lines: list[str], idx: int, masked) -> bool:
    """表行上方是否是「列表项内的缩进段落续行」（是则表行只是它的懒续写）。

    `- item` + `  ---`（项内分隔线，结束上一段）+ `  z`（重开段落）+ 表 与
    `- item` + `  # h` + `  z` + 表 的 md 真值都是 0 张；G3 的回溯会在项内
    `---`/`# h` 处 break，静默放行（第 127 轮 B2/B3 实测六守卫全空）。

    排除项（都说明项内没有活跃段落）：上一行自身是块起始（标题/分隔线/围栏/
    注释/缩进代码）、标记与续行之间夹着围栏或注释开块、续行缩进小于内容列。
    """
    j = idx - 1
    while j >= 0 and (j in masked or not lines[j].strip(" \t")):
        j -= 1
    if j < 0:
        return False
    prev = lines[j]
    if prev[:1] not in (" ", "\t") or is_table_row(prev):
        return False
    if _opens_block(prev):
        return False
    ind = _indent_width(prev)
    for k in range(j - 1, -1, -1):
        if k in masked:
            return False
        s = lines[k]
        if not s.strip(" \t"):
            continue
        _st = s.strip(" \t")
        if _is_fence_opener(_st) or _is_comment_block_opener(_st):
            return False
        lm = _LIST_MARKER_RE.match(s)
        if lm:
            col = _list_content_col(s) or 0
            if not col or ind < col:
                return False
            for kk in range(k + 1, j):
                if kk in masked:
                    continue
                t = lines[kk]
                if t.strip(" \t") and _indent_width(t) < col and not is_table_row(t):
                    return False
            return True
        # 项内分隔线（缩进 ≥ 续行）只是该项内部的一个块，段落会在其后重开；
        # 只有比续行更浅的分隔线才把列表项整个结束（`- item` + 顶格 `---`）。
        if _THEMATIC_RE.match(s) and _indent_width(s) <= 3 \
                and _indent_width(s) < ind:
            return False
        if _QUOTE_RE.match(s):
            return False
    return False


_QMARK_RE = re.compile(r" {0,3}>")


def _quote_depth_leaf(line: str, eat_ws: bool = False):
    """返回 (引用深度, 去掉全部 `>` 前缀后的叶子文本)。非引用行返回 (0, 整行)。

    `eat_ws=False`（默认）是**逐层宽松**口径：`>` 后只在「恰好一个空格」时吃掉，
    ≥2 个空格一律留着当缩进。`_prev_opens_lazy_container` 依赖这个口径判断
    「容器里还有没有活跃段落」——第 145 轮 A/B 实测：改成严格口径会让 9 条
    「缩进块/段落续行不能打断段落」的形状（`>    >     ``` ` 等）从 ok 退化为
    幽灵表，所以那条调用链保持原样。

    `eat_ws=True` 是 CommonMark 的**标记空白**口径，只给「这一行是不是引用内的
    Setext 下划线 / 段落行」这类**文本形态**判断用：入口先把 TAB 按 4 列制表位
    展开（cmark 的制表位就是「推进到下一个 4 的倍数」），此后每层吃掉恰好一个
    空白。原来 TAB 既不展开、≥2 空格又不吃，叶子缩进被算大 1~2 列：TAB 后接
    `===` 得 4 列（被当缩进代码）、4 个空格后接 `===` 得 4 列（真值 3 列），
    于是紧随的顶格真表整张静默丢失（第 145 轮实测 7 条 md=1 / 我方 0 / 守卫全空）。
    """
    if eat_ws:
        line = line.expandtabs(4)
        i = 0
        depth = 0
        while True:
            m = _QMARK_RE.match(line, i)
            if not m:
                break
            depth += 1
            i = m.end()
            if line.startswith(" ", i):
                i += 1
        return depth, line[i:]
    i = 0
    depth = 0
    while True:
        m = _QMARK_RE.match(line, i)
        if not m:
            break
        depth += 1
        i = m.end()
        # `>` 后允许吃掉一个空格（两个空格起算缩进，留给缩进代码判定）
        if line.startswith(" ", i) and not line.startswith("  ", i):
            i += 1
    return depth, line[i:]


# 「块是不是真的开着」用的形状（第 145 轮：只按子串判断会把孤立闭合符当块闭合）。
_COMMENT_OPEN_RE = re.compile(r"<!--")
_COMMENT_CLOSE_RE = re.compile(r"-->")
_PI_OPEN_RE = re.compile(r"<\?")
_PI_CLOSE_RE = re.compile(r"\?>")
_B1_OPEN_RE = re.compile(r"(?i)<(?:pre|script|style|textarea)(?=[\s/>]|$)")
_B1_CLOSE_RE = re.compile(r"(?i)</(?:pre|script|style|textarea)\s*>")
# 整行就是一段标题串（`"t"` / `'t'` / `(t)`）；LRD 的标题行必须**整行**才是标题。
_LRD_TITLE_RE = re.compile(r"""(?:"[^"]*"|'[^']*'|\([^)]*\))""")
# 完整但**没有**标题的链接引用定义：`[x]: /u`、`[x]: <u>`。
_LRD_NOVEL_TITLE_RE = re.compile(
    r"\[[^\]\s][^\]]*\]\s*:\s*(?:<[^>]*>|\S+)\s*$")
# 只写了标签的链接引用定义（`[x]:`）：**下一行**整行就是它的目的地址，所以下划线
# 落在再下一行时同样不是 Setext。漏掉这条时 `[x]:` + `"t"` + `===` 的顶格表会被
# 当成真表切出（md 真值 0 张，第 145 轮实测）。
_LRD_LABEL_ONLY_RE = re.compile(r"\[[^\]\s][^\]]*\]\s*:\s*$")


def _quote_block_open_above(lines, i, depth, opener_re, closer_re, masked):
    """`lines[:i]` 里同深度上「`opener_re` 开过且没被 `closer_re` 闭过」吗。

    只统计与当前行同引用深度的行：跨容器比较没有意义（`> <!--` 不会让顶层的
    `-->` 变成注释结尾）。遇到同深度的闭合行即判定「块已结束」，返回 False。
    """
    for j in range(i - 1, -1, -1):
        if j in masked:
            continue
        d, leaf = _quote_depth_leaf(lines[j], eat_ws=True)
        if d != depth:
            continue
        if closer_re.search(leaf):
            return False
        if opener_re.search(leaf):
            return True
    return False


def _quote_para_open(lines, i, masked, depth):
    """`lines[i]` 结束时，同深度引用容器里是否还有**活跃段落**（同深度回扫）。

    只有「缩进续行」这一档需要跨行：缩进 ≥4 的行不能打断段落，段落可能还在更
    上面（`> a` + `>     b` + `> =` 是真 Setext，md=1）；一行段落都找不到时它
    就是缩进代码（`>     b` 单独打头 + `> =` 里 `=` 只是段落文字，md=0）。

    注意别把它扩散到别的形状：第 146 轮曾让懒续闸无条件走本函数，9 条既有护栏
    翻成幽灵（`>    >     ``` ` 这类深度 2 嵌套块起始，md=0）；收窄成「仅缩进
    续行」后才归零。
    """
    if lines is None or i is None or i < 0:
        return False
    for j in range(i, max(-1, i - 64), -1):
        if j in (masked or ()):
            continue
        d, leaf = _quote_depth_leaf(lines[j], eat_ws=True)
        if d != depth:
            continue
        s = leaf.strip(" \t")
        if not s:
            return False
        if _is_fence_opener(s) or _THEMATIC_RE.match(s) \
                or re.match(r"#{1,6}(?:\s|$)", s) \
                or _html_block_start(s) or _HTML_TAG_ONLY_RE.match(s) \
                or _is_comment_block_opener(s) \
                or re.fullmatch(r"(?:=+|-+)[ \t]*", s):
            return False
        if _indent_width(leaf[:len(leaf) - len(leaf.lstrip(" \t"))]) >= 4:
            continue
        return True
    return False


def _quote_setext_above(lines: list[str], i: int, masked: set) -> bool:
    """`lines[i]` 是否「引用块内的 Setext 下划线」，且其上是同深度的引用段落行。

    第 143 轮放宽（codex 复核实测 3 条静默）：原实现只认**单层、且该段落在
    文档开头或空行之后**的引用段，于是 `p\n> q\n> ===\n`、`> a\n> b\n> ===\n`、
    `> > q\n> > ===\n` 三种形状里 `===` 确实闭合了引用内的 Setext 标题（或acle
    token 为 heading_open），紧随的顶格表是真表，却因例外未命中而禁掉断首重试
    → md=1 / 我方 0 / 六守卫全空。放宽后只要求「上方同深度、叶子不是块起始、
    不是缩进代码、不是 `<`/`[` 开头」，仍排除 `> - a`、`> <div>`、`> [x]: /u`、
    `>     code` 这些「上方不是普通段落」的形状。
    """
    if i <= 0 or i in masked:
        return False
    depth_eq, leaf_eq = _quote_depth_leaf(lines[i], eat_ws=True)
    # `=` 和 `-` 都是 Setext 下划线：引用内的 `---` 是分隔线（本函数不适用），
    # 但 `-` / `--`（不足 3 个横线）只能是 Setext h2 —— `>q\n>--` 后面的顶格表
    # 是真表，原实现只认 `=+` → 断首重试被禁 → 表丢失（第 143 轮 codex 复核）。
    # 下划线与 `>` 之间可以夹空白：`>  ===`（多一个空格）、`>\t===`（制表符）在
    # CommonMark 里仍是引用内的 Setext 下划线（内容缩进 ≤3），原实现要求叶子
    # 立刻以 `=`/`-` 开头 → 谓词返回 False → 断首重试被禁 → 顶格真表丢失
    # （第 144 轮 codex 复核实测 md=1 / 我方 0 / 六守卫全空，共 2 条）。
    # 上限仍是 3 列（4 列起是缩进代码，`>     ===` 不是下划线）。
    _ul = leaf_eq.lstrip(" \t")
    if depth_eq < 1 or _indent_width(leaf_eq[:len(leaf_eq) - len(_ul)]) > 3 \
            or not re.fullmatch(r"(?:=+|-+)[ \t]*", _ul):
        return False
    if i - 1 in masked:
        return False
    depth_prev, leaf_prev = _quote_depth_leaf(lines[i - 1], eat_ws=True)
    if depth_prev != depth_eq:
        return False
    # 空白行（含 `>` 后只有空格）关闭段落：`> a` + `>     ` + `> =` 里 `=` 不是
    # 给段落加下划线（md=0，实测）。保留为显式口径，注释说明它当前与下面
    # `_opens_block("")` 的拒绝等价——变异 M146-1（把这段改成 `if False`）全绿，
    # 即功能上冗余，但删掉会让「空白行不是段落」这条语义只靠一个空串正则兜着。
    if not leaf_prev.strip(" \t"):
        return False
    if _indent_width(leaf_prev[:len(leaf_prev) - len(leaf_prev.lstrip(" \t"))]) >= 4:
        return _quote_para_open(lines, i - 1, masked, depth_prev)
    leaf = leaf_prev.lstrip(" \t")
    # 只按**首字符**排除 `<` / `[` 会把合法段落误判成块起始：`> <3` 与 `> [x]`
    # 后面接 `> ===` 时 md 里是真正的 Setext 标题（第 144 轮 codex 复核实测
    # md=1 / 我方 0 / 六守卫全空）。改为只拒真起始形状：HTML 块/整行标签、
    # 链接引用定义（`[x]: /u`）。
    # 列表项放宽必须有边界：只有下划线缩进**对齐到项内容列**时才是项内 Setext
    # （`> - a` + `>   =`，md=1）；顶格下划线落在项外、`=` 只是新段落（md=0），
    # 放宽过头会把 md=0 / 我方 0 的形状翻成幽灵（第 146 轮探针实测）。
    _lm_prev = _LIST_MARKER_RE.match(leaf)
    _list_ok = False
    if _lm_prev and _opens_block(leaf):
        _col_prev = _list_content_col(leaf) or 0
        _list_ok = _col_prev > 0 and \
            _indent_width(leaf_eq[:len(leaf_eq) - len(_ul)]) >= _col_prev
    if (_opens_block(leaf) and not _list_ok) \
            or _html_block_start(leaf) \
            or _HTML1_RE.match(leaf) or _HTML_TAG_ONLY_RE.match(leaf) \
            or re.match(r"\[[^\]\s][^\]]*\]\s*:\s*(?:<[^>]*>|\S+)"
                       r"(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*$", leaf) \
            or re.fullmatch(r"(?:=+|-+)[ \t]*", leaf):
        return False
    # 上面那行还必须是**普通段落行**：若是刚闭合的块（注释 `-->`、PI `?>`、闭合
    # 标签 `</...>`），或链接引用定义的第二行（标题串），`===` 就不是给段落加
    # 下划线，而是自己又开了一段，紧随的顶格表是那段文字的懒续写（md 不成表）。
    # 但**必须是「对应块真的开着」才拒**：只按子串拒会把孤立 `-->`、段落里的
    # `</`、以及定义已自带标题时的 `"..."` 段落一起杀掉，真表静默丢失
    # （第 145 轮 grok 静态评审指出、实测 6 条 md=1 / 我方 0 / 守卫全空）。
    # 扫描起点是 `i - 1`（即从上一行的**上一行**开始）：上一行本身就是要判断的
    # 那个闭合符，把它算进「已闭合」会让 G2 族（`> <!--` + `> -->` + 下划线）反被
    # 放行（第 145 轮实测 R145r/s/t 变幽灵表）。真正的开块必须在更上面。
    if leaf.startswith("-->") and _quote_block_open_above(
            lines, i - 1, depth_prev, _COMMENT_OPEN_RE, _COMMENT_CLOSE_RE, masked):
        return False
    if leaf.startswith("?>") and _quote_block_open_above(
            lines, i - 1, depth_prev, _PI_OPEN_RE, _PI_CLOSE_RE, masked):
        return False
    if "</" in leaf and _quote_block_open_above(
            lines, i - 1, depth_prev, _B1_OPEN_RE, _B1_CLOSE_RE, masked):
        return False
    if i - 2 >= 0 and i - 2 not in masked and _LRD_TITLE_RE.fullmatch(leaf.strip()):
        _d2, _l2 = _quote_depth_leaf(lines[i - 2], eat_ws=True)
        if _d2 == depth_prev:
            _s2 = _l2.strip(" \t")
            if _LRD_NOVEL_TITLE_RE.fullmatch(_s2) or _LRD_LABEL_ONLY_RE.fullmatch(_s2):
                return False
    return True


# 第 142 轮实测：**不要把这个谓词单独当成「整块起始行」的闸**。
# 它偏惰性（宁可说"是"，好让断首重试闭嘴）。一旦拿它拒起始行，会改变 5 个
# 「真值 0 张 / 我方 1 张 / G4 报 [2]」形状的输出（T111e `<3` 不是标签、T112e
# 引用内孤立 `===`、T115a `>` 后 4 空格、T120a/b `>` 后 TAB）——这些是**幽灵表**，
# 拒掉本身不算错，但打红 9 条把「切出 + 报出」当契约的单测（第 143 轮 codex
# 复核逐条实测 md=0，订正本轮早先「它们是 md=1 静默风险」的说法）。
# 真正不可接受的是 parity 的 R138-agy-10（md=1 / 我方 0 / 守卫全空）：那次补丁
# **绕过了 rescan 闸的 `_prev_setext` 例外**（上一行是 `> ===`），把本该允许的
# 断首重试也禁掉了。正确写法是把它叠在闸上：`if not allow_rescan and <谓词>`，
# 而不是让谓词自己决定。补丁已按字节回滚（129,937 B / 95CE5215…）。
#
# 同理，"用上一行反推段落态"（para_open_before + 非 1 起始有序项）也不行：
# `  2. item` 上方其实还开着段落（非 1 起始有序项不能打断段落），反推会把
# 「列表已开」判反 —— 889 形状语料上修好 15 条、却新造 5 条静默，加到三条件
# 版本更差（修 23 / 静默 11）。幽灵族要治只能用扫描器自己的状态（容器栈 +
# 段落归属），不能用字符串启发式；这是路线 B 一直没被采纳的原因。


def _prev_opens_lazy_container(prev: str, lines=None, i=None, masked=None) -> bool:
    """上一行是否留下「可供懒续写」的容器 + 活跃段落。

    只用于 `parse_tables` 的**断首重试**闸，不可用于整块起始行（见上方实测记录）。

    `parse_tables` 的断首重试管闸靠它：块紧跟在列表项/引用行之后（无空行）时
    这些竖线行属于那段文字的惰性续写，md 不会在其中另起一张表。但上一行若是
    **分隔线 / 空列表项 / 容器内围栏 / 容器内标题 / 非 1 起始号有序项**，容器
    并没有带走一个活跃段落，块照常成表（第 109 轮 agy N-SM4a-e）。
    """
    if not prev:
        return False
    if _THEMATIC_RE.match(prev) and _indent_width(prev) <= 3:
        return False
    lm = _LIST_MARKER_RE.match(prev)
    if lm:
        tail = prev[lm.end():].lstrip(" \t")
        if not tail:
            return False
        # `- -`（标记后面只有标记）是**空**列表项：它没有段落可供懒续写，
        # 紧随其后的第 0 列竖线行按 md 是顶层段落/表（R134x：md 在 `|a|b|` 起
        # 切出 1 张表，我方因禁止断首重试而整张判掉）。
        if re.fullmatch(r"(?:[-*+]|\d{1,9}[.)])(?:[ \t]+(?:[-*+]|\d{1,9}[.)]))*[ \t]*",
                        tail):
            return False
        if (_is_fence_opener(tail) or _THEMATIC_RE.match(tail)
                or re.match(r"#{1,6}(?:\s|$)", tail)
                or _html_block_start(tail)):
            return False
        num = re.match(r"^ {0,3}(\d{1,9})[.)]", prev)
        if num and int(num.group(1)) != 1:
            return False
        return True
    if _QUOTE_RE.match(prev):
        # `>` 之后的缩进要在 lstrip **之前**量：`>     c`（≥4 列）是引用内的缩进
        # 代码，没有活跃段落可懒续写，其后的第 0 列表是真表；先 lstrip 再量恒为 0，
        # 会把它当段落、禁止断首重试、整张真表判掉（agy 第 111 轮 A10b）。
        _q_rest = prev[prev.index(">") + 1:]
        # 叶子必须剥到**最深一层**再判：只剥一层时 `> >``` ` 的叶子是 `>``` `，
        # 既不是围栏也不是标题，于是被判成「引用里有活跃段落」→ 禁掉断首重试 →
        # 顶格紧凑表（首行不是合法表头）整张丢失（第 143 轮 codex 复核 4 行最小
        # 形状 `> >```\n|x\n|a\n|-`：md=1 / 我方 0 / 六守卫全空）。
        _q_depth, _q_leaf = _quote_depth_leaf(prev)
        tail = _q_leaf.lstrip(" \t")
        # 只有「Setext 下划线形状」的上一行才交给同深度回扫，其余形状（尤其
        # 深度 2 的嵌套块起始 `>    >     ``` `、`>    >     # h`、`>    >     ---`
        # 等）**必须沿用旧口径**：它们 md=0（表行确实被当懒续写），旧口径 True
        # 是对的，交给回扫会翻成 False → 5 条既有护栏变幽灵（第 146 轮 A/B 实测）。
        #
        # 下划线这一种则相反：`> <!DOCTYPE x` + `> =` 里 `=` 落在 HTML 块内、上方
        # 没有段落，容器里没有可懒续写的东西，紧随的顶格真表必须允许断首重试
        # （md=1 / 我方 0 / 守卫全空，第 146 轮）。判据是「下划线上方是否还有段落」，
        # 因此从 `i - 1` 起扫，不能把下划线自己算进去。
        if lines is not None and i is not None \
                and re.fullmatch(r"(?:=+|-+)[ \t]*", tail.strip(" \t")) and i - 1 >= 0:
            _d1, _l1 = _quote_depth_leaf(lines[i - 1], eat_ws=True)
            _s1 = _l1.strip(" \t")
            # 外层「是下划线形状」这个条件与内部两向判定等价（变异 M146-9 把外层
            # 去掉后全绿：非下划线形状在内部同样落到「不 return」，效果一致）。
            # 保留是为了让「只有下划线这一档会重新判定懒续」的意图自明。
            # 只接管「上一行开 HTML 块」这一档：`> <!DOCTYPE x` / `> <![CDATA[` /
            # `> <!--` 之后那一行 `=` 落在块内，容器里没有可懒续写的段落，紧随的
            # 顶格真表必须允许断首重试（md=1，第 146 轮）。其余形状（`> # h`、
            # `> ---`、`>     b`、空白行）保留旧口径 True，否则会把 md=0 的形状
            # 翻成幽灵。
            if _d1 == _q_depth and (_html_block_start(_s1) or _is_comment_block_opener(_s1)):
                return False
            # 围栏开启行同理：`> ``` ` 之后那一行 `=` 落在围栏内容里、容器中并无活跃
            # 段落，紧随的顶格真表必须允许断首重试（md 实测 `> ``` ` + `> =` + 顶格表
            # = 1 张表 / 我方 0 张 / 六守卫全空；第 147 轮 260 形状交叉网格 20 例同族）。
            # 只接管「下划线上方是围栏开启行」这一档，其余形状保留下方旧口径。
            if _d1 == _q_depth and _is_fence_opener(_s1):
                # 口径取舍（第 151 轮定）：这里**只认围栏形态、不判开闭**。
                # 加过「未闭合 + 自身缩进 ≤3」的收紧（第 149 轮），实测净负——
                # agy 第 4 轮复核给出 20 条形状，收紧版 14 条错（11 条六守卫全空
                # 静默：三围栏奇偶、`>` 后 TAB、`>` 后 4 空格、4 反引号、波浪号、
                # info 伪闭合、深度 2、注释内假围栏、跨空行、已开围栏内伪闭合、
                # 列表内围栏），而它只修好 1 类（未闭合档）。
                # 项目口径是「静默不可接受、幽灵可记账」，故退回无条件 False：
                # 闭合对 `> ``` ` + `> ``` ` + `> =` 会切出幽灵（md=0/我方 1），
                # 已登记进 `_test_doc_tables.py` 的已知债务与 parity 的 KNOWN_*。
                return False
            # 反向也要显式：下划线上方是普通段落行时，容器里**确实**还有活跃段落
            # （`> q` + `>     ===`：下划线自身带 5 空格，下方那条「内容缩进 ≥4 →
            #  无段落」的旧口径会误判成 False，紧随的顶格表被当新表切出 → md=0 /
            #  我方 1 幽灵）。
            if _d1 == _q_depth and _s1 and not (
                    _is_fence_opener(_s1) or _THEMATIC_RE.match(_s1)
                    or re.match(r"#{1,6}(?:\s|$)", _s1)
                    or _HTML_TAG_ONLY_RE.match(_s1)
                    or re.fullmatch(r"(?:=+|-+)[ \t]*", _s1)):
                return True
        # `>` 后那**一个可选空格**属于容器标记，不计入内容缩进：`>    note`
        # （> 后 4 空格）吃掉 1 格后只剩 3 格，是段落而不是缩进代码，其后的第 0 列
        # 表行是它的懒续写（md=0）。先 lstrip 再量会把 4 格当缩进代码、放行断首
        # 重试，切出幽灵表（codex 第二轮实测 md=0 / 我方 1 张、四守卫全空）。
        if _q_rest.strip(" \t") and _quote_content_indent(_q_rest) >= 4:
            return False
        # 整行只有一个 HTML 标签（`> <pre>` / `> </div>`）或注释块（`> <!--`）在
        # 引用里是 HTML 块，**没有活跃段落**可被懒续写：其后的顶格表是真表，
        # 解析层必须允许断首重试用（codex 第 111 轮实测 `> <pre>` 后第 3–4 行
        # 是真表、我方整张判掉）。
        if not tail or _is_fence_opener(tail) or _THEMATIC_RE.match(tail) \
                or re.match(r"#{1,6}(?:\s|$)", tail) \
                or _HTML_TAG_ONLY_RE.match(tail) \
                or _is_comment_block_opener(tail) \
                or _html_block_start(tail) \
                or (_LIST_MARKER_RE.match(tail) is not None
                    and not tail[_LIST_MARKER_RE.match(tail).end():].strip(" \t")
                    # **只对 bullet 生效**：`> q` + `> -` 里的 `-` 是 Setext 下划线
                    # （段落被收成标题，顶格表是真表，md=1）。有序标记不行——
                    # `> p` + `> 01.` 的空项**不能打断段落**（markdown-it 按字符串
                    # 比较起始号，"01" 不算 1），`01.` 只是段落续行，紧随的表被懒
                    # 续写吞掉（md=0）；判成「无段落」会切出幽灵表（第 150 轮实测）。
                    # 有序标记只在**上方没有活跃段落**时才算「空列表项」：
                    # 有段落时它只是段落续行（`> p` + `> 01.`，md=0），无段落时它
                    # 开的是空列表、表是真表（`> 01.` 单独起，md=1）。这一档是唯一
                    # 需要回扫的窄档，别处仍走旧口径。
                    and (not re.match(r"^\d{1,9}[.)]", tail)
                         or i is None or lines is None or i - 1 < 0
                         or not _quote_para_open(lines, i - 1, masked, _q_depth))):
            # `_html_block_start` 原来没接进来：`> <![CDATA[` 与 `> <!DOCTYPE x`
            # 在引用里开的是 HTML 块（Type 5 / Type 4），没有活跃段落，紧随的顶格
            # 真表必须允许断首重试 —— 缺这一条时两条形状 md=1 / 我方 0 / 守卫全空
            # （第 145 轮实测，基线同样复现）。
            return False
        return True
    return False
def _lazy_para_container_col(lines: list[str], idx: int, masked):
    """`idx` 上方若还开着**有活跃段落**的容器，返回其内容列；否则 None。

    markdown-it 的表格规则要求分隔行缩进不浅于容器基准
    （`if (state.sCount[nextLine] < state.blkIndent) return false`），
    所以「容器段落仍开着 + 表行更浅」时那些竖线行只是**惰性续写**，md 不成表。
    G3 的回溯只看紧邻几条普通行，下面三种形状会走到它的 break 分支而静默：

    * `-` + `  x` + 表行：紧邻上一行是续写行，容器（空列表标记）在更上面，
      而「空标记」在 G3 里被判成「没有段落」——但后面那行缩进 ≥ 内容列，
      项内其实已开了段落（GHOST1）。
    * `- x` + 项内注释 + `> -->` + 表行：G3 回溯撞到屏蔽行就 break，
      容器（`- x`）在屏蔽区之上（GHOST3）。
    * `- <pre>` + 顶格围栏（未闭合）：围栏吞到 EOF，表行在 md 里是代码；
      屏蔽层在「项内 HTML 标签 + 顶格围栏」组合上没有开围栏（GHOST2），
      这里顺着未闭合围栏往上找到容器。

    `masked` 里的行**只跳过、不当容器**：`<!--\n- hidden\n-->` 之后的表是
    顶层真表，把注释里的 `- hidden` 当列表项会把它误报成懒续写。
    """
    j = idx - 1
    while j >= 0:
        s = lines[j]
        if j in masked:
            # 屏蔽行默认只跳过（GHOST3：容器在注释区之上）。但「缩进比表行更深的
            # 围栏」是例外：它属于外层容器，表行比它浅即出容器、围栏随之结束，
            # 其后的表是真表（T60：`- item` + 缩进 2 的围栏 + 第 0 列表行，md=1）。
            _st = s.strip(" \t")
            if _is_fence_opener(_st) and _indent_width(s) > _indent_width(lines[idx]):
                return None
            # 单行自闭注释（`<!-- c -->`）是完整的 html_block，会结束项内段落，
            # 其后的顶格表是真表；跨行注释（`  <!--` + `> -->`）之后容器仍在
            # （两者 md 实测分别是 1 张与 0 张）。但「注释之后还有缩进续行」时
            # 段落被重新打开、容器仍在，表行仍是惰性续写（md=0），不能收手。
            if _st.startswith("<!--") and "-->" in _st[4:] and not any(
                    lines[k].strip(" \t") and k not in masked
                    for k in range(j + 1, idx)):
                return None
            j -= 1
            continue
        if not s.strip(" \t"):
            return None
        if _QUOTE_RE.match(s):
            if not _prev_opens_lazy_container(s, lines, j, masked):
                return None
            return _indent_width(s[:s.index(">")]) + 2
        lm = _LIST_MARKER_RE.match(s)
        if lm:
            col = _list_content_col(s) or 0
            # `_prev_opens_lazy_container` 不含「标记后是注释开块」与「空嵌套列表」
            # 两档，这里要同口径补上，否则 `- <!--` / `- -` 其后为真表时会误报。
            _tail = s[lm.end():].lstrip(" \t")
            _no_para = (not _tail or _is_fence_opener(_tail)
                        or _THEMATIC_RE.match(_tail)
                        or re.match(r"#{1,6}(?:\s|$)", _tail)
                        or _is_comment_block_opener(_tail)
                        # HTML 块起点（`- <pre>`）不在此列：
                        # `_prev_opens_lazy_container` 已同口径返回 False，两处都写
                        # 属互相掩盖（第 127 轮 M127-6/8 单独变异全绿即证据），
                        # 只留一处，另一处失效时才会被变异打红。
                        or not _tail.lstrip("-*+ \t"))
            # 项内的注释块/整行标签块会结束段落：`- x` + `  <!--` + `  -->` +
            # 顶格表的 md 真值是 1 张（第 127 轮 A10）。只有「块之后又出现缩进
            # 段落文字」时段落才被重开、表行才是懒续写。
            _html_at = -1
            _para_at = -1
            _fence_at = -1
            for k in range(j + 1, idx):
                _t = lines[k]
                _st = _t.strip(" \t")
                if k in masked:
                    # 屏蔽行里的引用（`> -->`）本身另起一段：表行是那一层的
                    # 懒续写（第 127 轮 D2：md=0）。纯代码行不算段落。
                    if _st.startswith(">") and _st.lstrip(">").strip(" \t"):
                        _para_at = k
                    continue
                if not _st:
                    continue
                if _is_fence_opener(_st):
                    # 比内容列更浅的围栏已出容器：它若未闭合（其后围栏数为偶）
                    # 会吞掉表行（md=0），必须报（T124b）；已闭合则表是真表。
                    if _indent_width(_t) < col:
                        _later = sum(1 for x in range(k + 1, idx)
                                     if _is_fence_opener(lines[x].strip(" \t")))
                        if _later % 2 == 0:
                            _fence_at = k
                        else:
                            _html_at = k
                    else:
                        _html_at = k
                    continue
                if (_st.startswith("<!--") or _st.startswith("-->")
                        or _is_comment_block_opener(_st)
                        or _HTML_TAG_ONLY_RE.match(_st)):
                    _html_at = k
                    continue
                if _indent_width(_t) >= col:
                    _para_at = k
            if _fence_at >= 0:
                return col
            if _html_at >= 0 and _para_at < _html_at:
                return None
            if _prev_opens_lazy_container(s) and not _no_para:
                return col
            if _para_at >= 0:
                return col
            return None
        if _is_fence_opener(s.strip(" \t")):
            # 已闭合的围栏是块边界（`- <pre>` + 围栏对 + 表 的 md 真值是 1 张）。
            if any(_is_fence_opener(lines[k].strip(" \t"))
                   for k in range(j + 1, len(lines))):
                return None
            # 未闭合时还要看围栏与表行的相对缩进：
            #   围栏缩进 <= 表行缩进 ⇒ 表行落在围栏内部（GHOST2 的顶格围栏 +
            #     顶格表行，md=0），继续向上找「开了围栏的那个容器」；
            #   围栏比表行更深 ⇒ 表行是出容器的行，围栏随之结束，该表是真表
            #     （T60：`- item` + 缩进 2 的围栏 + 第 0 列表行，md=1）。
            if _indent_width(s) > _indent_width(lines[idx]):
                return None
            j -= 1
            continue
        if (_THEMATIC_RE.match(s)
                or re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", s)):
            return None
        j -= 1
    return None


def _quote_content_indent(rest: str) -> int:
    """`>` 之后的内容缩进列数（`rest` 是 `>` 之后的部分）。

    CommonMark 只把**一个**空白当着可选间隔，其余空白是内容缩进；TAB 按制表位
    从第 2 列起展开。因此 `>    note`（4 空格）的缩进是 3（段落），`>     c`
    （5 空格）是 4（缩进代码），`>` 后接 TAB 的缩进是 0（段落）。
    直接用整串空白量宽度会把 TAB 当 4 列、把可选空格也算进去，导致
    `>TAB note` 被误判成缩进代码、其后的顶格表无人报出（codex 第四轮实测）。
    """
    if not rest:
        return 0
    col = 1                      # `>` 占第 1 列
    i = 0
    if rest[:1] == chr(9):       # TAB 作为那一个可选空白，整格消费
        col += 4 - (col % 4)
        i = 1
    elif rest[:1] == " ":
        col += 1
        i = 1
    _start = col
    while i < len(rest) and rest[i] in (" ", chr(9)):
        col += 4 - (col % 4) if rest[i] == chr(9) else 1
        i += 1
    return col - _start


def _bare_sep_ok(line: str, base: int = 0) -> bool:
    """裸分隔行（省略行首竖线）是否是 GFM 认的 delimiter row。

    三条都来自第 121 轮 codex 的 md 真值矩阵：
    · 单个 `-`（无冒号）是 **Setext 下划线**，`|x\n-` 真值 0 张表；
    · `:-` / `-:` / `:-:` 只有 1 个横线也成表（带冒号即合法）；
    · 缩进 >3 列是缩进代码 / 惰性续写，`|x\n    ---` 真值 0 张表。
    base 是调用方所在的容器内容列（列表项内 `    --` 相对内容列仍是 2 列）。
    """
    ind = _indent_width(line) - base
    if ind > 3 or ind < -3:
        return False
    s = line.strip(" \t")
    if not s or _BARE_SEP_RE.match(s) is None:
        return False
    return s.count("-") >= 2 or ":" in s


def bare_sep_table_lines(text: str) -> list[int]:
    """表行后紧跟**裸分隔行**、GFM 会成表而本扫描器切不出的行（1 起，指分隔行）。

    `| x |` + `---` 在 GFM 里是一张单列表（分隔行省略了行首竖线）；本扫描器只认
    行首竖线，因此切不出表。这类「切不出」必须被报出，否则门禁会静默放行
    （codex 第四轮实测：文档尾部追加 `| - |\n---\n504` 后真值 +1、我方 +0、
    四守卫全空）。

    判据固定为「**表头恰好 1 列** + 下一非空行是裸分隔行」：2 列表头 + 裸 `---`
    的真值是 0 张表（`| a | b |\n---` md=0），不能一并报出。
    """
    text = _norm(text)
    lines = text.split("\n")
    masked = {i for i, _l, m in _masked_lines(text) if m}
    # 已经被本扫描器切成表的行：紧跟其后的 `---` 是表后的 thematic break，
    # 不是「另一个单列表的裸分隔行」（`|x\n|-\n---` 真值 1 张表；把 `|-` 当
    # 表头会把第 3 行误报成裸分隔行，第 121 轮 codex W5）。
    try:
        _tab_lines = set(parse_tables(text)[1])
    except Exception:
        _tab_lines = set()
    out: list[int] = []
    for i, raw in enumerate(lines):
        if i in masked or i in _tab_lines:
            continue
        if not is_table_row(raw) or len(_cells(raw)) != 1:
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if not _bare_sep_ok(nxt):
            continue
        # 表头若是**惰性续写**，GFM 根本不成表：前一行是列表项（`- item\n|x\n--`
        # md=0）或**有内容**的引用行（`> q\n|x\n--` md=0）时跳过。反过来，
        # 前一行是分隔线/标题/空引用（`> `）时 md=1，不能跳过。
        prev = lines[i - 1] if i > 0 else ""
        if prev.strip(" \t"):
            if _LIST_MARKER_RE.match(prev):
                continue
            _pq = re.match(r"^ {0,3}>[ \t]*", prev)
            if _pq and prev[_pq.end():].strip(" \t|:"):
                continue
            # 前一行打开 HTML 块时表头是块内原始文本、GFM 不成表：`<pre>\n|x\n--`
            # 与 `<!DOCTYPE\n|x\n--` 真值都是 0 张（第 121 轮 codex W3/W4）。
            if _HTML_BLOCK_OPEN_RE.match(prev):
                continue
        out.append(i + 2)
    return out


def _setext_has_paragraph_above(lines: list[str], idx: int) -> bool:
    """第 idx 行是引用内的 setext 下划线时，同一引用**紧邻上行**是否真能升级成标题。"""
    j = idx - 1
    if j < 0:
        return False
    cur = lines[j]
    if not cur.strip(" \t") or not _QUOTE_RE.match(cur):
        return False
    tail = cur[cur.index(">") + 1:].lstrip(" \t")
    _d = 0
    while tail.startswith(">") and _d < 8:
        tail = tail[1:].lstrip(" \t")
        _d += 1
    if not tail:
        return False
    return not (_is_fence_opener(tail) or _THEMATIC_RE.match(tail)
                or re.match(r"#{1,6}(?:\s|$)", tail)
                or _is_comment_block_opener(tail)
                or _HTML_TAG_ONLY_RE.match(tail)
                or re.match(r"^(?:=+|-{2,})\s*$", tail))


def lazy_table_lines(text: str) -> list[int]:
    """紧跟在列表项/引用行之后（中间无空行）的表行（1 起行号）。

    这类表会被 GFM 并进上一个段落的懒续写里（markdown-it 实测 `table_open=0`），
    但本扫描器只看行首竖线，会切出一张「渲染时不存在」的幽灵表 —— 判据据此
    报错而不是静默当成决策表（第 102 轮 agy 复核 D1 实测：`- 注意：` 后紧跟表
    时 `evaluate()` 原样放行）。
    """
    text = _norm(text)
    lines = text.split("\n")
    masked = {idx for idx, _l, m in _masked_lines(text) if m}
    out: list[int] = []
    for idx, raw in enumerate(lines):
        if idx in masked or not is_table_row(raw):
            continue
        # 只有「紧邻上一行」才算懒续写：空行会终止懒续写，空行后的表就是顶层表
        # （markdown_it 实测 `- note\n\n| a | b |\n| - | - |` 得 1 张真表）。
        # 早期版本跳过空行往回找，会把合法顶层表误报成违规（第 103 轮实测）。
        if idx == 0:
            continue
        prev = lines[idx - 1]
        # 「空行」只能按 ASCII 空白判：`\xa0`（NBSP）在 md 里是**段落内容**，
        # 拿 `str.strip()`（会吃掉 NBSP）判空会把列表项当成已结束，紧跟的表被
        # 切成顶层表（第 108 轮 codex H2：md=0 / 我方 dt=1）。
        if not prev.strip(" \t"):
            continue
        # `- - -` 是 thematic break，不是列表标记：把它当列表项会让紧跟其后的
        # 合法顶层表被误报成懒续写（第 104 轮 grok F3b 实测 md=1 张、我们报红）。
        # 缩进 ≥4 列（含 tab 展开）的 `---` 是**缩进代码 / 段落续行**，不是
        # thematic break，终止不了容器：`> a` + `\t---` + 表的真值是 0 张
        # （第 108 轮 codex H4）。原实现只看正则，把整条回溯短路成「无容器」。
        if _THEMATIC_RE.match(prev) and _indent_width(prev) <= 3:
            continue
        # 懒续写可能是多行段落：`- first\n  second\n| a |` 与
        # `> first\nlazy\n| a |` 的上一行只是段落续行，只看它会把整张幽灵表
        # 放行（md=0 但 parse_tables 切出 1 张，四守卫全空 —— 第 106 轮 agy B5
        # 实测 Q02/Q05/Q09）。回溯到「开启该段落的行」再判。
        # 一张幽灵表只报一次：表体第 2 行起 `prev` 已是表行，跳过（T43 要求 [2]）。
        if is_table_row(prev):
            continue
        # 项内缩进续行若是**普通段落文字**，表行就是它的懒续写：`- item` +
        # `  ---`（项内分隔线结束上一段）+ `  z`（重开段落）+ 表，md=0，而回溯
        # 会在项内 `---`/`# h` 处 break、静默放行（第 127 轮 B2/B3）。
        if idx + 1 not in out and _indented_para_after_item(lines, idx, masked):
            out.append(idx + 1)
            continue
        # 空行只有在「已跨过缩进续行」时才继续回溯：`- first\n\n  second\n| a |`
        # 的空行没有结束列表项（缩进续行证明项还开着，md 仍判懒续写 = 0 张）；
        # 而 `- note\n\n| a |` 的空行之后直接是第 0 列表行，列表已结束、md=1 张，
        # 必须放过（T42）。
        j = idx - 1
        fired = False
        # 是否以「温和中断」收尾（屏蔽行 / 空列表标记 / 围栏行）：只有这三种
        # 情况下，容器可能仍在更上面而既有回溯看不见，才轮到 helper 补判。
        # 其余 break（项内注释、空嵌套列表、setext、缩进代码…）都是已定语义的
        # 真块边界，越过它们会把其后的**真表**误报成懒续写（第 124 轮 7 条假红）。
        benign_break = False
        indented_seen = False
        indented_col = 0
        while j >= 0:
            cur = lines[j]
            # 回溯不能走进被屏蔽的区域（注释块/围栏内部）：`<!--\n- hidden\n-->`
            # 里的 `- hidden` 不是列表项，拿它当「懒续写的容器」会把紧随其后的
            # **合法顶层表**判红（第 107 轮 agy FR-1）。
            if j in masked:
                benign_break = True
                break
            if not cur.strip(" \t"):
                # 空行能否跨过取决于后面的缩进是否还留在项内：` second`（1 空格）
                # 撑不起内容列 2 的列表项，列表已结束、表是顶层真表（FR-4）；
                # `  second`（2 空格）才是项内续行，懒续写成立。
                if indented_seen and indented_col >= 2:
                    j -= 1
                    continue
                break
            if _THEMATIC_RE.match(cur) and _indent_width(cur) <= 3:
                break
            # 只有**真正的块边界**才终止回溯。行内 `<!--`、4 空格「缩进代码」、
            # 带反引号 info 的伪围栏（```` ```cmd``` ````）本身都是段落内容，
            # 后面那张表仍被并进段落 → 幽灵表，必须继续回溯到容器行
            # （第 107 轮 agy BLK-4a/b/c 实测 md=0 而我方 dt=1）。
            if _is_fence_opener(cur):
                benign_break = True
                break
            if _is_comment_block_opener(cur):
                break
            # 第 0 列的 ATX 标题是块级终止符，它之前的列表/引用容器已经结束，
            # 后面的顶格表是真表 —— 不 break 会一路回溯到列表行判成懒续写
            # （第 108 轮 codex F1 假红）。
            if re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", cur):
                break
            # 项内注释块（`- item` 内容列 2 之后缩进 4/5 的 `<!--`）同样结束项内
            # 段落：md 把它当项内 HTML 块，紧随的顶格表是**顶层真表**（md=1 张），
            # 不能回朔到 `- item` 判懒续写。`_is_comment_block_opener` 只认 ≤3 缩进，
            # 项内这一档必须按「相对内容列 ≤3」另判。
            _co = _comment_open(cur)
            if _co >= 0 and not cur[:_co].strip(" \t"):
                _ic = _indent_width(cur[:_co])
                if _ic <= 3:
                    break
                _lc2 = 0
                for _k3 in range(idx - 1, -1, -1):
                    if _LIST_START_RE.match(lines[_k3]):
                        _lc2 = _list_content_col(lines[_k3]) or 0
                        break
                if _lc2 and _ic <= _lc2 + 3:
                    break
            lm = _LIST_MARKER_RE.match(cur)
            if not lm and _LIST_START_RE.match(cur):
                # 标记后空白 >4 列：markdown 把内容列钉在 2，其余算缩进代码，
                # 因此没有活跃段落可被懒续写（`-     code` 后顶格表是 0 张，
                # 第 109 轮 agy N-FP4f）。
                _m0 = re.match(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])", cur)
                if _m0 and cur[_m0.end():].startswith("    "):
                    break
            if lm:
                # 这个列表项与表之间若夹着「缩进小于项内容列」的非空行，项已经
                # 结束（该行出项）→ 表是顶层真表，不能判懒续写
                # （第 108 轮 codex K2：md=1 张，原实现回溯到 `10. item` 判红）。
                _col = _list_content_col(cur) or 0
                _seen_blank = False
                for _k in range(j + 1, idx):
                    _l = lines[_k]
                    if not _l.strip(" \t"):
                        _seen_blank = True
                        continue
                    if _seen_blank and _indent_width(_l) < _col \
                            and not _LIST_START_RE.match(_l):
                        _col = 0
                        break
                if not _col:
                    break
                # 跨过空行之后，表行自身的缩进若已小于内容列，它**可能**是顶层真表
                # （`- item\n\n      x\n| a | b |` 的 md 真值是 1 张 —— grok code6）。
                # 但只有「上一条非空行自己闭合了段落」才算真表：项内缩进代码
                # （缩进 ≥ 内容列+4）、围栏、标题、分隔线、注释块都会结束段落；
                # 若它只是普通段落文字（`- item\n\n    cont\n| a | b |`），表行仍是
                # 该项段落的惰性续行、md 真值是 0 张，必须继续回溯报出幽灵表
                # （T58c：先按「跨空行即真表」收会把它判成 PASS）。
                if _seen_blank and _indent_width(lines[idx]) < _col:
                    _pnb = -1
                    for _k2 in range(idx - 1, j, -1):
                        if lines[_k2].strip(" \t"):
                            _pnb = _k2
                            break
                    if _pnb > j:
                        _pn = lines[_pnb]
                        if (_indent_width(_pn) >= _col + 4
                                or _is_fence_opener(_pn)
                                or _THEMATIC_RE.match(_pn)
                                or re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", _pn)
                                or _is_comment_block_opener(_pn)):
                            break
                tail = cur[lm.end():].lstrip(" \t")
                # 空列表项（`-` / `1.` 后什么都没有）没有段落可续写，紧跟的顶格表
                # 是真表（md=1 张）。原实现把它当容器，判成懒续写 → 误报
                # （第 108 轮：`-\n| a | b |\n| --- | --- |`）。
                if not tail:
                    benign_break = True
                    break
                # 容器标记后紧跟围栏/标题/分隔线时容器本身已结束、不可懒续写：
                # `- ``` ` 的围栏在项尾关闭，其后的表是顶层真表（FR-3）；`> ``` `
                # 同理（FR-2）；`> #` / `> ---` 也不是段落。
                if (_is_fence_opener(tail) or _THEMATIC_RE.match(tail)
                        or re.match(r"#{1,6}(?:\s|$)", tail)
                        # 项内注释块（`- <!--`）没有段落（N-FP4d）；项内空嵌套列表
                        # （`- -`，剥掉标记后只剩标记/空白）同样没有（N-FP4e）。
                        or _is_comment_block_opener(tail)
                        or _html_block_start(tail)
                        or not tail.lstrip("-*+ \t")):
                    # 这三类的「没有段落」只在**标记之后没有缩进续行**时成立：
                    # `- -` 单独出现时其后的顶格表是真表（T109v md=1），而带
                    # `  z` 续行时段落被重开、容器仍在（md=0）。是否真在容器里
                    # 交给 helper 的缩进续行判定，这里只放行补判。
                    benign_break = True
                    break
                # 有序列表起始号不是 1 时不能打断段落（CommonMark）：`para\n2. item`
                # 里的 `2. item` 只是段落续行，后面的表照样成表（FR-6）。
                # 起始号必须按**数值**判：`01.` 的起始号也是 1，能打断段落
                # （字符串比对 `!= "1"` 会把 `para\n01. item` 判成段落续行，
                # 而其后的表真值是被吞掉的幽灵表 —— 第 109 轮 agy N-GT5）。
                # `2.` 类标记只有「上方真有活跃段落」时才不能打断段落：
                # `# h\n2. item`、`---\n2. item`、`<!-- c -->\n2. item` 之上
                # 没有段落，`2.` 直接开列表、表被吞（N-GT4a-e）。
                num = re.match(r"^ {0,3}(\d{1,9})[.)]", cur)
                if num and int(num.group(1)) != 1:
                    prev_line = lines[j - 1] if j else ""
                    if prev_line.strip(" \t") and not _opens_block(prev_line):
                        break
                fired = True
                break
            if _QUOTE_RE.match(cur):
                # 缩进要在 lstrip 之前量：`>     text` 的 `>` 之后是 5 列空白，
                # 先 lstrip 再量恒为 0，缩进代码就会被当成活跃段落。
                q_rest = cur[cur.index(">") + 1:]
                # 但 `>` 后那**一个可选空格**属于容器标记、不计入内容缩进：
                # `>    note`（4 空格）吃掉 1 格只剩 3 格，是**段落**而不是缩进代码，
                # 其后的第 0 列表行是它的懒续写、必须报出（codex 第二轮实测
                # md=0 / 我方 1 张、四守卫全空）。不扣这一格就会把段落当代码、
                # 直接 break 掉，幽灵表静默放行。
                tail = q_rest.lstrip(" \t")
                # 多层引用要剥到最内层再判：`> > # h` 只看一层会漏掉内层标题
                # （第 109 轮 agy N-FP4b）。
                _depth = 0
                while tail.startswith(">") and _depth < 8:
                    tail = tail[1:].lstrip(" \t")
                    _depth += 1
                # 空引用（`>` 后什么都没有）不开启任何段落（N-FP4a）。
                if not tail:
                    break
                # 引用内 setext 下划线（`> h` + `> ===`）把上文收成标题，
                # 引用里没有活跃段落（N-FP4g）。但**只有上方同一引用里真有可升级
                # 的段落**时才是标题：`> =` 单独出现只是引用里的段落文本，其后顶格
                # 表仍是它的懒续写（codex 第 111 轮实测 `> =\n| a | b |\n| - | - |`
                # md=0 / 我方 1 张 → 幽灵表静默放行）。
                if re.match(r"^(?:=+|-{2,})\s*$", tail):
                    # 这一行若落在**同深度围栏的内容里**，它就不是段落文本：
                    # `> ``` ` 开围栏后 `> =` 是围栏内容，引用块在下一行顶格表处
                    # 结束，那张表是真表（md=1）。不排除会在 G4 里多报一条懒续写，
                    # 与解析层新口径（第 147 轮 A 段：围栏上方无活跃段落）自相矛盾。
                    _dcu, _ = _quote_depth_leaf(cur)
                    if j - 1 >= 0:
                        _dpr, _lpr = _quote_depth_leaf(lines[j - 1], eat_ws=True)
                        if _dpr == _dcu and _is_fence_opener(_lpr.strip(" \t")):
                            # 这里**不加**「闭合对算不算围栏」的分支：闭合对时那条
                            # `|` 行确实是被懒续写吞掉的（md=0），报警是对的；加了
                            # 反而把 `> ``` ` 成对 + 单列表的幽灵表（md=0/我方 1）
                            # 的最后一条报警也清掉，变六守卫全空（第 149 轮 codex
                            # 复核指出「第 3 处不改变表数，但能让幽灵表不再报警」，
                            # 探针实测 4 条形状 G4 从 [4] 变 []，属负收益，已撤）。
                            break
                    if not _setext_has_paragraph_above(lines, j):
                        fired = True
                    break
                # `>     text` 是引用块里的**缩进代码**（`>` 之后 ≥4 列），不是活跃
                # 段落，其后顶格表是真表（md=1 张）。原实现只要见到引用行就判懒续写
                # → 误报（第 108 轮）。`>   text`（3 列）仍是段落，照旧判懒续写。
                if q_rest.strip() and _quote_content_indent(q_rest) >= 4:
                    break
                # 引用里开启注释（`> <!--`）同样是块边界：注释之后的顶格表是
                # 真表，不 break 会回溯到引用行判成懒续写（第 108 轮 codex F2）。
                if _is_comment_block_opener(tail):
                    break
                if (_is_fence_opener(tail) or _THEMATIC_RE.match(tail)
                        or re.match(r"#{1,6}(?:\s|$)", tail)):
                    break
                # 整行只有一个标签时，**只有上方没有活跃段落**它才是块边界
                # （`> <div>` + 表 → 真表）；若上方是段落，Type 7 行内标签
                # （`<span>` / `</span>`）**不能打断段落**，表行仍是懒续写
                # （agy 第 111 轮 A8b：`> foo\n> <span>\n| a |\n| - |` md=0）。
                if _HTML_TAG_ONLY_RE.match(tail):
                    if _setext_has_paragraph_above(lines, j):
                        fired = True
                    break
                fired = True
                break
            if cur[:1] in (" ", "\t"):
                indented_seen = True
                indented_col = max(indented_col, _indent_width(cur))
            j -= 1
        if fired:
            out.append(idx + 1)
        elif benign_break:
            # 温和中断之后容器可能仍在更上面（空标记 + 缩进续行 / 项内注释 /
            # 未闭合围栏），见 `_lazy_para_container_col` 的 docstring。
            _ccol = _lazy_para_container_col(lines, idx, masked)
            if _ccol is not None and _indent_width(raw) < _ccol:
                out.append(idx + 1)
    return out


def html_leading_lines(text: str) -> list[int]:
    """行首 HTML 标签（1 起行号）。注释 `<!--` 除外，因为它不影响表格渲染。"""
    text = _norm(text)
    lines = text.split("\n")
    out: list[int] = []
    for idx, _line, masked in _masked_lines(text):
        if masked:
            continue
        # 排除自动链接（`<https://a.com>` / `<mailto:x@y>`）：它们是内联 HTML 的
        # 一种，不打开 HTML 块，后面的表照常成表（第 103 轮 agy g8 误报）。
        # 收尾再加 `(?=[A-Za-z/!])`：`<3` 这种「小于号 + 数字」既不是标签也不是
        # 自动链接，原正则只排除了 `<!--` 与 `scheme:`，把它当行首 HTML 误报
        # （第 104 轮 grok F6）。`</div>` / `<!DOCTYPE` 仍要能命中，故不许只收字母。
        if re.match(
            r"^ {0,3}<(?!!--)(?![A-Za-z][A-Za-z0-9+.\-]*:)"
            # 自动链接的负前瞻必须「整段就是一个邮箱」：原来的 `\S+@\S+>` 让 `\S`
            # 跨过 `<` `>` `!` `?` `[`，于是 `<div><a@b.com>`、`<pre><a@b.com>`、
            # `<?x@y>`、`<![CDATA[a@b>` 全被当成自动链接放过，后面的表变成幽灵表
            # （第 107 轮 agy BLK-5 实测 md=0 而我方 dt=1）。
            # 邮箱必须以字母/数字开头：`<?x@y>` 的 `?x@y`、`<![CDATA[a@b>` 的
            # `!CDATA[a@b` 虽然形如 local@domain，但 `<` 后紧跟 `?`/`!` 是块级起始
            # （第 107 轮 agy BLK-5c）。
            r"(?![A-Za-z0-9][A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*>)"
            r"(?=[A-Za-z/!?])", lines[idx]
        ):
            # 还要在**这一行**就构成块级起始：`<x` 不是 Type 7 整行标签，不打开
            # HTML 块，紧随的表照常成表（第 121 轮 codex F2：md=1 且我方 dt=1，
            # 属纯误报）。上面那条正则只管「行首像 HTML」，完整性由这里补。
            if not _HTML_BLOCK_OPEN_RE.match(lines[idx]):
                continue
            out.append(idx + 1)
    return out


_UNCLOSED_HTML_OPENERS = (
    ("<pre", "</pre>"),
    ("<script", "</script>"),
    ("<style", "</style>"),
    ("<textarea", "</textarea>"),
    ("<!--", "-->"),
    ("<?", "?>"),
)
_LIST_MARKER_ONE_RE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+")


def unclosed_html_block_lines(text: str) -> list[int]:
    """未闭合 Type 1-5 HTML 块之后的表头行（1 起行号）。

    `- <pre>` 这类「容器里开块、块又没闭合」的形状会让块一路吞到 EOF
    （markdown-it 实测 table_open=0），而本扫描器只看行首竖线，会切出一张
    渲染时不存在的幽灵表，且四个既有守卫全空（第 125 轮实测：`- <pre>` +
    顶格 `<!--` + 表，md=0 / 我方 1 张 / 四守卫 []）。行首块由 G2 报出；
    容器里的块只有这里能看到。

    引用块不在此列：`> <pre>` 的块随引用一起结束，其后的顶层表照常成表
    （md=1），报它会是纯误报。
    """
    text = _norm(text)
    lines = text.split("\n")
    masked = {idx for idx, _l, m in _masked_lines(text) if m}
    out: list[int] = []
    for idx, raw in enumerate(lines):
        if idx in masked:
            continue
        # 只剥一层列表标记：`- <pre>` / `1. <pre>` 的块起点就在这里。
        # 不剥 `> `，理由见 docstring。
        body = _LIST_MARKER_ONE_RE.sub("", raw, count=1)
        for opener, closer in _UNCLOSED_HTML_OPENERS:
            if not body.startswith(opener):
                continue
            # 标签名边界（第 129 轮 agy F14a/F14b）：CommonMark 的 Type 1 起始
            # 条件是 `<pre`/`<script`/`<style`/`<textarea` 之后必须紧跟空白、`>`
            # 或行尾。原实现只判前缀，`<precursor` / `<scriptx` 被当成开块，于是
            # 紧随其后的**真**表被报成幽灵表（md 实测各 1 张真表）。注释 `<!--`
            # 与 `<?` 没有这个要求，故只对四个标签开块加边界。
            if opener not in ("<!--", "<?") and not re.match(
                    re.escape(opener) + r"(?=[\s>]|$)", body):
                continue
            # 闭符可以出现在同一行剩余部分（`<!-- c -->` 是单行闭合）。
            tail = body + "\n" + "\n".join(lines[idx + 1:])
            if closer in tail:
                break
            # 表行必须仍在该开块**所在的容器**里：`- <pre>` 之后缩进更浅的顶格表
            # 已经出了列表项（项在那一行结束、`<pre>` 随之结束），md 真值是 1 张
            # 真表；原实现无条件向下找第一条表行，把这类真表全报成幽灵表
            # （第 127 轮 C3/C6/T125e 实测 md=1 而我方报 [2]）。
            try:
                _base = _list_content_col(raw) or 0
            except Exception:
                _base = 0
            for k in range(idx + 1, len(lines)):
                if k in masked or not is_table_row(lines[k]):
                    continue
                if _indent_width(lines[k]) < _base:
                    break
                # 一张幽灵表只报一次：外层 `<pre>` 与它里面的 `<!--` 都是
                # 「未闭合开块」，两者会指向同一张表（第 125 轮实测 [3, 3]）。
                if (k + 1) not in out:
                    out.append(k + 1)
                break
            break
    return out


_BLOCK_START_RE = re.compile(
    # `<\S` 会把 `<3 | 504` 当成块级起始，于是它既不进表体、也不报「丢行」，
    # 整行静默消失（第 107 轮 agy BLK-7）。行首 HTML 只认字母/`/`/`!`/`?`。
    r"^\s{0,3}(?:#{1,6}(?:\s|$)|>|[-*+]\s|\d{1,9}[.)]\s|```|~~~|<[A-Za-z/!?]"
    r"|(?:[-*_][ \t]*){3,}$)"
)
_SEP_LINE_RE = re.compile(r"^\s*:?-{1,}:?(\s*\|\s*:?-{1,}:?)*\s*\|?\s*$")
# 行首 HTML 是否**在这一行就构成块级起始**（第 121 轮 codex F2）：
# ` <x`（没有 `>`）不是 Type 7 整行标签、不打开 HTML 块，后面的表照常成表
# （`<x\n|x\n|-` 真值 md=1 且我方也切出 1 张，G2 却报红）；`<!` / `<?` 声明块
# 是例外——它们到 `>` 为止，未闭合也开块（`<!DOCTYPE\n|x\n--` 真值 0 张表）。
_HTML_BLOCK_OPEN_RE = re.compile(
    r"^ {0,3}(?:<[!?]|(?i:<(?:pre|script|style|textarea)(?=[\s/>]|$))"
    r"|</?[A-Za-z][A-Za-z0-9-]*(?:\s+[^<>]*)?/?>)")
_BARE_SEP_RE = re.compile(r"^\s*:?-{1,}:?\s*$")


def missing_leading_pipe_lines(text: str) -> list[int]:
    """像表行却没有行首竖线的行（1 起行号）。GFM 允许省略，本扫描器不支持。"""
    # U+FEFF 撞进表行时，markdown-it 会把它当成**一个单元格的内容**：
    # `\ufeff|a|` + `|-|-` 真值是 1 张 2 列表（首格是 BOM）、`|a|\ufeff` + `|-|-`
    # 同理（第 135 轮 R134aa/ab 实测 token）。本扫描器要么按 BOM 剥行首、要么
    # 把尾部 BOM 当空白裁掉，两种都会把表判成「列数不一致」而静默漏过，
    # 所以直接按「不可见字符出现即报」处理（路线 A：报出来比猜更安全）。
    _bom = {_i + 1 for _i, _l in enumerate(text.split("\n"))
            if "\ufeff" in _l and "|" in _l}
    text = _norm(text)
    lines = text.split("\n")
    masked = {idx for idx, _l, m in _masked_lines(text) if m}
    out: list[int] = []
    for idx, raw in enumerate(lines):
        # 不在第 0 列、以 `|` 开头的行归 G1（nested_table_lines）报，这里跳过：
        # 两处都报会让同一行出现两条违规、诊断里数不清（第 105 轮 N20 实测）。
        if idx in masked or is_table_row(raw) or re.match(r"^[ \t]+[|]", raw):
            continue
        # 分属 G1 的表格「分隔行」也不再报：表头不在第 0 列时整张表已由 G1 报出，
        # 这里再报同一张表的第二行属重复计数（第 105 轮 T53d 实测）。
        if (idx >= 1 and re.match(r"^[ \t]+[|]", lines[idx - 1])
                and _SEP_LINE_RE.match(raw)):
            continue
        # 空行既不是表行、也不能当「夹在表行之间」的那一行：两张表之间隔一个空行
        # 是合法的（`| a |\n| --- |\n\n| b |\n| --- |` 有 2 张真表），
        # 原实现会把空行当夹心行报出来，直接判掉合法文档（第 103 轮 agy g1）。
        if not raw.strip():
            continue
        # 单列表的裸分隔行（`| a |` / `a |` 后跟整行 `---`）：markdown-it 真值是 1 张表
        # （`---` 就是 1 列分隔行），而本扫描器要求分隔行也带竖线 → 切不出表。
        # 不报就是整张表连「被拒」的痕迹都没有（第 105 轮 F2c/N8 静默漏过）。
        # 只认 1 列：`| a | b |` + `---` 是 setext 标题（md=0），报了会判红合法文档。
        # 只认「紧跟在表头之后」的裸分隔行：`| a |\n| --- |\n| 1 |\n---` 里的
        # `---` 是表后的 thematic break（md=1 张合法表），原实现只看「上一行含竖线
        # 且 1 列」就报，把合法表判红（第 106 轮 agy B8 实测 Q10）。
        # 「上一行是不是一张新表的表头」不能只看 idx-2 不是表行：
        # `| x | y |\n| a |\n---` 里 idx-2 是表行但**不是分隔行**，前两行并不构成
        # 一张表，`| a |` 才是这张 1 列表的表头（md=1 张）——原判据把它当「已有表、
        # 这是表后 thematic break」而静默漏过（第 107 轮 agy BLK-8）。反过来
        # `| a |\n| --- |\n| 1 |\n---` 里前两行确是表头+分隔行，末尾 `---` 是表后的
        # thematic break，不能报（第 106 轮 B8 的修复必须保住）。
        # `-` / `*` / `1.` 这些列表标记在 `_BARE_SEP_RE` 眼里也像裸分隔行，
        # 但 GFM 里它们是**新的列表项**、表格到此结束（md=1 张合法表）——
        # 不排除会把合法表判红（第 108 轮 codex F3）。
        if (_BARE_SEP_RE.match(raw) and not _LIST_START_RE.match(raw)
                and idx >= 1 and "|" in lines[idx - 1]
                and len(_cells(lines[idx - 1])) == 1
               
                # 紧邻上方那行本身就是分隔行 ⇒ 它上面已经是一张完整的表，
                # 本行的 `---` 只能是表后的 thematic break（md=1 张表 + hr）。
                # 不排除会把合法表判红（第 109 轮 agy N-FP1a）。
                # 例外只在「上方两行构成表头+分隔行」时成立：`|-` 本身是合法
                # 的 1 列分隔行，但它上面没有表头，所以 `|-` + `---` 里的 `---`
                # 不是「表后 thematic break」，而是那张 1 列表的分隔行
                # （第 135 轮 R134y：md=1 / 我方 0 张 / 四守卫全空）。
                and not (is_sep(lines[idx - 1]) and idx >= 2
                         and is_table_row(lines[idx - 2])
                         and not is_sep(lines[idx - 2]))
                # 上方连续表行里只要出现过分隔行，同样说明表已完整
                # （N-FP1b/c：`| a |\n| --- |\n| 1 |\n| 2 |\n---` = 1 表 + hr）。
                and not _sep_completes_table_above(lines, idx)):
            out.append(idx + 1)
            continue
        prev_starts = idx - 1 >= 0 and is_table_row(lines[idx - 1])
        next_starts = idx + 1 < len(lines) and is_table_row(lines[idx + 1])
        # 单列表可以整行只写 `---`（无竖线）当分隔行：本扫描器不认，必须报出来，
        # 否则整张表连「被拒」的痕迹都没有（第 102 轮 agy 复核 D2 实测）。
        # 但只有「紧跟在表头行之后、且下一行仍是表行」才算分隔行 —— 表体之后的
        # `---` 是 thematic break（S120 实测：不收紧会把 `###` 小节判红）。
        if _BARE_SEP_RE.match(raw) and prev_starts and next_starts:
            # 「上一行是不是一张新表的表头」不能只看 idx-2 不是表行：
            # `| x | y |\n| a |\n---` 里 idx-2 是表行但**不是分隔行**，前两行并不
            # 构成一张表，`| a |` 才是这张 1 列表的表头（md=1 张）。原判据把它当成
            # 「已有表、这是表后 thematic break」而静默漏过（第 107 轮 agy BLK-8）。
            header_is_prev = not (idx >= 2 and is_table_row(lines[idx - 2])
                                  and is_sep(lines[idx - 1]))
            if header_is_prev:
                out.append(idx + 1)
                continue
        # 表体中间夹一行没有行首竖线的行（如 `503`）：GFM 把它当表体行，本扫描器
        # 会就地断表，于是紧随其后的 `| 504 | x |` 连孤儿行都不算 —— 静默消失
        # （第 102 轮 codex 复核实测）。夹在表行之间的行一律报出来。
        if prev_starts and next_starts:
            # 两张表之间夹的若是**块级起点**，它自己就终止了上方表体、随后开新表
            # （md=2 张），报出来是把合法文档判红（第 109 轮 agy N-FP2a/b）。
            if (_THEMATIC_RE.match(raw)
                    or re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", raw)
                    or _QUOTE_RE.match(raw) or _LIST_START_RE.match(raw)
                    or _indent_width(raw) >= 4):
                continue
            out.append(idx + 1)
            continue
        # 表体末尾的无竖线行（`| a | b |\n| - | - |\n503`）：GFM 把 503 当表体行，
        # 本扫描器就地断表 → 这一行静默消失，且表数仍是 1，没有任何痕迹
        # （第 103 轮 agy g4/g5）。紧跟在表行之后的无竖线行一律报出来。
        if prev_starts and not next_starts:
            # 只报「真会被 GFM 吞成表体行」的那些行。markdown-it 4.3.0 实测的
            # 终止符只有四类：thematic break（含裸 `-`/`*` 列表标记以外的 `---`）、
            # ATX 标题、引用、列表项，以及缩进 ≥4 列的缩进代码；围栏（```）与
            # 行内 HTML（`<ab:x>`）**终止不了表体**，它们自己会变成表体行 ——
            # 用宽泛的 `_BLOCK_START_RE` 跳过会把「表体丢行」静默咽掉
            # （第 108 轮 codex R1/R2），而放过列表标记与缩进代码又会误报
            # 合法文档（同轮 F3/F4）。
            if not (_THEMATIC_RE.match(raw)
                    or re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", raw)
                    or _QUOTE_RE.match(raw) or _LIST_START_RE.match(raw)
                    or _indent_width(raw) >= 4):
                out.append(idx + 1)
            continue
        if "|" not in raw:
            continue
        # 下一行必须是「带竖线的分隔行」才算「表头忘了行首竖线」。整行只有 `---`
        # 时那是 setext 标题下划线：`foo | bar` + `---` 在 GFM 里是 1 级标题、0 张表，
        # 原实现按 _SEP_LINE_RE 收下它，把合法文档判红（第 104 轮 grok F2c）。
        next_is_sep = (
            idx + 1 < len(lines)
            and "|" in lines[idx + 1]
            and bool(_SEP_LINE_RE.match(lines[idx + 1]))
        )
        if _SEP_LINE_RE.match(raw) or prev_starts or next_starts or next_is_sep:
            out.append(idx + 1)
    return sorted(set(out) | _bom)
