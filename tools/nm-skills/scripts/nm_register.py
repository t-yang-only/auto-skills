#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nm_register (nm-skills 技能内转发入口)
====================================
nm-skills 的 SKILL.md / README.md 里所有示例都是 `python scripts/nm_register.py ...`，
但本技能目录原先**只有四个文档、没有 scripts/** —— 照文档敲命令会直接
`can't open file 'scripts/nm_register.py'`。这个文件把该路径补齐。

真正的实现在 auto-skills 仓库的 `scripts/nm_register.py`（47KB，含原子锁、
严格单调编号、租约回收、数据库落库）。这里只做转发，不复制一份实现：
**同一份逻辑只能有一个源**，否则两边会慢慢走样。

为什么用 runpy 而不是 subprocess：argparse、退出码、stdout 全都保持原样，
调用方（以及 Agent 根据 exit code 做的判断）感觉不到中间多了一层。
"""

import runpy
import sys
from pathlib import Path

# tools/nm-skills/scripts/nm_register.py → parents[0]=scripts, [1]=nm-skills,
# [2]=tools, [3]=auto-skills 仓库根
REAL = Path(__file__).resolve().parents[3] / "scripts" / "nm_register.py"

if not REAL.is_file():
    sys.stderr.write(
        "[ERROR] 未找到 nm-skills 的实际实现: %s\n"
        "        本文件是转发入口，需要与 auto-skills 主仓库一起使用。\n" % REAL
    )
    sys.exit(1)

runpy.run_path(str(REAL), run_name="__main__")
