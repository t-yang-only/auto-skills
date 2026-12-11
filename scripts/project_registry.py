#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
project_registry.py — 跨 Agent 项目登记库（落点 .evolution/registry/，随私有库上云）
================================================================================

为什么需要它
------------
nm-skills 的台账（`agent_word/`）记的是**本机本仓库**的认领与日志：它回答「这个任务现在
谁在做」。但它回答不了换一个 Agent、换一台机器之后最先冒出来的三个问题：

  1. 这个项目是干什么的、核心要点在哪？
  2. 上一轮做到哪一步了，为什么停在那？
  3. 这些事实是**哪台机器、哪个 Agent** 跑出来的，后来推没推到 GitHub？

于是同一个项目在不同 Agent 眼里是三个不同的东西（名字不一样、路径不一样、进度不一样），
接手成本全落在「重新读一遍代码」上。本模块把这三件事固化成一条**追加写入的事件流**，
随 `.evolution/` 推送到 GitHub 私有库，任何 Agent 拉一次私有库就能查到。

三条设计约束（决定了下面的全部结构）
------------------------------------
1. **事件是唯一事实源，其余全部是派生物。**
   `events-<host>.jsonl` 只追加、永不重写；`project.json` / `profile.md` / `index/*`
   都是可由事件重建的视图（`--rebuild`）。因此多台机器同时写、git 合并冲突时，
   冲突只可能落在派生物上——重建即可，事实不会丢。

2. **一机一文件。**（沿用 `op_journal.py` 的既有结论）
   跨端同步的文件若被多台机器追加，git 里必然反复冲突；按主机名拆文件就把
   「多端历史可查」与「单端只追加」同时拿到。所以事件流是 `events-<host>.jsonl`，
   索引是 `index/*-<host>.jsonl`。

3. **写库失败绝不影响主流程。**（沿用 `op_journal.record` 的纪律）
   `hook_*` 与 `register_event` 内部吞掉一切异常并返回 False——登记一个项目
   远没有「让 claim/done/route 正常返回」重要。失败痕迹写进本机
   `.errors-<host>.log`（git 排除），由 `--doctor` 暴露，不做静默黑洞。

目录结构（为什么这样分）
------------------------
    .evolution/registry/
      README.md                       手写入口：怎么查、怎么接手
      schema/v1.md                    字段契约
      hosts/<host>.json               本机档案：主机名/IP/系统/首次/最后（每机只写自己那份）
      projects/<shard>/<pid>/         shard = sha1(身份) 前 2 位 —— 十万级也不会把单目录撑爆
          project.json                首次见到时的快照（可由事件重建）
          profile.md                  人/Agent 可读摘要（**接手的入口文件**）
          events-<host>.jsonl         事件流（追加，唯一事实源）
      index/
          projects-<host>.jsonl       pid → 路径/名称（快速列举）
          aliases-<host>.jsonl        模糊名/别名 → pid（不同 Agent 的叫法都能检索到）
          summary.md                  总览（重建产物）
      .errors-<host>.log              本机写入失败留痕（git 排除）
      .push-<host>.json               推送水位（git 排除）

为什么 `pid` 同时带可读 slug 与哈希
-----------------------------------
纯 slug 会在两个同名项目（`D:\\a\\api`、`D:\\b\\api`）上撞车；纯哈希不可读、没法用
`ls` 看懂。取 `"<slug>-<sha1(身份)[:6]>"`：slug 给人看，哈希保证唯一且稳定。
身份优先用 git 远端（`git:github.com/org/repo`）——**同一个仓库在两台机器克隆下来
会落到同一个 pid**，事件流天然合并；没有远端才退化成绝对路径。

怎么被「自动」调用
------------------
不是靠使用者记得，而是挂在既有必经路径上（全部包在 try/except 里，禁用有开关）：
  * `auto_router.py` 路由判定完成 → `stage=route`
  * `nm_register.claim_task_atomic` → `stage=claim`（成功/被他人占用/文件冲突都记）
  * `nm_register.complete_task_atomic` → `stage=done`
  * `nm_register.release_task_atomic` → `stage=release`
  * `sync_evolution.py` 推送成功 → `flush_push()` 给期间变动过的项目补 `stage=push`

用法
----
    # 查：不同 Agent 用自己习惯的叫法都能命中
    python scripts/project_registry.py find my-app
    python scripts/project_registry.py find D:\\proj\\api

    # 看：直接给出接手摘要（含 nm-skills 台账位置与下一步建议）
    python scripts/project_registry.py show --project D:\\proj\\api

    # 手工登记一条线索（agent 之间交接「坑」与「下一步」就用它）
    python scripts/project_registry.py event --stage note --project . --note "迁移到 v2 卡在 X"

    # 维护
    python scripts/project_registry.py list --limit 20
    python scripts/project_registry.py rebuild
    python scripts/project_registry.py doctor
    python scripts/project_registry.py selftest

隔离（测试必须用）
------------------
`AUTO_SKILLS_REGISTRY_DIR` 把整个登记库重定向到临时目录（与
`AUTO_SKILLS_DB_ISOLATE` / `AUTO_SKILLS_JOURNAL_DIR` 同一思路：只影响本进程及子进程，
崩溃即失效，不改任何配置文件）；`AUTO_SKILLS_REGISTRY_DISABLE=1` 直接停用。
回归测试漏了隔离的代价是往**要跨端同步的私有库**里灌假项目记录，比数据库脏数据更难清。
"""

from __future__ import annotations
from functools import lru_cache

import argparse
import hashlib
import json
import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"

SCHEMA_VERSION = 1
REGISTRY_DIR_ENV = "AUTO_SKILLS_REGISTRY_DIR"
DISABLE_ENV = "AUTO_SKILLS_REGISTRY_DISABLE"

# 阶段词表：词表本身是契约（守卫与文档都按它校验），新增阶段只加不改。
STAGES: Dict[str, str] = {
    "invoke": "技能被调用（进程级入口，尚未做判定）",
    "route": "路由判定完成（档位/成员计划已定）",
    "claim": "nm-skills 任务认领（含被拒与被拦截）",
    "execute": "执行阶段（显式登记）",
    "verify": "验证阶段（测试/审查的结论）",
    "release": "任务锁释放（放弃或提前释放）",
    "done": "任务完成（工作登记表已落盘）",
    "push": "已推送到 GitHub 私有库（由 sync_evolution 回填）",
    "note": "自由备注（接手线索、坑、下一步）",
}

# 触发 profile.md 重渲染的阶段：高频的 route 不重写，避免每次调用都多一次 IO。
_PROFILE_STAGES = ("claim", "done", "push", "verify", "release", "note")

_BAD_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SLUG_KEEP = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff._-]+")

# 自由文本里的凭据：`route` 的任务原话是**用户顺手打出来的**（「把 sk-xxx 换掉」
# 「连 mysql://root:pw@host 那个库」），不经确认就会被写进登记库并跨端同步。
# 这不是"用户主动提交"，所以必须在出口做一次最小化遮蔽，而不是指望用户不写。
#
# 契约（字段级 fail-closed；PR#9 五轮评审后定稿）
# ----------------------------------------------
#   · 一个字段里只要发现**任何**凭据候选，整条隐去；否则逐字符原样返回。
#   · 不做局部遮蔽：两轮评审证明「只遮命中的那一段」不可收敛——多候选、YAML 块头带参数、
#     跨行 authority、JWT 与邮箱同字段、重叠值域、全角冒号、同形字母、编码后再拆行，
#     每一类都能让「已遮蔽第一处」掩盖掉第二处。
#   · 判定看四个变体（只判定、绝不输出）：原文 / 去掉换行的拼行 / 同形字母折叠 /
#     百分号与 JSON 转义解码；变体要**组合**（解码后再拼行、折叠后再拼行都要查）。
# 代价：含凭据的笔记整条不可读（与 sync_evolution 外发边界同源取舍）；正常文本不受影响。
_REDACTED = "***"
# 整条隐去的固定占位（与 sync_evolution._AMBIG_PLACEHOLDER 同义）。
_WHOLE_HIDE = "[含凭据或编码边界不确定，已整条隐去]"

# 单字段长度上限。逐变体扫描的代价与长度成正比，但常数不小：实测 30KB 字段
# 约 0.8 秒、100KB 约 5 秒、300KB 约 36 秒（`'[.]'*100000` 聚簇），一个超大
# 字段就能把一次写入拖成几十秒，而调用方（登记事件 / 路由 hook）没有超时保护。
# 超过上限不再逐字符检查，直接按 fail-closed 整条隐去——与「看不清就按有候
# 选处理」同一口径。16KB 远大于任何真实自由文本字段（note / purpose /
# key_points 都是短串），因此代价只落在明显异常的输入上。
_REDACT_MAX_CHARS = 16384

# 键名内部允许的分隔（不含换行）：换行拆键属于「不可判」，由拼行判定处理。
# 键名内部的连接符：任意**非换行**空白（`\xa0` / `\x0b` 也要认，agy 第二十三轮阻断 5）
# 加 `_` / `-`。不用 `\s`：`\s` 含 CR/LF，会让跨行的两个词拼成一个键名。
# `.` 也要认：`api.key` / `access.token` / `client.secret` 是常见的点分写法
# （agy 第二十五轮阻断 7）。
_KEY_SEP = r"(?:[^\S\r\n]|[_\-.])"
# 注意 `pass` 后面必须跟 `word|wd`：`pass:` 在正常文本里是动词（`All tests pass: 12/12`），
# 一律当敏感键会把测试结论整条吃掉；裸 `pass` 由 `_PASS_KEY_RE` 按值形态单独判。
_STRONG_KEY = (r"(?:pass" + _KEY_SEP + r"*(?:word|wd|phrase)|secret|token|authorization"
               r"|api" + _KEY_SEP + r"*key|access" + _KEY_SEP + r"*token"
               r"|private" + _KEY_SEP + r"*token|client" + _KEY_SEP + r"*secret)")
# 弱键（`key` / `auth`）**不再参与判定**（codex 第 14 轮设计裁决）：同一份
# `{"key":"abc123def456789"}` 可以是公开记录号，也可以是有效访问密钥，
# 检测器无从区分——调长度、字符类别或熵阈值只能移动分界。因此通用文本与未知
# 结构里的 `key` / `auth` 一律按普通字段语义处理，只有命中**可独立识别的凭据
# 格式**（令牌 / PEM / Bearer / userinfo / JWT / 强键赋值）才整条隐去。
# 键名后的分隔符：ASCII 与全角都认（中文输入下 `password：xxx` 是最自然的写法）。
# 键名与分隔符之间允许「包裹符 + 下标闭括号」：`**password**:`（Markdown 加粗）、
# `` ``password``: ``、`“password”:`（中文弯引号）、`cfg["password"]=` / `user[password]=`
# （下标）都算同一个键名（agy 第二十五轮阻断 7）。原来只认单个 ASCII 引号/反引号，
# 这些形状整条漏判。
# 键名与分隔符之间：原来用「若干可选分组 + 各自 `\s*`」拼，连续空白上四段空白
# 互相分配即立方级回溯（第三十轮 agy 实测 `'a' + ' '*150` 3.2 秒、
# `'pass' + ' '*150` 6.4 秒，经 register_event 落盘 29.6 秒）。改成**单个字符类 +
# 一次量词**：引擎在每个起点只做一次线性回退，语义反而更宽（包裹符与空白可任意交错）。
_KV = ('[\\s\\]\\)>"\\\'`*_“”‘’「」『』]*[:=：＝]')

_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_\-])(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}"
    r"|sk-[A-Za-z0-9_\-]{8,}|xox[abprs]-[A-Za-z0-9\-]{8,}|xoxo-[A-Za-z0-9\-]{8,}"
    r"|glpat-[A-Za-z0-9_\-]{8,})",
    re.I,
)
# 贴连在长串后面的令牌（agy 第二十六轮阻断 7 的真实形状）：`x`*292 + `sk-LEAK…`。
# 左侧无边界时 `_TOKEN_RE` 不认，而这类串多半是拼接产生的（`hook_done` 截断只是把
# 它切短，不是成因）。要求前面有 **≥8 位连续字母数字**才判：`disk-`/`task-`/`risk-`
# 这些词干只有 3~4 位，不会被误伤（超过 8 位的英文词干才可能，属可接受误伤）。
_TOKEN_GLUED_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z0-9]{8,}(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}"
    r"|sk-[A-Za-z0-9_\-]{8,}|xox[abprs]-[A-Za-z0-9\-]{8,}|xoxo-[A-Za-z0-9\-]{8,}"
    r"|glpat-[A-Za-z0-9_\-]{8,})",
    re.I,
)
# AWS Access Key ID 必须**大写**且恰好 20 位（`AKIA`/`ASIA` + 16 位大写数字）。整条
# `re.I` 会把 `AsiaRegionDeployment01` / `asianpacificregion01` 当成密钥，尾部无边界
# 又会把 `ASIAPACIFICREGION0123` 这类更长的全大写标识整段吃掉（第十八轮 agy 阻断）。
# 口径与 sync_evolution 一致：大小写敏感 + 尾部边界。
_AWS_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])")
# 强键赋值：键名内部允许 `[ \t_\-]*` 分隔（`api_key` / `api key` / `api_ key` 都认），
# 与改前完全同形，只是把命中的键名捕获出来。带**空白**分隔的写法在散文里是普通名词
# 短语（`Generate an API key: documentation`），按值形态判（与裸 `pass` 同口径）；
# 不带空白的结构化写法一律判，值形态再弱也不放过（`password: hunter2` 必须隐去）。
_STRONG_KEY_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?P<key>" + _STRONG_KEY + r")" + _KV)
# 前缀连写强键（`dbPassword=` / `DBPASSWORD=` / `APIToken=` / `JWTSecret=`）与复数强键
# （`secrets:` / `api_keys:`）：键名前面没有边界或带复数 `s`，`_STRONG_KEY_RE` 挡掉。
# 按值形态判——值是**单个**不带引号的纯字母短词时按散文放行（agy 第十八轮阻断 7）。
# 代价：连写强键后跟纯字母短值会漏判（台账 T29）。
# 前缀**不设上限**且左边界收到标识符起点（agy 第二十二轮阻断 4）：`{1,20}?` 让
# `myverylongapplicationpassword=`（26 个字母、无下划线）整条失配；而 `(?<![A-Za-z0-9_\-])`
# 把 `finditer` 的尝试点限制在每个标识符起点，放开上限仍是线性，不会 O(n^2) 回溯。
# 裸 `pass` 不在这里：它由 `_PASS_KEY_RE`（前缀不设上限）按值形态判，否则
# `tests_pass: 352/352` / `bypass: 0` 这类统计与散文会被整条销毁
# （agy 第十九轮阻断 3）。
# 前缀量词收到 `{0,64}`：无界惰性前缀在长词元上每个起点都要试一遍，是平方级
# （第二十九轮实测 `'x'*16000` 端到端 5.0 秒、`'x'*65536` 96.8 秒）。
# 64 个字符以上的「前缀」已经不可能是键名的一部分；真的出现时由线性的
# `_iter_key_assignments` + `_is_sensitive_key_name` 兜（T44-E3 断言这条不塌）。
_STRONG_KEY_PREFIXED_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?:[A-Za-z0-9_\-]{0,64}?(?:" + _STRONG_KEY + r")s?"
    r"|(?:" + _STRONG_KEY + r")s)" + _KV)
_PEM_HDR_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----")
# `Bearer:` 冒号写法与 `Bearer "…"` 引号写法都要认（agy 第二十六轮非核心补充）：
# 只写 `\s+` 时这两种最常见的抄写方式整条漏判。
_BEARER_RE = re.compile(
    r"(?i)\b(bearer)\s*:?\s*[\"']?([A-Za-z0-9._~+/=\-]{8,})")
# userinfo 必须含**冒号**才算凭据：`ssh://git@host/org/repo` 只有用户名，是正常远端；
# `https://user:pw@host` 才是凭据。以令牌当用户名的写法（`https://ghp_...@host`）
# 由 `_TOKEN_RE` 单独命中，不会因此漏掉。
# 密码段允许字面/转义引号（agy 第二十五轮阻断 8）：`mysql://root:pass\"word@host`
# 与 `https://deploy:p"ss@host` 原来被引号排除类挡掉，整条连接串明文落盘。
# 密码段允许 `/`（agy 第二十六轮阻断 6）：JSON 里正斜杠常被转义成 `\/`，解码后
# `mysql://user:p/w@db.internal` 的密码里就带 `/`，旧排除类 `[^/\s?#]*` 在 `/` 处断掉、
# 整条连接串明文落盘。放开 `/` 的代价是「主机:端口/路径@」这种形状会被误认，用
# `(?![0-9/]*@)` 挡掉：端口与路径都是数字/斜杠，真密码至少含一个字母。
# scheme 名字长度同样收到 32：`[a-z0-9+.\-]*` 在每个起点都会先吞到串尾再回头找
# `://`，于是 `'a.'*8000`（16000 字符）单跑 10.5 秒、`'a-'*4000` 2.6 秒
# （第三十轮两家共同报的同类形状）。真实 scheme 没有超过 32 字符的。
_URL_USERINFO_RE = re.compile(
    r"(?i)\b[a-z][a-z0-9+.\-]{0,31}://[^/\s?#:]*:(?![0-9/]*@)[^\s?#@]*@")
# 裸 `pass` 在 query 里同样只认 `password`/`passwd`：`?pass=true` 是普通开关
# （第十八轮 agy 阻断）；裸 `?pass=` 由 `_PASS_KEY_RE` 按值形态判，与自由文本同口径。
_QUERY_STRONG_RE = re.compile(
    r"(?i)[?&](?:pass(?:word|wd)|secret|token|authorization|api[_-]?key"
    r"|access[_-]?token|private[_-]?token|client[_-]?secret)=[^&\s\"'#]+")
# 裸 `prefix:word@host`（无 scheme）：捕获前缀与值，判定见 `_bare_userinfo_is_credential`。
_BARE_USERINFO_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])(?P<pre>[A-Za-z0-9._%+\-]+):(?P<pw>[^\s/@:]+)@"
    r"(?P<host>[A-Za-z0-9](?:[A-Za-z0-9\-.]*[A-Za-z0-9])?)"
)
_DOTTED_RUN = re.compile(r"[A-Za-z0-9_\-.]+")
# 裸 `pass`：只有值像凭据才算（见 `_has_candidate`）。
# **值不放进正则**（agy 第二十一轮阻断 1）：值写成 `\s*(\S+)` 时 `finditer` 一次就把
# 「分隔符之后直到下一个空白」的整段无空白串吞完，游标直接跳过后面所有参数——
# `?pass=true&dbpass=S3cr3tP@ss` / `{"pass":true,"dbpass":"S3cr3tP@ss"}` 里的第二个
# 凭据永远扫不到。与 `_STRONG_KEY_RE` 同口径：正则只匹配到分隔符，值由调用方用
# `re.match(r"\s*(\S+)", wl[m.end():])` 取。
# `pass` 后面允许短后缀/编号（`pass_prod` / `pass1` / `dbpass2`）：agy 第二十五轮阻断 7
# 里这类键名整条漏判。后缀仍按值形态判，不按名字销毁。
# 裸 `pass` 的后缀：`pass_prod` / `pass_production`（≤10 字母）/ `dbpass_v1_prod`
# （两段）/ `dbpass1`（纯编号）。原来只允许单段 ≤6，`dbpass_staging` / `dbpass_v1_prod`
# 整条漏判（agy 第二十六轮阻断 2）。
_PASS_TAIL = r"(?:[_\-.][A-Za-z0-9]{1,10}(?:[_\-.][A-Za-z0-9]{1,10})?|[0-9]{1,4})?"
# 裸 `pass` 专用式：**不含**强键。含强键时 `%3Btoken=` 里的 `3Btoken` 会被当成「前缀
# 连写键」，再按「结构化写法一律判」把文档锚点整条吃掉（本轮回归 T38-K3 实测）。
# 裸 `pass`（含 `pass_1` / `pass123` 这类尾巴）不再用正则扫：那条正则的前缀
# `[A-Za-z0-9_.\[\]\-]*?` 是**惰性无界**的，在同一段长聚簇上每个起点都要重试，
# 是平方级（第二十九轮 codex 实测 `'['*8000 + ' pass'` 单跑正则 407ms、
# `_redact` 端到端 13.7 秒，16000 字符 57 秒）。改按 `pass` 出现位置线性驱动，
# 见 `_iter_pass_assignments`。
_PASS_TAIL_RE = re.compile(_PASS_TAIL)
_KV_RE = re.compile(_KV)
# 强键后缀/下标（`password_prod` / `password[1000]` / `password_environment` /
# `passwords[0]` / `password["prod"]`）**不再用有界正则尾部**：先线性提取完整键名，
# 再交给 `_is_sensitive_key_name`（字典路径早已验证的同一套口径，含安全后缀/前缀豁免）。
# 有界尾部两头都错——漏判（codex/agy 第二十八轮共 13 条），又带来 O(N²)~O(N³) 回溯
# （agy 实测 1000 字符 20 秒跑不完）；而且它无条件 `return True` 架空了既有散文豁免，
# 把 `token_count: 1200` / `max_tokens: 4096` / `secrets: overview` 整条隐去。
# 键名长度本来就不该有上限，判定标准也不该有两份。
# 键名主干与下标**可任意交错**（`password[1000]` / `password["prod"]` /
# `password[0]_prod` / `password[0]["prod"]`）。主干字符类与 `[` 不相交，每一处的
# 走向是确定的，所以不会回溯爆炸。下标**长度不设上限、允许任意深度嵌套**：
# 旧写法 `{0,32}` + 禁嵌套两条上限各自都能被绕过（codex/agy 第二十九轮：
# `user[credentials[password]][123456]=` 与 33 位下标整条漏判）。上限本身
# 就是缺陷，不是「再放宽一点」——改成「一次建配对表、各候选起点查表」，
# 见下面的 `_bracket_matches`。逐个起点现数括号的写法已删除：它让不配对的长串
# 每个起点都扫到行尾，4001 字符实测 17 秒（同一个语义不需要两份实现）。
# 主干必须以 `+` 起头：写成 `*` 会匹配空串，扫描循环在原地打转。
# 早先把 `[` `]` 放进主干字符类，导致引号下标整条漏判（codex/agy 第二十八轮）。


def _bracket_matches(text: str) -> dict:
    """一次性算出每对 `[` → `]`（键为 `[` 的下标，值为 `]` 的下标）。

    换行是硬边界：栈在换行处清空，所以配对结果天然不跨行，调用方不必再比行尾。
    必须先建表再逐个候选起点扫描。若让每个起点自己去数括号，不配对的长串会让
    「每个起点都扫到行尾」，形成平方级——第二十九轮复核实测 `'a['*2000 + ']'`
    共 4001 字符耗 17.0 秒（n=250/500/1000/2000 分别 0.18/0.79/3.30/17.0 秒，
    倍率稳定在 x4.2~x5.2，正是 O(n²) 的形状）。
    """
    out = {}
    stack = []
    for idx, ch in enumerate(text):
        if ch == "\n":
            stack.clear()
        elif ch == "[":
            stack.append(idx)
        elif ch == "]" and stack:
            out[stack.pop()] = idx
    return out


_INNER_QUOTED_RE = re.compile(r"\"[^\"]*\"|'[^']*'")
_INNER_ASSIGN_KEY_RE = re.compile(
    r"(?i)(?:" + _STRONG_KEY + r"|pass(?:word|wd|phrase)?)\s*"
    r"(?:\[\s*[^\]]*\]\s*)*(?:_[A-Za-z0-9]+)*\s*" + _KV)


def _inner_is_bracket_assignment(inner: str) -> bool:
    """方括号内部是「敏感键名 + 赋值」还是下标/条件。

    `note[password[0]=X]` 是被方括号包住的赋值（内层键名要自己参与判定）；
    `password[env=prod]=X` 里的 `env=prod` 是条件下标、`password[0:1]` 是切片，
    两者都不是「括号内藏了一个凭据赋值」，把它们当赋值会让外层扫描停在 `[` 上、
    到不了 `]` 之后的赋值符（agy 第三十一轮阻断 1）。
    """
    return bool(_INNER_ASSIGN_KEY_RE.search(inner))


def _key_run_end(text: str, i: int, match=None) -> int:
    """从 `i` 起吃掉一个完整键名，返回结束位置（不含）。

    主干字符与 `[...]` 下标任意交错；换行是硬边界；下标不配对时键名停在
    `[` 之前（与旧正则同口径）。必须以主干字符起头（否则返回 `i`）。
    `match` 是 `_bracket_matches` 的结果：同一份文本上要扫很多个候选起点时
    由调用方建一次传进来，单次扫描的代价才与文本长度成正比。
    """
    n = len(text)
    nl = text.find("\n", i)
    limit = n if nl < 0 else nl
    if match is None:
        match = (_bracket_matches(text[:limit])
                 if ("[" in text and "]" in text) else {})
    j = i
    while j < limit and text[j] in _ID_CHARS:
        j += 1
    if j == i:
        return i
    while j < limit:
        if text[j] != "[":
            break
        close = match.get(j, -1)
        if close < 0 or close >= limit:
            break
        # 括号内部含赋值分隔符时，这一段不是下标而是「被方括号包住的赋值」
        # （`note[password[0]=M8kP3qZ9xL]`，第三十轮 agy 阻断 2）。配对表会一步跳到
        # 闭括号之后，把内层键名整段跳过；所以这里停在 `[` 上，让内层自己参与判定。
        # 只认「引号外、且后面真的跟着值」的 `=`：切片 `a:b` 与含等号的字符串下标
        # `["a=b"]` 都不是赋值，把它们当成赋值会让外层扫描停在 `[` 上、
        # 从此到不了 `]` 之后的赋值符，`password[a:b]=…` 会整条明文落盘
        # （codex 第三十一轮阻断 1）。`_INNER_QUOTED_RE` 先抹掉引号内的内容，
        # `_INNER_ASSIGN_RE` 再要求 `=` 后还有非空白字符。
        _inner = _INNER_QUOTED_RE.sub("", text[j:close])
        if _inner_is_bracket_assignment(_inner):
            break
        j = close + 1
        while j < limit and text[j] in _ID_CHARS:
            j += 1
    return j
# 键名之后允许「包裹符 + 下标闭括号」再跟分隔符：`**password**:` / `cfg["password"]=` /
# `“password”:` 都算同一个键名（与 `_KV` 同口径）。
_KEY_SEP_RE = re.compile(_KV)


# 片段/查询参数里的键名粗筛式：**不含任何尾部量词**（`password_prod` / `password[1000]`
# 这类完整键名由 `_iter_key_assignments` + `_is_sensitive_key_name` 判，不靠正则尾部）。
# 尾部量词是本项目 O(N²)~O(N³) 回溯的唯一来源（agy 第二十八轮实测 1000 字符 20 秒跑不完）。
_CRED_NAME = (r"[A-Za-z0-9_.\[\]\-]*?(?:" + _STRONG_KEY
              + r"|pass" + _PASS_TAIL + r")")

_ID_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def _key_start_ok(text: str, i: int) -> bool:
    """位置 `i` 能不能当键名的起点。

    两条守卫都来自实测回归：
      · 不从**标识符中间**起步——`3Btoken` 里的 `token` 不是独立键名；
      · 不从 **`%XX` 转义序列内部**起步——`%3Btoken:` 里 `3B` 是转义 `%3B` 的尾巴，
        把它并进键名会把文档锚点当凭据整条吞掉（本轮回归 T38-K3 实测）。
    紧跟在完整转义**之后**的位置算真正的边界：`%3Bpassword=` 的 `password` 是键名
    （前一个字符是转义的第二个十六进制位，不是标识符正文）。
    """
    if i == 0:
        return True
    prev = text[i - 1]
    if prev not in _ID_CHARS:
        return True
    return (i >= 3 and text[i - 3] == "%" and text[i - 2] in _HEX_CHARS
            and text[i - 1] in _HEX_CHARS)


def _iter_key_assignments(text: str):
    """线性扫出每一处「完整键名 + 分隔符」，产出 (键名, 值起点)。

    引擎只在标识符起点各试一次，整体线性；键名长度不设上限，所以不会出现
    「换个更长的后缀就漏判」或「前缀惰性量词逐位重试」的平方级退化。
    """
    n = len(text)
    # 括号配对表整段只建一次：不这么做的话，不配对的长串会让每个候选起点
    # 各自扫到行尾，退化成 O(n²)（见 `_bracket_matches` 的实测数字）。
    match = (_bracket_matches(text)
             if ("[" in text and "]" in text) else {})
    i = 0
    while i < n:
        # `%XX` 转义整体跳过：它的十六进制位不是键名的一部分，跳过后下一个位置
        # 由 `_key_start_ok` 认作真正的边界（`%3Bpassword=` 的 `password`）。
        if (text[i] == "%" and i + 2 < n
                and text[i + 1] in _HEX_CHARS and text[i + 2] in _HEX_CHARS):
            i += 3
            continue
        start = i
        j = _key_run_end(text, start, match)
        if j <= start:
            i = start + 1
            continue
        i = j
        if not _key_start_ok(text, start):
            # 标识符中间：这一段的最大串里所有位置都是中间位置，整段跳过。
            continue
        s = _KEY_SEP_RE.match(text, j)
        if s:
            yield text[start:j], s.end()

# query 参数边界：`&键=` 形态。裸 `pass` 的值在第一个「& + 参数名 + =」处截断，
# 否则 `?pass=true&v2=1` 的下一个参数会被并进值（agy 第二十轮非阻断观察 2）。
# 参数名允许数字开头（agy 第二十一轮非阻断观察 4）：`&2fa=1` 是普通参数，只认
# `[A-Za-z_]` 会让 `?pass=true&2fa=1` 的 `2fa=1` 并进裸 pass 的值而误伤。
_QUERY_PARAM_SEP_RE = re.compile(r"&[A-Za-z0-9_][A-Za-z0-9_.\-\[\]]*=")
# 常见同形字母（西里尔/希腊）→ ASCII。只用于判定，绝不用于输出。
_CONFUSABLE = str.maketrans({
    # 西里尔小写
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    "і": "i", "ѕ": "s", "ј": "j", "ԝ": "w", "ё": "e",
    # 西里尔大写（`p\u0410ssword` 这类：大写的 А 不通折就整段漏判）
    "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "Х": "X", "У": "Y",
    "І": "I", "Ѕ": "S", "Ј": "J", "Ё": "E",
    # `\u0422OKEN=` / `API_\u041aEY=` 这类（agy 第二十二轮非阻断观察 2）
    "Т": "T", "К": "K", "Н": "H", "В": "B", "М": "M",
    # 希腊小写/大写。`ν` / `ι` 原来只映射了大写（`Ν` / `Ι`），小写 `tokeν=` 与
    # `apι_key=` 整条漏判（codex 第二十七轮阻断 1）——大小写必须成对补，漏一半等于漏判。
    "α": "a", "ε": "e", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "κ": "k",
    "ι": "i", "ν": "n", "ϲ": "c",
    "Α": "A", "Ε": "E", "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Κ": "K",
})
# 同形折叠还得覆盖两类（agy 第二十六轮阻断 6）：全角 ASCII（`ｐａｓｓｗｏｒｄ=`）与
# 常见希腊大写同形字母（`TOKE\u039d=` / `AP\u0399_KEY=`）。用代码生成而不是逐条手写——
# 逐条写一定会漏字，而漏一个字母就整条漏判。
_CONFUSABLE.update({cp: cp - 0xFEE0 for cp in range(0xFF01, 0xFF5F)})
_CONFUSABLE.update({ord(k): ord(v) for k, v in zip("ΖΗΙΜΝΒΧϹ", "ZHIMNBXC")})

# 零宽/不可见格式字符：`pa\u200bssword=` / `db\u200bfe\u200bff` / `pa\xadssword=` 这类
# 写法把键名与令牌拆开，任何按字符匹配的正则都认不出来（agy 第二十六轮阻断 1）。
# 只在**判定**里剥，绝不改动输出。空白类字符（`\u2000`-`\u200a`）不在此列：
# 它们由 `_secret_shape` 的 `\s` 判定处理，剥掉反而会把两个词粘成一个。
# U+034F（组合字形连接符）与 U+FE00-FE0F（变体选择符）同样是「键名中间插一个看不见
# 的东西」的写法，codex 第二十七轮阻断 3 实测整条漏判。
_INVISIBLE_RE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f"
    "\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f"
    "\ufeff\uffa0\ufff9-\ufffb"
    # 补充平面：标签字符 U+E0000-E007F 与变体选择符补充 U+E0100-E01EF
    # （codex 第二十八轮阻断 4：`pa\U000e0100ssword=` 整条漏判）。
    "\U000e0000-\U000e007f\U000e0100-\U000e01ef]")


def _strip_invisible(s: str) -> str:
    """剥掉零宽/不可见格式字符（只用于判定）。"""
    return _INVISIBLE_RE.sub("", s)


def _strip_invisible_tracked(s: str, prot: str):
    """`_strip_invisible` 的带保护位版本：删字符时同步删保护位。"""
    # 入口先校验长度（codex 第二十七轮非阻断观察 3）：过短的保护串会被下面的
    # `else "0"` 静默补齐，输出长度检查照样通过——等长错位就再也发现不了。
    if len(prot) != len(s):
        raise ValueError("prot length mismatch")
    if not _INVISIBLE_RE.search(s):
        return s, prot
    out, pout = [], []
    for i, ch in enumerate(s):
        if _INVISIBLE_RE.match(ch):
            continue
        out.append(ch)
        pout.append(prot[i] if i < len(prot) else "0")
    return "".join(out), "".join(pout)


# 时间戳 / 日期 / 版本号是结构化值，不参与「像不像凭据」的判定。
_STRUCT_VALUE_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?"
    r"(?:Z|[+\-]\d{2}:?\d{2})?)?"
    r"|\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?"
    # 版本号带预发布/构建后缀（`v1.2.3-rc1` / `1.2.3+build5`）
    r"|[A-Za-z]{0,12}\d+(?:\.\d+)+(?:[-+][A-Za-z0-9.]+)?"
    r"|\d+(?:\.\d+)+"
    # 常见运行时/环境版本串（`python312` / `node20` / `ubuntu22.04`）
    r"|(?i:python|py|node|npm|java|jdk|go|golang|ruby|php|gcc|clang|llvm"
    r"|ubuntu|debian|alpine|centos|fedora|win|windows|mac|macos|ios|android"
    r"|chrome|firefox|safari|edge|linux|unix)[-_]?\d+(?:\.\d+)*")
# 驼峰变体会在 `10T15` 之间插 `_`，先把这种下划线还原再判结构化值。
_CAMEL_UNDO_RE = re.compile(r"(?<=[a-z0-9])_(?=[A-Z])")


@lru_cache(maxsize=8192)
def _looks_like_secret_value(v: str) -> bool:
    """裸 `pass` 的值是否**像**凭据：够长、无空白、含数字或符号。

    原文与「去掉百分号转义」两种形态各判一次（codex 第二十五轮阻断 1）：原来先删
    `%XX` 再判，`M8%6BP3%71Z9%78L` 被削成 `M8P3Z9L`（7 位）、掉到长度门槛以下而整条
    放行。任一形态像凭据即判——多判是 fail-closed 允许的代价，漏判不是。
    """
    # 前后空白也要剥（agy 第二十二轮阻断 6）：字典路径的值常带引号内空白
    # （`{"dbpass": " K9mP2xQ8vL"}`），留着空白会让下面的 `re.search(r"\s", v)`
    # 直接判「不像凭据」。
    # 先剥引号再剥空白，两步都做：`" K9m…"` 与 `\u00a0K9m…` 都要归一
    # （agy 第二十三轮阻断 1：只剥 ASCII 空白时 `\u00a0` / `\x0b` 前导值整条放行）。
    raw = str(v or "").strip().strip("\"'").strip()
    # 零宽/不可见格式字符先剥（agy 第二十六轮阻断 1）：`M\u200b8\u200bk\u200bP…`
    # 把每个字符都隔开，`_secret_shape` 的「字母数字混在同一段」永远不成立。
    raw = _strip_invisible(raw)
    if _secret_shape(raw):
        return True
    dec = re.sub(r"%[0-9A-Fa-f]{2}", "", raw)
    if dec != raw and _secret_shape(dec):
        return True
    # 百分号编码的值要**解出来**再判（agy 第二十六轮阻断 3）：`%61%62%63%64%31%32%33%34`
    # 里没有 A-F 字母，删掉 `%XX` 后变成空串，删而不解 ⇒ 恒判「不像凭据」。
    uq = unquote(raw)
    return uq != raw and _secret_shape(uq)


def _secret_shape(v: str) -> bool:
    """单个值形态的形状判定：调用方已剥掉引号与（可选的）百分号转义。"""
    v = _strip_invisible(v)
    # `All tests pass: 2026-12-10T15:54:51` 的 `10T15`、`Tests pass: Python3.11` 的
    # `Python3` 曾被当成字母数字混合密钥（第十八轮 agy 阻断）。
    if _STRUCT_VALUE_RE.fullmatch(_CAMEL_UNDO_RE.sub("", v)):
        return False
    # YAML 块标记不是值：`auth: >-\n  deployment notes` 抹平换行后会变成 `>-deployment`，
    # 那个 `-` 曾让普通正文被当成令牌（第七轮反例）。
    if v[:1] in ("|", ">"):
        return False
    if len(v) < 8 or re.search(r"\s", v):
        return False
    if not (re.search(r"[0-9]", v) or re.search(r"[._~+/=\-]", v)):
        return False
    # 不能只看「有数字或符号」：`Ctrl-Shift-P` 也带符号，但它是快捷键说明
    # （PR#9 第十轮反例）。凭据的共同形状是「数字与字母混在同一段」
    # （`S3cr3tP@ss` / UUID / 哈希），或者无数字的组合编码串（长度 + `+/=`）。
    if any(re.search(r"[0-9]", run) and re.search(r"[A-Za-z]", run)
           for run in re.findall(r"[A-Za-z0-9]+", v)):
        return True
    # 无数字的组合编码串要更像 base64：`Ctrl+Shift+PageDown` 有 17 个字母和一个 `+`，
    # 但它只是快捷键（PR#9 第十一轮反例）——还要求带填充或带数字。
    if len(re.sub(r"[^A-Za-z0-9]", "", v)) < 16 or not re.search(r"[+/]", v):
        return False
    return bool(re.search(r"[0-9]", v)) or v.rstrip().endswith("=")


def _decode_round(s: str) -> str:
    r"""一轮解码：百分号 + JSON 转义（`\uXXXX` / `\xHH`）+ HTML 字符引用。只判定，不输出。

    HTML 引用是 codex 第二十六轮阻断：`password&#61;M8kP3qZ9xL` 里 `&#61;` 就是 `=`，
    原来只解百分号与 JSON 转义，判定因此看不到赋值分隔符。
    """
    out = unquote(s, errors="replace")
    out = _HTML_REF_RE.sub(_html_ref_text, out)
    out = _JSON_ESC_RE.sub(_json_esc_text, out)
    # JSON 的正斜杠转义 `\/`：`mysql:\/\/user:p\/w@db.internal` 里 `://` 被拆开，
    # `_URL_USERINFO_RE` 与 `_BARE_USERINFO_RE` 都认不出（agy 第二十六轮阻断 6）。
    out = out.replace("\\/", "/")
    for esc, ch in (("\\n", "\n"), ("\\r", "\r"), ("\\t", "\t"),
                    ('\\"', '"'), ("\\'", "'")):
        out = out.replace(esc, ch)
    # 行边界统一成 LF：`%0D` 解出来的孤立 CR 也是换行，块正文提取要与 LF 同口径
    # （PR#9 第十三轮反例）。
    return out.replace("\r\n", "\n").replace("\r", "\n")


def _decode_all(s: str, rounds: int = 6) -> Tuple[str, bool]:
    """反复解码到收敛，返回 (结果, 是否收敛)。未收敛说明边界不确定。"""
    cur = s
    for _ in range(rounds):
        nxt = _decode_round(cur)
        if nxt == cur:
            return cur, True
        cur = nxt
    return cur, _decode_round(cur) == cur


_HEX2_RE = re.compile(r"[0-9A-Fa-f]{2}")
_JSON_U_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
# Python 风格 `\xHH` 与 `\uXXXX` 同族：`pass\x3d"M8k…"` 里的 `\x3d` 就是 `=`。
_JSON_ESC_RE = re.compile(r"\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})")
# HTML 字符引用：`&#61;` / `&#x3D;` / `&equals;`（codex 第二十六轮阻断）。只判定、不输出。
_HTML_REF_RE = re.compile(
    r"&(?:#(?P<dec>[0-9]{1,7})|#[xX](?P<hex>[0-9A-Fa-f]{1,6})"
    r"|(?P<name>[A-Za-z][A-Za-z0-9]{1,31}));")
# 命名实体查 **标准库 HTML5 全表**（2231 条），不再手写子集：手写一份必然漏，
# codex 第二十八轮实测 `&UnderBar;` / `&lbrack;` / `&Nu;` 等 7 条整条漏判。
# 只认带分号的名字（无分号写法在散文里误伤面太大）；未知名字原样返回。
from html.entities import html5 as _HTML5_ENTITIES


def _scalar_ok(cp: int) -> bool:
    """码点能否安全转成 str：拒 0、超范围与代理区。

    `\\ud800` 这类孤立代理在 UTF-8 编码时会抛 UnicodeEncodeError——判定路径一旦把它
    真的造出来，落盘时就可能炸；保持原样不替换是安全的（它本来也不等于任何分隔符）。
    """
    return 0 < cp <= 0x10FFFF and not 0xD800 <= cp <= 0xDFFF


def _json_esc_text(m) -> str:
    r"""`\uXXXX` / `\xHH` 解成一个字符；非法码点原样返回（不替换）。"""
    hexs = m.group(1) or m.group(2)
    cp = int(hexs, 16)
    return chr(cp) if _scalar_ok(cp) else m.group(0)


def _html_ref_text(m) -> str:
    """HTML 字符引用解成一个字符；非法码点或未知名字原样返回。"""
    name = m.group("name")
    if name is not None:
        return _HTML5_ENTITIES.get(name + ";", m.group(0))
    cp = (int(m.group("dec"), 10) if m.group("dec") is not None
          else int(m.group("hex"), 16))
    return chr(cp) if _scalar_ok(cp) else m.group(0)


def _tracked_re_sub(s: str, prot: str, rx, fn):
    """正则替换并同步保护位：替换出来的字符一律标 `1`（来自转义）。"""
    if not rx.search(s):
        return s, prot
    out, pout, i = [], [], 0
    for m in rx.finditer(s):
        rep = fn(m)
        if rep == m.group(0):
            continue
        out.append(s[i:m.start()])
        pout.append(prot[i:m.start()])
        out.append(rep)
        pout.append("1" * len(rep))
        i = m.end()
    out.append(s[i:])
    pout.append(prot[i:])
    return "".join(out), "".join(pout)
# 拼行吃掉换行与缩进（保护位版本见 `_flatten_tracked`）。续行反斜杠**不在**这里删：
# `\u00` + 换行 + `6frd` 里那个 `\` 属于转义序列本身，删了就拼不出 `\u006f`。
_FLATTEN_RE = re.compile(r"\r?\n\s*")
# 续行反斜杠单独一条变体（`pass\` + 换行 + `word=` → `password=`）：人类书写里行尾的
# `\` 表示「这一行还没完」，它与「转义序列被折行劈开」是两种相反诉求，只能各出一条
# 变体、由判定层取「任一命中即隐去」（agy 第二十六轮阻断 5）。
_FLATTEN_BS_RE = re.compile(r"\\\r?\n\s*")


def _tracked_replace(text: str, prot: str, old: str, new: str,
                     mark: Optional[str] = None):
    """`str.replace` 的带保护位版本（左到右、不重叠，与 `str.replace` 同序）。"""
    if not old or old not in text:
        return text, prot
    out = []
    pout = []
    i, n = 0, len(text)
    while i < n:
        if text.startswith(old, i):
            out.append(new)
            if mark is not None:
                pout.append(mark * len(new))
            else:
                seg = prot[i:i + len(old)]
                pout.append(("1" if "1" in seg else "0") * len(new))
            i += len(old)
            continue
        out.append(text[i])
        pout.append(prot[i] if i < len(prot) else "0")
        i += 1
    return "".join(out), "".join(pout)


def _decode_round_tracked(s: str, prot: str):
    """`_decode_round` 的带保护位版本：文本逐字符一致，保护位标出转义来源。"""
    out = []
    pout = []
    i, n = 0, len(s)
    while i < n:
        if s[i] == "%" and i + 3 <= n and _HEX2_RE.fullmatch(s[i + 1:i + 3]):
            j = i
            buf = bytearray()
            while j + 3 <= n and s[j] == "%" and _HEX2_RE.fullmatch(s[j + 1:j + 3]):
                buf.append(int(s[j + 1:j + 3], 16))
                j += 3
            text = bytes(buf).decode("utf-8", "replace")
            out.append(text)
            pout.append("1" * len(text))
            i = j
            continue
        out.append(s[i])
        pout.append(prot[i] if i < len(prot) else "0")
        i += 1
    cur, cprot = "".join(out), "".join(pout)
    out = []
    pout = []
    i, n = 0, len(cur)
    while i < n:
        m = _JSON_ESC_RE.match(cur, i)
        if m:
            _ch = _json_esc_text(m)
            if _ch != m.group(0):
                out.append(_ch)
                pout.append("1" * len(_ch))
                i = m.end()
                continue
        out.append(cur[i])
        pout.append(cprot[i] if i < len(cprot) else "0")
        i += 1
    cur, cprot = "".join(out), "".join(pout)
    cur, cprot = _tracked_re_sub(cur, cprot, _HTML_REF_RE, _html_ref_text)
    cur, cprot = _tracked_replace(cur, cprot, "\\/", "/", "1")
    for esc, ch in (("\\n", "\n"), ("\\r", "\r"), ("\\t", "\t"),
                    ('\\"', '"'), ("\\'", "'")):
        cur, cprot = _tracked_replace(cur, cprot, esc, ch, "1")
    cur, cprot = _tracked_replace(cur, cprot, "\r\n", "\n")
    cur, cprot = _tracked_replace(cur, cprot, "\r", "\n")
    return cur, cprot


def _decode_all_tracked(s: str, rounds: int = 6):
    """`_decode_all` 的带保护位版本：返回 (文本, 保护位, 是否收敛)。"""
    cur, cprot = s, "0" * len(s)
    for _ in range(rounds):
        nxt, nprot = _decode_round_tracked(cur, cprot)
        if nxt == cur:
            return cur, cprot, True
        cur, cprot = nxt, nprot
    nxt, _ = _decode_round_tracked(cur, cprot)
    return cur, cprot, nxt == cur


def _flatten_tracked(s: str, prot: str):
    r"""`re.sub(r"\r?\n\s*", "", s)` 的带保护位版本（删字符时同步删保护位）。"""
    if len(prot) != len(s):
        raise ValueError("prot length mismatch")
    out = []
    pout = []
    i, n = 0, len(s)
    while i < n:
        m = _FLATTEN_RE.match(s, i)
        if m and m.end() > i:
            i = m.end()
            continue
        out.append(s[i])
        pout.append(prot[i] if i < len(prot) else "0")
        i += 1
    return "".join(out), "".join(pout)


def _flatten_bs_tracked(s: str, prot: str):
    """先吃掉「续行反斜杠 + 换行」，再走普通拼行（带保护位）。"""
    if len(prot) != len(s):
        raise ValueError("prot length mismatch")
    out = []
    pout = []
    i, n = 0, len(s)
    while i < n:
        m = _FLATTEN_BS_RE.match(s, i)
        if m and m.end() > i:
            i = m.end()
            continue
        m = _FLATTEN_RE.match(s, i)
        if m and m.end() > i:
            i = m.end()
            continue
        out.append(s[i])
        pout.append(prot[i] if i < len(prot) else "0")
        i += 1
    return "".join(out), "".join(pout)




def _jwt_spans(text: str) -> List[Tuple[int, int]]:
    """已验证的 JWT/JWE 候选区间（首段必须解出完整 JSON 对象）。

    返回**精确区间**而不是「全文里有没有 JWT」：后者会让同字段里的普通点分串
    （邮箱域名）一起被当成 JWT 遮掉。
    """
    import base64
    import json as _json

    spans: List[Tuple[int, int]] = []
    for m in _DOTTED_RUN.finditer(text):
        raw_run = m.group(0)
        core = raw_run.strip(".")
        parts = core.split(".")
        if len(parts) < 3 or len(parts[0]) < 8:
            continue
        try:
            pad = parts[0] + "=" * (-len(parts[0]) % 4)
            head = _json.loads(base64.urlsafe_b64decode(pad.encode()).decode("utf-8", "replace"))
        except Exception:
            continue
        if isinstance(head, dict) and head:
            lead = len(raw_run) - len(raw_run.lstrip("."))
            start = m.start() + lead
            spans.append((start, start + len(core)))
    return spans




# URL 片段在结构化文本里的终止符：紧凑 JSON / 列表 / 括号 / 参数串的后缀字符。
# 少一个就会把「片段之后的独立字段」一起掩进片段里，等于放弃那段文本的判定。
_FRAG_ENDS = "\"',;)]}><|`"
# URL 起点紧跟在引号后面时，token 到**闭合引号**为止：`"…/guide#sections;token:overview"`
# 里那个 `;` 仍属同一片段，拿它当终止符会把文档锚点误判成凭据（PR#9 第十六轮反例 B）。
# 引号内只放宽 `;` 一项，其余结构符照旧终止——放宽面越小，「片段之后真有独立赋值」
# 被一起吞掉的风险越小。
_QUOTES = "\"'`"
# 保护位：该字符来自转义（`%23` / `%3B` / `\u0023` …）。受保护的 `#` **不开片段**：
# `https://h/a%23b?%74oken=X` 解码后路径里的 `#` 是路径内容，当成片段起点会把
# 后面的查询凭据一起掩掉（PR#9 第十六轮反例 A）。受保护的引号也不开引号上下文。
# scheme 名字长度收到 32：`[A-Za-z0-9+.\-]*` 是**无界贪婪**字符类，在每个起点
# 都会先把整段词元吞掉再回头找 `://`，于是长词元上是平方级（第二十九轮实测
# `'x'*16000` 单跑 126ms × 每次掩码，端到端 6.2 秒）。真实 scheme 没有超过
# 32 个字符的；即使漏认，URL 里的 `user:pw@host` 仍由 `_URL_USERINFO_RE` 独立
# 命中（T44-E5 断言这条不塌），所以这里只是范围收窄，不是漏判通道。
_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]{0,31}://")


def _is_prot(prot: str, i: int) -> bool:
    return bool(prot) and i < len(prot) and prot[i] == "1"


def _mask_url_fragments(s: str, prot: str = "") -> str:
    """把 URL 片段（`scheme://…` 之后第一个**字面** `#` 起）抹成空格。

    片段里的 `&key=…` 是片段内容，不是查询参数；抹掉后弱键扫描不再把它当候选
    （PR#9 第十一轮反例）。`prot` 是与 `s` 等长的保护位串（'1' = 该字符来自转义），
    只用来回答两件事：这个 `#` 是不是原文里真的片段起点、这个引号是不是真引号。
    """
    if prot and len(prot) != len(s):
        # 保护位与文本错位时不能猜：调用方按「编码边界不确定」整条隐去。
        raise ValueError("prot length mismatch")
    lines = s.split("\n")
    plines = []
    idx = 0
    for ln in lines:
        plines.append(prot[idx:idx + len(ln)])
        idx += len(ln) + 1
    return "\n".join(_mask_url_line(ln, lp) for ln, lp in zip(lines, plines))


# 编码分隔符（`%3B` / `%2C` / `%22` 解码出来的 `;` `,` 引号）后面紧跟的强键赋值：
# 值不是普通英文单词时它是独立赋值而不是文档锚点，掩码必须在这里终止。
# 分隔符（字面或编码）后面紧跟的强键赋值：值不是普通英文单词时它是独立赋值而不是文档
# 锚点，掩码必须在这里终止。键名前缀按连写形态一并认（`dbPassword` / `my_token` /
# `DBPASSWORD`），否则前缀连写键会漏判（codex/agy 第十八轮阻断）。带引号的值是结构化
# 数据，不给散文豁免（agy 第十八轮：`%3Bpassword="DemoOnly42"`）。
_ENC_SEP_KV = (r"\s*(?:[\]\)>]?\s*[\"'`*_“”‘’「」『』]{0,3}\s*[\]\)>]?)?"
               r"\s*(?P<sep>[:=：＝])")
# 前缀**不设上限**（codex 第二十二轮阻断 3）：`{0,64}?` 只是把边界从 22 推到 65，
# 换个更长的前缀照样漏判——上限本身就是缺陷，不是「再放宽一点」。`[A-Za-z0-9_\-]` 配惰性
# 量词时引擎逐位尝试、每个位置都是锚定分支，复杂度对输入长度线性，不会因放开上限回溯爆炸。
# 前缀仍允许为空（无前缀强键），`s?` 保持可选：单数与复数强键都要认。
# 值捕获跨空白用 `[^\S\r\n]`（codex 第二十二轮阻断 2）：原来只写 `[ \t]`，`%0B`（垂直制表符）
# 解码出的空白把值截在首段——`password=secret%0BDemoOnly42` 只判到 `secret` 就放行。
# 不用 `\s`：`\s` 含 CR/LF，会跨行把下一行并进值，反而把「本行之后的独立字段」一起吞掉。
# 开括号类补全角（`（password=…）`，codex 阻断 8-8），键名前缀补点号
# （`service.password=…`，codex 阻断 8-7）：原来只覆盖 ASCII 括号与 `[A-Za-z0-9_\-]`。
# 前导类再补 `!` `/` `*` `_` `[` `]` 与全角括号，前缀类补 `[` `]`：`#!password=`、
# `#/password=`、`#user[password]=`、`#ref;/password=` 都是「片段里直接写凭据」
# （agy 第二十五轮阻断 6），原来这几种前导符一个都不认，整条被抹成空格。
_ENC_SEP_ASSIGN_RE = re.compile(
    # 起点前不许是字母数字或 `%`：否则 `search` 会从十六进制转义中间起匹配
    # （`%3Btoken:` 的 `3B`+`token` 被读成「前缀连写键」），把文档锚点当凭据
    # 整条吞掉（本轮回归 T38-K3 实测）。起点为字符串开头时负向后顾无字符可比，仍通过。
    # 前导类**不含** `_` `[` `]`：这三个字符与 `_CRED_NAME` 的前缀字符类重叠，引擎会在
    # 每个位置重试——1000 个下划线要跑 304 秒（agy 第二十八轮实测，可用性故障）。移出后
    # 键名前缀照样能吃掉它们：19 个前导符形状语义零差异，N=600 从 1904ms 降到 10.5ms。
    r"(?i)(?<![A-Za-z0-9%])\s*[\"'`({（【〔［｛〈《「『!/*:~+]*" + _CRED_NAME + r"s?"
    + _ENC_SEP_KV + r"\s*(?P<val>\S+(?:[^\S\r\n]+\S+)*)")
_ENC_SEP_STOPS = _FRAG_ENDS + "#"
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
# 前瞻只看到分隔符之后这么远。**必须有限**：`_ENC_SEP_ASSIGN_RE` 的
# 惰性前缀 + 多分支强键在「同一种标点长聚簇」上是平方级，`search` 又对每个
# 分隔符扫一遍整条尾巴，两者相乘就是 O(K*M^2)（agy 第二十九轮：3012 个下划线
# 要 5.7 秒、711 字符的组合输入要 6.3 秒）。真正的强键赋值紧贴分隔符，512 字符
# 已是极宽松的上界；超出窗口时返回 False（继续掩码），而整体判定另有
# `_scan_candidates` 在**未掩码全文**上扫，所以窗口不会变成漏判通道。
_ENC_SEP_WINDOW = 512
# 分隔符之后紧跟另一个 URL 且带强键 query（agy 第二十一轮非阻断观察 2）：
# `{"url":"https://h/#docs;https://other/?token=LEAK"}` 里引号内的 `;` 后面是独立 URL，
# 不是文档锚点，掩码必须在这里终止，否则后面的 `?token=` 被整段抹掉而漏判。
# 强键 query 的**尾部**（`?TOKEN=` / `&db_api_key=` / `?dbpass=`）必须 `(?i)` 且认前缀
# 连写键（codex 第二十二轮阻断 1、agy 第二十二轮阻断 1）。它同时覆盖两种位置：分隔符后
# 紧跟另一个带强键 query 的 URL、以及先普通参数再接强凭据（agy 阻断 5）。
# 曾经为前者单独写过 `_ENC_SEP_URL_RE`（要求前面有 `scheme://`）——它是本式的**真子集**，
# 两份都在时摘掉其中一份变异自检照样全绿，属冗余守卫，已删除。
# 前缀允许点号（`&service.password=`），分隔符认 `:` 与全角（codex 第二十五轮阻断 3）：
# `#ref;page=1&TOKEN:M8k…` 里凭据用的是冒号，原来只认 `=`，整条漏判。
# 起点再认 `#`：片段里嵌 URL 的第二个 `#TOKEN=` 也是凭据参数（agy 第二十五轮阻断 6）；
# `#sections%3Btoken:overview` 这类锚点不受影响——它走 `:` + 纯英文值的散文分支。
_QUERY_CRED_TAIL = r"[?&#](?:" + _CRED_NAME + r"s?" + _KV + ")"
_QUERY_CRED_RE = re.compile(r"(?i)" + _QUERY_CRED_TAIL)


def _enc_sep_tail_hit(rest: str) -> bool:
    """分隔符之后先接普通参数、再接强凭据（`;page=1&token=…`）。

    首个词元不是强键赋值时 `_ENC_SEP_ASSIGN_RE` 不命中，但整段里带着 `&强键=`——那是
    独立的凭据参数，掩码必须在这里终止（agy 第二十二轮阻断 5）。只看**第一段无空白
    文本**，不跨空白：跨空白会把「本行后半句的普通查询说明」也算进来。
    """
    # 只看**第一个非空白词元**会漏掉「键名与分隔符之间有空格」的写法
    # （`page=1&dbpassword = hunter.`，agy 第二十五轮阻断 1）：词元在 `=` 之前就断了。
    # 改成扫整行（不跨行）：`\s*` 会在 `_QUERY_CRED_TAIL` 里吃掉那段空格。
    head = rest[:_ENC_SEP_WINDOW].split("\n", 1)[0]
    return bool(head and _QUERY_CRED_RE.search(head))


def _enc_sep_hides_credential(rest: str, literal: bool = False) -> bool:
    """分隔符之后是不是「强键赋值」这种独立赋值（不是文档锚点）。

    `literal=True` 表示分隔符是**字面**字符（引号内外的 `;` / `,` …）：此时 `=` 赋值的
    结构化写法不给散文豁免（台账：结构化写法不受影响，agy 第十九轮阻断 4）；`:` 写法仍按
    值形态判，否则 `#sections;token:overview` 这类文档锚点会被整条隐去（PR#9 第十六轮 B）。
    值以结构符开头（引号 / 反引号 / YAML 块头 `|` `>` / `#` / `<` / `,`）时它是结构化数据
    而不是锚点，一律当独立赋值——原来只有引号被特判，其余会被截成空串放行
    （agy 第十九轮阻断 1）。
    """
    # 前瞻的窗口口径（第二十九轮修）：
    #   · 一次看得完：正常判；
    #   · 看不完、且窗口里连空白都没有 ⇒ **按有候选处理**（fail-closed）。
    #     不能因为「够不着」就把整段当锚点掩掉：片段一旦被掩码，窗口之外的强键
    #     在全文扫描里同样看不见，窗口就成了漏判通道（T42-C0 实测漏判）。
    #     返回 True 只会让掩码提前终止，全文扫描照旧能看见后面的内容。
    #     这一条同时把聚簇输入挡在重正则之外：`[`/`]`/`_` 长串没有空白，第一次
    #     前瞻就返回 True，既不错判也不耗时（实测 4000 字符 0.07~0.14 秒）。
    if len(rest) > _ENC_SEP_WINDOW:
        if re.search(r"\s", rest[:_ENC_SEP_WINDOW]):
            rest = rest[:_ENC_SEP_WINDOW]
        else:
            return True
    # 窗口里没有 ASCII 字母 ⇒ 不可能含键名（强键都是英文词），直接放行。
    if not _ASCII_LETTER_RE.search(rest):
        return False
    m = _ENC_SEP_ASSIGN_RE.match(rest)
    if not m:
        # 键名带下标（`password[1000]=` / `password["prod"]=`）时 `_CRED_NAME` 的主干
        # 匹配不上，同样整段被抹、下游失明（codex 第二十八轮阻断 2）。改用线性扫描 +
        # `_is_sensitive_key_name`，值判定与上面逐字同口径，文档锚点仍按普通词放行。
        for _k, _vend in _iter_key_assignments(rest):
            # 裸 `pass` 系键名（`dbpass` / `pass`）走 `_is_bare_pass_key_name`：
            # 强键名判定不含裸 `pass`，只认前者会把 `#ref/dbpass=` 这类
            # 「片段路由前缀 + 裸 pass」形状漏掉（T39-F2 回归）。
            if not (_is_sensitive_key_name(_k)
                    or _is_bare_pass_key_name(_k)):
                continue
            _v, _ = _value_run(rest, _vend)
            if _v[:1] and _v[:1] in _ENC_SEP_STOPS:
                return True
            if literal and rest[_vend - 1:_vend] in ("=", "＝"):
                return True
            # 值要先解 HTML 实体再切段：`&#35;` 解出来才是 `#`，与解码轮同口径。
            # 不解就按 `#` 切成 `overview&` / `35;details`，两个都不是纯英文词 ⇒
            # 文档锚点 `#sections%3Btoken:overview&#35;details` 被整条误判（本轮回归 T38-K3）。
            _vd = _HTML_REF_RE.sub(_html_ref_text, unquote(_v))
            for _seg in re.split("[" + re.escape(_ENC_SEP_STOPS) + "]", _vd):
                if not _seg.strip():
                    continue
                if any(not _PLAIN_WORD_RE.match(_tok) for _tok in _seg.split()):
                    return True
        return _enc_sep_tail_hit(rest)
    val = m.group("val")
    if val[:1] and val[:1] in _ENC_SEP_STOPS:
        return True
    if literal and m.group("sep") in ("=", "＝"):
        # 字面分隔符 + `=` 赋值：结构化写法不给散文豁免。必须排在「空值」判定**之前**——
        # 值全是标点（`password=!!!` / `password=...`）时旧代码先被 rstrip 裁成空串直接
        # 返回 False，整条明文落盘（codex 第二十轮阻断）。
        return True
    # 值要按**整段逐段**判，不能截断到第一个结构符只看前半段：`password=secret#DemoOnly42`
    # 截成 `secret` 会被当普通词放行，后半段的密钥体整段漏掉（agy 第二十轮阻断 2）。
    # 文档锚点（`token:overview#details`）每一段都是普通英文单词，仍然放行。
    # 先解码：编码子锚点 `%23details` 解出来才是 `#`，否则「字面分号 + 编码子锚点」的组合
    # 会被误伤（agy 第二十轮非阻断观察 1）。
    # 与下面回退分支同口径：`&#35;` 解出来才是 `#`，不解就按 `#` 切段，
    # `overview&#35;details` 会切成 `overview&` / `35;details` 两段非纯词，
    # 文档锚点被误隐（agy 第二十九轮阻断 4）。
    val = _HTML_REF_RE.sub(_html_ref_text, unquote(val))
    # 段判定：段内**每个**空白分隔的令牌都必须是普通英文单词才算文档锚点。
    #   · `token:overview see the docs`（锚点后跟散文）仍放行；
    #   · `secret DemoOnly42` 里 `DemoOnly42` 带数字 → 判独立赋值（观察 1）。
    # 句末标点**不剥**（观察 3）：`password=secret!` / `password=secret%21` 里的 `!` 是值的
    # 一部分，自由文本 `password=secret!` 会隐去，编码分隔符后必须同口径。段内只剩标点
    # （`!!!` / `...`）不是普通词，也不是「没有值」，仍然判。
    for seg in re.split("[" + re.escape(_ENC_SEP_STOPS) + "]", val):
        if not seg.strip():
            continue
        if any(not _PLAIN_WORD_RE.match(tok) for tok in seg.split()):
            return True
    return _enc_sep_tail_hit(rest)


def _mask_url_line(line: str, prot: str) -> str:
    """单行掩码。逐字符扫描：正则表达不了「受保护 `#` 不算起点」与「引号内只看闭合引号」。"""
    # 没有 `://` 就不可能有 scheme，直接原样返回：省掉正则与整行的 list 分配
    # （长词元上这是主要开销，见 `_SCHEME_RE` 的注释）。
    if "://" not in line:
        return line
    chars = list(line)
    n = len(line)
    pos = 0
    while pos < n:
        m = _SCHEME_RE.search(line, pos)
        if not m:
            break
        start, after = m.start(), m.end()
        quote = ""
        if start > 0 and line[start - 1] in _QUOTES and not _is_prot(prot, start - 1):
            quote = line[start - 1]
        frag = -1
        end = after
        while end < n:
            ch = line[end]
            if ch.isspace():
                break
            # 受保护（来自转义）的字符不参与结构判定：解码出来的 `;` / `,` / 引号仍是
            # 片段内容，不是终止符（第十八轮 codex 阻断：文档锚点被整条隐去）。
            # 代价：写在片段里、且用**编码**分隔符隔开的通用强键赋值不再被判；可识别的
            # 令牌格式 / Bearer / PEM / userinfo 仍在**未掩码**全文上扫，不受影响。
            prot_ch = _is_prot(prot, end)
            if quote and ch == quote and not prot_ch:
                break
            if ch in _FRAG_ENDS:
                if _enc_sep_hides_credential(line[end + 1:], literal=not prot_ch):
                    # 分隔符（字面或编码、引号内外）后面紧跟「强键 + 非普通英文单词的值」
                    # 或「尾部带强键 query」时它是独立赋值而不是片段内容，掩码必须在这里终止。
                    break
                if prot_ch or (quote and ch == ";"):
                    # 受保护（来自转义）的字符、以及引号内的字面分号，仍是片段内容。
                    pass
                else:
                    break
            if ch == "#" and frag < 0 and not prot_ch:
                # `#` 后面直接就是凭据（`#access_token=…` / `#/auth/cb?TOKEN=…` /
                # `#ref&password=…` / `#ref?password=…`）时不能把整段抹成空格——那会让
                # 下游扫描器完全失明（agy 第二十三轮阻断 4b）。这里用 literal=False：
                # `:` 写法仍按值形态判，`#sections:overview` 这类锚点不受影响。
                if (_enc_sep_hides_credential(line[end + 1:])
                        or _enc_sep_tail_hit(line[end + 1:])):
                    end += 1
                    continue
                frag = end
            end += 1
        if frag >= 0:
            chars[frag:end] = [" "] * (end - frag)
        pos = end if end > start else start + 1
    return "".join(chars)




_PLAIN_WORD_RE = re.compile(r"^[A-Za-z]{1,20}$")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# 裸 `prefix:word@host`（无 scheme）里**不是凭据**的前缀：标准 URI scheme 与人/包标签
# （第十八轮 agy 阻断：`mailto:alice@example.com` / `author:alice@example.com` /
# `npm:lodash@4.17.21` 被整条隐去）。值本身像凭据时仍然一律判（见
# `_bare_userinfo_is_credential`），所以这份名单只放行「值是普通词」的情形。
_SAFE_USERINFO_PREFIXES = frozenset({
    "mailto", "email", "mail", "author", "authors", "maintainer", "maintainers",
    "owner", "owners", "contact", "contacts", "from", "to", "cc", "bcc",
    "replyto", "sender", "recipient", "npm", "pkg", "package", "gem", "pip",
    "cargo", "composer", "maven", "nuget", "go", "docker", "ghcr", "quay",
})


def _bare_userinfo_is_credential(pre: str, pw: str) -> bool:
    """裸 `prefix:word@host` 是不是凭据：白名单前缀一律放行，其余一律判。

    `mailto:` 依规范不可能携带密码；`author:` / `npm:` / `docker:` 是标签与包/镜像坐标。
    白名单前缀下的值一律按普通联系地址放行（agy 第十八轮阻断 6：
    `mailto:alice2026@example.com` / `docker:python311@latest` 被整条隐去）。
    残余（台账 T29）：白名单前缀 + 真凭据会漏判。
    """
    norm = re.sub(r"[^a-z0-9]", "", str(pre or "").lower())
    return norm not in _SAFE_USERINFO_PREFIXES


def _camel_split_tracked(s: str, prot: str):
    """在驼峰边界插 `_`（与 `_key_variants` 同口径），保护位同步补位。"""
    if not _CAMEL_BOUNDARY_RE.search(s):
        return s, prot
    out = []
    pout = []
    for i, ch in enumerate(s):
        if (i > 0 and "A" <= ch <= "Z"
                and ("a" <= s[i - 1] <= "z" or "0" <= s[i - 1] <= "9")
                and not _CAMEL_ESCAPE_GUARD.search(s[max(0, i - 8):i])):
            out.append("_")
            pout.append("0")
        out.append(ch)
        pout.append(prot[i] if i < len(prot) else "0")
    return "".join(out), "".join(pout)


_BLOCK_HDR_RE = re.compile(r"^[|>][0-9+\-]*")
# 驼峰变体不能插进**转义序列内部**：`%3B` / `\u00A0` / `&#35;` 里的十六进制是大写字母，
# 插进去会得到 `%3B_token`——`_` 成了合法左边界，`search` 就从 `token` 起匹配成功，
# 文档锚点被当成凭据整条吞掉（本轮回归 T38-K3 实测）。
_CAMEL_ESCAPE_GUARD = re.compile(
    r"(?:%[0-9A-Fa-f]{1,2}|\\u[0-9A-Fa-f]{0,3}|\\x[0-9A-Fa-f]?|&#x?[0-9A-Fa-f]{0,6})$")


def _block_has_secret_value(text: str, pos: int) -> bool:
    """YAML 块标量头之后的缩进行里有没有像凭据的值（agy 第十八轮阻断 5）。"""
    for ln in text[pos:].split("\n"):
        if not ln.strip():
            continue
        if not ln[:1].isspace():
            break
        for tok in ln.split():
            if _looks_like_secret_value(tok):
                return True
    return False


_NEW_FIELD_RE = re.compile(r"\s*[\"'`][^\"'`]*[\"'`]\s*[:=：＝]")


def _pass_value_token(v: str, vprot: str = "") -> str:
    r"""裸 `pass` 的值令牌：紧凑 JSON 里不能把后续字段一起吞进来。

    紧凑 JSON（`{"pass":true,"tests_pass":"352/352"}`）没有空白，`\S+` 会把后面整串
    字段吞成一个「像令牌的长值」，于是统计 JSON 被整条销毁（第二十轮 K3-3）。
    规则：值以引号开头时取到闭合引号（未闭合则整段，按保守判）；值里带引号时在第一个
    结构符（`,` `}` `]`）处截断；值里**没有**引号时原样返回——普通凭据带逗号
    （`pass: abc123,def456`）仍要整段判，不能因此漏掉。
    残余（台账 T30）：裸 `pass` 的无引号值里同时含引号与逗号、且逗号前那段不像凭据时
    会漏判；带引号的值（最常见的 JSON 形态）不受影响。

    query 参数切分（agy 第二十轮非阻断观察 2）：`?pass=true&v2=1` 里 `\S+` 会把下一个
    query 参数一起并进值，于是普通开关被整条销毁。值里出现 `&键=` 形态时在 `&` 处截断。
    代价（台账）：真凭据里恰好含 `&xxx=` 形态、且 `&` 之前那段不像凭据时会漏判
    （`pass=p@ss&word=1`）；`&` 后没有 `=`（`pass=aB3&xY9zQ2wR`）与 `&` 前那段已像凭据
    （`pass=S3cr3tP@ss&x=1`）仍整条隐去。
    """
    if not v:
        return v
    if v[:1] in _QUOTES:
        # 闭合引号必须跳过**转义引号**（agy 第二十二轮阻断 6）：`{"pass":"K9\"mP2xQ8vL"}`
        # 里第一个 `"` 是转义出来的，拿它当闭合符会把值截成 `K9\`（长度不足）而放行。
        # 顺带把转义还原，判定看的是真实值。
        q = v[0]
        out = []
        i = 1
        while i < len(v):
            ch = v[i]
            if ch == "\\" and i + 1 < len(v):
                out.append(v[i + 1])
                i += 2
                continue
            if ch == q:
                # 闭合引号后必须接结构符 / 空白 / 结尾才算真闭合（agy 第二十三轮阻断 2）。
                # 保护位里的引号**不是**闭合符（codex 第二十五轮阻断 8）：
                # `pass%3D%22K9%5C%22%20M8k…%22` 同一轮解码后 `\"` 已折成受保护的 `"`，
                # 只看「后面跟空白」会把它当真闭合、值截成 `K9` 而放行。
                nxt = v[i + 1:i + 2]
                if not _is_prot(vprot, i) and (
                        i + 1 >= len(v) or nxt in ",}] \t\r\n"):
                    head = "".join(out)
                    if i + 1 >= len(v):
                        return head
                    rest = v[i + 1:]
                    cut = 1 if rest[:1] in ",}]" else 0
                    return head + _second_segment(rest[cut:],
                                                  vprot[i + 1 + cut:] if vprot else "")
                out.append(ch)
                i += 1
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    if any(q in v for q in _QUOTES):
        cut = -1
        for i, ch in enumerate(v):
            if ch in ",}]":
                cut = i
                break
        if cut > 0:
            head, tail = v[:cut], v[cut + 1:]
            # 逗号后面形如「引号 + 键名 + 分隔符」时先看**它自己的值**：像凭据就并回来，
            # 不像就按下一个字段截断（见 `_second_segment`）。
            return head + _second_segment(tail, vprot[cut + 1:] if vprot else "")
    m = _QUERY_PARAM_SEP_RE.search(v)
    if m:
        return v[:m.start()]
    return v


_VALUE_RUN_RE = re.compile(r"[^\S\r\n]*(\S+(?:[^\S\r\n]+\S+)*)")
# 散文值允许的句末标点：只有句号。`!` / `?` / `;` 不收——`hunter!` 是值不是句子
# （agy 第二十二轮阻断 3）。
_PROSE_TAIL = ".。"


def _second_segment(tail: str, vprot: str = "") -> str:
    """逗号/结构符之后的第二段：是第二个**值**就并回判定，是下一个普通**字段**就不并。

    `{"pass":true,"tests_pass":"352/352"}` 里 `"tests_pass"` 是下一个字段、它的值
    `352/352` 不像凭据 → 不并（统计 JSON 不能被销毁）；而 `dbpass=alpha, "env":K9mP2xQ8`
    的字段值像凭据 → 必须并回来（agy 第二十五轮阻断 3、codex 阻断 8-13）。
    """
    m = _NEW_FIELD_RE.match(tail)
    if m:
        rm = _VALUE_RUN_RE.match(tail, m.end())
        if not rm:
            return ""
        v2 = rm.group(1)
        start = rm.start(1)
        tok = _pass_value_token(v2, vprot[start:start + len(v2)] if vprot else "")
        if tok and any(_looks_like_secret_value(t) for t in tok.split()):
            return " " + tok
        return ""
    return " " + re.sub(r"[,}\]]", " ", tail)


def _value_run(s: str, pos: int):
    """分隔符之后**整段**值（可跨空白分隔的多个词元）与段末偏移。

    只取首个词元会让一个普通词替整段凭据开路：`dbpassword=alpha K9mP2xQ8` 里真正像
    凭据的是第二段（agy 第二十二轮阻断 2）。空白口径与 `_ENC_SEP_ASSIGN_RE` 一致：
    跨任何空白但**不跨行**（`\s` 含 CR/LF，会把下一行并进值）。
    """
    m = _VALUE_RUN_RE.match(s, pos)
    if not m:
        return "", pos
    return m.group(1), m.end()


def _is_prose_value(run: str, allow_period: bool = False,
                    allow_digits: bool = False) -> bool:
    """这段值算不算「散文里的普通词」：**单个** ASCII 纯字母短词。

    这是唯一保留的散文豁免形状，多词值 / 带标点值 / 带引号值一律判
    （agy 第二十二轮阻断 2、3）。`allow_period` 只给**含空白分隔的键名**分支用：
    `Generate an API key: documentation.` 是句子，句号属于标点；连写强键
    （`dbpassword=hunter!`）没有这个豁免。
    """
    if not run or run[0] in _QUOTES:
        return False
    toks = run.split()
    if len(toks) != 1:
        return False
    t = toks[0]
    if allow_period:
        t = t.rstrip(_PROSE_TAIL)
    if _PLAIN_WORD_RE.match(t):
        return True
    # 含空白的键名（`pass word` / `api key`）自带散文气质，值里的**短纯数字**
    # 也按散文放过（`compass word=123`、`api key: 8080`）。连写强键没有这个豁免：
    # `password=12345678` 仍整条隐去。
    return bool(allow_digits) and len(t) <= 8 and t.isdigit()


_KEY_SUFFIX_RE = re.compile(r"[_-][A-Za-z0-9]{1,16}")
_ID_PREFIX_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
_STRONG_KEY_AT_RE = re.compile(r"(?i)(?:" + _STRONG_KEY + r")s?")
_PASS_LIT_RE = re.compile(r"pass", re.I | re.A)


def _iter_strong_key_assignments(text: str):
    """线性产出 `(完整键名, 分隔符结束位置)`。

    替代 `_STRONG_KEY_PREFIXED_RE.finditer`：那条正则的前缀量词有界（64），
    65 个字符的前缀就整条漏判——第三十轮 codex 与 agy 各自独立报出
    `'x'*65 + 'api key=M8kP3qZ9xL'` / `'x'*65 + 'pass word=…'` 明文落盘。
    设界在这里不可用：`_iter_key_assignments` 的主干字符类不含空白，遇到
    `api key` 会在空白处断成普通名 + 弱键，接不住。

    改成「先找强键出现位置，再往回吃前缀字符」：前缀长度不设上限，整段线性
    （每个字符只在被 finditer 走过一次、回扫时被走过一次）。
    """
    for m in _STRONG_KEY_AT_RE.finditer(text):
        e = m.end()
        tail = ""
        structured = False
        sep = _KV_RE.match(text, e)
        if not sep:
            # 下标形态 `api key[0]=` / `dbpass[0]=`：隔着 `[...]` 再找分隔符。
            k = e
            if k < len(text) and text[k] == "[":
                # 下标窗口给到 120（单层嵌套的下标串可达数十字符）；仍找不到闭合就退一步：
                # 只要同一行后面还有分隔符，就按「下标赋值」判——漏判一条真凭据的代价远大于
                # 多隐去一条（codex/agy 第三十二轮阻断）。
                close = text.find("]", k, min(len(text), k + 120))
                if close > k:
                    sep = _KV_RE.match(text, close + 1)
                    if sep:
                        tail = text[k:close + 1]
                        structured = True
                if not sep:
                    _line_end = text.find("\n", k)
                    _win = len(text) if _line_end < 0 else _line_end
                    for _c in range(k, min(_win, k + 120)):
                        if text[_c] in "=:":
                            sep = _KV_RE.match(text, _c)
                            if sep:
                                structured = True
                            break
            # 后缀形态 `api key_prod=` / `pass word_prod=`：隔着 `_suffix` 再找分隔符。
            if not sep and k < len(text) and text[k] in "_-":
                _sm = _KEY_SUFFIX_RE.match(text, k)
                if _sm:
                    sep = _KV_RE.match(text, _sm.end())
                    if sep:
                        tail = text[k:_sm.end()]
                        structured = True
        if not sep:
            continue
        i = m.start()
        while i > 0 and text[i - 1] in _ID_PREFIX_CHARS and text[i - 1] != "%":
            i -= 1
        # `[...]` 下标不是键名的一部分（`dbpass[0]=` 的键名是 `dbpass`）：带上会让安全/
        # 敏感判定看到一个不存在的字段名（agy 第三十一轮阻断 4）。`_suffix` 则要带——
        # 它是标识符本身（`api key_prod=`）。
        yield text[i:m.end()] + ("" if tail.startswith("[") else tail), sep.end(), structured


def _iter_pass_assignments(text: str):
    """线性产出裸 `pass` 赋值的「分隔符结束位置」。

    语义与原来的 `_PASS_KEY_RE` 一致：`pass` + 可选尾巴 + 可选 `s` + `_KV`。
    但引擎换成「先 find 出现位置、再在位置处 match 常数长度」，整段只做一次
    线性查找，所以长聚簇不再把每个起点都重试一遍。
    """
    n = len(text)
    # 不能用 `text.lower()` 的偏移去索引原文：`İ.lower()` 会产生两个码点，
    # 之后所有偏移都错位，`'İ pass=…'` 因此漏判（第三十轮 codex 阻断 2）。
    # 用 IGNORECASE 直接在原文上定位，偏移天然对齐。
    for _m in _PASS_LIT_RE.finditer(text):
        p = _m.start()
        tail = _PASS_TAIL_RE.match(text, p + 4)
        j = tail.end() if tail else p + 4
        if j < n and text[j] in "sS":
            j += 1
        sep = _KV_RE.match(text, j)
        _structured = False
        if not sep and j < n and text[j] == "[":
            # 下标形态 `dbpass[0]=` / `note[dbpass[0]=L]`：裸 `pass` 家族隔着 `[...]` 的赋值
            # （agy 第三十一轮阻断 4）。
            _close = text.find("]", j, min(n, j + 120))
            if _close > j:
                sep = _KV_RE.match(text, _close + 1)
                _structured = bool(sep)
        if sep:
            yield sep.end(), _structured


_INDEXED_ROOT_LIT_RE = re.compile(r"(?i)pass|pwd|secret|token|key|credential")
_INDEXED_ROOT_SUFFIX_RE = re.compile(r"(?i)(?:pass|pwd|passwd|secret|token|key|credential)$")


def _indexed_assignment_hides(wl: str) -> bool:
    """凭据词根 + 任一 `[...]` 下标 + 分隔符 ⇒ 整条隐去，不看值形态。

    不看值形态是刻意的：`=1` / `=""` / `=X; mode=dev` / `=overview` 这些形态逐个补规则
    永远补不完（第三十二/三十三/三十四轮各报一批）。这里也不设任何数量词边界——
    前缀长度、下标层数、单层下标宽度都不设上限，否则 `'x'*65+'pwd[0]=X'`、
    `dbpass[0][1][2][3][4]=X`、`'pwd[' + '0'*121 + ']=X'` 会整族漏判
    （codex 第三十四轮阻断）。
    """
    n = len(wl)
    for m in _INDEXED_ROOT_LIT_RE.finditer(wl):
        i = m.start()
        while i > 0 and wl[i - 1] in _ID_PREFIX_CHARS:
            i -= 1
        j = m.end()
        while j < n and wl[j] in _ID_PREFIX_CHARS:
            j += 1
        ident = wl[i:j]
        if not ident:
            continue
        # 先看后面有没有下标：没有就与下标赋值无关，直接跳过（否则每次 `pass=1;` 都白跑
        # 一遍 `_is_sensitive_key_name`，400 处累计 3 秒，codex 第三十五轮性能阻断）。
        # 下标不一定紧贴在词根后面：`user[pwd][0]=X`（词根夹在括号里）、
        # `pwd[0]_prod=X`（下标后还带后缀）、`dbpass\xa0[0]=X`（NBSP 分隔）。
        # 判定放宽为「词根附近有 `[`，且同一行后面有分隔符」，仍按 fail-closed 处理；
        # 统计字段（`max_tokens[0]=4096`）被上面的安全名单提前豁免（agy 第三十七轮）。
        _q0 = j
        while _q0 < n and wl[_q0] in " \t\xa0\u3000":
            _q0 += 1
        _near_idx = ("[" in wl[max(0, i - 8):min(n, _q0 + 8)])
        if not _near_idx:
            continue
        flat = _norm_key(ident).replace("_", "")
        if any(flat == _safe or (flat.endswith(_safe) and len(flat) > len(_safe))
               for _safe in _SAFE_KEY_NAMES):
            continue
        if not (_is_sensitive_key_name(ident) or _INDEXED_ROOT_LIT_RE.search(ident)):
            continue
        p = j
        groups = 0
        while p < n:
            q = p
            while q < n and wl[q] in " \t":
                q += 1
            if q >= n or wl[q] != "[":
                break
            # 按深度配对：`dbpass[a[0]]=1` 的内层 `]` 不算结束（agy 第三十四轮 B2）。
            depth = 0
            r = q
            close = -1
            while r < n:
                if wl[r] == "[":
                    depth += 1
                elif wl[r] == "]":
                    depth -= 1
                    if depth == 0:
                        close = r
                        break
                elif wl[r] == "\n":
                    break
                r += 1
            if close < 0:
                break
            groups += 1
            p = close + 1
        if groups:
            q = p
            while q < n and wl[q] in " \t\xa0\u3000":
                q += 1
            if q < n and wl[q] in "=:":
                return True
        # 下标不紧贴词根/下标后带后缀也能判（`user[pwd][0]=X`、`pwd[0]_prod=X`、
        # `dbpass\xa0[0]=X`）：取本行后 200 字符里**最后一个** `]` 之后的部分，
        # 允许空白、`_suffix`、括号收尾，再要求出现分隔符（agy 第三十七轮）。
        _tw = wl[j:j + 200]
        if "]" in _tw:
            _aft = _tw[_tw.rfind("]") + 1:]
            _aft = _aft.lstrip(" \t\xa0\u3000)]")
            _sm2 = _KEY_SUFFIX_RE.match(_aft)
            if _sm2:
                _aft = _aft[_sm2.end():].lstrip(" \t\xa0\u3000")
            if _aft[:1] in ("=", ":"):
                return True
    return False


_SAFE_TAIL_NAMES = ("max_tokens", "token_count", "token_counts", "token_saving_mode")


def _safe_tail_holds_credential(wl: str) -> bool:
    """`user_max_tokens=DemoOnly42`：安全尾 + 显式前缀 + **非数值**值 ⇒ 按凭据判。

    统计字段的值是数字（`max_tokens: 4096`），带显式前缀却给非数值时字段语义已经不成立
    （codex / agy 第三十四轮一致判定该隐）。扫描而不是正则：前缀长度不设界、允许中间夹
    下标（`user_max_tokens[0]=X`）、值取到分隔符后的第一个词元（agy 第三十五轮 B1）。
    """
    n = len(wl)
    for _name in _SAFE_TAIL_NAMES:
        _from = 0
        while True:
            k = wl.lower().find(_name, _from)
            if k < 0:
                break
            _from = k + 1
            if k == 0 or wl[k - 1] not in "_-":
                continue          # 没有显式前缀：纯安全字段名，豁免
            p = k + len(_name)
            # 夹下标/后缀
            while p < n:
                q = p
                while q < n and wl[q] in " \t":
                    q += 1
                if q < n and wl[q] == "[":
                    depth = 0
                    r = q
                    close = -1
                    while r < n:
                        if wl[r] == "[":
                            depth += 1
                        elif wl[r] == "]":
                            depth -= 1
                            if depth == 0:
                                close = r
                                break
                        elif wl[r] == "\n":
                            break
                        r += 1
                    if close < 0:
                        break
                    p = close + 1
                    continue
                break
            q = p
            while q < n and wl[q] in " \t":
                q += 1
            if q >= n or wl[q] not in ":=":
                continue
            q += 1
            while q < n and wl[q] in " \t":
                q += 1
            e = q
            while e < n and wl[e] not in " \t\n\"\',;":
                e += 1
            val = wl[q:e].strip("\"'")
            if val and not re.fullmatch(r"\d+(?:\.\d+)?", val):
                return True
    return False


_VALUE_WINDOW = 4096


def _value_run_win(s: str, i: int):
    """`_value_run` 的常数窗口版：只在位置后 `_VALUE_WINDOW` 字符内取值。

    无窗口时每个 `pass=` / 强键位置都会读到行尾，`'pass=1;' * n` 因此 O(n²)
    （codex 第三十五轮阻断）。窗口是常数，整段仍线性。
    """
    _w = s[i:i + _VALUE_WINDOW]
    _v, _p = _value_run(_w, 0)
    return _v, i + _p


def _scan_candidates(s: str, prot: str = "") -> bool:
    """单份文本里有没有可独立识别的凭据候选（不含驼峰变体）。"""
    if (_TOKEN_RE.search(s) or _TOKEN_GLUED_RE.search(s) or _AWS_KEY_RE.search(s)
            or _PEM_HDR_RE.search(s) or _BEARER_RE.search(s)
            or _URL_USERINFO_RE.search(s) or _jwt_spans(s)):
        return True
    for m in _BARE_USERINFO_RE.finditer(s):
        if _bare_userinfo_is_credential(m.group("pre"), m.group("pw")):
            return True
    # 键赋值类只在「URL 片段已抹掉」的副本上扫：`https://docs.example/guide#token:overview`
    # 的 `token:` 是文档锚点，不是凭据（PR#9 第十四轮反例）。
    try:
        wl = _mask_url_fragments(s, prot)
    except ValueError:
        # 保护位与文本错位：不能猜，按「有候选」处理（fail-closed）。
        return True
    if _indexed_assignment_hides(wl):
        return True
    if _safe_tail_holds_credential(wl):
        return True
    if _QUERY_STRONG_RE.search(wl):
        return True
    for m in _STRONG_KEY_RE.finditer(wl):
        if not re.search(r"\s", m.group("key")):
            # 结构化写法（`api_key` / `apikey` / `password` / `token`）：值形态再弱也判。
            # 两处例外：安全字段名（`max_tokens` / `token_count` 这类统计字段）与**没有值**
            # 的裸键标签（`'risk token:'` / `'x' * 65 + 'password:'`）——无值就无可泄漏内容，
            # 隐去只是把正常行文销毁掉（agy 第三十一轮阻断 2）。
            if not _is_sensitive_key_name(m.group("key")):
                continue
            if not _value_run_win(wl, m.end())[0].strip():
                continue
            return True
        # 含空白分隔（`api key` / `access token` / `pass word`）：散文里的普通名词短语
        # （`Generate an API key: documentation`，拼行后尤其常见）。值是**不带引号的纯字母
        # 短词**时按散文放行；带引号、带数字或带符号的值一律判（第十八轮 agy 阻断）。
        # 代价：空格分隔的强键后面跟纯字母短凭据（≤20 字符、无数字无符号）会漏判；
        # 结构化写法（`api_key` / `apiKey` / `token`）不受影响。
        # 判的是**整段值**：多词值里只要有一段不像普通词就判（agy 第二十二轮阻断 2）。
        if not _is_prose_value(_value_run_win(wl, m.end())[0], allow_period=True):
            return True
    for _kn, _kend, _st46 in _iter_strong_key_assignments(wl):
        # 连写/复数强键（`dbpassword=` / `api_keys=` / `secrets:`）与含空格的键名
        # （`api key:`）都走这里。句号豁免**只给含空格的键名**：那是散文名词短语
        # （`Generate an API key: documentation.`）；连写强键是结构化赋值，句号也属于值
        # （agy 第二十三轮阻断 3：`dbpassword=hunter.` 曾整条放行）。
        # 只看**键名**有没有空白：`m.group(0)` 含分隔符前的排版空白，于是
        # `dbpassword = hunter.` 被当成散文名词短语、给了句号豁免（codex 第二十五轮阻断 6）。
        # 安全名单豁免必须在这条老循环里也生效（agy 第二十八轮非阻断 2）：`max_tokens` /
        # `token_count` 这类统计字段此前只在新扫描循环里被豁免，走到这条就整条隐去。
        if _kn and not _is_sensitive_key_name(_kn):
            continue
        # 下标/后缀形态是结构化赋值（`api key[0]=X` / `api key_prod=X`），不是散文名词短语：
        # 短纯字母值也要判（codex/agy 第三十二轮阻断）。
        prose_key = (not _st46) and any(ch.isspace() for ch in _kn)
        _v45 = _value_run_win(wl, _kend)[0]
        # 键名后没有值（`'risk token:'`、`'x'*65 + 'password:'`）没有可泄漏内容，
        # 判它只会把普通标签整条销毁——与「`password: abc` 反而保留」自相矛盾
        # （agy 第三十一轮阻断 2）。
        if not _v45.strip():
            continue
        if not prose_key:
            # 结构化键（无空白键名，含 `password[0]=` 这类下标形态）的**极短纯字母值**不是
            # 散文：`password[0]=X` / `dbpassword=abc` 曾被散文口径放行并原样落盘
            # （codex 第三十二轮阻断）。三个字母以下没有"普通英文单词"的解释空间。
            _v45s = _v45.strip()
            if len(_v45s) <= 3 and _v45s.isalpha():
                return True
        if not _is_prose_value(_v45, allow_period=prose_key, allow_digits=prose_key):
            return True
    # 完整键名交给 `_is_sensitive_key_name` 判（与字典路径同一口径）：键名长度不设上限，
    # `password[1000]` / `password_environment` / `passwords[0]` / `password["prod"]` 一律
    # 敏感，`token_count` / `max_tokens` / `token_saving_mode` 一律豁免。
    # 原来那条有界尾部正则两头都错：13 条漏判（codex/agy 第二十八轮），又因无条件
    # `return True` 架空了上面的散文豁免，把 `token_count: 1200` / `max_tokens: 4096` /
    # `secrets: overview` 整条隐去。值判定沿用既有散文口径（键名含空白才给句号豁免）。
    for _kname, _vend in _iter_key_assignments(wl):
        if not _value_run_win(wl, _vend)[0].strip():
            continue  # 无值裸键标签（`risk token:` / `'x'*65 + 'password:'`）无可泄漏内容
        if not _is_sensitive_key_name(_kname):
            continue
        _prose_k = any(ch.isspace() for ch in _kname) and "[" not in _kname
        if not _is_prose_value(_value_run_win(wl, _vend)[0], allow_period=_prose_k):
            return True
    # 预筛：`_PASS_KEY_RE` 的惰性前缀在同一种标点长聚簇上是平方级
    # （`[` 聚簇 n=2000 单次 23ms、n=4000 约 92ms，乘上变体数就是几秒）。
    # 它只能命中含 `pass` 的键名，所以先做一次子串预筛：没有 `pass` 就不可能命中。
    for _pend, _pst in _iter_pass_assignments(wl):
        # 值扫描限长：`'pass=1;' * n` 上每个 `pass=` 都扫到行尾会退化成 O(n²)
        # （agy 第三十三轮阻断 5，实测 n=400 已达 2.7 秒）。512 字符足够覆盖任何
        # 真实凭据值，同时把每处开销钉成常数。
        # 值扫描加固定窗口：`_value_run` 在无空白的长串上会一直读到行尾，`'pass=1;' * n`
        # 因此是 O(n²)（codex 第三十五轮阻断，n=400 已 2.6 秒）。窗口 1024 字符是常数上限，
        # 覆盖任何真实凭据值；超出部分由 `_REDACT_MAX_CHARS` 的整段上限兜住。
        v, _vpos = _value_run_win(wl, _pend)
        _vtail = ""
        if len(v) > 512:
            # 只截断会 fail-open（agy 第三十四轮 B3）。头 512 + 中段 256 + 尾 512 三段都参与
            # 判定——中段也要看，否则 512..len-512 之间的凭据会被漏掉（agy 第三十七轮）。
            _mid = len(v) // 2
            _vtail = v[max(0, _mid - 128):_mid + 128] + " " + v[-512:]
            _vpos = _vpos - (len(v) - 512)
            v = v[:512]
        if not v:
            continue
        # 块标量的正文扫描起点必须落在**值令牌之后**：正则不再吞值，`m.end()` 停在
        # 分隔符处，直接拿它扫会把块头 `|-` 当成「不缩进的首行」而立刻 break，块体漏扫。
        vend = _vpos
        if v[:1] in ("|", ">"):
            # YAML 块标量头：值在后续缩进行里（或拼行后紧跟在头后面）。
            rest_v = _BLOCK_HDR_RE.sub("", v, count=1)
            # 逐词元判（agy 第二十五轮阻断 4）：`=>`（PHP/Ruby 箭头）里的 `>` 会被
            # `_BLOCK_HDR_RE` 当成块头吃掉，剩下的 `alpha K9mP2xQ8` 带空白，
            # 整串丢给 `_looks_like_secret_value` 一律返回 False。
            if rest_v and any(_looks_like_secret_value(t) for t in rest_v.split()):
                return True
            if _block_has_secret_value(wl, vend):
                return True
            continue
        # 逐个词元判：整段丢给 `_looks_like_secret_value` 时，值里的空白会让
        # `dbpass=alpha K9mP2xQ8` 一律被判「不像凭据」（agy 第二十二轮阻断 2）。
        # 极短纯字母值（`note[dbpass[0]=X]` / `'x'*65 + 'dbpass[0]=X'`）没有"普通词"的
        # 解释空间：裸 `pass` 家族是凭据词根，值只有一两个字母时按凭据判
        # （codex/agy 第三十二轮阻断的末两条）。
        _core = _pass_value_token(v, "").strip().strip("]})>;,).").strip("'\"")
        # 只对**下标形态**（`dbpass[0]=X`）用极短值规则；`password: abc` 这类散文形态
        # 仍按既有口径保留（T47 的 keep 组）。
        if _pst and len(_core) <= 3 and _core.isalpha():
            return True
        vprot = (prot[_vpos - len(v):_vpos]
                 if prot and len(prot) == len(wl) else "")
        _toks = _pass_value_token(v, vprot).split()
        if _vtail:
            _toks = _toks + _vtail.split()
        for _t in _toks:
            if len(_t) > 128:
                # 超长词元（`'pass=1;' * n` 拼成一个千字符 token）只判首尾两段：
                # 逐字符 `_secret_shape` 会把它变成 O(len)，n 处叠加就是平方级。
                if (_looks_like_secret_value(_t[:64])
                        or _looks_like_secret_value(_t[-64:])):
                    return True
                continue
            if _looks_like_secret_value(_t):
                return True
    return False


def _has_candidate(s: str, prot: str = "") -> bool:
    """这个文本里有没有**可独立识别的**凭据候选。

    契约（PR#9 第十五轮，按 codex 第 14 轮设计裁决改为「按明确凭据语义脱敏」）：
      · 强信号（令牌格式 / PEM / Bearer / userinfo / JWT / **强键赋值**）→ 有就整条隐去。
      · 弱键 `key` / `auth` **不再按值形状判定**：同一份 `{"key":"abc123def456789"}`
        可以是公开记录号，也可以是有效访问密钥，检测器无从区分。代价是未知来源、
        无格式特征的凭据可能留存，调用方需提供明确的字段语义。
      · 裸 `pass` 仍按值形状判（codex 明确把这一项留在设计裁决范围之外）。
      · `prot` 是判定变体的保护位串：受保护的 `#`（来自 `%23`）不算片段起点，
        否则解码后路径里的 `#` 会把后面的查询凭据一起掩掉（PR#9 第十六轮 A）。
    """
    if not s:
        return False
    if _scan_candidates(s, prot):
        return True
    # 前缀驼峰强键（`dbPassword` / `githubToken`）在自由文本里同样要判：左边界
    # `(?<![A-Za-z0-9])` 会被前面的字母挡住（第十八轮 agy 阻断）。口径与字段名判定
    # （`_key_variants`）一致。
    cs, cprot = _camel_split_tracked(s, prot)
    if cs == s:
        return False
    return _scan_candidates(cs, cprot)


def _trim_placeholder(limit: int) -> str:
    return _WHOLE_HIDE[:limit] if limit and 0 < limit < len(_WHOLE_HIDE) else _WHOLE_HIDE


def _redact(text: Any, limit: int = 0) -> str:
    """字段级 fail-closed：发现任何凭据候选就整条隐去，否则原样返回。

    为什么不做「只遮命中的那一段」：PR#9 两轮评审证明局部遮蔽不可收敛——多候选、
    块头带参数、跨行 authority、JWT 与邮箱同字段、重叠值域、编码/同形字母，每一类
    都能让「已遮蔽第一处」掩盖掉第二处。判据改成「有没有候选」，结构上不存在
    「第二个候选漏掉」；代价是含凭据的笔记整条不可读。

    判定要看四个变体（都不输出）：
      原文 / 去掉换行后的拼行 / 百分号与 JSON 转义解码 / 同形字母折叠。
    解码未收敛（六轮后仍在变）同样整条隐去。

    幂等：占位符里没有任何候选，二次处理必然原样返回。
    """
    raw = str(text or "")
    if not raw:
        return ""
    if len(raw) > _REDACT_MAX_CHARS:
        # 超大字段：按 fail-closed 整条隐去，见 `_REDACT_MAX_CHARS` 的实测数字。
        # 放在所有扫描之前，所以任何输入的最坏耗时都被上限钉住。
        return _trim_placeholder(limit)
    if _has_candidate(raw):
        return _trim_placeholder(limit)
    dec, converged = _decode_all(raw)
    if not converged:
        return _trim_placeholder(limit)
    # 解码要同时带出「哪些字符来自转义」：否则 `%23` 解出来的 `#` 会被当成片段起点，
    # 把后面的查询凭据一起掩掉（PR#9 第十六轮反例 A）。
    dec_t, prot_t, conv_t = _decode_all_tracked(raw)
    if not conv_t or dec_t != dec or len(prot_t) != len(dec_t):
        # 带保护位的解码与普通解码对不上 ⇒ 编码边界不可判，按契约整条隐去。
        return _trim_placeholder(limit)

    def _flat_checked(s: str, prot: str):
        """拼行结果必须与普通 `re.sub` 逐字符一致、保护位等长，否则边界不可判。"""
        flat, fprot = _flatten_tracked(s, prot)
        if flat != _FLATTEN_RE.sub("", s) or len(fprot) != len(flat):
            raise ValueError("flatten mismatch")
        return flat, fprot

    def _flat_bs_checked(s: str, prot: str):
        """拼行并吃掉续行反斜杠；结果与普通 `re.sub` 逐字符一致、保护位等长才算数。"""
        flat, fprot = _flatten_bs_tracked(s, prot)
        if (flat != _FLATTEN_RE.sub("", _FLATTEN_BS_RE.sub("", s))
                or len(fprot) != len(flat)):
            raise ValueError("flatten bs mismatch")
        return flat, fprot

    def _dec_conv(s: str, prot: str):
        """把 (文本, 保护位) 解到收敛；六轮不收敛或保护位错位 ⇒ 边界不可判。"""
        cur, cprot, ok = s, prot, False
        for _ in range(6):
            nxt, nprot = _decode_round_tracked(cur, cprot)
            if nxt == cur:
                ok = True
                break
            cur, cprot = nxt, nprot
        if not ok or len(cprot) != len(cur):
            raise ValueError("decode mismatch")
        return cur, cprot

    def _variants(s: str, prot: str):
        """判定变体：原文 / 拼行 / 同形折叠 / 折叠后拼行 / 先按行掩码再拼行。

        必须**组合**而不是各查一次：`passw%0Aord=DEMO` 解码后才出现换行，
        `p\u0410ssword` 折叠后才认得出来。每一份都带自己的保护位串。
        """
        conf = s.translate(_CONFUSABLE)
        flat, flat_prot = _flat_checked(s, prot)
        conf_flat, conf_flat_prot = _flat_checked(conf, prot)
        # 拼行会把下一行的折行强键粘进前一行 URL 的 `#fragment`，片段掩码随后把凭据
        # 一起抹掉（第十八轮 agy 阻断）。先按行掩码再拼行，片段就跨不过行边界。
        masked = _mask_url_fragments(s, prot)
        conf_masked = _mask_url_fragments(conf, prot)
        masked_flat, masked_flat_prot = _flat_checked(masked, prot)
        conf_masked_flat, conf_masked_flat_prot = _flat_checked(conf_masked, prot)
        # 三条补充分支，各修一类漏判：
        #   · 剥零宽/不可见格式字符后重判（`pa\u200bssword=`，agy 第二十六轮阻断 1）；
        #   · **拼行之后**再解一轮码（`%\n70assword=`，阻断 5）——折行把转义串劈成两半
        #     时，单看「先解码」或「先拼行」都凑不出完整转义；
        #   · 拼行并吃掉**续行反斜杠**（`pass\` + 换行 + `word=`，同一阻断的另一半）。
        inv, inv_prot = _strip_invisible_tracked(s, prot)
        if len(inv_prot) != len(inv):
            raise ValueError("invisible prot mismatch")
        inv_flat, inv_flat_prot = _flat_checked(inv, inv_prot)
        bs, bs_prot = _flat_bs_checked(s, prot)
        dec_flat, dec_flat_prot = _dec_conv(flat, flat_prot)
        dec_bs, dec_bs_prot = _dec_conv(bs, bs_prot)
        # 变换**组合**（codex 第二十七轮阻断 4）：折叠 / 剥不可见 / 拼行 / 解码四者叠加时
        # 单独每一条都不认——`ｐａ<ZWSP>ssword` 要先剥再折，`pa<ZWSP>%7<换行>3sword` 要剥完
        # 拼行再解码，`ｐ%6\<换行>1ssword` 要折完吃续行再解码，`ｐａ\<换行>ssword` 要折完再折。
        # 一条固定顺序的链覆盖全部形状：剥不可见 → 折叠 → 拼行（两种）→ 解码 → 再折叠一次
        # （解码可能造出新的同形字母）。
        # 加守卫：纯 ASCII 单行文本上每一步都是恒等变换，链只会重复已有变体、白翻一倍开销。
        chain = []
        if (_INVISIBLE_RE.search(s) or "\\" in s or "\n" in s
                or "\r" in s or conf != s):
            ch_s, ch_p = _strip_invisible_tracked(s, prot)
            if len(ch_p) != len(ch_s):
                raise ValueError("chain invisible mismatch")
            ch_s = ch_s.translate(_CONFUSABLE)
            if len(ch_s) != len(ch_p):
                raise ValueError("chain fold mismatch")
            chain.append((ch_s, ch_p))
            for _flat in (_flat_checked, _flat_bs_checked):
                _a, _ap = _flat(ch_s, ch_p)
                _b, _bp = _dec_conv(_a, _ap)
                chain.append((_a, _ap))
                chain.append((_b, _bp))
                # 解码可能**造出**新的不可见字符（`&lrm;` 解出 U+200E）：解完必须再剥一次
                # 再折叠（codex 第二十八轮阻断 3）。
                _c, _cp = _strip_invisible_tracked(_b, _bp)
                if len(_cp) != len(_c):
                    raise ValueError("chain restrip mismatch")
                _c = _c.translate(_CONFUSABLE)
                if len(_c) != len(_cp):
                    raise ValueError("chain refold mismatch")
                chain.append((_c, _cp))
                # 再走一轮：剥完不可见后可能又拼出新的转义/换行形状。
                for _flat2 in (_flat_checked, _flat_bs_checked):
                    _d, _dp = _flat2(_c, _cp)
                    _e, _ep = _dec_conv(_d, _dp)
                    _f, _fp = _strip_invisible_tracked(_e, _ep)
                    if len(_fp) != len(_f):
                        raise ValueError("chain round2 mismatch")
                    _f = _f.translate(_CONFUSABLE)
                    if len(_f) != len(_fp):
                        raise ValueError("chain round2 fold mismatch")
                    chain.append((_d, _dp))
                    chain.append((_e, _ep))
                    chain.append((_f, _fp))
            # 收敛轮（agy 第二十九轮阻断 6）：两轮展开接不住三层嵌套（折行拆开实体、
            # 实体又拆出新的换行实体）。从「已变换得最深」的那份继续跑同一条流水线，
            # 跑到不动点为止；`password=` 这种形状 2~3 轮内必然出现。
            # 不做无上限循环，也不在手写轮次上加第四轮——那只是把边界从 2 推到 4。
            _cs, _cp = chain[-1]
            _converged = False
            for _ in range(8):
                # 必须走「吃掉续行反斜杠」的那一支：解码可能造出**换行**（`&NewLine;`），
                # 而换行前面常常还有一个续行反斜杠（`pass\` + 换行 + `word=`）。
                # 只走 `_flat_checked` 会留下裸反斜杠，拼不出 `password`（agy 阻断 6 的另一半）。
                _g1, _gp1 = _flat_bs_checked(_cs, _cp)
                _g2, _gp2 = _dec_conv(_g1, _gp1)
                _g3, _gp3 = _strip_invisible_tracked(_g2, _gp2)
                if len(_gp3) != len(_g3):
                    raise ValueError("chain converge mismatch")
                _g3 = _g3.translate(_CONFUSABLE)
                if _g3 == _cs:
                    _converged = True
                    break
                chain.append((_g3, _gp3))
                _cs, _cp = _g3, _gp3
            if not _converged:
                # 用尽预算还没到不动点 ⇒ 无法证明「里面没有凭据」，按 fail-closed 隐去。
                # 原先是直接拿最后一轮的结果继续判，深层折行链因此原样落盘
                # （第二十九轮 codex 阻断 4：10 层 111 字符输入原样返回）。
                raise ValueError("chain did not converge")
        return [(s, prot), (flat, flat_prot), (conf, prot), (conf_flat, conf_flat_prot),
                (masked_flat, masked_flat_prot), (conf_masked_flat, conf_masked_flat_prot),
                (inv, inv_prot), (inv_flat, inv_flat_prot),
                (bs, bs_prot), (dec_flat, dec_flat_prot), (dec_bs, dec_bs_prot)] + chain

    try:
        variants = []
        variants.extend(_variants(raw, "0" * len(raw)))
        variants.extend(_variants(dec, prot_t))
    except ValueError:
        # 拼行/掩码与普通实现对不上 ⇒ 边界不可判，按契约整条隐去。
        return _trim_placeholder(limit)
    if any(_has_candidate(v, vp) for v, vp in variants):
        return _trim_placeholder(limit)
    if not limit or limit <= 0 or len(raw) <= limit:
        return raw
    cut = limit
    # 不切断转义序列：`deployment%20notes` 截成 `deployment%2` 后，那个裸 `2`
    # 会让下一轮把它当成「含数字的令牌值」→ 第二轮变成整条隐去，幂等破坏。
    while cut > 0 and (re.search(r"%[0-9A-Fa-f]?$", raw[:cut])
                       or re.search(r"\\u[0-9A-Fa-f]{0,3}$", raw[:cut])
                       # 孤立反斜杠（奇数个）同样是半个转义：回退到 `\\` 起点。
                       or re.search(r"(?<!\\)(?:\\\\)*\\$", raw[:cut])
                       # `\xHH` 同样不能切成半个（codex 第二十七轮非阻断观察 4）：
                       # 截在 `\x` 上会留下一个字面 `\x`，二次处理认不出是半个转义。
                       or re.search(r"\\x[0-9A-Fa-f]?$", raw[:cut])):
        cut -= 1
    out = raw[:cut]
    # 兜底：万一截断结果本身会被判成含凭据，退回占位符前缀（占位符无候选，天然稳定）。
    if _redact(out) != out:
        return _trim_placeholder(limit)
    return out


def _safe_commit_id(commit: Any) -> str:
    """提交标识只认 hex（7~64 位）；不合形状的值不进回执、也不写水位。"""
    s = str(commit or "").strip()
    if not s:
        return ""
    return s if re.fullmatch(r"[0-9a-fA-F]{7,64}", s) else _REDACTED


# 事件/快照里会被渲染或转发的自由文本键及其长度上限。写与读共用同一份。
_REDACT_LIMITS = {"task": 400, "note": 4000, "result": 400, "purpose": 400,
                  "task_name": 400, "changes": 400, "name": 120,
                  "alias": 120, "key_points": 2000}


def _sanitize_project_fields(d: Dict[str, Any]) -> Dict[str, Any]:
    """清洗 project.json 的自由文本与**派生字段**（身份、slug、路径、远端）。

    为什么连 identity/slug 也要洗：它们是「由原始身份/名称派生」的持久化文本，
    无远端项目的 identity 就是 `path:<绝对路径>`，目录名里的令牌会原样落盘
    （PR#9 第二轮 O 的反例）。pid 仍由**内存里的原始身份**算，不受影响。
    """
    if not isinstance(d, dict):
        return {}
    for key, lim in (("names", 120), ("aliases", 120), ("key_points", 2000)):
        vals = d.get(key)
        if isinstance(vals, list):
            d[key] = [_redact(str(x), lim) for x in vals if str(x).strip()]
    for key, lim in (("purpose", 400), ("slug", 120), ("identity", 400)):
        if d.get(key):
            d[key] = _redact(str(d[key]), lim)
    for key in ("paths", "tops"):
        vals = d.get(key)
        if isinstance(vals, list):
            d[key] = [_redact(str(x), 400) for x in vals if str(x).strip()]
    repo = d.get("repo")
    if isinstance(repo, dict):
        for key in ("remote", "normalized"):
            if repo.get(key):
                repo[key] = _redact(str(repo[key]), 400)
    return d


def _shorten(text: Any, limit: int, mark: str = "…") -> str:
    """截断摘要类文本，并让「截断了」这件事在文本里看得见。

    为什么不能直接 `[:60]`：summary.md 是索引，硬切会让读者把半截词当成事实本身
    （实测出现过 `…名下仓库的元`——半截词，看不出是截断）。这里优先停在空白/标点上，
    只有当截断窗口内一个边界都没有（一长串中文没有空格）时才硬切：中文没有可退的
    词边界，硬切是唯一选择，但至少带省略号。
    """
    s = str(text or "")
    if limit <= 0 or len(s) <= limit:
        return s
    cut = s[:max(1, limit - len(mark))]
    for i in range(len(cut) - 1, max(0, len(cut) - 24), -1):
        if cut[i] in " \t\r\n,.;:!?，。；：、！？)）]】」\"'":
            cut = cut[:i]
            break
    return cut.rstrip() + mark


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def registry_dir() -> Path:
    """登记库根目录。环境变量优先（测试隔离），否则 .evolution/registry。"""
    env = os.environ.get(REGISTRY_DIR_ENV, "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return EVOLUTION_DIR / "registry"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _ts_key(at: Any) -> float:
    """事件时间 → 可比较的数字。

    为什么不能直接用字符串比：`at` 是**本机时区**的 ISO8601，字典序在跨时区时会错序
    （`T04:47:50+08:00` 会排在更晚的 `T21:00:00+00:00` 前面）——那会让「最后活跃」
    倒挂、`flush_push` 的水位漏记回执。解析失败按 0 处理（不抛，这是热路径）。
    """
    try:
        return datetime.fromisoformat(str(at or "")).timestamp()
    except Exception:
        return 0.0


def host_key() -> str:
    """主机名 → 文件名安全键。跨机器共用私有库时，它就是「这份事件是谁写的」的标识。"""
    raw = ""
    try:
        raw = socket.gethostname() or ""
    except Exception:
        raw = ""
    key = re.sub(r"[^0-9A-Za-z._-]+", "-", raw).strip("-._").lower()
    return key[:48] or "unknown-host"


def _tun_ip(ip: str) -> bool:
    """代理 TUN 的 fake-ip 网段（198.18.0.0/15）。记机器指纹时不能把它当本机 IP。

    实测本机：UDP 探测与 gethostbyname 都可能先返回 `198.18.0.1`（FlClash TUN 抢了默认
    路由），只取「第一个能拿到的地址」会把代理网卡写进登记库，跨端看就完全不可信了。
    """
    try:
        a, b = ip.split(".")[0], ip.split(".")[1]
        return a == "198" and b in ("18", "19")
    except Exception:
        return False


def host_ips() -> List[str]:
    """本机全部候选 IPv4（去重、去回环、去 TUN），按「更像物理内网」排序。"""
    cands: List[str] = []
    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = item[4][0]
            if ip and ip not in cands:
                cands.append(ip)
    except Exception:
        pass
    for probe in ("10.255.255.255", "223.5.5.5", "8.8.8.8"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((probe, 1))
                ip = s.getsockname()[0]
                if ip and ip not in cands:
                    cands.append(ip)
            finally:
                s.close()
        except Exception:
            continue

    def rank(ip: str) -> int:
        if _tun_ip(ip):
            return 90
        if ip.startswith("127.") or ip.startswith("169.254."):
            return 80
        if ip.startswith("192.168."):
            return 0
        if ip.startswith("10."):
            return 1
        if ip.startswith("172."):
            try:
                if 16 <= int(ip.split(".")[1]) <= 31:
                    return 2
            except Exception:
                pass
        return 10

    return sorted([ip for ip in cands if ip], key=rank)


def host_ip() -> str:
    """主 IPv4：优先物理内网段，绝不返回 TUN 的 fake-ip。"""
    ips = host_ips()
    return ips[0] if ips else ""


_MACHINE: Dict[str, str] = {}


def machine_block() -> Dict[str, str]:
    """本机指纹。进程内缓存一次：`host_ips()` 会做 `getaddrinfo(gethostname())`，
    在 DNS/NetBIOS 异常时会阻塞数秒，而这条路径挂在 claim/route 上 —— 崩溃能被
    try 住，**慢**不能。"""
    if _MACHINE:
        return dict(_MACHINE)
    blk = {
        "host": host_key(),
        "ip": host_ip(),
        "os": platform.system(),
        "os_release": platform.release(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
    }
    _MACHINE.update({k: v for k, v in blk.items() if v})
    return dict(_MACHINE)


# 字段名里的强语义允许带前缀/后缀：`DB_PASSWORD` / `X-Api-Key` / `githubToken` 都是
# 最常见写法，全名锚定（`^…$`）会让它们整段漏判（PR#9 第十轮）。
# 字段名判定走「归一化后包含强键」：`DB_PASSWORD` / `X-Api-Key` / `githubToken` /
# `DBPassword` / `APIToken` / `JWTSecret` / `secrets` / `api_keys` / `passphrase` 都是
# 最常见写法，全名锚定或边界断言都会让它们整段漏判（PR#9 第十轮、agy 第十八轮阻断 7）。
# 裸 `pass` **不在**这里：它按值形态判（`_is_bare_pass_key_name`），否则 `verify.pass` /
# `tests_pass` / `pass_rate` 这类统计字段会被整条销毁。
_STRONG_NAME_RE = re.compile(
    r"(?:password|passwd|passphrase|secret|token|authorization|apikey"
    r"|accesstoken|privatetoken|clientsecret)s?")


def _key_variants(key: str) -> List[str]:
    """字段名的判定变体：原文 / 拼行 / 同形折叠 / 解码（及其组合）。

    字段名同样会被编码或同形字母伪装（`%70assword`、`p\u0410ssword`），只比对原始
    字面量会让它们整段漏判。
    """
    dec, _ = _decode_all(key)
    bases: List[str] = []
    for base in (key, dec):
        flat = re.sub(r"\r?\n\s*", "", base)
        bases.extend([base, flat, base.translate(_CONFUSABLE),
                      flat.translate(_CONFUSABLE)])
    out: List[str] = []
    for b in bases:
        out.append(b)
        # 驼峰也是伪装（`dbPassword`）；而且**折叠之后**才出现的大小写边界同样要切：
        # `db\u0420assword` 折叠成 `dbPassword` 才有边界（PR#9 第十一轮反例）。
        out.append(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", b))
    return out


# 自身元数据白名单：字段名带强键片段但语义是开关/统计，必须原样落盘
# （`hook_route` 的 `route["token_saving_mode"]` 曾被整条隐去，第十八轮 agy 阻断）。
# 强键后面跟这些后缀时是统计/开关字段而不是凭据：`token_count` / `token_saving_mode` /
# `pass_rate`（agy 第十八轮阻断 7）。
_SAFE_KEY_SUFFIXES = frozenset({
    "count", "rate", "mode", "saving", "savings", "limit", "budget", "total",
    "num", "number", "size", "len", "length", "max", "min", "used", "usage",
    "expiry", "expire", "expires", "ttl", "type", "name", "id", "path", "url",
    "enabled", "flag", "threshold", "ratio", "percent", "pct", "stat", "stats",
    "metric", "metrics", "quota", "cost", "price", "score", "level", "tier",
    "version",
})
# 强键**前面**是这些词、且命中文本正是复数 `tokens` 时才是统计字段而不是凭据：
# `max_tokens` / `total_tokens` / `input_tokens` / `prompt_tokens`（agy 第十九轮非阻断观察：
# 末尾复数 `tokens` 无后缀可查）。**只对 `tokens` 生效**：`cached_token` / `used_token` /
# `input_secret` / `max_password` 这类「计数前缀 + 强键」是真凭据字段名（agy 第二十轮阻断 1）。
# `auth` / `access` / `db` 这类前缀一律不放行。
# 命中之后的尾巴是**派生词**时不是凭据语义：`tokenizer` / `tokenized` /
# `secretary` / `secretion` 里的 `token` / `secret` 是另一个英文词的词根，
# 不是键名本体（agy 第二十九轮阻断 3）。这是有界的英语派生后缀表，
# 不是「再放宽一点」：凭据语义的键名（`password` / `api_key` / `secret`）
# 永远不落在这些尾巴上。
_SAFE_KEY_DERIVATIONS = frozenset({
    "izer", "izers", "ize", "ized", "izes", "izing", "ization", "izations",
    "ising", "isation", "isations", "ary", "aries", "ory", "ories",
    "ion", "ions",
})
_SAFE_KEY_PREFIXES = frozenset({
    "max", "min", "total", "avg", "mean", "sum", "num", "count", "input",
    "output", "prompt", "completion", "cached", "used", "remaining", "budget",
    "limit", "daily", "monthly", "estimated", "estimate",
})


def _is_safe_key_tail(tok: str) -> bool:
    """命中之后的尾巴是不是统计/版本/派生词（而不是凭据本体）。

    三类都来自实测误伤（agy 第二十九轮阻断 3）：
      · 统计后缀的复数：`token_counts` / `token_metrics`；
      · 下标与版本尾段：`max_tokens[0]` / `max_tokens_v2`；
      · 英文派生词：`tokenizer` / `secretary` / `secretion`。
    空尾巴（强键就是键名末尾或整名）不算豁免。
    """
    if not tok:
        return False
    if tok in _SAFE_KEY_SUFFIXES or tok in _SAFE_KEY_DERIVATIONS:
        return True
    if tok.endswith("s") and tok[:-1] in _SAFE_KEY_SUFFIXES:
        return True
    return False


def _key_occurrence_exempt(joined: str, spans, start: int, end: int,
                            hit_text: str = "") -> bool:
    """`joined` 里 `[start, end)` 这一处强键命中是不是统计字段（可豁免）。

    豁免必须落在**完整词**上：`token_identity` 的 `identity` 不是 `id`；`token_id_secret`
    里 `token` 被 `id` 豁免后，后面的 `secret` 仍要单独判（agy 第十九轮阻断 2）。
    前缀豁免**只对复数 `tokens` 生效**（`max_tokens` / `total_tokens` / `maxtokens`）；
    单数 `token` 与其它强键一律不放行——`cached_token` / `used_token` / `input_secret` /
    `max_password` 这类「计数前缀 + 强键」是真凭据字段名（agy 第二十轮阻断 1）。
    """
    pre = ""
    post = ""
    prev_tok = ""
    next_tok = ""
    for ts, te in spans:
        if ts <= start < te:
            pre = joined[ts:start]
        if ts < end <= te:
            post = joined[end:te]
        if te <= start:
            prev_tok = joined[ts:te]
        if ts >= end and not next_tok:
            next_tok = joined[ts:te]
    # 尾巴不安全**不等于**这个键名就是凭据：`max_tokens[0]` 的尾巴是下标 `0`、
    # `prompt_tokens_cached` 的尾巴是 `cached`，它们靠下面「`tokens` + 安全前缀」那条
    # 豁免（agy 第二十九轮阻断 3）。所以这里只能「命中就豁免」，不能命中就返回 False——
    # 提前 return 会让前缀规则永远不可达（原来 `max_tokens[0]` 就是这样被误隐的）。
    if post and _is_safe_key_tail(post):
        return True
    if next_tok and _is_safe_key_tail(next_tok):
        return True
    if hit_text != "tokens":
        return False
    # 统计前缀豁免只在前面的**每一段**都是统计前缀时成立：`user_max_tokens` /
    # `password_max_tokens` 里 `user`/`password` 不是统计词，整名按凭据判
    # （codex / agy 第三十四、三十七轮；dict 路径与自由文本必须同口径）。
    _pre_toks = [joined[ts:te] for ts, te in spans if te <= start and joined[ts:te]]
    if any(t not in _SAFE_KEY_PREFIXES for t in _pre_toks):
        return False
    if pre:
        return pre in _SAFE_KEY_PREFIXES
    if prev_tok:
        return prev_tok in _SAFE_KEY_PREFIXES
    return False
# 自身元数据白名单：字段名带强键片段但语义是开关/统计，必须原样落盘
# （`hook_route` 的 `route["token_saving_mode"]`，第十八轮 agy 阻断）。
# 统计/配置类字段名：强键词面命中但不是凭据（`ts2` / `max_tokens` 这类）。
_SAFE_KEY_NAMES = frozenset({"tokensavingmode", "maxtokens"})


def _norm_key(v: str) -> str:
    """字段名归一化：小写、非字母数字压成 `_`、去掉首尾 `_`。"""
    return re.sub(r"[^a-z0-9]+", "_", str(v or "").lower()).strip("_")


@lru_cache(maxsize=8192)
def _is_sensitive_key_name(key: Any) -> bool:
    """字段名本身是不是**强**凭据语义（`password` / `api_key` / `token` …）。

    逐处命中判：**任何一处**强键命中不能被统计后缀/前缀豁免，就整条隐去。只查首处命中
    会让 `token_id_secret` 被 `id` 豁免后整条放行（agy 第十九轮阻断 2）。
    整名里出现**两处以上**强键命中时一律判敏感：前后两处命中会被各自的统计词互相豁免
    （`token_count_secret` / `token_limit_secret` / `token_used_password`），夹心词
    正是这样把真凭据字段名整条放行的（agy 第二十轮阻断 1）。
    """
    if not isinstance(key, str):
        return False
    # 安全名单只按**原始键名**判一次：变体会剥掉前缀（`user_max_tokens` → `max_tokens`），
    # 拿变体去查名单会把真字段名整条放行（codex 第三十四/三十七轮、agy 第三十四轮）。
    _orig_flat = _norm_key(key).replace("_", "")
    if _orig_flat in _SAFE_KEY_NAMES:
        return False
    for v in _key_variants(key):
        norm = _norm_key(v)
        if not norm:
            continue
        joined = norm.replace("_", "")
        _raw_low = re.sub(r"[^a-z0-9]", "", str(v).lower())
        _alnum_pos = [i for i, ch in enumerate(str(v).lower()) if ch.isalnum()]
        for _safe in _SAFE_KEY_NAMES:
            # 回扫/拼行会把前导片段吸进键名（`%3Bmax_tokens` → `3Bmax_tokens`、
            # `'x'*65 + 'max_tokens'` → `x…max_tokens`）：键名本体仍是统计字段，按安全处理。
            # 但真字段名（`user_max_tokens` / `password_max_tokens`）前面紧跟 `_`/`-`，
            # 必须仍按敏感判（agy 第三十三轮阻断 4）。
            if not (len(joined) > len(_safe) and joined.endswith(_safe)):
                continue
            _cut = len(_alnum_pos) - len(_safe)
            if _cut <= 0:
                continue
            _prev = str(v)[_alnum_pos[_cut] - 1] if _alnum_pos[_cut] > 0 else ""
            if _prev in "_-":
                continue
            return False
        spans = []
        pos = 0
        for t in norm.split("_"):
            if t:
                spans.append((pos, pos + len(t)))
                pos += len(t)
        hits = list(_STRONG_NAME_RE.finditer(joined))
        if not hits:
            continue
        if len(hits) > 1:
            return True
        m = hits[0]
        if not _key_occurrence_exempt(joined, spans, m.start(), m.end(), m.group(0)):
            return True
    return False


def _is_bare_pass_key_name(key: Any) -> bool:
    """字段名里有没有**裸** `pass` 词（不含 password/passwd/passphrase）。

    连写前缀也算（`dbpass` / `DBPass` / `mypass`），否则字典路径会漏判（agy 第十九轮
    阻断 3）；`bypass` / `compass` 这类同形词也进来，但一律按**值形态**判，不按名字销毁。
    """
    if not isinstance(key, str):
        return False
    for v in _key_variants(key):
        norm = _norm_key(v)
        for t in norm.split("_"):
            if t and t.endswith("pass"):
                return True
        # 零宽空格插进键名中间时（`db\u200bpa\u200bss`）`_norm_key` 把它压成 `db_pa_ss`，
        # 逐段再也拼不出 `pass`，于是整条按普通字段放行、值不做形状判定（codex 第二十五
        # 轮阻断 2）。去掉全部分隔符再判一次。
        squeezed = norm.replace("_", "")
        # `pass_prod` / `dbpass1` / `pass2` 这类带后缀的键名（agy 第二十五轮阻断 7）。
        if re.search(r"pass[a-z0-9]{0,6}$", squeezed):
            return True
    return False






def _any_secret_shaped(obj: Any) -> bool:
    """值（字符串 / 列表 / 字典）里有没有**像凭据**的叶子。

    裸 `pass` 字段名按值形态判；原来只判 `isinstance(v, str)`，列表值会整条放行
    （agy 第十九轮阻断 3）。
    """
    if isinstance(obj, str):
        # 逐词元判（agy 第二十三轮阻断 1）：整串丢给 `_looks_like_secret_value` 时，
        # `alpha K9mP2xQ8` 里的空白会让它一律返回 False。
        toks = obj.split() or [obj]
        if any(_looks_like_secret_value(t) for t in toks):
            return True
        # 值里带换行时逐词元全会短于门槛，但拼起来是完整凭据
        # （`"K9mP\\` + 换行 + `2xQ8"`，agy 第二十五轮阻断 5）。拼行后再判一次。
        flat = re.sub(r"\s+", "", obj)
        return flat != obj and _looks_like_secret_value(flat)
    if isinstance(obj, dict):
        return any(_any_secret_shaped(v) for v in obj.values())
    if isinstance(obj, (list, tuple, set, frozenset)):
        return any(_any_secret_shaped(v) for v in obj)
    return False


def _redact_tree(obj: Any, limits: Optional[Dict[str, int]] = None,
                 _key: str = "") -> Any:
    """递归遮蔽所有字符串叶子。只遮几个具名字段是不够的：`hook_claim` 会把任务原话
    同时写进 `nm.task_name`，`route`/`verify`/`key_points` 也都是自由文本入口。"""
    limits = limits or {}
    if isinstance(obj, dict):
        # 敏感**字段名**（`{"nm":{"password":"DEMO"}}`）单独判定：键名里没有 `=`，
        # 上面的候选判定看不见它，必须按「字段名即语义」把值整条隐去。
        # **键也要洗**：`nm={"data":{"sk-...":"sk-..."}}` 只遮值会让密钥以键的身份进事件。
        # 替换后可能撞键（两把不同的 key 都变成 `***`），加 `#2` 后缀保证确定性。
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            nk = _redact(str(k), 200) if isinstance(k, str) else k
            if nk == _WHOLE_HIDE:
                nk = "[键名含凭据，已隐去]"
            base, i = nk, 2
            while nk in out:
                nk = "%s#%d" % (base, i)
                i += 1
            if _is_sensitive_key_name(k):
                out[nk] = _WHOLE_HIDE
            elif _is_bare_pass_key_name(k) and _any_secret_shaped(v):
                # 裸 `pass` 字段名按值形态判（与自由文本 `_PASS_KEY_RE` 同口径）：
                # `verify.pass` / `tests_pass` / `pass_rate` 是统计字段，不能按名字销毁。
                out[nk] = _WHOLE_HIDE
            else:
                out[nk] = _redact_tree(v, limits, str(nk))
        return out
    if isinstance(obj, (list, tuple)):
        # 元组也要递归：JSON 序列化会把元组写成数组，不处理就等于明文直达事件文件。
        return [_redact_tree(v, limits, _key) for v in obj]
    if isinstance(obj, str):
        return _redact(obj, limits.get(_key, 0))
    return obj


def _atomic_write(path: Path, text: str) -> bool:
    """先写临时文件再 os.replace —— 崩溃时不会留下半截 JSON。

    失败要留痕：磁盘满 / 只读挂载 / ACL 拒绝都会走这里，静默返回 False 就等于
    「事实源写失败了但没人知道」，与本模块开头承诺的「不做静默黑洞」直接矛盾。
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 唯一临时名：并发写同一目标时，固定 `.tmp` 会互相截断（Windows 上还可能让
        # os.replace 抛共享冲突，视图更新被静默丢弃 —— 那就等于事实在、视图不更新）。
        tmp = path.with_name("%s.%d.%s.tmp" % (path.name, os.getpid(),
                                               uuid.uuid4().hex[:8]))
        # 目标被别的进程/杀软打开时，Windows 的 MoveFileExW 需要删除权，会抛
        # PermissionError —— 尤其在并发 route 时。重试两次即可吃掉绝大多数瞬时占用。
        for attempt in range(3):
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                os.replace(str(tmp), str(path))
                return True
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(0.05)
        return False
    except Exception as e:
        _note_error("atomic_write(%s)" % path.name, e)
        return False


def _registry_lock() -> "_FileLock":
    """注册库级的跨进程锁：追加、轮转、历史清洗共用同一把。

    为什么不能用「按文件」的锁：清洗是「枚举 → 逐文件清洗」，轮转若在枚举之后把
    活跃文件搬进 history，新建的归档不在本轮列表里，这一轮就会以「无需清洗」收尾，
    明文留在归档里（PR#9 第八轮）。全局锁让清洗期间不可能发生追加/轮转。
    """
    return _FileLock(registry_dir() / "events")


def _lock_path(path: Path) -> Path:
    """锁文件放系统临时目录（按目标路径哈希命名），不往私有库里塞 `.lock`。"""
    h = hashlib.sha1(str(Path(path).resolve()).lower().encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / ("autoskills-reg-%s.lock" % h)


class _FileLock:
    """跨进程互斥（Windows `msvcrt` / POSIX `fcntl`），用于事件文件读—改—写。"""

    def __init__(self, path: Path, timeout: float = 5.0) -> None:
        self.path = _lock_path(path)
        self.timeout = timeout
        self._fh = None

    def __enter__(self) -> "_FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+b")
        deadline = time.time() + self.timeout
        while True:
            try:
                self._fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() >= deadline:
                    self._fh.close()
                    self._fh = None
                    raise TimeoutError("registry lock busy: %s" % self.path)
                time.sleep(0.02)

    def __exit__(self, *exc: Any) -> None:
        try:
            if self._fh is not None:
                self._fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            if self._fh is not None:
                self._fh.close()
            self._fh = None


def _append_jsonl(path: Path, obj: Dict[str, Any]) -> bool:
    """单行追加：与历史清洗共用同一把跨进程锁。

    为什么要锁：`_scrub_event_files` 是「读全文件 → 改 → 整文件替换」。追加若不同锁，
    哪怕只落在「复核哈希 → os.replace」这几微秒之间，也会被整文件替换覆盖掉。
    O_APPEND 只保证单行不撕裂，不保证与替换互斥。
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(obj, ensure_ascii=False, sort_keys=False) + "\n"
        with _registry_lock():
            return _append_line_locked(path, line)
    except Exception as e:
        _note_error("append_jsonl(%s)" % path.name, e)
        return False


def _append_line_locked(path: Path, line: str) -> bool:
    """真正的写入（调用方必须已持锁）：补齐半行残片，失败同样要留痕。"""
    try:
        # 上一次崩溃/外部工具可能把文件截成半行。若不管，这一条会**粘在残片后面**，
        # `json.loads` 失败 → 新写入的这条真实事件也一起被跳过：事实源静默丢两条。
        need_nl = False
        try:
            if path.exists() and path.stat().st_size > 0:
                with open(path, "rb") as rf:
                    rf.seek(-1, os.SEEK_END)
                    need_nl = rf.read(1) != b"\n"
        except Exception:
            need_nl = False
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            if need_nl:
                f.write("\n")
                _note_error("append_jsonl(%s)" % path.name,
                            ValueError("事件流尾部是半行，已补换行后追加"))
            f.write(line)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        return True
    except Exception as e:
        _note_error("append_jsonl(%s)" % path.name, e)
        return False


def _split_lf(text: str) -> List[str]:
    """只按 LF 切行。

    `str.splitlines()` 还会在 U+2028 / U+0085 / \x0b 处断行，而它们可以**合法地**
    出现在 JSON 字符串里——用它读事件流会把一条记录拆成两半，两条都解析失败、整条丢失
    （PR#9 第四轮：`{"note":"ordinary\u2028text"}` 在重建与尾部读取里都被丢掉）。
    """
    return [ln for ln in text.split("\n") if ln.strip()]


def _tail_lines(path: Path, limit: int, max_bytes: int = 96 * 1024) -> List[str]:
    """只读文件尾部若干行。事件流会无限增长，任何「全量读」都不能出现在热路径上。"""
    try:
        size = path.stat().st_size
        if size <= 0:
            return []
        block = min(size, max_bytes)
        with open(path, "rb") as f:
            f.seek(size - block)
            data = f.read().decode("utf-8", "replace")
        lines = _split_lf(data)
        if block < size and lines:
            lines = lines[1:]  # 首行可能是被截断的半个 JSON，丢掉
        return lines[-limit:]
    except Exception:
        return []


ROTATE_ENV = "AUTO_SKILLS_REGISTRY_ROTATE_BYTES"
DEFAULT_ROTATE_BYTES = 8 * 1024 * 1024


def _rotate_bytes() -> int:
    try:
        v = int(os.environ.get(ROTATE_ENV, "") or DEFAULT_ROTATE_BYTES)
    except Exception:
        return DEFAULT_ROTATE_BYTES
    return max(0, v)


def _rotate_events_if_needed(pdir: Path, ep: Path) -> None:
    """事件流按体积轮转：把整份文件搬进 `history/<host>/`，**从不删除任何事实**。

    为什么目录名必须是 `history/` 而不是 `archive/`：`.evolution/.gitignore` 里有一条
    无前导斜杠的 `archive/`，它会匹配任意层级的同名目录 —— 轮转出来的事件会被静默
    排除出私有库，等于丢事实。

    读者（`_events_of` / `rebuild` / `flush_push`）统一走 `_event_files()`，会把
    `history/` 一起读进来，所以轮转对「时间线」与「重建」是透明的。
    """
    try:
        limit = _rotate_bytes()
        if limit <= 0 or not ep.exists() or ep.stat().st_size < limit:
            return
        stamp = datetime.now().strftime("%Y%m")
        hist = pdir / "history" / host_key()
        dst = hist / ("events-%s.jsonl" % stamp)
        n = 1
        while dst.exists():          # 同月重复轮转：加序号，绝不覆盖
            n += 1
            dst = hist / ("events-%s-%d.jsonl" % (stamp, n))
        dst.parent.mkdir(parents=True, exist_ok=True)
        # 用 link 而不是 replace：两个进程同时轮转时，replace 会**无条件覆写**目标，
        # 把先归档的那整份历史吃掉；link 遇已存在会抛 FileExistsError，换序号再来。
        # link+unlink 必须与清洗/追加互斥：否则清洗刚替换完的文件会被搬进 history，
        # 未清洗的旧副本留在那里，原路径被重建——凭据仍在磁盘上。
        with _registry_lock():
            linked = False
            for _ in range(50):
                try:
                    os.link(str(ep), str(dst))
                    linked = True
                    break
                except FileExistsError:
                    n += 1
                    dst = hist / ("events-%s-%d.jsonl" % (stamp, n))
            if linked:
                ep.unlink()
    except Exception as e:
        _note_error("rotate_events", e)


def _event_files(pdir: Path) -> List[Path]:
    """本项目的全部事件文件：根目录还在写的 + `history/` 里已轮转的。"""
    out: List[Path] = []
    try:
        out.extend(sorted(pdir.glob("events-*.jsonl")))
        hist = pdir / "history"
        if hist.is_dir():
            out.extend(sorted(hist.glob("*/events-*.jsonl")))
    except Exception:
        pass
    return out


def _host_of_event_file(p: Path) -> str:
    """事件文件属于哪台机器。轮转后的形状是 `history/<host>/events-<stamp>.jsonl`。"""
    if p.parent.parent.name == "history":
        return p.parent.name
    return p.name[len("events-"):-len(".jsonl")]


def _note_error(where: str, exc: BaseException) -> None:
    """失败留痕：写本机 .errors-<host>.log（git 排除），由 --doctor 暴露。"""
    try:
        p = registry_dir() / (".errors-%s.log" % host_key())
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            # 异常文本里常带路径（甚至带令牌的目录名），留痕同样要过脱敏。
            f.write("%s\t%s\t%s: %s\n" % (
                now_iso(), _redact(str(where), 200), type(exc).__name__,
                _redact(str(exc), 300)))
    except Exception:
        pass


def sanitize_slug(text: str, limit: int = 40) -> str:
    """项目名 → 目录名片段。保留中文（Windows/UTF-8 都可用），去掉路径非法字符。"""
    s = _BAD_PATH_CHARS.sub("-", str(text or "").strip())
    s = _SLUG_KEEP.sub("-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-._")
    return s[:limit] or "project"


# --------------------------------------------------------------------------- #
# 开关
# --------------------------------------------------------------------------- #

def _cfg_registry_enabled() -> Optional[bool]:
    """读 .evolution/config.yaml 的 registry.enabled。读不到就返回 None（按默认开）。

    刻意不强依赖 PyYAML：技能链路上跑的可能是不带 yaml 的解释器（已有先例），
    而这里只需要一个布尔量。有 yaml 就用 yaml（更准），没有就走行扫描。
    """
    cfg = EVOLUTION_DIR / "config.yaml"
    if not cfg.exists():
        return None
    try:
        text = cfg.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text) or {}
        node = data.get("registry") if isinstance(data, dict) else None
        if isinstance(node, dict) and "enabled" in node:
            return bool(node.get("enabled"))
        return None
    except Exception:
        pass
    # 行扫描兜底：只认「registry: 段落下缩进的 enabled:」
    in_reg = False
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw.startswith((" ", "\t")):
            in_reg = raw.split(":")[0].strip() == "registry"
            continue
        if in_reg:
            k, _, v = raw.strip().partition(":")
            if k.strip() == "enabled":
                return v.strip().lower() in ("true", "1", "yes", "on")
    return None


def is_enabled() -> bool:
    if os.environ.get(DISABLE_ENV, "").strip() in ("1", "true", "yes", "on"):
        return False
    v = _cfg_registry_enabled()
    return True if v is None else bool(v)


# --------------------------------------------------------------------------- #
# 项目识别（身份 / 名字 / 作用 / 要点）
# --------------------------------------------------------------------------- #

def _scrub_url(url: str) -> str:
    """剥离 URL authority 里的 userinfo：`https://user:token@host/org/repo` → `https://host/org/repo`。

    为什么这一步是**上线前必须**的：登记的是**任意项目**的 git 远端，而
    `git clone https://me:ghp_xxx@github.com/org/repo` 是很常见的形态。这个字段会写进
    `project.json`、每条事件、`profile.md`，然后随 `.evolution/` 推到 GitHub —— 一旦
    带 token 落盘并推送，就等于把凭据写进了 git 历史，只能去轮换。
    `normalize_remote()` 早就剥了（身份键只用归一化值），漏的是**展示字段**。
    scp 形态 `git@host:org/repo` 里的 `git@` 是用户名不是凭据，保留。

    注意用 `[^/\\s]+@` 贪婪到 authority 里**最后一个** `@`：密码本身可能含 `@`
    （`https://u:p@ss@host/x`），只吃到首个 `@` 会把 `ss@host/x` 留成明文。
    """
    s = str(url or "").strip()
    return re.sub(r"(?<=://)[^/\s]+@", "", s)


def _config_candidates(gitdir: Path) -> List[Path]:
    """`.git/config` 的候选位置。worktree 的 `.git` 文件指向 `.git/worktrees/<name>`，
    真正的 config 在它 `commondir` 指的目录下（不在该子目录里）。"""
    out = [gitdir / "config"]
    try:
        cd = gitdir / "commondir"
        if cd.is_file():
            p = Path(cd.read_text(encoding="utf-8", errors="replace").strip())
            if not p.is_absolute():
                p = (gitdir / p).resolve()
            out.append(p / "config")
    except Exception:
        pass
    return out


def _read_git_url(gitdir: Path) -> str:
    """读 `[remote "origin"] url`。要容忍注释行、`url = "..."` 引号形态与 commondir。"""
    for cfg in _config_candidates(gitdir):
        try:
            if not cfg.exists():
                continue
            text = cfg.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        block = re.search(r'\[remote\s+"origin"\](.*?)(?=\n\[|\Z)', text, re.S)
        if not block:
            continue
        for line in block.group(1).splitlines():
            s = line.strip()
            if not s or s.startswith(("#", ";")):
                continue
            k, _, v = s.partition("=")
            if k.strip().lower() != "url":
                continue
            return _scrub_url(v.strip().strip('"').strip("'"))
    return ""


def _git_dir_of(top: Path) -> Optional[Path]:
    g = top / ".git"
    try:
        if g.is_dir():
            return g
        if g.is_file():
            txt = g.read_text(encoding="utf-8", errors="replace").strip()
            if txt.lower().startswith("gitdir:"):
                p = Path(txt.split(":", 1)[1].strip())
                return p if p.is_absolute() else (top / p).resolve()
    except Exception:
        return None
    return None


def normalize_remote(url: str) -> str:
    """把 https / ssh / scp 三种写法归一成 `host/org/repo`，让两台机器的克隆认成同一个项目。"""
    u = str(url or "").strip()
    if not u:
        return ""
    # query / fragment 不属于仓库身份，而且 `?token=...` 会把凭据带进身份键
    # （PR#9 第二轮：`host/o/r.git?token=demo` 直接落进 project.json.repo.normalized）。
    u = u.split("#", 1)[0].split("?", 1)[0]
    u = u.replace("\\", "/")
    m = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://([^/]+)/(.+)$", u)  # scheme://host/path
    if m:
        host, path = m.group(1), m.group(2)
        # `user:token@` 与 `:port` 都不是身份的一部分：
        # https://github.com:443/o/r 与 git@github.com:o/r 必须是同一个项目。
        host = re.sub(r":\d+$", "", host.split("@")[-1])
    else:
        m = re.match(r"^(?:[^@/]+@)?([^:/]+)[:/](.+)$", u)          # git@host:org/repo
        if not m:
            return u.rstrip("/").lower()
        host, path = m.group(1), m.group(2)
    path = re.sub(r"/+", "/", path).strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    return ("%s/%s" % (host, path)).lower()


def _git_probe(path: Path) -> Dict[str, str]:
    """拿 toplevel / branch / head。**两次调用**，别合并。

    合并成一次 `rev-parse --show-toplevel --abbrev-ref HEAD --short HEAD` 有个隐蔽后果：
    仓库已配 origin 但**还没有首个 commit** 时 `--short HEAD` 返回 128，整条命令失败，
    于是连 `--show-toplevel` 也一起丢 —— 身份退化成绝对路径，同一仓库的两个克隆从此
    分裂成两个项目。
    """
    out = {"top": "", "branch": "", "head": ""}
    try:
        p = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           text=True, encoding="utf-8", errors="replace", timeout=2.5)
        if p.returncode == 0:
            lines = [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()]
            if lines:
                out["top"] = lines[0]
    except Exception:
        pass
    try:
        p = subprocess.run(["git", "-C", str(path), "rev-parse",
                            "--abbrev-ref", "HEAD", "--short", "HEAD"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           text=True, encoding="utf-8", errors="replace", timeout=2.5)
        if p.returncode == 0:
            lines = [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()]
            if len(lines) > 0:
                out["branch"] = lines[0]
            if len(lines) > 1:
                out["head"] = lines[1]
    except Exception:
        pass
    return out


def _git_remote_via_cli(path: Path) -> str:
    """`_read_git_url` 读不到时再问 git（worktree / 特殊配置）。只有这条兜底路径
    才多起一个子进程——热路径上它几乎不会走到。"""
    try:
        p = subprocess.run(["git", "-C", str(path), "config", "--get", "remote.origin.url"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           text=True, encoding="utf-8", errors="replace", timeout=2.5)
        if p.returncode == 0:
            return _scrub_url((p.stdout or "").strip())
    except Exception:
        pass
    return ""


def _read_text_head(path: Path, limit: int = 8192) -> str:
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except Exception:
        return ""


def _guess_from_readme(top: Path) -> Tuple[str, str, List[str]]:
    """从 README 里取：名字（首个标题）、一句话作用、要点（子标题）。读不到就返回空。"""
    name, purpose, points = "", "", []
    for cand in ("README.md", "README.MD", "readme.md", "README.rst", "README.txt"):
        f = top / cand
        if not f.exists():
            continue
        text = _read_text_head(f)
        if not text:
            continue
        lines = text.splitlines()
        buf: List[str] = []
        for ln in lines:
            s = ln.strip()
            if s.startswith("#"):
                title = s.lstrip("#").strip()
                if not name:
                    name = title
                elif title and len(points) < 5 and len(title) <= 60:
                    points.append(title)
                buf = []
                continue
            if s and not s.startswith(("![", "[!", "<", "|", "```", "---", "===", ">")):
                if not purpose and len(s) > 8:
                    purpose = s
        break
    if purpose:
        purpose = re.sub(r"\s+", " ", purpose).strip()[:200]
    return name, purpose, points


def _guess_from_manifest(top: Path) -> Tuple[str, str]:
    """package.json / pyproject.toml / Cargo.toml / go.mod 里的名字与描述。"""
    for fn, pat_name, pat_desc in (
        ("package.json", r'"name"\s*:\s*"([^"]+)"', r'"description"\s*:\s*"([^"]*)"'),
        ("composer.json", r'"name"\s*:\s*"([^"]+)"', r'"description"\s*:\s*"([^"]*)"'),
        ("pyproject.toml", r'^\s*name\s*=\s*"([^"]+)"', r'^\s*description\s*=\s*"([^"]*)"'),
        ("Cargo.toml", r'^\s*name\s*=\s*"([^"]+)"', r'^\s*description\s*=\s*"([^"]*)"'),
        ("go.mod", r"^module\s+(\S+)", None),
    ):
        f = top / fn
        if not f.exists():
            continue
        text = _read_text_head(f)
        if not text:
            continue
        nm = re.search(pat_name, text, re.M)
        de = re.search(pat_desc, text, re.M) if pat_desc else None
        name = nm.group(1).strip() if nm else ""
        desc = de.group(1).strip() if de else ""
        if name or desc:
            return name, desc[:200]
    return "", ""


def detect_project(project_dir: Optional[str] = None) -> Dict[str, Any]:
    """把一个目录解析成登记用的项目事实（不写盘）。任何异常都不外抛。"""
    try:
        p = Path(project_dir or os.getcwd()).expanduser()
        try:
            p = p.resolve()
        except Exception:
            pass
    except Exception:
        p = Path.cwd()

    info: Dict[str, Any] = {
        "path": str(p),
        "top": str(p),
        "remote": "",
        "branch": "",
        "head": "",
        "name": "",
        "purpose": "",
        "key_points": [],
        "slug_source": "",
    }
    g = _git_probe(p)
    top = Path(g["top"]) if g.get("top") else p
    info["top"] = str(top)
    info["branch"] = g.get("branch", "")
    info["head"] = g.get("head", "")

    gd = _git_dir_of(top)
    if gd is not None:
        url = _read_git_url(gd)
        if not url:
            # worktree / 特殊引号与注释形态下，文件解析可能拿不到；再问一次 git。
            url = _git_remote_via_cli(top)
        if url:
            info["remote"] = _scrub_url(url)
            info["remote_normalized"] = normalize_remote(url)

    rd_name, rd_purpose, rd_points = _guess_from_readme(top)
    mf_name, mf_desc = _guess_from_manifest(top)

    # 名字优先级：清单文件（最权威）→ README 标题 → 远端仓库名 → 目录名
    remote_repo = ""
    if info.get("remote_normalized"):
        remote_repo = info["remote_normalized"].rstrip("/").split("/")[-1]
    info["name"] = _redact(mf_name or rd_name or remote_repo or top.name, 120)
    info["purpose"] = _redact(mf_desc or rd_purpose, 200)
    info["key_points"] = [_redact(x, 120) for x in rd_points if x != info["name"]][:5]
    info["slug_source"] = top.name or info["name"]
    return info


def identity_of(info: Dict[str, Any]) -> str:
    """身份键：有 git 远端就按仓库（跨机合并），否则按绝对路径（本机唯一）。"""
    norm = (info.get("remote_normalized") or "").strip()
    if norm:
        return "git:" + norm
    return "path:" + str(info.get("top") or info.get("path") or "").lower()


def pid_of(identity: str) -> Tuple[str, str]:
    """返回 (pid, shard)。pid 只由身份派生，**刻意不含项目名**。

    为什么名字不能进 pid：项目名是「不同 Agent 的叫法」——同一个人今天叫 shop-app、
    明天叫「点餐系统」；把名字编进 pid，同一个项目就会分裂成两个目录，事件流各写一半，
    正是本功能要消灭的那种状态（回归 `_test_project_registry.py` 的 T8 就是踩这条）。
    可读性交给 profile.md / summary.md / `list` 的 name 列；pid 只负责唯一与稳定。
    """
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()
    return digest[:10], digest[:2]


def slug_of(info: Dict[str, Any], display_name: str = "") -> str:
    """给人看的名字片段（写进 project.json / profile.md，不参与身份计算）。"""
    return sanitize_slug(display_name or info.get("name")
                         or info.get("slug_source") or "project")


def project_dir_of(pid: str, shard: str) -> Path:
    return registry_dir() / "projects" / shard / pid


# --------------------------------------------------------------------------- #
# 核心写入
# --------------------------------------------------------------------------- #

def _project_json_for(pid: str, identity: str, slug: str, info: Dict[str, Any],
                      name: str, purpose: str, purpose_source: str,
                      points: List[str], aliases: List[str],
                      stage: str) -> Dict[str, Any]:
    return {
        "v": SCHEMA_VERSION,
        "pid": pid,
        "identity": _redact(identity, 400),
        "slug": _redact(slug, 120),
        "names": [name] if name else [],
        "aliases": aliases,
        "purpose": purpose,
        "purpose_source": purpose_source,
        "key_points": points,
        "paths": [_redact(str(info.get("path") or ""), 400)],
        "tops": [_redact(str(info.get("top") or ""), 400)],
        "hosts": [host_key()],
        "repo": {
            # 调用方直接传 project= 时这两个字段是自由文本入口，必须在这里洗
            # （PR#9 第三轮：`remote_normalized` 带 `?token=` 时原样进了快照）。
            "remote": _redact(str(info.get("remote") or ""), 400),
            "normalized": _redact(str(info.get("remote_normalized") or ""), 400),
        },
        "created_at": now_iso(),
        "created_by": {"host": host_key(), "stage": stage},
    }


def _merge_fill_project_json(path: Path, info: Dict[str, Any], name: str,
                             purpose: str, purpose_source: str,
                             points: Iterable[str],
                             aliases: Iterable[str]) -> bool:
    """把新观察到的事实并进已存在的 project.json（只增不减；冲突可被 --rebuild 覆盖）。

    返回「是否真的有改动」并**只在该写的时候写盘**。理由有两个，缺一不可：
      1. 热路径：每次 route/claim/done 都重写一份 JSON，等于给 git 制造大量无意义 diff，
         也让多端合并更容易撞上同一个文件；
      2. 语义：事件流才是事实，project.json 只是首次见到时的快照——没有新事实就不该变。
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("project.json 不是对象")
    except Exception as e:
        # 解析失败最常见的来源是**多机 git 合并冲突**（project.json 是唯一被多机同写的
        # 文件）。留着它只会让后续每次事件都静默 return False，而 profile.md 仍从事件流
        # 正常渲染 → 看起来一切正常。改名让下一次事件重建，同时把坏档留作证据。
        try:
            path.rename(path.with_name(path.name + ".broken-%s" % host_key()))
        except Exception:
            pass
        _note_error("merge_fill(%s)" % path.name, e)
        return False

    changed = {"hit": False}
    # 读入的历史快照可能仍是旧版明文：先按同一规则清洗，清洗本身有变化就算「有改动」，
    # 否则这次合并会静默把旧明文原样写回去（PR#9 第二轮第 5 条）。
    _pre = json.dumps(data, ensure_ascii=False, sort_keys=True)
    data = _sanitize_project_fields(data)
    if json.dumps(data, ensure_ascii=False, sort_keys=True) != _pre:
        changed["hit"] = True

    def _union(key: str, values: Iterable[str]) -> None:
        cur = data.get(key)
        cur = list(cur) if isinstance(cur, list) else []
        for v in values:
            v = str(v or "").strip()
            if v and v not in cur:
                cur.append(v)
                changed["hit"] = True
        data[key] = cur

    if name:
        _union("names", [name])
    _union("aliases", aliases)
    # 手工填写的作用优先于自动推导；自动推导的值可以被后来的自动推导覆盖
    # （启发式改好了要能生效，否则脏值会永久留着 —— 首版就踩了这条）。
    if purpose:
        prev_src = str(data.get("purpose_source") or "")
        # manual → manual 也要允许更新：否则第一次写错就永久改不掉，
        # `event --purpose "新描述"` 会静默无效。
        if purpose_source == "manual" and (prev_src != "manual"
                                          or data.get("purpose") != purpose):
            data["purpose"] = purpose
            data["purpose_source"] = "manual"
            changed["hit"] = True
        elif not data.get("purpose") or (prev_src == "auto" and purpose_source == "auto"
                                         and data.get("purpose") != purpose):
            data["purpose"] = purpose
            data["purpose_source"] = purpose_source or "auto"
            changed["hit"] = True
    if points:
        _union("key_points", points)
        data["key_points"] = _dedupe_points(data.get("key_points") or [])
    _union("paths", [_redact(str(info.get("path") or ""), 400)])
    _union("tops", [_redact(str(info.get("top") or ""), 400)])
    _union("hosts", [host_key()])
    repo = data.get("repo") if isinstance(data.get("repo"), dict) else {}
    if info.get("remote") and not repo.get("remote"):
        repo["remote"] = _redact(str(info["remote"]), 400)
        changed["hit"] = True
    if info.get("remote_normalized") and not repo.get("normalized"):
        repo["normalized"] = _redact(str(info["remote_normalized"]), 400)
        changed["hit"] = True
    if repo:
        data["repo"] = repo
    if not changed["hit"]:
        return False
    return _atomic_write(path, json.dumps(_sanitize_project_fields(data),
                                          ensure_ascii=False, indent=2) + "\n")


def register_event(
    stage: str,
    project_dir: Optional[str] = None,
    *,
    actor: str = "",
    task: str = "",
    note: str = "",
    name: str = "",
    purpose: str = "",
    key_points: Optional[Iterable[str]] = None,
    aliases: Optional[Iterable[str]] = None,
    nm: Optional[Dict[str, Any]] = None,
    route: Optional[Dict[str, Any]] = None,
    verify: Optional[Dict[str, Any]] = None,
    pushed: Optional[Dict[str, Any]] = None,
    result: str = "",
    project: Optional[Dict[str, Any]] = None,
    force_pid: Optional[Tuple[str, str]] = None,
) -> bool:
    """登记一条事件。hot path 只做：解析项目（可能 1 次 git 子进程）+ 追加 1 行 + 两个小文件。"""
    if stage not in STAGES:
        stage = "note"
    if not is_enabled():
        return False
    # 自由文本从入口就截断：`event --note` 是公共入口，没有长度上限时会写出 >96KB 的单行，
    # 而 `_tail_lines` 只读文件尾部 96KB —— 单行超长会把最后一条事件整条丢掉（含 profile
    # 被空事实覆盖）。hook_* 各自截 300 是对的，但公共入口不能指望调用方自觉。
    # 脱敏必须在这里做：project.json / index/*.jsonl / profile.md 都是拿这几个值
    # 直接落盘的，等写事件时（原来在 L1040）才 _redact 已经晚了 —— 明文先进了
    # 私有库，再推上 GitHub。事件脱敏只是补第二道，不能当第一道。
    note = _redact(str(note or ""), 4000)
    purpose = _redact(str(purpose or ""), 400)
    result = _redact(str(result or ""), 400)
    task = _redact(str(task or ""), 400)
    key_points = [_redact(str(x), 2000) for x in (key_points or [])][:12]
    aliases = [_redact(str(x), 120) for x in (aliases or [])][:12]
    try:
        root = registry_dir()
        root.mkdir(parents=True, exist_ok=True)

        info_raw = project if isinstance(project, dict) else detect_project(project_dir)
        # 身份必须用**原始**值派生：`identity_of` 吃的是 remote_normalized / path/top，
        # 这两个一旦被遮成通用占位符，两个不同仓库就会算出同一个 pid 并互相覆盖
        # （codex PR#9 第 4 条阻断项）。脱敏只作用于展示与落盘字段。
        identity = identity_of(info_raw if isinstance(info_raw, dict) else {})
        info = info_raw
        # 调用方传 project= 时，name / purpose / key_points / remote 都是自由文本入口，
        # 会绕过 detect_project 的入口脱敏直接进 project.json、两种索引与 profile.md
        # （codex 第 29 轮点到的独立写入绕行）。先做一份脱敏副本再派生任何东西——
        # 只在 _redact_tree 那一层加强，会让事件文件看着干净，快照与索引仍是原值。
        info = dict(info) if isinstance(info, dict) else {}
        # `slug_source` 会经 sanitize_slug 把 `=` 换成 `-`，之后再也认不出
        # `password=DEMO` 这种形态，所以必须在替换**之前**洗。
        for _k, _lim in (("name", 120), ("purpose", 400), ("remote", 400),
                         ("slug_source", 120)):
            if info.get(_k):
                info[_k] = _redact(str(info[_k]), _lim)
        # slug 是给人看的短名：被整条隐去后不该把占位符本身当 slug，回落成项目名/目录名。
        if info.get("slug_source") == _WHOLE_HIDE:
            info["slug_source"] = ""
        if info.get("key_points"):
            info["key_points"] = [_redact(str(x), 2000)
                                  for x in info["key_points"] if str(x).strip()][:12]
        display_name = _redact((name or info.get("name") or "").strip(), 120)
        if force_pid:
            # 回填/迁移场景：调用方已经知道它是哪个项目，不能再按「路径」重算身份 ——
            # 那条路径可能是另一台机器的（本机不存在 → 会凭空多出一个重复项目）。
            pid, shard = str(force_pid[0]), str(force_pid[1])
            # pid 会直接变成目录名并写进快照与索引：必须是 10 位小写十六进制，
            # 且 shard 就是前两位。否则调用方能把任意文本（含凭据）写进库。
            if not re.fullmatch(r"[0-9a-f]{10}", pid) or shard != pid[:2]:
                _note_error("register_event", ValueError("非法 force_pid"))
                return False
        else:
            pid, shard = pid_of(identity)
        slug = slug_of(info, display_name)
        # 名字被整条隐去时，slug 不该变成占位符的残片（可读性差且难检索），回落成 project。
        if "含凭据" in slug or "含凭据" in display_name:
            slug = "project"
        pdir = project_dir_of(pid, shard)
        first_sight = not pdir.exists()
        pdir.mkdir(parents=True, exist_ok=True)

        pts = [str(x).strip() for x in (key_points or []) if str(x).strip()]
        als = [str(x).strip() for x in (aliases or []) if str(x).strip()]
        # 见过的名字只取「最后一段目录名」。原先用 split("\\")[-1] / split("/")[-1]
        # 两个分支，在 Windows 路径上第二个分支会返回**整条绝对路径**，于是绝对路径被
        # 当成别名写进索引（真实数据里出现过，且每次事件都重复追加一次）。
        _top = str(info.get("top") or info.get("path") or "")
        _base = Path(_top).name if _top else ""
        # 目录名也是别名来源，同样会进别名索引——一样要过脱敏。
        seen_name = [x for x in (display_name, _redact(_base, 120)) if x]

        pj = pdir / "project.json"
        # 注意：`_load_project_json()` 收的是**项目目录**，不是 project.json 路径。
        # 传错会让每次事件都读到空快照 → known 恒空 → 别名索引每个事件重复追加一遍
        # （两份独立评审都独立指到了这个现象，根因就是这一行）。
        prev = _load_project_json(pdir)
        known = set(prev.get("aliases") or []) | set(prev.get("names") or [])
        if first_sight or not pj.exists():
            _atomic_write(pj, json.dumps(
                _project_json_for(pid, identity, slug, info, display_name,
                                  purpose or info.get("purpose", ""),
                                  "manual" if purpose else "auto",
                                  pts or list(info.get("key_points") or []), als, stage),
                ensure_ascii=False, indent=2) + "\n")
        else:
            _merge_fill_project_json(pj, info, display_name,
                                     purpose or info.get("purpose", ""),
                                     "manual" if purpose else "auto",
                                     pts or list(info.get("key_points") or []),
                                     list(als) + seen_name)

        event: Dict[str, Any] = {
            "v": SCHEMA_VERSION,
            "at": now_iso(),
            "stage": stage,
            "pid": pid,
            "path": _redact(str(info.get("path") or ""), 400),
            "top": _redact(str(info.get("top") or ""), 400),
            "machine": machine_block(),
        }
        for key, val in (("actor", actor), ("task", task), ("note", note),
                         ("result", result), ("name", display_name),
                         ("purpose", purpose or info.get("purpose", ""))):
            if val:
                event[key] = val
        # purpose 的来源必须进事实源，不能只写在 project.json 里：
        # 渲染层要靠它判断「这条是手写的还是从 README 自动摘的」。只存快照时，
        # 那份快照一旦被合并冲突/旧版本写坏，手写的值就再也认不出来，自动摘录
        # 立刻反超（本项目的「作用行变残句」就是这么发生的）。事件流才是权威。
        event["purpose_source"] = "manual" if purpose else "auto"
        if pts:
            event["key_points"] = pts
        if als:
            event["aliases"] = als
        if info.get("remote") or info.get("head"):
            event["repo"] = {
                "remote": info.get("remote", ""),
                "normalized": info.get("remote_normalized", ""),
                "branch": info.get("branch", ""),
                "head": info.get("head", ""),
            }
            event["repo"] = {k: v for k, v in event["repo"].items() if v}
        if nm:
            event["nm"] = {k: v for k, v in nm.items() if v not in (None, "", [], {})}
        if route:
            event["route"] = route
        if verify:
            event["verify"] = verify
        if pushed:
            event["pushed"] = pushed
        event = {k: v for k, v in event.items() if v not in (None, "", [], {})}

        # 所有字符串叶子统一遮蔽（含 nm.task_name / key_points / aliases / route / verify）：
        # 只遮 4 个具名字段是不够的 —— `hook_claim` 会把任务原话同时写进 nm.task_name，
        # 那里就成了明文凭据通道。长度上限也在这里给，别让单行撑爆事件流。
        event = _redact_tree(event, _REDACT_LIMITS)

        ep = pdir / ("events-%s.jsonl" % host_key())
        _rotate_events_if_needed(pdir, ep)
        if not _append_jsonl(ep, event):
            # 事实源写失败必须出声：否则接手方看到的时间线缺一段，却以为那段时间没人干活。
            _note_error("append_event(%s)" % stage, OSError("append failed: %s" % ep))
            return False

        # 索引（只增）：新项目或新别名才写，避免每次调用都动索引文件
        idx = root / "index"
        # `not prev` 兜住「目录已建、事件还没写成功」的中间态（上次崩在 mkdir 之后）：
        # 那种情况 first_sight 已是 False，若只看 first_sight，这个项目**永远进不了索引**，
        # `list` 从此看不到它。
        if first_sight or not prev or not (idx / ("projects-%s.jsonl" % host_key())).exists():
            _append_jsonl(idx / ("projects-%s.jsonl" % host_key()),
                          {"at": event["at"], "pid": pid, "shard": shard,
                           "path": _redact(str(info.get("path") or ""), 400),
                           "name": display_name})
        for a in [x for x in dict.fromkeys(list(als) + seen_name) if x and x not in known]:
            known.add(a)   # 同一批里的重复也要挡住，否则一次事件写下两行同样的别名
            _append_jsonl(idx / ("aliases-%s.jsonl" % host_key()),
                          {"at": event["at"], "pid": pid, "alias": a,
                           "alias_norm": a.lower()})

        # 本机档案：每机只写自己那份，不会被别人并发写
        _touch_host(root, info)

        if first_sight or stage in _PROFILE_STAGES:
            _atomic_write(pdir / "profile.md", render_profile(pid, pdir))
        return True
    except (KeyboardInterrupt, SystemExit):
        # 中断不该被"登记失败"吞掉：CLI 批量调用时那会把 Ctrl-C 变成 exit 1 并延迟一拍。
        raise
    except BaseException as e:  # noqa: BLE001 —— 登记失败绝不能打断主流程
        try:
            _note_error("register_event(%s)" % stage, e)
        except Exception:
            pass
        return False


def _touch_host(root: Path, info: Dict[str, Any]) -> None:
    hp = root / "hosts" / ("%s.json" % host_key())
    data: Dict[str, Any] = {}
    try:
        if hp.exists():
            data = json.loads(hp.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                data = {}
    except Exception:
        data = {}
    # 每次 route 都重写这份 JSON，等于每次技能调用都给私有库造一份 diff；
    # last_seen 精确到小时已经足够回答「这台机器还在不在」。
    try:
        _prev = datetime.fromisoformat(str(data.get("last_seen") or ""))
        if (datetime.now().astimezone() - _prev).total_seconds() < 3600:
            return
    except Exception:
        pass
    m = machine_block()
    data.setdefault("first_seen", now_iso())
    data["last_seen"] = now_iso()
    data.update(m)
    alembic = data.get("clients")
    alembic = alembic if isinstance(alembic, list) else []
    for a in ("auto_router", "nm_register"):
        if a not in alembic:
            alembic.append(a)
    data["clients"] = alembic
    data.setdefault("registry_root", "")
    data["registry_root"] = str(root)
    _atomic_write(hp, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------- #
# 渲染（profile.md 是「接手入口」，所以它必须能独立看懂）
# --------------------------------------------------------------------------- #

def _all_lines(path: Path) -> List[str]:
    """整文件读（只给 rebuild / show 这类显式、低频的命令用）。

    `_tail_lines` 的 96KB/尾部窗口是**热路径**的省法；一旦用它做「重建」，就等于
    宣称「事件流是唯一事实源」却只从最后 200 条恢复事实——超过 200 条的老名字、
    老路径、首条时间会凭空消失。
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return _split_lf(f.read())
    except Exception:
        return []


def _events_of(pdir: Path, limit: int = 200, full: bool = False) -> List[Dict[str, Any]]:
    recs: List[Dict[str, Any]] = []
    try:
        for p in _event_files(pdir):
            lines = _all_lines(p) if full else _tail_lines(p, limit)
            for ln in lines:
                try:
                    r = json.loads(ln)
                except Exception:
                    continue
                if isinstance(r, dict):
                    # 事件行是历史事实，磁盘上可能仍是旧版明文；读出来用于
                    # 渲染/重建之前先过一遍脱敏，派生视图才不会是脏的。
                    recs.append(_redact_tree(r, _REDACT_LIMITS))
    except Exception:
        pass
    recs.sort(key=lambda r: _ts_key(r.get("at")))
    return recs if full else recs[-limit:]


def _load_project_json(pdir: Path) -> Dict[str, Any]:
    try:
        d = json.loads((pdir / "project.json").read_text(encoding="utf-8"))
        return _sanitize_project_fields(d) if isinstance(d, dict) else {}
    except Exception:
        return {}


def _is_cap_len(n: int) -> bool:
    """这个长度像不像「被 cap 截断」的残尾。

    两种缩水都要容忍：截断点落在空白上被 strip 掉几个字符；脱敏把 sk-xxx 换成 ***
    又短一截。所以不是死等 120/400，而是给每个 cap 留一段容差带。
    代价：一条正好 100~120 字符的合法要点，如果恰是另一条更长要点的前缀，
    会被当成截断副本合并掉（极罕见，且内容没丢，只是少了重复那条）。
    """
    return (100 <= n <= 120) or (380 <= n <= 400) or (1980 <= n <= 2000)


def _dedupe_points(values) -> List[str]:
    """去掉「截断前缀」形态的重复要点。

    事件流/历史写入时会把字符串叶子截到 120/400 字符，于是同一条长要点可能同时存在
    全量版与截断版；两者内容前缀相同、字面不同，逐字比较的 union 会把它们都留下，
    profile 里就出现两条一模一样的要点。这里保留更长的那条。
    """
    out: List[str] = []
    for v in values:
        v = str(v or "").strip()
        if not v or v in out:
            continue
        # 长度按 strip 后算：截断点正好落在空白上会少 1 个字符，用原始长度判会漏。
        shorter = [q for q in out if _is_cap_len(len(q.strip())) and v.startswith(q.strip())]
        if shorter:
            out = [q for q in out if q not in shorter]
            out.append(v)
            continue
        if any(_is_cap_len(len(v)) and q.startswith(v) for q in out):
            continue
        out.append(v)
    return out


def _merge_facts(pdir: Path, full: bool = False) -> Dict[str, Any]:
    """从事件流 + project.json 汇总出渲染所需的全部事实（事件优先，project.json 兜底）。"""
    pj = _load_project_json(pdir)
    evs = _events_of(pdir, full=full)
    names: List[str] = list(pj.get("names") or [])
    aliases: List[str] = list(pj.get("aliases") or [])
    paths: List[str] = list(pj.get("paths") or [])
    hosts: List[str] = list(pj.get("hosts") or [])
    points: List[str] = _dedupe_points(pj.get("key_points") or [])
    purpose = str(pj.get("purpose") or "")
    # 手工写的 purpose（purpose_source=manual）必须压过事件里自动抓取的那条。
    # register_event 写 project.json 时已经用同一判据护住了 manual，但「渲染」这一层
    # 原来只看「最后一条非空 purpose 胜出」——而 route/claim/done 每轮都会带一条从
    # README/SKILL 摘出来的 auto purpose，于是用户写的一句话被摘录片段盖掉，且摘录
    # 常停在「……往往面临严重混乱：」这种没写完的冒号上（实测 106 字符截断）。
    manual_purpose = purpose if str(pj.get("purpose_source") or "") == "manual" else ""
    identity_hint = ""
    latest_purpose = ""
    stages: Dict[str, int] = {}
    last_push: Dict[str, Any] = {}
    last_nm: Dict[str, Any] = {}
    first_at = last_at = ""

    for e in evs:
        st = str(e.get("stage") or "")
        if st:
            stages[st] = stages.get(st, 0) + 1
        at = str(e.get("at") or "")
        if at:
            first_at = first_at or at
            last_at = at
        # identity 也要能从事件流恢复：project.json 被合并冲突写坏时，否则会退化成
        # 「按本机路径算身份」——同一仓库在两台机器上就再也不会合并到同一个 pid。
        if not identity_hint:
            norm = str(((e.get("repo") or {}).get("normalized")) or "")
            if norm:
                identity_hint = "git:" + norm
            elif e.get("top"):
                identity_hint = "path:" + str(e["top"]).lower()
        if e.get("purpose"):
            latest_purpose = str(e["purpose"])   # 最后一条非空 purpose 胜出
            if str(e.get("purpose_source") or "") == "manual":
                # 事件自己记着「这条是手写的」，所以手工作用能从事实源恢复 ——
                # 不依赖 project.json 里的这一位（那份快照会被合并冲突/旧版本写坏）。
                manual_purpose = latest_purpose
        for k, sink in (("name", names), ("aliases", aliases)):
            v = e.get(k)
            if isinstance(v, str) and v and v not in sink:
                sink.append(v)
            elif isinstance(v, list):
                for x in v:
                    if x and x not in sink:
                        sink.append(x)
        if e.get("path") and e["path"] not in paths:
            # 分发快照（.dist/snapshot）与私有库自身不是"项目的路径"：它们只是同一份
            # 内容经 junction 被别的 cwd 访问时被记下来的别名，收进 profile 的
            # 「其他路径」会让接手方以为存在第二个真实目录（复查实测踩到过）。
            _p = str(e["path"]).replace("/", "\\").lower()
            if "\\.dist\\" not in _p and ".dist\\snapshot" not in _p:
                paths.append(e["path"])
        h = (e.get("machine") or {}).get("host")
        if h and h not in hosts:
            hosts.append(h)
        for x in (e.get("key_points") or []):
            # 截断副本的归并只认 _dedupe_points 一处：这里再抄一份判据，
            # 改了一处忘了另一处，重复条目就会重新长回来。
            if isinstance(x, str) and x.strip():
                points = _dedupe_points(points + [x.strip()])
        if not purpose and e.get("purpose"):
            purpose = str(e["purpose"])
        if e.get("pushed"):
            last_push = dict(e["pushed"])
            last_push["at"] = at
        if e.get("nm"):
            last_nm = dict(e["nm"])
            last_nm["at"] = at

    return {
        "pj": pj, "events": evs, "names": names, "aliases": aliases,
        # 这里再滤一次 .dist：路径既来自事件（上面已滤）也来自 project.json 的旧快照，
        # 只在事件侧滤，历史脏值会一直留在 profile 的「其他路径」里（复查实测）。
        "paths": [p for p in paths
                  if ".dist\\" not in str(p).replace("/", "\\").lower()],
        "hosts": hosts, "points": points[:8],
        "purpose": (manual_purpose or latest_purpose or purpose), "identity_hint": identity_hint,
        # 来源一并给出：rebuild 必须能看出「这条是手写的」，否则它按快照里的
        # purpose_source 判非 manual，就会用 detect_project 的摘录把手工作用覆盖掉。
        "purpose_source": ("manual" if manual_purpose
                           else ("auto" if (latest_purpose or purpose) else "")),
        "stages": stages, "first_at": first_at, "last_at": last_at,
        "last_push": last_push, "last_nm": last_nm,
    }


def render_profile(pid: str, pdir: Path, full: bool = False) -> str:
    f = _merge_facts(pdir, full=full)
    top = (f["paths"] or [""])[0]
    display = (f["names"] or [pid])[0]
    lines: List[str] = []
    lines.append("# %s（`%s`）" % (display, pid))
    lines.append("")
    lines.append("> 本文件由 `project_registry.py` 从事件流生成，**改它无效**（重建即覆盖）。"
                 "要补事实请用 `project_registry.py event --note ...`。")
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("| --- | --- |")
    lines.append("| 项目目录 | `%s` |" % (top or "未记录"))
    for extra in f["paths"][1:4]:
        lines.append("| 其他路径 | `%s` |" % extra)
    lines.append("| 身份键 | `%s` |" % (f["pj"].get("identity") or ""))
    repo = (f["pj"].get("repo") or {})
    lines.append("| Git 远端 | `%s` |" % (repo.get("remote") or "无（本地项目）"))
    lines.append("| 作用 | %s |" % (f["purpose"] or "**待补充**（用 event --purpose 写一句）")
                 .replace("|", "\\|"))
    lines.append("| 见过它的机器 | %s |" % (", ".join("`%s`" % h for h in f["hosts"]) or "-"))
    lines.append("| 首次 / 最后 | %s / %s |" % (f["first_at"] or "-", f["last_at"] or "-"))
    lines.append("| 阶段计数 | %s |" % (", ".join("%s×%d" % (k, v)
                                                  for k, v in sorted(f["stages"].items())) or "-"))
    if f["last_push"]:
        lines.append("| 已推送 | `%s` @ `%s`（%s） |" % (
            f["last_push"].get("repo", "?"),
            (f["last_push"].get("commit") or "?")[:12],
            f["last_push"].get("at", "?")))
    else:
        lines.append("| 已推送 | 尚未推送（仅在本地私有库） |")
    if f["last_nm"]:
        lines.append("| 最近认领 | `%s`（%s） |" % (
            f["last_nm"].get("task_id", "?"), f["last_nm"].get("at", "?")))
    lines.append("")
    lines.append("## 核心要点")
    if f["points"]:
        for p in f["points"]:
            lines.append("- %s" % p)
    else:
        lines.append("- （尚未登记；接手时把你读出来的关键点用 `event --stage note --note` 补上）")
    lines.append("")
    lines.append("## 已知叫法（不同 Agent 用哪个名字都能检索到）")
    als = [a for a in f["aliases"] if a not in f["names"]]
    lines.append(("- " + "、".join(als)) if als else "- （暂无别名）")
    lines.append("")
    lines.append("## 阶段时间线（最近 15 条）")
    lines.append("")
    if f["events"]:
        lines.append("| 时间 | 阶段 | 行为者 | 说明 |")
        lines.append("| --- | --- | --- | --- |")
        for e in f["events"][-15:]:
            who = e.get("actor") or (e.get("machine") or {}).get("host", "")
            desc = e.get("note") or e.get("task") or e.get("result") or ""
            if e.get("nm"):
                desc = ("%s %s" % (desc, e["nm"].get("task_id", ""))).strip()
            desc = str(desc).replace("|", "\\|")[:120]
            lines.append("| %s | `%s` | %s | %s |" % (
                e.get("at", ""), e.get("stage", ""), who, desc))
    else:
        lines.append("（无事件）")
    lines.append("")
    lines.append("## 接手步骤（给下一个 Agent）")
    lines.append("")
    lines.append("1. 读上面「阶段时间线」的最后一条 —— 那就是上一轮停下的位置。")
    lines.append("2. 查本仓库的 nm-skills 台账，确认没有别人正在做：")
    lines.append("   `python <skills>/scripts/nm_register.py board --root \"%s\"`" % (top or "."))
    lines.append("3. 有在跑的锁就换任务或等它释放；没有就 `claim` 后开工（会自动记进本文件）。")
    lines.append("4. 发现本文件缺事实（作用/要点/坑）就用 `event --stage note --note` 补，"
                 "别直接改这个文件。")
    lines.append("")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# 检索
# --------------------------------------------------------------------------- #

def _is_link_like(p: Path) -> bool:
    """链接/junction 判定：`is_dir()` 会跟随链接，`resolve()` 也看不出「这一步是链接」。

    `projects/<shard>/<pid>` 若是指向库内祖先（甚至登记库根自身）的 junction，
    `is_dir()` 为真且 `resolve()` 仍落在库内，纯包含性判定会放行 —— 于是 rebuild()
    会顺着它往登记库根写 project.json / profile.md（agy 第 42 轮实测）。
    链接形态的项目目录一律不认。
    """
    try:
        if p.is_symlink():
            return True
        if os.name != "nt":
            return False
        st = os.lstat(str(p))
        tag = getattr(st, "st_reparse_tag", None)
        if tag:
            return tag in (0xA000000C, 0xA0000003)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except FileNotFoundError:
        return False
    except OSError:
        return True          # 探测失败时按链接处理（fail-closed，宁可少认一个项目）


def _inside_root(p: Path) -> bool:
    """路径包含性：任何写点都必须落在登记库根目录内。

    为什么需要：`Path.is_dir()` **会跟随符号链接/junction**。若 `projects/<shard>/<pid>`
    是指向库外的链接（同仓库同步到 Linux/macOS 端时符号链接会被真实还原），
    `rebuild` 与 `register_event` 就会通过它写到库外。
    """
    if _is_link_like(p):
        return False
    try:
        return p.resolve().is_relative_to(registry_dir().resolve())
    except Exception:
        return False


def _all_project_dirs() -> List[Path]:
    root = registry_dir() / "projects"
    if not root.exists():
        return []
    return sorted([p for p in root.glob("*/*") if p.is_dir() and _inside_root(p)])


def _read_jsonl_index(pattern: str, max_lines: int = 50000) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    idx = registry_dir() / "index"
    if not idx.exists():
        return out
    for p in sorted(idx.glob(pattern)):
        for ln in _tail_lines(p, max_lines, max_bytes=8 * 1024 * 1024):
            try:
                rec = json.loads(ln)
            except Exception:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def find_projects(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """模糊检索：别名 > 目录名/项目名 > 路径 > 作用。查询本身也被归一化（去符号、小写）。"""
    q = str(query or "").strip().lower()
    if not q:
        return []
    q_compact = re.sub(r"[\s_\-/\\]+", "", q)

    def hit(text: str) -> int:
        t = str(text or "").lower()
        if not t:
            return 0
        tc = re.sub(r"[\s_\-/\\]+", "", t)
        if t == q or tc == q_compact:
            return 100
        if q in t or (q_compact and q_compact in tc):
            return 60
        return 0

    scored: Dict[str, Tuple[int, Dict[str, Any]]] = {}

    # 1) 别名索引（跨机器：index/aliases-*.jsonl）
    for rec in _read_jsonl_index("aliases-*.jsonl"):
        pid = rec.get("pid")
        if not pid:
            continue
        s = hit(rec.get("alias")) or hit(rec.get("alias_norm"))
        if s:
            cur = scored.get(pid)
            if not cur or s > cur[0]:
                scored[pid] = (s, {"pid": pid, "alias": rec.get("alias", "")})

    # 2) 路径/名称索引
    for rec in _read_jsonl_index("projects-*.jsonl"):
        pid = rec.get("pid")
        if not pid:
            continue
        s = max(hit(rec.get("name")), hit(rec.get("path")))
        if s:
            cur = scored.get(pid)
            if not cur or s > cur[0]:
                scored[pid] = (s, {"pid": pid, "alias": rec.get("name", "")})

    # 3) 兜底：索引缺失/过期时直接扫 project.json（有界）
    if len(scored) < limit:
        for pdir in _all_project_dirs()[:5000]:
            pj = _load_project_json(pdir)
            pid = pj.get("pid") or pdir.name
            if pid in scored:
                continue
            s = 0
            for nm in (pj.get("names") or []) + (pj.get("aliases") or []):
                s = max(s, hit(nm))
            for pth in (pj.get("paths") or []) + (pj.get("tops") or []):
                s = max(s, hit(pth))
            s = max(s, hit(pj.get("purpose")))
            if s:
                scored[pid] = (s, {"pid": pid, "alias": ""})

    rows: List[Dict[str, Any]] = []
    for pid, (score, meta) in scored.items():
        pdir = _find_pdir(pid)
        if pdir is None:
            continue
        f = _merge_facts(pdir)
        rows.append({
            "pid": pid,
            "score": score,
            "name": (f["names"] or [pid])[0],
            "matched_alias": meta.get("alias", ""),
            "path": (f["paths"] or [""])[0],
            "purpose": f["purpose"],
            "last_at": f["last_at"],
            "last_stage": (f["events"][-1].get("stage") if f["events"] else ""),
            "profile": str(pdir / "profile.md"),
        })
    rows.sort(key=lambda r: (-r["score"], -_ts_key(r["last_at"]), r["pid"]))
    return rows[:limit]


def _find_pdir(pid: str) -> Optional[Path]:
    # pid 会被 `show --pid` 与跨机同步来的索引当作输入传进来（**不可信输入**）：
    # 校验成纯十六进制 10 位，否则 `glob("*/%s" % pid)` 里的 `..` 会把 pdir 抬到库外。
    if not re.fullmatch(r"[0-9a-f]{10}", str(pid or "")):
        return None
    root = registry_dir() / "projects"
    if not root.exists():
        return None
    for p in root.glob("*/%s" % pid):
        if p.is_dir() and _inside_root(p):
            return p
    return None


def list_projects(limit: int = 30) -> List[Dict[str, Any]]:
    seen: Dict[str, Dict[str, Any]] = {}
    for rec in _read_jsonl_index("projects-*.jsonl"):
        pid = rec.get("pid")
        if not pid:
            continue
        cur = seen.get(pid)
        if not cur or str(rec.get("at", "")) > str(cur.get("at", "")):
            seen[pid] = rec
    rows = []
    for pid, rec in seen.items():
        pdir = _find_pdir(pid)
        if pdir is None:
            continue
        f = _merge_facts(pdir)
        rows.append({
            "pid": pid,
            "name": (f["names"] or [pid])[0],
            "path": (f["paths"] or [""])[0],
            "purpose": f["purpose"],
            "last_at": f["last_at"],
            "stages": f["stages"],
            "profile": str(pdir / "profile.md"),
        })
    rows.sort(key=lambda r: _ts_key(r["last_at"]), reverse=True)
    return rows[:limit] if limit else rows


# --------------------------------------------------------------------------- #
# 维护：重建 / 推送回填 / 体检
# --------------------------------------------------------------------------- #

def _scrub_one_event_file(p: Path) -> Tuple[int, int, bool]:
    """清洗单个事件文件（调用方必须已持锁）。返回 (改动行数, 是否成功)。

    写前再读一遍并比对哈希：期间有任何追加（包括不持锁的外部工具）就放弃替换，
    计为失败——宁可这一轮不清，也不能把并发写入的新事件覆盖掉。
    """
    text = p.read_text(encoding="utf-8", errors="replace")
    before = hashlib.sha1(text.encode("utf-8")).hexdigest()
    # 只按 LF 切：`splitlines()` 会在 U+2028 / U+0085 处断行，把一条记录拆成两半。
    lines = [ln for ln in text.split("\n") if ln != ""]
    out: List[str] = []
    changed = 0
    bad = 0
    for ln in lines:
        try:
            rec = json.loads(ln)
        except Exception:
            out.append(ln)      # 解析不了不猜，但必须计入失败
            bad += 1
            continue
        new = json.dumps(_redact_tree(rec, _REDACT_LIMITS), ensure_ascii=False)
        if new != ln:
            changed += 1
        out.append(new)
    if not changed:
        return 0, bad, True
    body = "\n".join(out) + "\n"
    # 先把清洗结果写进临时文件，再复核原文件哈希，最后一步只剩 os.replace：
    # 「复核 → 替换」的窗口从「写完整份文件」缩到一次 rename。
    tmp = p.with_name("%s.%d.%s.tmp" % (p.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        now = hashlib.sha1(p.read_text(encoding="utf-8", errors="replace")
                           .encode("utf-8")).hexdigest()
        if now != before:
            return 0, bad, False    # 读完之后被追加过 → 放弃，绝不覆盖
        os.replace(str(tmp), str(p))
        return changed, bad, True
    except Exception as e:
        _note_error("scrub(%s)" % p.name, e)
        return 0, bad, False
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


def _scrub_event_files() -> Tuple[int, int]:
    """把历史事件行按同一规则重写，返回 (成功改写的行数, 失败的文件数)。

    事件流是事实源，所以这是**显式迁移**：逐行解析→清洗→重新序列化，解析不了的行
    原样保留但计入失败；每个文件在跨进程锁内完成「读—改—写」，并在写前复核哈希，
    期间被追加就放弃。默认不跑，只有 `rebuild(scrub_events=True)` 才调用。
    """
    rewritten = 0
    failed = 0
    try:
        root = registry_dir()
        # 整段持有全局锁：期间不会再发生追加/轮转，枚举与文件系统保持一致，
        # 一轮即可覆盖全部事件文件（含 history/）。
        with _registry_lock():
            for p in sorted(root.rglob("events-*.jsonl")):
                try:
                    file_changed, bad_lines, ok = _scrub_one_event_file(p)
                except Exception:
                    failed += 1
                    continue
                failed += bad_lines
                if not ok:
                    failed += 1
                    continue
                rewritten += file_changed
    except Exception:
        failed += 1
    return rewritten, failed


def rebuild(scrub_events: bool = False) -> Dict[str, Any]:
    """从事件流重算全部派生物：project.json / profile.md / 索引 / 总览。

    这是「冲突善后」与「事实回填」的唯一入口：任何被 git 合并搞乱的视图，
    跑一次 rebuild 就与事实流对齐。

    `scrub_events=True` 额外把**历史事件行**按同一脱敏规则就地重写（保持行数与顺序、
    坏行原样保留）。默认关闭：事件流是事实源，重写它必须由调用方显式选择。
    """
    root = registry_dir()
    scrubbed, scrub_failed = _scrub_event_files() if scrub_events else (0, 0)
    dirs = _all_project_dirs()
    hosts_seen: Dict[str, Dict[str, Dict[str, Any]]] = {}
    projects: List[Dict[str, Any]] = []

    for pdir in dirs:
        # 重建必须读**全量**事件：`_events_of` 默认只回最后 200 条，用它重建就等于
        # 宣称「事件流是唯一事实源」却只从尾部恢复 —— 超过 200 条的老名字/老路径/
        # 首条时间会凭空消失。
        f = _merge_facts(pdir, full=True)
        pid = f["pj"].get("pid") or pdir.name
        pj = {
            "v": SCHEMA_VERSION,
            "pid": pid,
            "identity": f["pj"].get("identity") or f.get("identity_hint") or "",
            "slug": f["pj"].get("slug") or sanitize_slug((f["names"] or ["project"])[0]),
            "names": f["names"],
            "aliases": [a for a in f["aliases"] if a not in f["names"]],
            "purpose": f["purpose"],
            # 来源跟着**事实源**走，不只看快照：事件流里标了 manual 时，即便
            # project.json 的 purpose_source 被合并冲突/旧版本写坏，也要认回手工作用。
            # 否则下面那段「非 manual 就用 detect_project 重算」会拿 README 摘录
            # 把用户写的一句话覆盖掉（复查实测的退化路径）。
            "purpose_source": (f.get("purpose_source")
                               or f["pj"].get("purpose_source") or "auto"),
            "key_points": f["points"],
            "paths": [p for p in f["paths"] if p],
            "tops": [t for t in (f["pj"].get("tops") or []) if t],
            "hosts": f["hosts"],
            "repo": f["pj"].get("repo") or {},
            "stages": f["stages"],
            "first_at": f["first_at"],
            "last_at": f["last_at"],
            "last_push": f["last_push"],
            "last_nm": f["last_nm"],
        }
        # 派生字段跟着启发式走：README 解析规则改好之后 rebuild 应当把它重算一遍；
        # 手工写的（purpose_source=manual）永不覆盖。否则首版把 `>` 引用块当简介的
        # 脏值会永久留在登记库里（首版实测就踩了）。
        if pj.get("purpose_source") != "manual":
            top = (pj.get("tops") or pj.get("paths") or [""])[0]
            if top and Path(top).is_dir():
                _fresh = detect_project(top)
                if _fresh.get("purpose"):
                    pj["purpose"] = _fresh["purpose"]
                if _fresh.get("key_points"):
                    pj["key_points"] = list(_fresh["key_points"])
        # rebuilt_at 只在内容真的变了才更新：否则每次 rebuild 都产生一份无意义 diff，
        # 与「派生视图不该给跨端私有库添噪音」的初衷冲突。
        _prev_built = ""
        _prev_body: Dict[str, Any] = {}
        try:
            _prev_raw = (pdir / "project.json").read_text(encoding="utf-8")
            _prev_body = json.loads(_prev_raw) or {}
            if isinstance(_prev_body, dict):
                _prev_built = str(_prev_body.pop("rebuilt_at", "") or "")
            else:
                _prev_body = {}
        except Exception:
            _prev_body = {}
        _now_body = {k: v for k, v in pj.items() if k != "rebuilt_at"}
        pj["rebuilt_at"] = _prev_built if (_prev_body and _prev_body == _now_body) else now_iso()
        pj = _sanitize_project_fields(pj)
        _atomic_write(pdir / "project.json", json.dumps(pj, ensure_ascii=False, indent=2) + "\n")
        _atomic_write(pdir / "profile.md", render_profile(pid, pdir, full=True))
        projects.append(pj)

        # 同一项目可能有多个事件文件（根目录在写的 + history/ 已轮转的），
        # 按 pid 去重，否则索引里会出现同一项目的多行。
        for p in _event_files(pdir):
            bucket = hosts_seen.setdefault(_host_of_event_file(p), {})
            bucket[pid] = pj

    # 索引按主机重建：**每台机器只重建自己那份**。
    #
    # 之前会遍历所有 host 并覆写 `index/*-<other_host>.jsonl`，写进去的还是跨机共享的
    # paths[0] 与全量别名 —— 两台机器各跑一次 rebuild，这些文件内容就不同，git 里
    # 必然冲突，正好破坏「一机一文件」这条约束。他机索引由他机自己 rebuild。
    idx = root / "index"
    idx.mkdir(parents=True, exist_ok=True)
    mine = host_key()
    for h, pid_map in hosts_seen.items():
        if h != mine:
            continue
        ev = []
        al = []
        for pid, pj in pid_map.items():
            pdir = _find_pdir(pid)
            if pdir is None:
                continue
            # `at` 取该主机全部事件文件里最新的一条（轮转后根目录文件可能为空）。
            last = ""
            for p in _event_files(pdir):
                if _host_of_event_file(p) != h:
                    continue
                for ln in _tail_lines(p, 1):
                    try:
                        at = str(json.loads(ln).get("at", ""))
                    except Exception:
                        at = ""
                    if _ts_key(at) > _ts_key(last):
                        last = at
            ev.append({"at": last, "pid": pid,
                       "shard": pid[:2],
                       "path": (pj["paths"] or [""])[0], "name": (pj["names"] or [""])[0]})
            for a in list(pj["names"]) + list(pj["aliases"]):
                if a:
                    al.append({"at": last, "pid": pid, "alias": a,
                               "alias_norm": a.lower()})
        _atomic_write(idx / ("projects-%s.jsonl" % h),
                      "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in ev))
        _atomic_write(idx / ("aliases-%s.jsonl" % h),
                      "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in al))

    _atomic_write(idx / "summary.md", render_summary(projects))
    return {"projects": len(projects), "hosts": sorted(hosts_seen.keys()),
            "scrubbed_events": scrubbed, "scrub_failed": scrub_failed}


def render_summary(projects: List[Dict[str, Any]]) -> str:
    lines = ["# 项目登记总览（重建产物）", "",
             "共 **%d** 个项目。查某个项目请用 `project_registry.py find <关键词>`；"
             "接手前先读该项目目录下的 `profile.md`。" % len(projects), ""]
    if not projects:
        lines.append("（登记库为空）")
        return "\n".join(lines) + "\n"
    # 列名必须与取数口径一致：这一列取的是「出现次数最多的阶段」（见下面的
    # sorted(..., -kv[1])），原来标成「最后阶段」会让读者把它当成时间线上的最后一环。
    lines.append("| 项目 | 目录 | 作用 | 阶段(最多) | 最后活跃 |")
    lines.append("| --- | --- | --- | --- | --- |")
    rows = sorted(projects, key=lambda p: _ts_key(p.get("last_at")), reverse=True)
    for pj in rows[:300]:
        # 渲染入口也复用同一清洗：本函数是公开 API，不能假定调用方已经洗过。
        name = _redact(str((pj.get("names") or [pj.get("pid", "")])[0]), 120)
        # 入口兜底：本函数是公开 API，调用方可能直接喂未清洗的 project 字典
        # （`rebuild()` 内部先过 `_sanitize_project_fields` 才安全），`purpose` 同样要过
        # 同一套脱敏，否则凭据会直接渲染进 summary.md（agy 第二十一轮非阻断观察 5）。
        purpose = _shorten(
            _redact(str(pj.get("purpose") or ""), 400).replace("|", "\\|"), 60)
        stages = pj.get("stages") or {}
        last_stage = ""
        if stages:
            last_stage = sorted(stages.items(), key=lambda kv: -kv[1])[0][0]
        # 与 purpose 同理：阶段名也是渲染入口，未清洗的字典里它同样可能是自由文本。
        last_stage = _redact(str(last_stage), 120)
        lines.append("| %s | `%s` | %s | `%s` | %s |" % (
            name, _redact(str((pj.get("paths") or [""])[0]), 400), purpose, last_stage,
            _redact(str(pj.get("last_at", "")), 40)))
    if len(rows) > 300:
        lines.append("")
        lines.append("（仅列最近 300 个，共 %d 个）" % len(rows))
    return "\n".join(lines) + "\n"


def flush_push(repo: str = "", branch: str = "", commit: str = "",
               until: str = "") -> Dict[str, Any]:
    """把「自上次推送水位以来有变动的项目」各补一条 stage=push 事件。

    由 sync_evolution 推送成功后调用。水位存 `.push-<host>.json`（git 排除）：
    它是**每台机器各自的游标**，跨端同步只会互相覆盖。
    """
    root = registry_dir()
    state_p = root / (".push-%s.json" % host_key())
    last_at = ""
    try:
        if state_p.exists():
            last_at = str(json.loads(state_p.read_text(encoding="utf-8")).get("last_at") or "")
    except Exception:
        last_at = ""

    # `until` = 本次推送**暂存完成**的时刻（由 sync_evolution 传入）。只给「暂存之前
    # 就已存在」的事件盖已推送回执：否则 git add 之后并发写进来的事件会被错误地标成
    # 「已推送」——那比漏记更坏，它让云端事实看起来比实际更完整。
    t0 = until or now_iso()
    repo = _redact(_scrub_url(repo), 400)   # URL 自己也可能带 userinfo/query 凭据
    commit = _safe_commit_id(commit)        # 只认 hex，杜绝把任意文本写进回执
    if until:
        try:
            datetime.fromisoformat(str(until))
        except Exception:
            # 水位里存的是时间戳；`until` 是调用方自由文本，必须校验后再落盘，
            # 否则 `flush_push(until="password=DEMO")` 会把凭据写进 .push-*.json。
            return {"pushed_projects": 0, "pids": [], "repo": repo,
                    "commit": commit, "incomplete": True,
                    "error": "invalid until"}
    touched: List[str] = []
    failed = False
    for pdir in _all_project_dirs():
        mine = [p for p in _event_files(pdir) if _host_of_event_file(p) == host_key()]
        if not mine:
            continue
        fresh = False
        for ev_p in mine:
            for ln in _tail_lines(ev_p, 500):
                try:
                    r = json.loads(ln)
                except Exception:
                    continue
                if (_ts_key(r.get("at")) > _ts_key(last_at)
                        and _ts_key(r.get("at")) <= _ts_key(t0)
                        and r.get("stage") != "push"):
                    fresh = True
                    break
            if fresh:
                break
        if not fresh:
            continue
        # 用**已知 pid** 回填，不按历史路径重新识别：paths[0] 可能是另一台机器的路径，
        # 重新识别会 (a) 记到别的项目上，或 (b) 在本机凭空多出一个内容重复的项目目录。
        f = _merge_facts(pdir)
        base = (f["paths"] or [""])[0]
        ok = register_event(
            "push",
            project={"path": base, "top": base, "name": (f["names"] or [""])[0],
                     "purpose": "", "key_points": []},
            force_pid=(pdir.name, pdir.parent.name),
            actor="sync_evolution", result="pushed",
            pushed={"repo": repo, "branch": branch, "commit": commit, "at": t0},
        )
        if ok:
            touched.append(pdir.name)
        else:
            failed = True
    # 有项目回填失败就**不动水位**：否则这一批的推送回执永久丢失，且没有任何信号
    # （profile 会永远停在「尚未推送」，与事实相反）。
    if not failed:
        _atomic_write(state_p, json.dumps({"last_at": t0, "repo": repo, "commit": commit},
                                          ensure_ascii=False, indent=2) + "\n")
    return {"pushed_projects": len(touched), "pids": touched, "repo": repo,
            "commit": commit, "incomplete": failed}


def _gitignore_report(msgs: List[str]) -> bool:
    """私有库 .gitignore 的成对性：该提交的要提交，该排除的要排除。"""
    ok = True
    gi = EVOLUTION_DIR / ".gitignore"
    if not gi.exists():
        msgs.append("[WARN] 找不到 .evolution/.gitignore")
        return ok
    try:
        txt = gi.read_text(encoding="utf-8", errors="replace")
    except Exception:
        txt = ""
    if re.search(r"^registry/\s*$", txt, re.M):
        ok = False
        msgs.append("[FAIL] .evolution/.gitignore 整个忽略了 registry/ —— 登记库不会上云")
    elif "registry/.push-*.json" not in txt:
        msgs.append("[WARN] .gitignore 未排除推送水位 registry/.push-*.json（每机不同，应排除）")
    else:
        msgs.append("gitignore         : 登记库会提交，推送水位已排除")
    return ok


def doctor() -> Tuple[bool, List[str]]:
    """体检：开关/落点/权限/事件与视图是否一致/失败留痕/私有库是否忽略了登记库。"""
    msgs: List[str] = []
    ok = True

    root = registry_dir()
    msgs.append("registry_dir      : %s" % root)
    msgs.append("enabled           : %s" % is_enabled())
    msgs.append("host              : %s" % host_key())
    msgs.append("machine           : %s" % json.dumps(machine_block(), ensure_ascii=False))

    # gitignore 检查必须**先于**「登记库是否已存在」的早退：全新机器上登记库还没建，
    # 而「整个 registry/ 被忽略」这个致命配置错误恰恰最需要在那一刻被发现
    # （早先这里先 return，正好跳过了唯一能抓到它的检查）。
    ok = _gitignore_report(msgs) and ok
    if not root.exists():
        msgs.append("[WARN] 登记库尚未创建（还没有任何事件被写入过）")
        return ok, msgs

    try:
        probe = root / ".doctor-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        msgs.append("writable          : True")
    except Exception as e:
        ok = False
        msgs.append("[FAIL] 登记库不可写: %s" % e)

    dirs = _all_project_dirs()
    msgs.append("projects          : %d" % len(dirs))
    hosts = sorted(p.stem for p in (root / "hosts").glob("*.json")) if (root / "hosts").exists() else []
    msgs.append("hosts             : %s" % (", ".join(hosts) or "-"))

    no_events, stale_profile = 0, 0
    for pdir in dirs:
        if not list(pdir.glob("events-*.jsonl")):
            no_events += 1
        if not (pdir / "profile.md").exists():
            stale_profile += 1
    if no_events:
        ok = False
        msgs.append("[FAIL] %d 个项目目录没有事件流（脏目录，建议 rebuild 后清理）" % no_events)
    if stale_profile:
        ok = False
        msgs.append("[FAIL] %d 个项目缺 profile.md（跑一次 rebuild）" % stale_profile)

    # 视图滞后：route 是高频阶段，不触发落盘渲染，所以 profile.md 落后是正常的；
    # 但落后太多就意味着有人正在读一份过时的时间线（`show` 会重渲，`rebuild` 会全刷）。
    stale_view = 0
    for pdir in dirs:
        prof = pdir / "profile.md"
        evs = sorted(pdir.glob("events-*.jsonl"))
        if not (prof.exists() and evs):
            continue
        try:
            if max(p.stat().st_mtime for p in evs) > prof.stat().st_mtime + 2:
                stale_view += 1
        except Exception:
            pass
    if stale_view:
        msgs.append("[WARN] %d 个项目的 profile.md 落后于事件流（`show` 会重渲，或跑 rebuild）"
                    % stale_view)

    err = root / (".errors-%s.log" % host_key())
    if err.exists():
        n = len(_tail_lines(err, 1000))
        msgs.append("errors(this host) : %d 行 -> %s" % (n, err))
        if n:
            # 有失败就变红：这条日志只增不减，若永远只当信息行打印，长期失败会让
            # 「体检通过」与事实脱钩（本项目已多次踩过「静默失败看起来一切正常」）。
            ok = False
            msgs.append("[FAIL] 本机登记失败 %d 行 -> %s" % (n, err))
            msgs.append("  最近一条: %s" % (_tail_lines(err, 1) or [""])[0][:200])

    # project.json 是唯一被多机同写的文件：git 合并冲突会让它不可解析，此后每次事件
    # 都静默 return False，而 profile.md 仍从事件流正常渲染 —— 看起来一切正常。必须报出来。
    bad_pj: List[str] = []
    idx_pids = {r.get("pid") for r in _read_jsonl_index("projects-*.jsonl")}
    missing_idx: List[str] = []
    for pdir in dirs:
        f = pdir / "project.json"
        if f.exists():
            try:
                json.loads(f.read_text(encoding="utf-8"))
            except Exception as e:
                bad_pj.append("%s(%s)" % (pdir.name, str(e)[:40]))
        if pdir.name not in idx_pids:
            missing_idx.append(pdir.name)
    if bad_pj:
        ok = False
        msgs.append("[FAIL] %d 个项目 project.json 不可解析（git 合并冲突？跑 rebuild）: %s"
                    % (len(bad_pj), bad_pj[:3]))
    if missing_idx:
        ok = False
        msgs.append("[FAIL] %d 个项目不在索引里（list 看不到，跑 rebuild）: %s"
                    % (len(missing_idx), missing_idx[:3]))
    return ok, msgs


# --------------------------------------------------------------------------- #
# 钩子（挂在既有必经路径上，绝不抛出）
# --------------------------------------------------------------------------- #

def hook_route(query: str, plan: Dict[str, Any], actor: str = "auto_router",
               project_dir: Optional[str] = None) -> bool:
    try:
        route = {}
        if isinstance(plan, dict):
            for k in ("task_tier", "tier_reason", "token_saving_mode", "primary_focus",
                      "pipeline", "members", "intent"):
                v = plan.get(k)
                if isinstance(v, list):
                    names = []
                    for item in v[:8]:
                        if isinstance(item, dict):
                            nm = item.get("name") or item.get("skill") or item.get("member")
                            if nm:
                                names.append(str(nm))
                        elif isinstance(item, str):
                            names.append(item)
                    if names:
                        route[k] = names
                elif isinstance(v, bool):
                    # 只收 str 会把开关型字段整条丢掉：`token_saving_mode` 实际是
                    # bool，于是摘要里全是 `mode=-`，事后查不出当时走的是不是省 token 档。
                    route[k] = "true" if v else "false"
                elif isinstance(v, (int, float)):
                    route[k] = str(v)
                elif isinstance(v, str) and v:
                    route[k] = v
        # 只存结构化摘要，不存用户原话。registry/ 整棵树都会推上用户自己的 GitHub
        # 私有库（events / project.json / profile.md 都落盘），而同一件事在
        # skill_usage.py 里只记 query_len —— 两处口径必须一致，否则「账本脱敏、
        # 登记库明文」只是把泄漏挪了个地方（实测 profile.md 里原样躺着三条用户原话）。
        # 需要人读的「这个项目在做什么」由 `event --purpose` 承担，不该由原话承担。
        digest = "route mode=%s tier=%s qlen=%d" % (
            str(route.get("token_saving_mode") or "-")[:24],
            str(route.get("task_tier") or "-")[:24],
            len(str(query or "")),
        )
        return register_event("route", project_dir=project_dir, actor=actor,
                              task=digest, route=route)
    except BaseException as e:  # noqa: BLE001
        try:
            _note_error("hook_route", e)
        except Exception:
            pass
        return False


def hook_claim(root: Any, res: Dict[str, Any], task_name: str, client: str,
               files: str = "", ttl_minutes: int = 0,
               task_id: str = "", project: Optional[Dict[str, Any]] = None) -> bool:
    try:
        nm = {
            "task_id": task_id or (res.get("task_id") if isinstance(res, dict) else "") or "",
            "task_name": task_name,
            "client": client,
            "files": [f.strip() for f in str(files or "").split(",") if f.strip()],
            "ttl_minutes": ttl_minutes or None,
            "status": (res.get("status") if isinstance(res, dict) else "") or "",
            "holder": (res.get("holder") if isinstance(res, dict) else "") or "",
        }
        result = "success" if (isinstance(res, dict) and res.get("success")) else \
                 (str(res.get("status", "")).lower() if isinstance(res, dict) else "failed")
        return register_event("claim", project_dir=str(root), actor=client,
                              task=task_name, nm=nm, result=result, project=project)
    except BaseException as e:  # noqa: BLE001
        try:
            _note_error("hook_claim", e)
        except Exception:
            pass
        return False


def hook_done(root: Any, task_id: str, changes: str, files: str = "",
              skills: str = "", tools: str = "",
              project: Optional[Dict[str, Any]] = None) -> bool:
    try:
        return register_event(
            "done", project_dir=str(root), actor="nm_register", task=task_id,
            result="done", project=project,
            # 先脱敏再截断（agy 第二十六轮阻断 7）：先 `[:300]` 会把跨边界的令牌切成
            # `sk-LEAK1`（不足 8 位）漏过 `_TOKEN_RE`，截断后的半截明文原样落盘。
            nm={"task_id": task_id, "changes": _redact(str(changes), 300),
                "files": [f.strip() for f in str(files or "").split(",") if f.strip()],
                "skills": skills, "tools": tools},
        )
    except BaseException as e:  # noqa: BLE001
        try:
            _note_error("hook_done", e)
        except Exception:
            pass
        return False


def hook_release(root: Any, task_id: str, reason: str = "",
                 result: str = "released",
                 project: Optional[Dict[str, Any]] = None) -> bool:
    try:
        return register_event("release", project_dir=str(root), actor="nm_register",
                              task=task_id, note=reason, result=result,
                              nm={"task_id": task_id}, project=project)
    except BaseException as e:  # noqa: BLE001
        try:
            _note_error("hook_release", e)
        except Exception:
            pass
        return False


# --------------------------------------------------------------------------- #
# 自检（不依赖 pytest；给人与子代理一个「一次跑通」的入口）
# --------------------------------------------------------------------------- #

def selftest() -> int:
    import tempfile
    import shutil

    fails: List[str] = []

    def ck(name: str, cond: bool, detail: str = "") -> None:
        print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                               "" if cond else "   <- %s" % (detail,)))
        if not cond:
            fails.append(name)

    tmp = Path(tempfile.mkdtemp(prefix="registry-selftest-"))
    old_env = os.environ.get(REGISTRY_DIR_ENV)
    old_dis = os.environ.get(DISABLE_ENV)
    os.environ[REGISTRY_DIR_ENV] = str(tmp / "registry")
    os.environ.pop(DISABLE_ENV, None)
    proj = tmp / "demo-project"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "README.md").write_text(
        "# 点餐系统\n\n门店点餐与后厨联动。\n\n## 模块\n\n## 部署\n", encoding="utf-8")

    try:
        print("[1] 首次登记")
        ck("register_event(route) 成功", register_event(
            "route", project_dir=str(proj), actor="selftest", task="初始化"))
        dirs = _all_project_dirs()
        ck("项目目录已创建", len(dirs) == 1, dirs)
        pdir = dirs[0]
        ck("events 有 1 行", len(_tail_lines(pdir / ("events-%s.jsonl" % host_key()), 10)) == 1)
        ck("project.json 已生成", (pdir / "project.json").exists())
        ck("profile.md 已生成", (pdir / "profile.md").exists())
        prof = (pdir / "profile.md").read_text(encoding="utf-8")
        ck("profile 含项目目录", str(proj) in prof)
        ck("profile 含 nm-skills 接手步骤", "nm_register.py board" in prof)
        ck("profile 含 README 推出的作用", "门店点餐" in prof, prof[:200])
        ck("hosts/<host>.json 已生成",
           (tmp / "registry" / "hosts" / ("%s.json" % host_key())).exists())

        print("[2] 追加不改身份")
        ck("register_event(claim) 成功", register_event(
            "claim", project_dir=str(proj), actor="CODE", task="T-1",
            nm={"task_id": "T-1", "files": ["a.py"], "ttl_minutes": 45}, result="success"))
        ck("仍是同一个项目目录", len(_all_project_dirs()) == 1)
        ck("events 有 2 行",
           len(_tail_lines(pdir / ("events-%s.jsonl" % host_key()), 10)) == 2)
        ck("claim 触发 profile 重渲染", "T-1" in (pdir / "profile.md").read_text(encoding="utf-8"))

        print("[3] 别名让不同叫法都能检索")
        ck("登记别名", register_event(
            "note", project_dir=str(proj), actor="selftest",
            note="接手线索", aliases=["点餐", "order-food"]))
        rows = find_projects("点餐")
        ck("按中文别名命中", bool(rows) and rows[0]["path"] == str(proj), rows[:1])
        rows2 = find_projects("order-food")
        ck("按英文别名命中", bool(rows2) and rows2[0]["pid"] == rows[0]["pid"], rows2[:1])
        rows3 = find_projects("demo-project")
        ck("按目录名命中", bool(rows3), rows3[:1])

        print("[4] 重建不丢事实")
        before = _merge_facts(pdir)
        st = rebuild()   # 自检不走 CLI，args 不在作用域；事件清洗是显式迁移，默认关
        ck("rebuild 报 1 个项目", st.get("projects") == 1, st)
        after = _merge_facts(pdir)
        ck("名字与别名集合不变",
           (set(before["names"]) | set(before["aliases"]))
           == (set(after["names"]) | set(after["aliases"])),
           (before["names"], before["aliases"], after["names"], after["aliases"]))
        ck("summary.md 生成", (tmp / "registry" / "index" / "summary.md").exists())
        ck("rebuild 后仍能检索", bool(find_projects("点餐")))

        print("[5] 推送回填（幂等）")
        r1 = flush_push(repo="https://github.com/x/y.git", commit="abc1234", branch="main")
        ck("第一次回填 1 个项目", r1.get("pushed_projects") == 1, r1)
        r2 = flush_push(repo="https://github.com/x/y.git", commit="abc1234", branch="main")
        ck("第二次回填 0（水位生效、不重复记）", r2.get("pushed_projects") == 0, r2)
        prof2 = (pdir / "profile.md").read_text(encoding="utf-8")
        ck("profile 显示已推送仓库", "github.com/x/y" in prof2, prof2[:400])
        ck("profile 显示推送 commit", "abc1234" in prof2)

        print("[6] 开关与失败留痕")
        os.environ[DISABLE_ENV] = "1"
        n_before = len(_tail_lines(pdir / ("events-%s.jsonl" % host_key()), 50))
        ck("停用后不写入", register_event("note", project_dir=str(proj), note="x") is False)
        n_after = len(_tail_lines(pdir / ("events-%s.jsonl" % host_key()), 50))
        ck("事件行数未变", n_before == n_after, (n_before, n_after))
        os.environ.pop(DISABLE_ENV, None)

        ok, msgs = doctor()
        print("[7] doctor")
        for m in msgs:
            print("      " + m)
        ck("doctor 通过", ok, msgs)
    finally:
        if old_env is None:
            os.environ.pop(REGISTRY_DIR_ENV, None)
        else:
            os.environ[REGISTRY_DIR_ENV] = old_env
        if old_dis is None:
            os.environ.pop(DISABLE_ENV, None)
        else:
            os.environ[DISABLE_ENV] = old_dis
        shutil.rmtree(str(tmp), ignore_errors=True)

    print("\nRESULT: %s" % ("PASS" if not fails else "FAIL %s" % fails))
    return 0 if not fails else 1


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="跨 Agent 项目登记库（.evolution/registry/，随私有库上云）")
    sub = ap.add_subparsers(dest="cmd")

    p_ev = sub.add_parser("event", help="登记一条事件")
    p_ev.add_argument("--stage", default="note", choices=sorted(STAGES.keys()))
    p_ev.add_argument("--project", default=None, help="项目目录，默认当前目录")
    p_ev.add_argument("--actor", default="cli")
    p_ev.add_argument("--task", default="")
    p_ev.add_argument("--note", default="")
    p_ev.add_argument("--name", default="", help="模糊项目名（不同 Agent 叫法不同，都记下来）")
    p_ev.add_argument("--purpose", default="", help="一句话作用")
    p_ev.add_argument("--point", action="append", default=[], help="核心要点，可重复")
    p_ev.add_argument("--alias", action="append", default=[], help="别名，可重复")
    p_ev.add_argument("--result", default="")

    p_find = sub.add_parser("find", help="模糊检索项目")
    p_find.add_argument("query")
    p_find.add_argument("--limit", type=int, default=10)
    p_find.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="打印接手摘要（profile.md）")
    p_show.add_argument("--project", default=None)
    p_show.add_argument("--pid", default=None)

    p_list = sub.add_parser("list", help="列出项目")
    p_list.add_argument("--limit", type=int, default=30)
    p_list.add_argument("--json", action="store_true")

    p_rb = sub.add_parser("rebuild", help="从事件流重建全部派生物")
    p_rb.add_argument("--scrub-events", action="store_true",
                      help="同时把历史事件行按脱敏规则就地重写（显式迁移）")
    sub.add_parser("doctor", help="体检")
    sub.add_parser("selftest", help="端到端自检（临时目录，不碰真实登记库）")

    p_push = sub.add_parser("flush-push", help="推送成功后回填 push 事件（由 sync_evolution 调用）")
    p_push.add_argument("--repo", default="")
    p_push.add_argument("--branch", default="")
    p_push.add_argument("--commit", default="")
    p_push.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "event":
        ok = register_event(args.stage, project_dir=args.project, actor=args.actor,
                            task=args.task, note=args.note, name=args.name,
                            purpose=args.purpose, key_points=args.point,
                            aliases=args.alias, result=args.result)
        print("OK" if ok else "SKIP/FAILED（登记库已停用或写入失败，见 --doctor）")
        return 0 if ok else 1

    if args.cmd == "find":
        rows = find_projects(args.query, limit=args.limit)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            if not rows:
                print("未命中：%s" % args.query)
            for r in rows:
                print("- %s  [%s]\n    路径: %s\n    作用: %s\n    最近: %s (%s)\n    摘要: %s" % (
                    r["name"], r["pid"], r["path"], r["purpose"] or "-",
                    r["last_at"] or "-", r["last_stage"] or "-", r["profile"]))
        return 0 if rows else 1

    if args.cmd == "show":
        pdir = None
        if args.pid:
            pdir = _find_pdir(args.pid)
        else:
            info = detect_project(args.project)
            pid, shard = pid_of(identity_of(info))
            pdir = project_dir_of(pid, shard)
        if pdir is None or not pdir.exists():
            print("未登记：%s" % (args.pid or args.project or os.getcwd()))
            return 1
        prof = pdir / "profile.md"
        # 每次 show 都重渲：route 是高频阶段、不触发落盘渲染，读旧文件会让人
        # 看到一条缺了最近调用的事件时间线（第一次实测就撞上了这个）。
        _atomic_write(prof, render_profile(pdir.name, pdir, full=True))
        print(prof.read_text(encoding="utf-8"))
        return 0

    if args.cmd == "list":
        rows = list_projects(limit=args.limit)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for r in rows:
                print("%-10s %-30s %s" % (r["last_at"][:10] or "-", r["name"][:30],
                                          r["path"]))
            print("\n共 %d 条（--limit 可调）" % len(rows))
        return 0

    if args.cmd == "rebuild":
        st = rebuild(scrub_events=getattr(args, "scrub_events", False))
        print(json.dumps(st, ensure_ascii=False))
        return 0

    if args.cmd == "flush-push":
        st = flush_push(repo=args.repo, branch=args.branch, commit=args.commit)
        print(json.dumps(st, ensure_ascii=False) if args.json else
              "已为 %d 个项目补记推送（repo=%s commit=%s）" % (
                  st["pushed_projects"], st["repo"] or "-", st["commit"] or "-"))
        return 0

    if args.cmd == "doctor":
        ok, msgs = doctor()
        for m in msgs:
            print(m)
        print("\nRESULT: %s" % ("PASS" if ok else "FAIL"))
        return 0 if ok else 1

    if args.cmd == "selftest":
        return selftest()

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
