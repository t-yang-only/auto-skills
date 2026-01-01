#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skill_contract.py — SKILL.md description 契约的唯一词表来源

为什么单独成模块：这套词表此前只在 `_test_registry.py` 里（第 47-100 行），
判据在用、而**纳管入口不用**——于是 `tool_onboarder.py --add` 可以把一个
description 只有占位文本、或缺触发条件的技能写进台账，随后判据才变红。
判据与入口各持一份词表的后果是"自检通过但实际用的不是同一份"，
所以这里把它抽出来，两边都从同一个地方 import。

`_test_registry.py` 第 12 节仍会对本文件里的词表做自检（TRIGGER_SAMPLES /
WEAK_SAMPLES）：删掉一个词只会让判据静默放宽，自检是唯一能抓住"悄悄变窄"的手段。
"""

import re

# ---- description 触发条件词表 ----
# description 是 agent 判断「何时加载本技能」的唯一依据：只写「能做什么」而不写
# 「什么时候用」，技能在真正需要时就不会被想起来。
#
# 2026-09-23 教训：这套词表被临时重写过两次，两次都漏了写法，安静地误报——
#   第一次漏 "before" / "whenever" / "Use for"，误报 4 个；
#   第二次（同一个会话里）又漏，误报 6 个（codex-project-closeout 靠 whenever、
#   markdown-viewer 靠 Use for、no-negative-echo 靠 Use after、requesting-code-review
#   与 writing-plans 靠 Use before、talk-like-girlfriend 靠 Activate when 命中）。
# 漏词的扫描器不会报错，它只会给出一个看起来很正常的假结果。
TRIGGER_RE = re.compile(
    r"Use when|Use this when|Use it when|Use (this )?(after|before|for|on|during|to)\b|"
    r"Triggers|Trigger only|Activate when|Invoke when|Load when|Consider using|"
    r"whenever|when the user|when you|when a |when an |when there|"
    r"MUST use this|must use|"
    r"当|触发|适用于|使用本技能",
    re.I,
)

# 弱表述：只说明「这个技能能干什么」，单独出现不足以让 agent 在正确时机加载它。
# 注意裸「用于」不在强词表里——「可以用于」是弱表述，把它当强触发等于放过 undertrigger。
WEAK_RE = re.compile(
    r"can be used|may be used|helps with|useful for|可以用于|可以用来|适合用于", re.I
)

# description 太短通常意味着没写清楚「什么时候用」。官方上限是 1024。
MIN_DESC_LEN = 60

# 占位描述：这类值看着"有 description"，实则不含任何可据以判断何时加载的信息。
# 来源是两处历史事故：一是旧版 `_write_skill_skeleton` 写的 "Auto-onboarded skill <name>"，
# 二是 `scan_dir` 在 SKILL.md 缺失时的回退值 `目录 <name>`。
PLACEHOLDER_DESC_RE = re.compile(r"Auto-onboarded skill|^TODO|自动纳管占位|^目录 ")

# 词表自检样本：每个已知写法各一条，任一不命中就说明词表被改窄了。
TRIGGER_SAMPLES = [
    "Use when the task requires X",
    "Use this when the user asks",
    "Use it when handling conflicts",
    "Use after corrections or discarded proposals",
    "Use before starting multi-step work",
    "Use for Mermaid-like diagram requests",
    "Triggers on grill me",
    "Trigger only for supported languages",
    "Activate when the user wants girlfriend mode",
    "Record a handoff whenever a task completes",
    "Use when the user asks to debug",
    "when you need to reach a real browser",
    "当用户要 find/install skill 时使用",
    "触发场景：用户询问如何在 CLI 调用",
    "适用于批量执行文档里的命令",
    "使用本技能处理安全审计",
]
WEAK_SAMPLES = [
    "can be used to format output",
    "helps with debugging",
    "可以用于整理素材",
]
