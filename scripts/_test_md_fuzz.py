# coding: utf-8
"""随机形状对拍（固定种子 → 可复现）：契约是「静默漏过 0 / 幽灵表 0」。

与 `_test_md_parity.py` 的分工：
  · 对拍矩阵是**人挑的形状**，钉住已知边界（含预算内的已知误报）；
  · 本文件是**机器挑的形状**，用来发现人没想到的组合（容器边界 / 引用前缀 / HTML 块 /
    自闭合注释 / 制表符 / setext 与 thematic 的歧义）。种子固定，所以每次跑的是同一批。

判据两条：
  ① 静默漏过 = md 有表、`parse_tables` 切 0 张、且四个守卫全空 —— 出现即 FAIL；
  ② 幽灵表   = md 无表、`parse_tables` 切出 ≥1 张、且四个守卫全空 —— 出现即 FAIL
     （会让文档「看上去有决策表」而实际渲染不出来，属假绿）。
崩溃同样算 FAIL（且必须能归因到形状）。
"""
import random
import sys

import _doc_tables as dt

try:
    from markdown_it import MarkdownIt
except ImportError:  # 可选依赖缺失时跳过，但**必须用非零退出码**（见 parity 同处注释）
    print("SKIP: 缺 markdown_it，无法对拍（pip install markdown-it-py；本机用 py，即 3.11）；退出码 3 = 未执行")
    sys.exit(3)

md = MarkdownIt("commonmark").enable("table")
GUARDS = (dt.nested_table_lines, dt.html_leading_lines,
          dt.missing_leading_pipe_lines, dt.lazy_table_lines,
          dt.unclosed_html_block_lines, dt.bare_sep_table_lines)

PREFIX = ["", " ", "  ", "   ", "    ", "\t", "> ", ">  ", ">   ", "> > ", "> - ", "- > ",
          "- ", "1. ", "10. ", "    > ", ">  > "]
BODY = [
    "| a | b |", "| --- | --- |", "| 1 | 2 |", "a | b", "--- | ---", "| a |", "---",
    "```", "~~~", "<!--", "-->", "<!---->", "<!-->", "para", "# h", "- - -", "<div>",
    "</div>", "<https://a.com>", "<3", "<?php", "?>", "", "  cont", "\tcont", "> x", "- x",
]
SEEDS = (20261206, 7, 12345, 999331)
PER_SEED = 700


def build():
    cases = []
    for seed in SEEDS:
        random.seed(seed)
        for _ in range(PER_SEED):
            lines = []
            for _i in range(random.randint(2, 7)):
                p = random.choice(PREFIX)
                b = random.choice(BODY)
                lines.append((p + b).rstrip() if b else "")
            cases.append("\n".join(lines) + "\n")
    # 定向补充：每种前缀 × 每种容器开合 × 表格
    for p in PREFIX:
        for opener, closer in (("```", "```"), ("<!--", "-->"), ("~~~", "~~~"),
                               ("<div>", "</div>")):
            cases.append(p + opener + "\n" + p + "| a | b |\n" + p + "| --- | --- |\n"
                         + p + closer + "\n")
    # 定向补充：每种前缀裸表（前缀网格 —— 前导空白/多层引用/列表标记的全覆盖）
    for p in PREFIX:
        cases.append(p + "| a | b |\n" + p + "| --- | --- |\n")
    # 定向补充：裸标记行 + 每种前导宽度的表（列表项结束/未结束两侧）
    for b in ("-", "- ", "1.", "1. ", ">", "> ", "*", "+", ">\t"):
        for pad in ("", " ", "  ", "   ", "    ", "\t"):
            cases.append(b + "\n" + pad + "| a | b |\n" + pad + "| --- | --- |\n")
    return cases


def main():
    cases = build()
    silent, ghost, crash = [], [], []
    for t in cases:
        try:
            n_md = sum(1 for x in md.parse(t) if x.type == "table_open")
            n_our = len(dt.parse_tables(t)[0])
            fired = any(g(t) for g in GUARDS)
        except Exception as e:  # 崩溃也要归因到形状
            crash.append("%r CRASH %s: %s" % (t, type(e).__name__, e))
            continue
        if n_md > n_our and not fired:
            silent.append("%r md=%d our=%d" % (t, n_md, n_our))
        elif n_md == 0 and n_our > 0 and not fired:
            ghost.append("%r md=0 our=%d" % (t, n_our))

    print("随机 + 定向形状 %d 个（种子 %s）" % (len(cases), ",".join(map(str, SEEDS))))
    for name, bag in (("静默漏过", silent), ("幽灵表", ghost), ("崩溃", crash)):
        if bag:
            print("\n[FAIL] %s %d 条：" % (name, len(bag)))
            for s in bag[:10]:
                print("  - " + s)
    bad = len(silent) + len(ghost) + len(crash)
    print()
    if bad:
        print("RESULT: FAIL %d" % bad)
        return 1
    print("RESULT: ALL_PASS（静默漏过 0 / 幽灵表 0 / 崩溃 0）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
