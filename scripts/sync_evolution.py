#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_evolution.py — 用户个人私有进化仓库自动同步与 Git 推送引擎
================================================================
核心功能：
1. 【专属私有隔离 (Zero Leakage)】：
   - 专用于 `.evolution/` 独立私有 Git 仓库；
   - 与公开上游开源库完全隔离，任何个人偏好、私有密钥与动态自安装技能绝不外泄；
2. 【双向同步 (Pull / Push)】：
   - `--pull` 从私有库拉取（多端之间把技能与配置取回来）；
   - 默认动作是把 `.evolution` 的改动提交并 push 上去；
3. 【操作留痕 (Journal)】：
   - 每一次拉取与推送都写进 `.evolution/journal/ops-<主机>.jsonl`（见 op_journal.py），
     否则「昨天到底同步了什么」没有任何地方能回答；
4. 【多渠道通知联动】：
   - 推送完成后可自动通过 Server酱/企微/飞书等向用户微信或移动端发送同步回执。

用法示例：
    # 查看当前私有进化仓库状态与远端配置
    python scripts/sync_evolution.py --status

    # 从私有库拉取（另一台机器推上去的技能/配置）
    python scripts/sync_evolution.py --pull

    # 设置远端私有 Git 仓库地址 (如 git@github.com:yourname/my-private-skills.git)
    python scripts/sync_evolution.py --set-remote "git@github.com:yourname/my-private-skills.git"

    # 执行一键同步与推送
    python scripts/sync_evolution.py -m "feat: add newly installed custom skill"
"""

import os
import re
import sys

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import note_optional_failure
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path:
        _sys.path.insert(0, _here)
    from runtime_io import note_optional_failure
import json
import time
import uuid
import argparse
import urllib.parse
import io
import contextlib
import subprocess
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple

# 对外通知里的脱敏：远端 URL 可能内嵌凭据（https://user:token@host），git 的错误
# 输出也可能回显令牌。通知会经第三方渠道（Server酱 / 企业微信）转发并留存，原样
# 贴出去等于把凭据交给渠道。
#
# 设计（codex 第 8 轮实测后重写）：**先把百分号编码完全收敛，再在解码后的文本上
# 一次性脱敏，并输出同一份文本**。旧实现「边遮边解码、输出半解码结果」会反复出现
# 同一类漏口：`u:p%40A%20B%2540host` 解出空格后 `[^\s]*@` 断在空格，尾巴留成明文；
# `%2522` 的多重编码要三轮才成形，中途每一步都可能把值切成两段。分析与输出用同
# 一份串，才可能同时做到「不泄漏」和「不吞正常文本」。
_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://")
# `key` 单独成项：query 形态规则遇到带引号的值会主动让路给 _redact_kv，
# 而 _redact_kv 只认这张表——漏了 `key` 就等于 `?key="..."` 无人遮蔽（agy 第 11 轮）。
_SENSITIVE_KEYS = (r"(?:password|passwd|secret|token|authorization|api[_-]?key|"
                   r"access_token|private_token|client_secret|key)")
_SENSITIVE_KEY_RE = re.compile(
    r'(?i)(?<![A-Za-z0-9_])(\\*[\"\']?' + _SENSITIVE_KEYS + r'\\*[\"\']?[ \t]*[:=][ \t]*)')

# 令牌形态规则：与编码无关，解码后照样命中。
_TOKEN_RULES = (
    (re.compile(r"(?i)(?<![A-Za-z0-9])(gh[pousr]_[A-Za-z0-9]{4})[A-Za-z0-9]{4,}"), r"\1***"),
    (re.compile(r"(?i)(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{8,}"), "github_pat_***"),
    (re.compile(r"(?i)(?<![A-Za-z0-9])glpat-[A-Za-z0-9_\-]{8,}"), "glpat-***"),
    (re.compile(r"(?i)(?<![A-Za-z0-9])(sk-[A-Za-z0-9_\-]{4})[A-Za-z0-9_\-]{4,}"), r"\1***"),
    (re.compile(r"(?i)(?<![A-Za-z0-9])(xox[abposr]-[A-Za-z0-9\-]{4})[A-Za-z0-9\-]{4,}"), r"\1***"),
    # query 参数形态：值不带引号（带引号的交给 _redact_kv，否则会把闭引号后的
    # 正常文本一起吞掉——codex 第 8 轮实测 `token="closed"tail` 丢了 `tail`）。
    (re.compile(r"(?i)(?<![A-Za-z0-9])((?:access_token|private_token|token|api_key|apikey|"
                r"key|secret|password)=)(?![\"'])[^\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(bearer(?:\s+)[A-Za-z0-9._\-+/=~%]{4})[A-Za-z0-9._\-+/=~%]{4,}"), r"\1***"),
    (re.compile(r"(?im)(identity\s*file[=\s]+).*$"), r"\1***"),
    (re.compile(r"(?im)(load\s+key\s+)[^\r\n]+"), r"\1***"),
)


def _decode_all(text: str, rounds: int = 6) -> str:
    """把百分号编码反复解到稳定（`%2540` → `%40` → `@`）。"""
    cur = text
    for _ in range(rounds):
        if "%" not in cur:
            break
        try:
            nxt = urllib.parse.unquote(cur)
        except Exception:
            break
        if nxt == cur:
            break
        cur = nxt
    return cur


def _url_token_end(text: str, start: int) -> int:
    """URL 记号在解码文本里的右端：空白或成对引号/尖括号/中英标点处截止。"""
    stop = " \t\r\n\"'<>()（）【】[]，。；、"
    i = start
    while i < len(text) and text[i] not in stop:
        i += 1
    return i


def _looks_like_kv_line(line: str) -> bool:
    """这一行像不像「正常的一行键值/说明」，用于终止未闭合引号的续行吞噬。"""
    s = line.strip()
    if not s:
        return True
    return bool(re.match(r"^[A-Za-z_][\w.\-]{0,39}\s*[:=]", s))


def _starts_new_key(line: str) -> bool:
    """这一行是不是以「另一个赋值」开头——是则不能拿它的引号当上一行的闭引号。

    只认敏感键不够：`token: "first\nNEXT="ok"` 里 NEXT 不是敏感键，但它的引号同样
    不能当前一行的闭引号（codex 第 9 轮 HIGH 实测）。
    """
    s = line.strip()
    # 非敏感键的形态同样要认 `:`：`token: "first\nNEXT: "ok"` 里 NEXT 用的是冒号，
    # 只认 `=` 会把它的开引号当成 token 的闭引号，后续行原文泄漏（agy 第 11 轮）。
    return bool(_SENSITIVE_KEY_RE.match(s) or re.match(r"^[A-Za-z_][\w.\-]{0,39}\s*[:=]", s))


# —— 句子里的邮箱：`@` 两边都是散文时，它不是凭据形态 ——
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 只认**句末**标点：顿号与汉字都能被塞进 URL 路径（`a.co/密 汉字X@a.co`），
# 而句号要真出现在凭据中间就罕见得多（codex 第 16 轮 1800 条交叉）。
_CJK_PUNCT_RE = re.compile(r"[\u3002\uff01\uff1f\u2026]")
# 一个「@ 记号」：两侧都是 URL/邮箱里会出现的 ASCII 字符。中文字与中文标点不并入，
# 这样「有问题联系 ops@c.com，处理」里的邮箱不会被中文拖进同一个记号。
_AT_TOKEN_RE = re.compile(r"[A-Za-z0-9._%+\-/:=?&@#~]+@[A-Za-z0-9._%+\-/:=?&@#~]+")
# 邮箱形状：local@domain.tld。userinfo/路径里才有的字符（`/` `:` `=` `?`）都不算。
_EMAIL_TOKEN_RE = re.compile(
    r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$")
_EMAIL_SENTINEL = "\x00"


def _is_email_token(tok: str) -> bool:
    return bool(_EMAIL_TOKEN_RE.match(tok.rstrip(".,;:!?")))


def _prose_email(seg: str, prefix: str) -> bool:
    """这一段里的 `@` 是否只是**句子里的邮箱**（于是这个 URL 没有 userinfo）。

    六道闸缺一不可，方向都是「判不出就按凭据处理、整条隐去」：
      * scheme 之前要有汉字 —— 散文里的 URL 长在句子里；凭据行前面什么都没有。
        这一条让「把中文塞进 URL 路径」的构造结构上就过不去；
      * 只中和**第一个** `@` 记号 —— 同一行还有别的 `@`（`admin/P@ssw0rd`）时它留着
        不动，整条仍隐去；
      * 这个记号必须是**邮箱形状** —— `admin/P@ssw0rd`、`ALPHA@internal/repo` 都不算；
      * 空白之前第一段要像 URL body（含 `.` 或 `/`）—— `https://密 X@a.co` 的第一段
        是凭据本身；
      * 空白之前不含冒号 —— `u:p with space@host` 的冒号是口令段；
      * 空白之后要有**句末**标点 —— 证明这是一句话，而不是塞进路径的一段字。
    """
    if not _CJK_RE.search(prefix):
        return False
    toks = _AT_TOKEN_RE.findall(seg)
    if not toks or not _is_email_token(toks[0]):
        return False
    # 不要求「本行只有这一个 `@`」：`_neutralize_prose_emails` 只中和第一个 `@`，
    # 同行还有别的 `@`（`admin/P@ssw0rd`、`密@主机`）时它留着不动，于是仍然整条隐去。
    # 变异 M4 证实「唯一 @ 记号」这个条件是冗余的（删掉后没有用例变红）。
    head = seg.split("@", 1)[0]
    parts = head.split(None, 1)
    if len(parts) < 2:
        return False
    first, rest = parts[0], parts[1]
    if not ("." in first or "/" in first):
        return False
    if ":" in head:
        return False
    return bool(_CJK_PUNCT_RE.search(rest))


def _neutralize_prose_emails(text: str) -> str:
    """把「句子里的邮箱」的 `@` 换成哨兵；剩下的 `@` 才按凭据形态处理。

    fail-closed 的代价是「自由文本里出现 `@` 就整条隐去」（codex 第 14 轮裁决），
    而中文通知里 `见 https://a/b 这份文档。联系 ops@x.com` 很常见 —— 整条消息会变成
    占位符，人什么都看不到。判定交给 `_prose_email` 的六道闸：任何一条不成立就不中和。

    只处理**同一行**。跨行的邮箱（`见 https://a/b 这份文档。\n联系 ops@x.com`）刻意
    不处理：那要判断「上一行的 URL 与下一行的邮箱属于同一句」，不确定就按凭据处理。
    """
    if "@" not in text:
        return text
    out = []
    i = 0
    while i < len(text):
        m = _SCHEME_RE.search(text, i)
        if not m:
            out.append(text[i:])
            break
        out.append(text[i:m.end()])
        line_end = text.find("\n", m.end())
        if line_end < 0:
            line_end = len(text)
        seg = text[m.end():line_end]
        if "@" in seg and _prose_email(seg, text[i:m.start()]):
            k = seg.index("@")
            out.append(seg[:k] + _EMAIL_SENTINEL + seg[k + 1:])
        else:
            out.append(seg)
        i = line_end
    return "".join(out)


def _hide_url_authority(text: str) -> str:
    """含 `@` 的 URL 整段吞成 `scheme://***`（含解码出来的换行续行）。

    判定用**整行**：解码会把 `%0A` 还原成换行、把 `%2F` 还原成 `/`，于是凭据可能被
    切到下一行或落到「路径」里。整行含 `@` 就吞到行尾；若下一行也含 `@` 且不像
    `key=value`，一并吞掉（那是同一个 URL 被解码换行切开的续行）。
    """
    out = []
    i = 0
    while i < len(text):
        m = _SCHEME_RE.search(text, i)
        if not m:
            out.append(text[i:])
            break
        out.append(text[i:m.end()])
        line_end = text.find("\n", m.end())
        if line_end < 0:
            line_end = len(text)
        seg = text[m.end():line_end]
        if "@" in seg:
            # 首行就含 `@` 也要往下吞：`%0A` 可能把 authority 的尾巴切到后面几行
            # （`u:p@A%0AB%0AC@host`），只吞「也含 @ 的行」会留下中间那段明文。
            # 往下找 authority 的收尾 `@`：`u:p@A%0AB%0AC@host` 里中间那段
            # `B` 不含 @，按「只吞含 @ 的行」会把它留成明文。找不到 `@` 就只吞首行
            # （否则会把后面真正独立的文本一起吞掉）。
            _tail = seg.split("@", 1)[1] if "@" in seg else ""
            _looks_complete = bool(_tail) and bool(re.search(r"[./\\]", _tail))
            cur = line_end
            hops2 = 0
            found = -1
            seen_at = False
            # urlsplit 以**最后一个** `@` 分界，所以不能遇到第一个含 @ 的续行就停；
            # 密码片段里出现 `scheme://` 字样也不算「新 URL 开始」（agy 第 13 轮）。
            while (not _looks_complete) and cur < len(text) and hops2 < 40:
                nxt_end = text.find("\n", cur + 1)
                if nxt_end < 0:
                    nxt_end = len(text)
                nxt = text[cur + 1:nxt_end]
                hops2 += 1
                cur = nxt_end
                if "@" in nxt:
                    seen_at = True
                    found = nxt_end
                    continue
                if seen_at:
                    break
            out.append("***")
            i = found if found >= 0 else line_end
            continue
        # 本行没有 `@`，但后面某行有且不像赋值行：那是 `%0A` 把 URL 切开，
        # 凭据可能被切成**多段**（`u:ALPHA%0ABETA%0AGAMMA@host`，codex 第 11 轮），
        # 只看下一行会让第二段之后留在通知里。向下最多看 6 行，遇到新 scheme 或
        # 像 kv 的行就停（避免把正常内容一起吞掉）。
        # 只有 `scheme://user:pass` 这种带 userinfo 的形态才可能在后面被
        # `%0A` 切断；普通 `https://host/path` 后面出现 `@` 是别的字段里的邮箱
        # （`contact=ops@example.com`，codex 第 13 轮）。
        _has_userinfo = ":" in seg.split("/", 1)[0]
        scan = line_end
        hit_end = -1
        hops = 0
        seen_at2 = False
        while _has_userinfo and scan < len(text) and hops < 40:
            nxt_end = text.find("\n", scan + 1)
            if nxt_end < 0:
                nxt_end = len(text)
            nxt = text[scan + 1:nxt_end] if scan + 1 <= len(text) else ""
            # 不因「看起来像新 scheme」或行数上限提前放弃：密码里可能就含 `http://`
            # 字样，urlsplit 也只认最后一个 `@`（agy 第 13 轮）。
            hops += 1
            scan = nxt_end
            if "@" in nxt:
                seen_at2 = True
                hit_end = nxt_end
                continue
            if seen_at2:
                break
        if hit_end >= 0:
            out.append("***")
            i = hit_end
            continue
        out.append(seg)
        i = line_end
    return "".join(out)


def _redact_kv(text: str) -> str:
    """敏感键的值：闭合引号吃到闭引号、未闭合吃到行尾（含续行）、裸值吃到行尾。

    三条来自 codex 第 9 轮的硬约束：
      * 键名后的空白不许跨行（`token:\nKEEP=ok` 不能把 KEEP 当值吞掉）；
      * 跨行闭引号只允许出现在「不是新键开头」的行上
        （`token: "first\nNEXT="ok"` 里 NEXT 的引号不算闭引号）；
      * 反斜杠转义的闭引号（`{\"token\":\"x\"}`）必须认；
      * 若原文含编码换行（%0A），未闭合值额外吞掉一行 kv——那一行本来就是值的一段。
    """
    out = []
    pos = 0
    for m in _SENSITIVE_KEY_RE.finditer(text):
        if m.start() < pos:
            continue
        out.append(text[pos:m.start()])
        out.append(m.group(1))
        i = m.end()
        while i < len(text) and text[i] in " \t\\":
            i += 1
        quote = text[i] if i < len(text) and text[i] in ('"', "'") else ""
        # 转义形态（`\"token\":\"x\"`）的闭引号也是转义的；普通形态里 `\"`
        # 是值内部的转义引号，不能当闭引号（`token: "a\"b DEMO"` 必须吃完整值）。
        escaped_open = quote and "\\" in text[m.end():i]
        line_end = text.find("\n", i)
        if line_end < 0:
            line_end = len(text)
        if quote:
            j = i + 1
            closed = -1
            while j < len(text):
                ch = text[j]
                if ch == "\\":
                    # 先数连续反斜杠：`\\\"`（3 个）是「转义反斜杠 + 引号」，
                    # 属于值内部形态；只有单个 `\"` 才是转义形态的闭引号（agy 第 11 轮）。
                    _k = 0
                    while j + _k < len(text) and text[j + _k] == "\\":
                        _k += 1
                    if text[j + _k:j + _k + 1] == quote:
                        if escaped_open and _k == 1:
                            closed = j + _k
                            break
                        j += _k + 1
                        continue
                    j += _k
                    continue
                if ch == quote:
                    # 判「这个引号是值的结束还是值内部」。两条都要满足才算闭合：
                    #   1) 紧跟字符是值终止符（`{"token":"x"}`、`token: "x" tail`）；
                    #   2) 本行余下不再出现同种引号 —— 否则说明这个引号是值内部的，
                    #      真正的结束在更后面（`{"token":"A%22%20TAIL"}` 解码后是
                    #      `A" TAIL"`，紧跟空格但后面还有一个引号，codex 第 12 轮 HIGH）。
                    _nx = text[j + 1:j + 2]
                    _rest_end = len(text)
                    _later = quote in text[j + 1:_rest_end]
                    # 结构性终止符（逗号/括号/分号等）就是值的结束：紧凑 JSON
                    # `{"token":"a","status":"b"}` 的后续字段必须留着（codex 第 13 轮）。
                    # `&` 不算结构终止符：编码进值里的 `&`（`%22A%22%26TAIL%22`）
                    # 会把值切早，尾巴留成明文（codex 第 12 轮那条 query 回归）。
                    _structural = bool(_nx) and _nx in ",;:)]}#|/>\\"
                    if _later and not _structural and _nx not in ("", "\n"):
                        j += 1
                        continue
                    closed = j
                    break
                if ch == "\n":
                    # 换行后若紧跟「另一个键」，说明本值未闭合，交回未闭合分支
                    nxt_end = text.find("\n", j + 1)
                    if nxt_end < 0:
                        nxt_end = len(text)
                    if _starts_new_key(text[j + 1:nxt_end]):
                        break
                j += 1
            if closed >= 0:
                out.append("***")
                pos = closed + 1
            else:
                end = line_end
                extra = 0
                while end < len(text) and extra > 0:
                    nxt_end = text.find("\n", end + 1)
                    if nxt_end < 0:
                        nxt_end = len(text)
                    end = nxt_end
                    extra -= 1
                while end < len(text):
                    nxt_end = text.find("\n", end + 1)
                    if nxt_end < 0:
                        nxt_end = len(text)
                    if _looks_like_kv_line(text[end + 1:nxt_end]):
                        break
                    end = nxt_end
                out.append("***")
                pos = end
        else:
            # 裸值同样可能有编码换行：`token: A%0ASECRETTAIL` 解出来是两行。
            end = line_end
            extra = 0
            while end < len(text) and extra > 0:
                nxt_end = text.find("\n", end + 1)
                if nxt_end < 0:
                    nxt_end = len(text)
                end = nxt_end
                extra -= 1
            while end < len(text):
                nxt_end = text.find("\n", end + 1)
                if nxt_end < 0:
                    nxt_end = len(text)
                if _looks_like_kv_line(text[end + 1:nxt_end]):
                    break
                end = nxt_end
            out.append("***")
            pos = end
    out.append(text[pos:])
    return "".join(out)


_QP_MARK_RE = re.compile(
    r"(?i)(?:(?<=\?)|(?<=&))((?:access_token|private_token|token|api_key|apikey|"
    r"key|secret|password)=)(?![\"'])")


def _mask_raw_encoded_newline_values(text: str) -> str:
    """在**原始串**上先吃掉「值里含编码换行」的敏感值。

    为什么要在解码前做：解码后 `%0A` 已经变成真换行，就再也分不清「这一行是值的
    续段」还是「另一字段的独立行」了。按全局换行数分摊预算会张冠李戴——一条 URL
    里 `?token=DEMO` 后面紧跟 `status=failed`，而编码换行其实属于后面 `message`，
    结果把 `status=failed` 一起吞掉（codex 第 12 轮 MEDIUM）。
    在原串上，编码换行还是字面量 `%0A`，整段值仍落在**同一个真实行**里，于是
    「值里有编码换行 -> 遮蔽到本行末尾」既不会漏，也不会侵占别的行。
    """
    marks = []
    for _rx in (_SENSITIVE_KEY_RE, _QP_MARK_RE):
        marks.extend((m.start(), m.end()) for m in _rx.finditer(text))
    if not marks:
        return text
    marks.sort()
    out = []
    pos = 0
    for _st, en in marks:
        if en < pos:
            continue
        eol = text.find("\n", en)
        if eol < 0:
            eol = len(text)
        cand = text[en:eol]
        # 值以引号开头时先截到配对闭引号：`token="demo" status=... message=a%0Ab`
        # 的编码换行属于 message，不能算到 token 头上（codex 第 13 轮）。
        _q = cand[:1]
        if _q in ('"', "'"):
            _close = cand.find(_q, 1)
            if _close > 0:
                cand = cand[:_close + 1]
        try:
            _has_nl = "\n" in _decode_all(cand)
        except Exception:
            _has_nl = False
        if not _has_nl:
            continue
        out.append(text[pos:en])
        out.append("***")
        pos = eol
    out.append(text[pos:])
    return "".join(out)


def _redact_once(text: str) -> str:
    text = _hide_url_authority(text)
    for _rx, _rep in _TOKEN_RULES:
        text = _rx.sub(_rep, text)
    text = _redact_kv(text)
    return text


_AMBIG_PLACEHOLDER = "[诊断含凭据或编码边界不确定，已整条隐去]"


_DOTTED_RUN = re.compile(r"[A-Za-z0-9_\-.]+")


def _looks_like_jwt(text: str) -> bool:
    """点分串里任意一段 base64 解码后是 JSON 对象 -> 判为 JWT/JWE。

    为什么判据长这样：
      * 非重叠 finditer 会被点号前缀带偏（`release.<JWT>`，codex 第 21 轮）；
      * 要求每段「纯 base64url」时，引号/括号/尾逗号/URL 路径贴在边缘就整窗跳过
        （codex 第 22 轮）；
      * 要求「三段都非空」时，直接加密的紧凑 JWE（`header..iv.ct.tag`）第二段是
        空段，整条被放行（codex 第 23 轮）。
    做法：把连续的点分 base64url 串整段取出来，按点切段，逐段试着解成 JSON——
    只要有一段是 JSON 对象且后面还有至少一段，就是 JWT/JWE。
    """
    if "." not in text:
        return False
    import base64 as _b64
    for m in _DOTTED_RUN.finditer(text):
        tok = m.group(0).strip(".")
        if "." not in tok:
            continue
        parts = tok.split(".")
        if len(parts) < 2:
            continue
        for k in range(len(parts) - 1):
            h = parts[k]
            if len(h) < 2:
                continue
            try:
                _dec = _b64.urlsafe_b64decode(
                    h + "=" * (-len(h) % 4)).decode("utf-8", "ignore").strip()
            except Exception:
                continue
            if not _dec.startswith("{"):
                continue
            # 只认**真的** JSON 对象：`example` 这类普通词 base64 解出来的随机字节
            # 偶尔以 `{` 开头，只看首字符会把含 `example.com` 的文本整条隐去
            # （第 26 轮实测：`_looks_like_jwt("example.com") == True`）。
            try:
                _obj = json.loads(_dec)
            except Exception:
                continue
            if isinstance(_obj, dict) and _obj:
                return True
    return False


def _shape_hit(text: str) -> bool:
    r"""单次扫描：这段（已归一化的）文本里有没有凭据结构。"""
    if _SENSITIVE_KEY_RE.search(text):
        return True
    _flat = re.sub(r"\s+", "", text)
    if _SENSITIVE_KEY_RE.search(_flat):
        return True
    # 换行/引号可能把键名与分隔符拆开（`"pass\nword"\n: "x"`）：压空后是
    # `"password":`，左边界与引号都会挡住常规判据，所以这里只认「键名 + 可选引号
    # + 分隔符」（codex 第 16/25 轮）。
    _KEYNAMES = (r"(?:password|passwd|secret|token|authorization|api[_\-]?key|"
                 r"access_token|private_token|client_secret|key)")
    if re.search(r"(?i)" + _KEYNAMES + r"[\"']?\s*[:=]", _flat):
        return True
    for _rx, _rep in _TOKEN_RULES:
        if _rx.search(text):
            return True
    if re.search(r"(?i)(bearer\s|identity\s*file|load\s+key)", text):
        return True
    # 密钥材料本身没有「键名: 值」的形状，靠上面那些规则一条都命中不到，
    # 但它是最高价值的凭据（codex 第 18 轮：整把 PEM 私钥原样进了通知标题与摘要）。
    if re.search(r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----", text):
        return True
    if re.search(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])", text):
        return True
    if _looks_like_jwt(text):
        return True
    # 自由文本里出现 `@`：可能是 userinfo、也可能是邮箱，二者在解码后的文本上无法
    # 区分，默认按凭据处理（codex 第 14 轮裁决：边界不确定就整条隐去）。例外是
    # 「句子里的邮箱」——中文通知里 `见 https://a/b 这份文档。联系 ops@x.com` 很常见，
    # 中和掉这处 `@` 之后若没有别的 `@`，就正常外发（见 `_neutralize_prose_emails`）。
    if "@" in _neutralize_prose_emails(text):
        return True
    return False


def _has_secret_shape(text: str) -> bool:
    r"""原文与「反解 JSON \uXXXX 转义后」的文本各跑一遍完整判据。

    只对反解文本查一部分规则是不够的：`{"password"\n: "x"}`（键的闭引号与冒号
    之间有真实换行）本身就是合法 JSON，而转义又会让原文里的键名不完整
    （codex 第 25 轮）。两边都走同一套判据才不会各漏一半。
    """
    if _shape_hit(text):
        return True
    if "\\u" in text:
        _uni = re.sub(r"\\u([0-9a-fA-F]{4})",
                      lambda m: chr(int(m.group(1), 16)), text)
        if _uni != text and _shape_hit(_uni):
            return True
    return False


def redact_for_notify(text: Any, limit: int = 800) -> str:
    """外发边界（codex 第 14 轮契约裁决）：**不做启发式精确遮蔽**。

    裁决原文要点：自由文本在外发边界只输出固定占位符；只有格式已知且能完整解析时
    才保留字段；编码使字段边界不确定时整条隐去。

    为什么放弃精确遮蔽：同一个字符既可能是值的续段、也可能是记录的分隔符；扩大
    扫描会把独立字段卷进来（codex 第 13/14 轮两次实测），缩小扫描又会放过值的
    续段（agy 第 11-13 轮持续复现）。这条启发式不可收敛，所以改成 fail-closed：
    只要出现凭据形态、或编码改变过字段边界，整条隐去，绝不输出半成品。
    """
    s = str(text if text is not None else "")
    decoded = _decode_all(s)
    try:
        _left = urllib.parse.unquote(decoded) != decoded
    except Exception:
        _left = True
    # 编码换行会把一行拆成多行，字段边界因此不可确定 -> 整条隐去。
    # 行边界不只是 LF：CR、VT、FF、NEL、LS、PS 都会把一行拆成两行，
    # 而 `%0D`/`%0B`/`%0C`/`%C2%85`/`%E2%80%A8`/`%E2%80%A9` 都能把它们编进文本
    # （codex 第 16/17 轮）。数量变了就说明编码改写过行的划分，整条隐去。
    _LB_CHARS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
    _enc_nl = (sum(1 for _c in decoded if _c in _LB_CHARS)
               > sum(1 for _c in s if _c in _LB_CHARS))
    if _left or _enc_nl or _has_secret_shape(s) or _has_secret_shape(decoded):
        return _AMBIG_PLACEHOLDER
    # 外发只用**原文**：解码后的文本会把 `%20` 变成空格、把 `%FF` 变成替换符，
    # 那是对外发内容的静默改写（codex 第 15 轮），而且改写本身就可能改变结构。
    # 原文里即便带 `%0A` 也只是字面量，不会变成真换行。
    out = s
    try:
        _lim = int(limit)
    except (TypeError, ValueError):
        _lim = 800
    if _lim <= 0:
        _lim = 0
    if len(out) > _lim:
        out = out[:_lim] + "…（已截断，原长 %d 字符）" % len(out)
    return out


def mask_debug(text: Any, limit: int = 800) -> str:
    """**内部/调试用**的精确遮蔽：尽力抹掉凭据并保留周围文本。

    它不是外发契约（契约见 redact_for_notify）——启发式在对抗输入下必然会在
    「漏遮」与「误吞」之间摆动，所以只用于人工排查与回归，不用于把文本推给渠道。
    """
    s = str(text if text is not None else "")
    decoded = _decode_all(s)
    try:
        _left = urllib.parse.unquote(decoded) != decoded
    except Exception:
        _left = False
    # 解到上限仍能继续解码：说明还有一层没解开，半解码结果会把「参数名已编码、
    # 值已明文」的密钥带出去。此时整条隐去，绝不输出半解码结果。
    try:
        _left = urllib.parse.unquote(decoded) != decoded
    except Exception:
        _left = False
    if _left:
        return "[诊断疑似含多重编码凭据，已整条隐去]"
    # 编码换行在**解码前**就地处理（见 _mask_raw_encoded_newline_values）：
    # 解码后只能靠全局换行数去猜，会把别的字段的行张冠李戴地吞掉。
    out = _redact_once(_decode_all(_mask_raw_encoded_newline_values(s)))
    if "%" in out and re.search(
            r"(?i)(?:token|secret|password|passwd|api[_-]?key|bearer|authorization)", out):
        return "[诊断疑似含多重编码凭据，已整条隐去]"
    try:
        _lim = int(limit)
    except (TypeError, ValueError):
        _lim = 800
    if _lim <= 0:          # 负数切片会从末尾取字符，等于把关键信息留成尾巴
        _lim = 0
    if len(out) > _lim:
        out = out[:_lim] + "…（已截断，原长 %d 字符）" % len(out)
    return out


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"

# 操作日志：日志模块缺失也不该让同步失败（一条记录 vs 一次同步，后者更重要）
try:
    from op_journal import record as journal_record
except Exception:  # pragma: no cover - 仅在文件被拆散时发生
    def journal_record(*_a, **_k):
        return False


GIT_TIMEOUT = 90  # 秒：后台推送卡死时不能把锁和进程一起挂住


def run_git_cmd(args: List[str], cwd: Path) -> Tuple[int, str, str]:
    """跑一条 git 命令，永不抛异常。后台 --auto 场景下这三点不钉死就是挂死：

      · timeout：远端不可达或凭据要弹窗时 git 会一直等，不设超时等于永久占锁；
      · GIT_TERMINAL_PROMPT=0 / GCM_INTERACTIVE=never：非交互环境必须禁止弹窗询问；
      · CREATE_NO_WINDOW：子进程是 DETACHED_PROCESS，再起控制台程序会闪窗口。
    """
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    extra = {}
    if os.name == "nt":
        extra["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        p = subprocess.run(
            ["git"] + args,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
            env=env,
            **extra
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "git %s 超时（%ss）" % (args[0] if args else "", GIT_TIMEOUT)
    except Exception as e:
        return -1, "", str(e)


def _head_sha() -> str:
    code, out, _ = run_git_cmd(["rev-parse", "--short", "HEAD"], EVOLUTION_DIR)
    return out if code == 0 else ""


# 私有库 `.gitignore` 的**唯一清单**。private_repo.init 也读这里：
# 以前 private_repo 自己抄了一份，两边一旦各自增删就会漂移——新机器上少一行的后果是
# 该运行期文件被提交进私有库（多端来回冲突，还会暴露本机活动痕迹）。
GITIGNORE_LINES = (
    "# 运行时状态：每台机器各自产生，不跨端同步",
    "db_spool/",
    "db_health.json",
    "db_cleanup.json",
    "db_sync_errors.log",
    "auto_skills.db",
    "# 通道自愈状态：每次探测都会改写，属本机状态",
    "hk-channel-state.json",
    "",
    "# 每轮自动上传留下的运行时状态：锁内容每轮都变，日志是本机噪音",
    "auto_sync.lock",
    "sync_auto.log",
    "registry/.push-*.json",
    "registry/.errors-*.log",
    "registry/.doctor-probe",
    "knowledge_bases.json",
    "archive/",
    "",
    "# Python 缓存",
    "__pycache__/",
    "*.py[cod]",
    "*.tmp",
)


def ensure_private_git_repo() -> bool:
    """确保 .evolution 拥有独立的 Git 仓库"""
    EVOLUTION_DIR.mkdir(parents=True, exist_ok=True)
    git_dir = EVOLUTION_DIR / ".git"
    if not git_dir.exists():
        print("[*] 正在为个人私有进化空间初始化独立 Git 仓库...")
        code, out, err = run_git_cmd(["init", "-b", "main"], EVOLUTION_DIR)
        if code != 0:
            print(f"[ERROR] git init 失败: {err}")
            return False
        # 初始化 .gitignore
        # 只同步「配置与资产」，不同步「运行时状态」——私有库的用途是多端
        # 配置同步，而 db_spool / db_health 这类是**每台机器各自产生**的
        # 瞬时状态，同步过去只会在多端之间来回冲突（且暴露本机活动痕迹）。
        # journal/ 例外：操作日志要跨端可查，靠「每台机器只写自己的
        # ops-<主机名>.jsonl」避免同文件追加冲突，因此它是要同步的。
        ign = EVOLUTION_DIR / ".gitignore"
        if not ign.exists():
            ign.write_text("\n".join(GITIGNORE_LINES) + "\n", encoding="utf-8")
        if not _stage_all(memory_sync_enabled()):
            print("[ERROR] 暂存面清理失败（凭据可能已进入索引），不创建初始化提交。", file=sys.stderr, flush=True)
            return False
        run_git_cmd(["commit", "-m", "chore: initialize user private evolution repository"], EVOLUTION_DIR)
        print("[OK] 独立私有 Git 仓库初始化完成！")
    return True


def get_private_remote_url() -> str:
    return _probe_private_remote()[0]


def _probe_private_remote() -> Tuple[str, str]:
    """读私有远端配置，并把「未配置」与「读不出来」分开。

    `git config --get` 的退出码：0=有值、1=没有这个键（真的未配置）、其他=读取失败
    （仓库损坏、权限、config 语法错误）。旧实现把三者都当「未配置」，于是远端明明
    配着却读不出来时，会返回成功并公告「未配置私有远端，仅本地提交」——使用者
    以为内容只在本地，而云端那份可能才是权威。
    """
    if not (EVOLUTION_DIR / ".git").exists():
        return "", "absent"
    code, out, err = run_git_cmd(["config", "--get", "remote.origin.url"], EVOLUTION_DIR)
    _val = (out or "").strip()
    if code == 0:
        return _val, ("configured" if _val else "absent")
    if code == 1 and not (err or "").strip():
        return "", "absent"
    return "", "error"


def set_private_remote_url(url: str) -> bool:
    ensure_private_git_repo()
    url = url.strip()
    if not url:
        # 删除 remote
        run_git_cmd(["remote", "remove", "origin"], EVOLUTION_DIR)
        print("[OK] 已移除私有远端仓库绑定。")
        return True

    existing = get_private_remote_url()
    if existing:
        code, _, err = run_git_cmd(["remote", "set-url", "origin", url], EVOLUTION_DIR)
    else:
        code, _, err = run_git_cmd(["remote", "add", "origin", url], EVOLUTION_DIR)

    if code == 0:
        print(f"[OK] 成功设置个人私有远端 Git 仓库: {remote_display(url)}")
        return True
    else:
        print(f"[ERROR] 设置私有远端失败: {redact_for_notify(err, 300)}")
        return False


def pull_private_evolution() -> bool:
    """
    从私有远端拉取（私有进化资产的多端回收方向）。

    为什么用 `pull --rebase --autostash`：私有库里既有各端各自的运行期产物，
    也有共同维护的技能与配置；rebase 让本地提交叠在本机改动的最前面，
    autostash 保证「本地有未提交改动时」不会因为 pull 而被拒绝（否则多端同步
    每次都要求人工先 stash，等于不可自动化）。
    """
    ensure_private_git_repo()
    remote_url, remote_state = _probe_private_remote()
    if remote_state == "error":
        # 读不出来 ≠ 没配：混为一谈会让人去「重新绑定远端」，而真正的问题是仓库/config。
        print("[!] 无法读取私有远端配置（git config 失败），本轮不拉取", file=sys.stderr, flush=True)
        journal_record("repo.pull", ok=False, reason="remote-config-error")
        return False
    if not remote_url:
        print("[!] 尚未配置私有远端，无从拉取。先执行: --set-remote <url>")
        journal_record("repo.pull", ok=False, reason="no-remote")
        return False

    before = _head_sha()
    print(f"[*] 正在从用户私有 Git 仓库拉取 ({remote_display(remote_url)})...")
    code, out, err = run_git_cmd(
        ["pull", "--rebase", "--autostash", "origin", "main"], EVOLUTION_DIR)
    after = _head_sha()

    changed_files: List[str] = []
    if code == 0 and before and after and before != after:
        d_code, d_out, _ = run_git_cmd(["diff", "--name-only", f"{before}..{after}"], EVOLUTION_DIR)
        if d_code == 0 and d_out.strip():
            changed_files = [l for l in d_out.splitlines() if l.strip()]

    if code == 0:
        commit_count = len(changed_files)
        if before == after:
            print(f"[OK] 私有库已是最新（HEAD {after or '初始'}），无新内容。")
        else:
            print(f"[OK] 拉取完成：{before} → {after}，涉及 {commit_count} 个文件。")
            for name in changed_files[:20]:
                print(f"     · {name}")
            if commit_count > 20:
                print(f"     · …另有 {commit_count - 20} 个文件")
    else:
        print(f"[ERROR] 拉取失败: {redact_for_notify(err or out, 300)}")

    journal_record(
        "repo.pull",
        ok=(code == 0),
        before=before or None,
        after=after or None,
        files=len(changed_files),
        error=redact_for_notify((err or out), 300) if code != 0 else None,
    )
    return code == 0


MEMORY_EXCLUDE_MARK = "# auto-skills: memory/ 跨端同步关闭时的本机排除（由 sync_evolution.py 维护）"
# 关闭同步时真正起作用的闸门是**pathspec**，不是 info/exclude：
# info/exclude 只挡「未跟踪」文件，而 memory/ 一旦入库（用户开过同步就是已跟踪），
# 关开关也拦不住 `git add -A` 继续把改动提交上去——这个漏洞被独立复查抓到过。
# 同一个 pathspec 必须同时用在 add 与 status 上：只挡 add 不挡 status，工作区会
# 永远显示「有改动」，has_changes 恒真，did_work 判空再度失效、噪音提交回来。
MEMORY_EXCLUDE_PATHSPEC = ":(exclude)memory"


def _stage_all(memory_sync_on: bool) -> bool:
    """`git add -A`；关闭记忆同步时用 pathspec 把 memory/ 排出暂存面（对已跟踪文件同样有效）。"""
    args = ["add", "-A"]
    if not memory_sync_on:
        args += ["--", ".", MEMORY_EXCLUDE_PATHSPEC]
    run_git_cmd(args, EVOLUTION_DIR)
    # 凭据类路径永远不进暂存面。.git/info/exclude 只挡未跟踪文件：已经进过索引的
    # secrets/ 或 obsidian_sync/config.json 仍会被这次 add -A 留在提交树里。
    # `-f` 必需（索引里内容与 HEAD 不同时 git rm --cached 会拒绝执行）。
    code, out, err = run_git_cmd(
        ["rm", "-r", "-f", "--cached", "--ignore-unmatch", "--",
         "secrets", "obsidian_sync/config.json"], EVOLUTION_DIR)
    if code != 0:
        print("[!] 从索引移除凭据路径失败：%s" % ((err or out).strip()),
              file=sys.stderr, flush=True)
        # 摘不掉就必须中止：此时 add -A 已经把凭据放进索引，继续 commit 就等于
        # 把它们提交并推送出去（评审实测：预先 git add -f 的两个凭据文件确实进了提交）。
        return False
    return True


def _status_porcelain(memory_sync_on: bool, short: bool = False):
    """与 _stage_all 对称的 status：关闭记忆同步时不把 memory/ 的改动算作「有待提交」。"""
    args = ["status", "-s" if short else "--porcelain"]
    if not memory_sync_on:
        args += ["--", ".", MEMORY_EXCLUDE_PATHSPEC]
    return run_git_cmd(args, EVOLUTION_DIR)


def _stash_ref() -> str:
    """当前栈顶 stash 的 commit id；没有 stash 时返回空串。"""
    code, out, _ = run_git_cmd(["rev-parse", "--verify", "-q", "refs/stash"], EVOLUTION_DIR)
    return (out or "").strip() if code == 0 else ""


def _z_paths(args: List[str]) -> Optional[List[str]]:
    """跑一条输出以 NUL 分隔路径的 git 命令（必须带 `-z`），返回路径清单。

    为什么不用「按行切」：Windows 上 `core.quotePath` 默认为真，中文等非 ASCII 路径
    会被转义成 `"memory/\346\226\207..."` 这样的引号串；把它回填给 reset/checkout
    会报 `pathspec ... did not match`，于是整批路径一起失败。`-z` 输出的是原样字节。

    失败返回 **None**，与「成功但没有路径」的空列表严格区分：调用方拿它当删除判据时，
    把「不知道」当成「一个都没有」，会把已跟踪的文件全判成多余而删掉。
    """
    code, out, _ = run_git_cmd(args, EVOLUTION_DIR)
    if code != 0:
        return None
    return [p for p in (out or "").split("\0") if p]


def _unmerged_paths(path: str) -> List[str]:
    """`path` 下尚未合并（UU/AA/DU…）的路径；取不到时按「没有」处理。

    用来区分两种 pop 失败，它们的处置**相反**：
      · 真起了合并冲突 → 索引里有未合并条目，必须清掉（否则后续 add/commit 带毒）；
      · 工作区有「未入 stash 的新改动会被覆盖」→ 索引干净，那些新改动不在 stash 里，
        一旦 checkout 就永久消失，所以只能什么都不动。
    只看「pop 返回非 0」分不开这两者，会把第二种当成第一种处理。
    """
    return _z_paths(["diff", "--name-only", "-z", "--diff-filter=U", "--", path]) or []


def _stash_paths(ref: str) -> Optional[List[str]]:
    """某条 stash 带来的路径清单（只认 memory/ 内；取不到返回 None）。

    用 `diff <ref>^1 <ref>` 而不是 `stash show`：冲突时拿到的是 `rev-parse` 的裸
    commit id，`stash show` 只保证认 `stash@{n}` 形状。
    `--no-renames`：关掉重命名检测，否则「删除 + 同内容新增」会被判成 R，原路径从
    `--name-only` 里消失（那份文件就既不复原也不删除，悄悄留在工作区）。
    `-- memory`：与 head_paths 的边界一致，绝不把 memory/ 之外的路径带进删除名单。
    """
    if not ref:
        return None
    return _z_paths(["diff", "--name-only", "-z", "--no-renames",
                     ref + "^1", ref, "--", "memory"])


def _plan_cleanup(brought: Optional[List[str]],
                  head_list: Optional[List[str]]):
    """按 stash 清单与 HEAD 清单算出「复原哪些 / 删除哪些」；任一方未知就返回 None。

    返回 None 表示**什么都不该做**。这不是洁癖：把「不知道」当成「一个都没有」，
    `brought` 里每个已跟踪文件都会被判成「HEAD 里没有」而删掉——一次 ls-tree 失败
    就能删空 memory/。所以「未知」必须有独立返回值，不能拿空列表顶替。
    """
    if brought is None or head_list is None:
        return None
    heads = set(head_list)
    return ([p for p in brought if p in heads],
            [p for p in brought if p not in heads])


def _rebase_in_progress() -> bool:
    """仓库是否停在未完成的 rebase 上（`pull --rebase` 冲突就停在这里）。

    必须单独判断，否则会把 **rebase 产生的** `UU` 当成 stash pop 的冲突去清理：
    索引里的冲突阶段被抹掉、工作区却留着 `<<<<<<<`，而 `.git/rebase-merge/` 继续
    把后续每一轮同步卡死。
    """
    code, out, _ = run_git_cmd(["rev-parse", "--git-dir"], EVOLUTION_DIR)
    if code != 0:
        return False
    gd = Path((out or "").strip())
    if not gd.is_absolute():
        gd = EVOLUTION_DIR / gd
    return (gd / "rebase-merge").exists() or (gd / "rebase-apply").exists()


def _pull_and_recover() -> int:
    """`git pull --rebase`；若它自己停在冲突里，中止并把仓库还原到拉取前。

    为什么必须统一封装：`_pull_rebase` 有三条 pull 出口（记忆同步开启、工作区干净、
    没建新 stash），只要漏掉任何一条，那条路径上的 rebase 半途态就会留在盘上——
    后续每轮同步都卡死，而工作区还带着 `<<<<<<<`。
    这里只 aborts 自己起的 rebase（进入前没有、之后才出现），不会误伤人工 rebase。
    """
    before = _rebase_in_progress()
    rc = run_git_cmd(["pull", "--rebase", "origin", "main"], EVOLUTION_DIR)[0]
    if not before and _rebase_in_progress():
        run_git_cmd(["rebase", "--abort"], EVOLUTION_DIR)
        print("[WARN] pull --rebase 遇到冲突，已 `rebase --abort` 回到拉取前"
              "（远端提交本轮未合入，下轮会重试）。", file=sys.stderr, flush=True)
        return rc or 1
    return rc


def _pull_rebase() -> int:
    """`git pull --rebase`；关闭记忆同步时先把 memory/ 的脏改动临时收进 stash 再放回。

    为什么必须处理：关闭同步后 memory/ 里**已跟踪**的文件（哪怕只是把 config.yaml 改成
    `enabled: false` 这件事本身）就是「未暂存改动」，`git pull --rebase` 会直接拒绝执行
    （`cannot pull with rebase: You have unstaged changes.`）——远端一旦领先，这台机器
    后续所有推送都会被钉死。

    为什么不用 `--autostash`：它结束时会整份工作区写回，恰好落在中间的并发追加会被劈成
    半截 JSON（实测过账本里只剩尾段 ` s"], "n_skills": 2…`）。这里只 stash memory 路径，
    范围最小。

    两个必须守住的边界（独立复查抓出来的）：
    ① **没有可 stash 的改动时绝不能 pop**——`stash push` 在「只有未跟踪文件」的情形下
       什么都不建，此时 pop 会把**更早那条** stash 误弹出来。判据是 pop 前后 refs/stash
       是否真的换了。
    ② **pop 冲突不能把索引留在 UU 态**——未合并条目会让后续 add/commit 带毒、同步反复失败。
       失败时保留 stash（数据不丢）；真冲突只清未合并路径并复原它们，被 pop 拒绝时一个字节都不动。两种都需手动 pop 收尾。
    """
    if _rebase_in_progress():
        # 上一轮留下的半途 rebase：这一轮绝不能叠上来（既不能 pull，也不能 pop）。
        # 返回非 0 而不是 0：返回 0 会让 `sync_private_evolution` 以为「可以重推了」，
        # 在那里再试一次注定失败的 push。
        print("[WARN] 仓库里存在未完成的 rebase（.git/rebase-merge|rebase-apply），"
              "本次跳过 pull；请先 `git rebase --continue` 或 `git rebase --abort`。",
              file=sys.stderr, flush=True)
        return 1
    memory_on = memory_sync_enabled()
    if memory_on:
        return _pull_and_recover()
    code, out, _ = run_git_cmd(["status", "--porcelain", "--", "memory"], EVOLUTION_DIR)
    if code != 0 or not (out or "").strip():
        return _pull_and_recover()
    before_ref = _stash_ref()
    st_code, _st_out, st_err = run_git_cmd(
        ["stash", "push", "-q", "-m", "autosync-memory-dirty", "--", "memory"], EVOLUTION_DIR)
    if st_code != 0:
        print(f"[WARN] memory/ 脏改动无法暂存，跳过本次 pull: {(st_err or '')[:160]}",
              file=sys.stderr, flush=True)
        return st_code
    after_ref = _stash_ref()
    if not after_ref or after_ref == before_ref:
        # 没有真的新建 stash（例如脏的只是未跟踪文件）：直接 pull，绝不 pop
        return _pull_and_recover()
    rc = _pull_and_recover()
    pop_code, _pop_out, pop_err = run_git_cmd(["stash", "pop", "-q"], EVOLUTION_DIR)
    if pop_code != 0:
        left = _stash_ref()
        conflicted = _unmerged_paths("memory")
        if conflicted:
            # 真冲突：把 stash 带来的那批改动整体退回 HEAD，且**只动这批路径**。
            # ① 索引先 `reset -q -- memory`（只清索引、不碰工作区）。不能只 reset
            #    冲突那几个：同一批 stash 里干净合并的文件会以 `A `/`M ` 留在暂存区，
            #    而记忆同步关闭时 `_stage_all` 的 pathspec 看不见「已暂存」项，它会被
            #    顺带提交并推上远端——记忆在关闭态悄悄进库。
            # ② 工作区按 stash 的真实路径清单复原：在 HEAD 里的 checkout 回来，不在
            #    HEAD 里的（远端删了该文件 → DU）删掉；两种情况下原样都还在 stash。
            #    不整目录 `checkout -- memory`：那会抹掉 pull 窗口内并发写入、且不在
            #    stash 里的新记忆。
            run_git_cmd(["reset", "-q", "--", "memory"], EVOLUTION_DIR)
            head_list = _z_paths(
                ["ls-tree", "-r", "--name-only", "-z", "HEAD", "--", "memory"])
            brought = _stash_paths(after_ref)
            if brought is not None and not brought:
                brought = list(conflicted)
            plan = _plan_cleanup(brought, head_list)
            if plan is None:
                # 清单取不到就**什么都不动**：把「不知道」当成「一个都没有」，
                # 会把 HEAD 里已跟踪的文件全判成多余而删掉。
                print("[WARN] 冲突清理取不到路径清单（ls-tree / stash diff 失败），"
                      "本次不改工作区、不删任何文件；改动仍在 stash，"
                      f"请手动 `git stash pop` 处理。详情: {(pop_err or '')[:160]}",
                      file=sys.stderr, flush=True)
            else:
                restore, drop = plan
                if restore:
                    run_git_cmd(["checkout", "HEAD", "--"] + restore, EVOLUTION_DIR)
                for rel in drop:
                    try:
                        (EVOLUTION_DIR / rel).unlink()
                    except OSError:
                        pass
                print("[WARN] memory/ 脏改动与刚拉下来的内容冲突：已存入 stash"
                      f"（{'仍在' if left else '已丢失？'}）；工作区已按 HEAD 复原"
                      f"（{len(restore)} 个复原 / {len(drop)} 个移除）。"
                      f"请手动 `git stash pop` 处理冲突。详情: {(pop_err or '')[:160]}",
                      file=sys.stderr, flush=True)
        else:
            # 不是冲突，而是「本地有未入 stash 的新改动会被覆盖」——pop 直接拒绝，
            # 索引是干净的。那些新改动（并发进程刚写的记忆）不在 stash 里，
            # 一旦按冲突去 checkout 就永久消失。此处一个字节都不动。
            print("[WARN] memory/ 有未入 stash 的新改动，pop 被拒；"
                  f"工作区与 stash 均未改动（{'stash 仍在' if left else '无 stash'}），"
                  f"请手动 `git stash pop` 处理。详情: {(pop_err or '')[:160]}",
                  file=sys.stderr, flush=True)
    return rc





def memory_sync_enabled() -> bool:
    """记忆层跨端同步开关（单一来源：.evolution/memory/config.yaml 的 sync.enabled）。

    模块缺失时按**关闭**处理：宁可不同步记忆，也不让记忆悄悄进库——记忆里有用户
    画像与项目细节，误同步的代价远高于「这次没同步」。
    """
    try:
        from agent_memory import sync_enabled as _sync_enabled
        return bool(_sync_enabled())
    except Exception:
        return False


def apply_memory_sync_policy() -> bool:
    """按开关决定 memory/ 是否进提交面。返回当前是否开启同步。

    用 `.git/info/exclude` 而不是 `.gitignore`：后者是被同步的文件，一旦把
    memory/ 写进去，任何一台机器上打开开关都会被它挡住，且改动本身也会进 diff。
    info/exclude 只对本机这份 clone 生效，正好对应「本机先不同步」。

    ⚠️ info/exclude **只管未跟踪文件**：memory/ 一旦入库（用户开过同步就是已跟踪），
    关开关也拦不住 `git add -A` 把改动提交上去。所以真正生效的闸门是同名的
    `MEMORY_EXCLUDE_PATHSPEC`（`_stage_all` / `_status_porcelain` 里用它排除
    memory/）；这里写 info/exclude 只是让新机器上「还没入库」的那个阶段也干净。
    """
    enabled = memory_sync_enabled()
    git_dir = EVOLUTION_DIR / ".git"
    if not git_dir.is_dir():
        return enabled
    excl = git_dir / "info" / "exclude"
    try:
        excl.parent.mkdir(parents=True, exist_ok=True)
        text = excl.read_text(encoding="utf-8", errors="replace") if excl.exists() else ""
        kept = [
            ln for ln in text.splitlines()
            if ln.strip() != "memory/" and not ln.startswith(MEMORY_EXCLUDE_MARK)
        ]
        if not enabled:
            kept += [MEMORY_EXCLUDE_MARK, "memory/"]
        new_text = ("\n".join(kept).rstrip("\n") + "\n") if kept else ""
        if new_text != text:
            excl.write_text(new_text, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"[WARN] 记忆层同步策略写入失败: {exc}")
    return enabled


def remote_display(url: Optional[str]) -> str:
    """通知里只暴露「哪个主机」，不暴露凭据与路径。

    路径与 query 里同样可能内嵌令牌（`https://host/repo?token=...`），而正则脱敏
    只能覆盖已知形态；只给 scheme+host 是唯一不依赖「枚举所有令牌格式」的做法。
    """
    if not url:
        return ""
    # 主机名只从**原始串**取：先解码再解析会把密码里的 `%40`/`%2F` 还原成 `@`/`/`，
    # 于是 `https://u:p%40MARK%2Ftail@host.example/repo` 解出来是
    # `https://u:p@MARK/tail@host.example/repo`，hostname 变成 `mark` 并原样外发
    # （codex 第 11 轮 HIGH）。解码只用来判断「有没有出现新的 @」，不参与取主机。
    raw = str(url)
    try:
        _sp_raw = urllib.parse.urlsplit(raw)
    except Exception:
        _sp_raw = None
    if _sp_raw is None or not _sp_raw.netloc:
        return "（远端地址已隐藏）"
    # authority 里带百分号：哪一段是凭据、哪一段是主机无法安全区分（可能是编码的
    # `@`，也可能是编码的 `/` 把路径混进 authority），不猜，整条隐去。
    if "%" in _sp_raw.netloc:
        return "（远端地址已隐藏：URL 含编码字符）"
    dec = raw
    for _ in range(10):
        try:
            _n = urllib.parse.unquote(dec)
        except Exception:
            break
        if _n == dec:
            break
        dec = _n
    # 解到上限仍能继续解码：说明还有一层编码没揭开，`@` 可能就藏在里面
    # （7 重编码的 `%25252525252540`，agy 第 13 轮），整条隐去。
    try:
        if "%" in dec or urllib.parse.unquote(dec) != dec:
            return "（远端地址已隐藏：凭据位置无法安全解析）"
    except Exception:
        return "（远端地址已隐藏：凭据位置无法安全解析）"
    try:
        _sp_dec = urllib.parse.urlsplit(dec)
        _host_dec = (_sp_dec.hostname or "").lower()
    except Exception:
        _host_dec = ""
        _sp_dec = None
    try:
        _host_raw = (_sp_raw.hostname or "").lower()
    except Exception:
        _host_raw = ""
    # `@` 只出现在解码后的 path/query/fragment 里（`https://user/PRIV@host`）：
    # 这时 hostname 取到的是 `user` 这段凭据，整条隐去。
    if "@" in dec and "@" not in (_sp_raw.netloc or ""):
        return "（远端地址已隐藏：凭据位置无法安全解析）"
    # 多个 `@`：userinfo 的边界无法安全判定（`https://first@DEMO/path@host/repo`
    # 会把 `DEMO` 当成主机名输出，codex 第 15 轮），整条隐去。
    if dec.count("@") >= 2:
        return "（远端地址已隐藏：凭据位置无法安全解析）"
    # 主机名必须像个主机名：控制字符（含制表符）会在 urlsplit 里被悄悄拼掉，
    # 逐段 DNS 标签校验则挡掉 `demo..example`、`-demo.example` 这类无效主机
    # （codex 第 16 轮）。
    if re.search(r"[\x00-\x20\x7f]", raw):
        return "（远端地址已隐藏：凭据位置无法安全解析）"
    _hn = (_sp_raw.hostname or "")
    _LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    if not _hn or not re.match(r"^" + _LABEL + r"(?:\." + _LABEL + r")*$", _hn):
        return "（远端地址已隐藏：凭据位置无法安全解析）"
    # 解码后主机归属变了（换了 host 或解析不出）：说明凭据位置不可信，整条隐去。
    if not _host_raw or _host_dec != _host_raw:
        return "（远端地址已隐藏：凭据位置无法安全解析）"
    # 带 userinfo 时只保留主机名：主机名本身不含凭据，且要保住「同步失败到哪台机器」。
    return "%s://%s" % (_sp_raw.scheme or "https", _sp_raw.hostname)
    # scp 形态（git@host:owner/repo.git）无法解析出主机时也不能原样回吐：
    # 路径里可能有令牌，回退成固定占位。
    return "（远端地址已隐藏）"


def build_sync_notification(*, message: str, commit_sha: str, remote_url: Optional[str],
                            sync_ok: bool, push_err: str = "",
                            push_out: str = "") -> Tuple[str, str]:
    """组装「同步结果」通知的标题与正文（纯函数：不读环境、不发网络）。

    提成纯函数是为了让判据能直接测**真代码**：此前判据只能照抄一份分支逻辑自己算
    「失败时标题含失败」，测的是副本而不是这里，等于没测（第 8 轮自查发现）。

    外发正文只放安全字段：提交说明会脱敏（用户 `-m` 里可能带 URL 凭据），
    远端只给主机（路径/query 的令牌无法靠正则穷举）。
    """
    _remote_show = remote_display(remote_url)
    _msg = redact_for_notify(message, 200)
    _stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if sync_ok:
        return (
            "【私有进化同步】auto-skills 个人私有知识与技能已同步",
            (f"## 🧬 个人私有进化仓库同步完成\n\n"
             f"- **提交说明**：{_msg}\n"
             f"- **Commit**：`{commit_sha}`\n"
             f"- **私有远端**：`{_remote_show or '仅本地私有仓库 (未配远端)'}`\n"
             f"- **时间**：{_stamp}\n\n"
             f"*由 auto-skills 私有进化中枢自动化推送*"),
        )
    return (
        "【私有进化同步失败】内容未推送",
        (f"## ⚠️ 私有进化仓库同步失败\n\n"
         f"- **提交说明**：{_msg}\n"
         f"- **Commit**：`{commit_sha}`\n"
         f"- **私有远端**：`{_remote_show}`\n"
         f"- **推送错误**：{redact_for_notify(push_err or push_out or '未知')}\n"
         f"- **时间**：{_stamp}\n\n"
         f"*内容仅在本机，请修复远端认证后重跑*"),
    )


def sync_private_evolution(message: str = "chore: sync user private evolution assets", notify: bool = True) -> bool:
    """
    暂存、提交并推送到用户的私有 Git 仓库
    """
    ensure_private_git_repo()

    # 仓库停在未完成的 rebase 上时**绝不能**往下走：此刻 HEAD 是游离的，
    # 下面的 `git add -A` + `git commit` 会把本轮改动提交到游离 HEAD 上——那批提交
    # 既不在 main 上、也推不上去（`_pull_rebase` 是推送失败后才调用的，那时候
    # 提交早就造出来了）。宁可本轮不同步，也不制造孤儿提交。
    if _rebase_in_progress():
        print("[WARN] .evolution 里有未完成的 rebase（.git/rebase-merge|rebase-apply），"
              "本轮跳过同步；请先 `git rebase --continue` 或 `git rebase --abort`。",
              file=sys.stderr, flush=True)
        _set_sync_state("跳过：私有库停在未完成的 rebase 上（未提交、未推送）")
        return False

    # 分支不是 main 时绝不能往下走：下面的 commit 会落在当前分支上，而 push 的是
    # main —— 结果是「本地提交成功、远端 main 没动」，却报成「已推送」。
    _b_code, _b_out, _ = run_git_cmd(["rev-parse", "--abbrev-ref", "HEAD"], EVOLUTION_DIR)
    _branch = (_b_out or "").strip()
    if _b_code == 0 and _branch and _branch != "main":
        print(f"[!] 当前分支是 {_branch}，不是 main；本轮跳过（未提交、未推送）",
              file=sys.stderr, flush=True)
        _set_sync_state("跳过：当前分支不是 main（%s），未提交、未推送" % _branch)
        return False

    # 记忆层是否随私有库走：关着就把它挡在提交面外（本机 info/exclude），
    # 开着就放回来。这一步必须在 git add -A 之前，否则 add 已经把文件收进去了。
    #
    # ⚠️ 这里**不能**写 journal：写一行就等于「本轮必然有改动」，会让下面的
    # has_changes 恒真、did_work 的判空守卫彻底失效——并发等锁的后到者每轮都会
    # 产出两个纯噪音提交（实测 6 个后到者制造 12 个提交，只改 journal 一行）。
    # 这条记录改到「推送成功后、且本轮确实有内容上云」时再写。
    memory_sync_on = apply_memory_sync_policy()
    if memory_sync_on:
        print("[*] 记忆层跨端同步：已开启（.evolution/memory/ 随私有库提交推送）")
        # 先把 DSH 的真实记忆文件快照进 memory/，再统一 add：否则推上去的只是
        # 私有层自己的那份，用户点名的项目日志 / KEY / 日志 / USER / MEMORY /
        # AGENTS.md 永远不会出现在私有库里。
        # journal=False 是硬约束：import 里那句 journal_record 会写 journal/，而
        # journal/ 是要提交的，写在下面的 git add -A 之前 → 本轮必然「有改动」，
        # 并发后到者每轮都会凭空产出一个纯噪音提交。
        try:
            from agent_memory import pull_from_dsh
            st = pull_from_dsh(journal=False)
            # 汇总行只在「本轮真的动了什么」时打：只更新了 AGENTS.md（或它写失败）也是
            # 一次真实快照动作，漏掉这条会让「规则没同步上去」查不出任何痕迹。
            if (st.get("copied") or st.get("failed")
                    or st.get("agents_md") in ("copied", "error")):
                tail = f"，失败 {st['failed']}" if st.get("failed") else ""
                print(f"[*] 记忆快照：更新 {st['copied']} 个文件"
                      f"（跳过 {st.get('skipped', 0)}{tail}，规则 {st.get('agents_md')}）")
        except Exception as exc:  # noqa: BLE001 - 快照失败不能拖垮推送
            print(f"[WARN] 记忆快照失败（继续推送其余内容）: {exc}")
    else:
        print("[*] 记忆层跨端同步：已关闭（.evolution/memory/ 仅在本机，不提交不推送）")

    print(f"[*] 正在为用户私有进化空间 (.evolution) 执行自动同步与暂存...")
    if not _stage_all(memory_sync_on):
        _set_sync_state("失败：暂存面清理失败（凭据路径未能从索引移除，已中止）")
        return False
    # 暂存完成时刻：推送成功后回填项目登记回执时以它为截止上界，
    # 免得把「git add 之后才写进来的事件」也标成已推送（那会让云端事实看起来更完整）。
    staged_at = datetime.now().astimezone().isoformat(timespec="seconds")

    # 检查是否有改动
    code, status_out, _ = _status_porcelain(memory_sync_on, short=True)
    if code != 0:
        # 状态查询失败绝不能当成「没有改动」：那会让推送被跳过，还报成「无变更」。
        print(f"[!] git status 失败 (rc={code})，无法确认工作区状态",
              file=sys.stderr, flush=True)
        _set_sync_state("失败：无法确认工作区状态（git status 非零）")
        return False
    staged = [l for l in status_out.splitlines() if l.strip()]
    has_changes = bool(staged)

    commit_sha = ""
    if has_changes:
        _safe_message = redact_for_notify(message, 200)
        code, commit_out, err = run_git_cmd(["commit", "-m", _safe_message], EVOLUTION_DIR)
        if code != 0:
            _cmsg = redact_for_notify(err, 300)
            print(f"[!] git commit 失败: {_cmsg}")
            print(f"[!] commit 失败详情: {_cmsg}", file=sys.stderr, flush=True)
            journal_record("repo.push", ok=False, stage="commit",
                       error=redact_for_notify(err, 300))
            _set_sync_state("失败：本地提交未成功")
            return False
        # 提取 commit sha
        c_code, c_sha, _ = run_git_cmd(["rev-parse", "--short", "HEAD"], EVOLUTION_DIR)
        commit_sha = c_sha if c_code == 0 else "HEAD"
        print(f"[OK] 私有进化内容已提交: {redact_for_notify(message, 200)} ({commit_sha})")
    else:
        print("[*] 私有进化工作区整洁，无待提交改动。")
        c_code, c_sha, _ = run_git_cmd(["rev-parse", "--short", "HEAD"], EVOLUTION_DIR)
        commit_sha = c_sha if c_code == 0 else ""

    # 推送远端
    remote_url, remote_state = _probe_private_remote()
    push_success = False
    # 必须先初始化：真正「未配置远端」时，通知要读这两个变量。之前只在
    # `if remote_url:` 分支里赋值，于是未配远端 + 有变更 + 开通知会直接
    # UnboundLocalError，通知一条都发不出去（而使用者只看到同步成功）。
    push_out = ""
    push_err = ""
    _remote_moved = False
    # 本轮到底有没有「新东西」要上云：并发调用会派生多个 --auto 子进程，后到的那些
    # 通常什么都不用推。区分开它们，才不会每个子进程都写一遍回执（否则 9 次调用
    # 能造出 9 次回执提交，把历史搅成噪音）。
    ahead = 0
    _pre_remote = ""
    if remote_url:
        _ac, _ao, _ = run_git_cmd(["rev-list", "--count", "origin/main..HEAD"], EVOLUTION_DIR)
        try:
            ahead = int((_ao or "0").strip() or 0) if _ac == 0 else 0
        except Exception:
            ahead = 0
        if _ac != 0:
            # 远端分支还不存在（首次推送）：`origin/main..HEAD` 必然失败，把它当成 0
            # 会让「首次推送成功」被误报成「无变更」。
            _ac2, _ao2, _ = run_git_cmd(["rev-list", "--count", "HEAD"], EVOLUTION_DIR)
            try:
                ahead = int((_ao2 or "0").strip() or 0) if _ac2 == 0 else 0
            except Exception:
                ahead = 0
        _lr, _lo, _ = run_git_cmd(["ls-remote", "origin", "refs/heads/main"], EVOLUTION_DIR)
        if _lr == 0 and (_lo or "").strip():
            _pre_remote = _lo.split()[0]
    if remote_state == "error":
        # 「读不出来」绝不能退化成「未配置」：那会返回成功并公告「仅本地提交」，
        # 而云端可能已有更新的内容，接手方会以为本机才是全部。
        print("[!] 无法读取私有远端配置（git config 非零且不是「键不存在」）——"
              "本轮不推送，也不按「未配置远端」处理", file=sys.stderr, flush=True)
        _set_sync_state("失败：无法读取私有远端配置（未推送、未确认云端状态）")
    elif remote_url:
        print(f"[*] 正在推送到用户私有 Git 仓库 ({remote_display(remote_url)})...")
        code, push_out, push_err = run_git_cmd(["push", "-u", "origin", "main"], EVOLUTION_DIR)
        if code != 0 and os.environ.get("AUTO_SKILLS_SYNC_NO_REBASE", "") != "1":
            # 另一台机器先推过就是 non-fast-forward。自动抓取 + rebase 后再推一次，
            # 否则每一轮都在本地攒一个推不上去的提交，越攒越多。
            #
            # 注意：**不能加 --autostash**。autostash 会在 rebase 前把工作区存起来、
            # 结束后原样写回，而那一刻可能有别的进程正在往 journal/、stats/ 追加行
            # （每次调用都会写）。写回等于「整文件截断后重写」，落在中间的那次追加
            # 就被劈成两半——实测账本里出现过只剩尾段的坏行（` s"], "n_skills": 2…`）。
            # 这里不需要 autostash：走到推送这一步时工作区已被 commit 收拾干净。
            _rb = _pull_rebase()
            if _rb == 0:
                code, push_out, push_err = run_git_cmd(
                    ["push", "-u", "origin", "main"], EVOLUTION_DIR)
                if code == 0:
                    # rebase 会重写提交号：不重取的话，旧 SHA 会被记进 journal、
                    # 推送回执与收尾提交说明里，接手方照它去云端找不到那条记录。
                    # 条件不限于 has_changes：本地已有未推提交（ahead>0）而本轮
                    # 没有新改动时，rebase 同样会改写那个提交。
                    c_code, c_sha, _ = run_git_cmd(
                        ["rev-parse", "--short", "HEAD"], EVOLUTION_DIR)
                    if c_code == 0 and c_sha:
                        commit_sha = c_sha
            else:
                # 先脱敏再截断：反过来会把 `https://user:pass@host` 的 `@host` 切掉，
                # 脱敏正则失去锚点，密码就明文进了通知。
                push_err = redact_for_notify(
                    "%s | pull --rebase 失败 (rc=%s)" % (push_err, _rb), 300)
        if code == 0:
            push_success = True
            # 以「远端引用真的动了」为准，而不是猜：首次推送/ahead 算错都能被这一步兜住。
            _lr2, _lo2, _ = run_git_cmd(["ls-remote", "origin", "refs/heads/main"], EVOLUTION_DIR)
            _post_ok = _lr2 == 0 and bool((_lo2 or "").strip())
            if _post_ok:
                _post_remote = _lo2.split()[0]
                _remote_moved = bool(_post_remote and _post_remote != _pre_remote)
            if _post_ok and not _remote_moved:
                # push rc=0 但远端引用原地不动 = 本来就是最新的（up to date）。
                # 把它说成「成功推送」会让「没东西可推」与「真的推上去了」在日志里
                # 长得一模一样——事后排查时根本分不清。
                print("🎉 [OK] 私有远端已是最新（本轮没有新提交需要上传）")
            elif not _post_ok:
                # 探测失败不是「已推送」：明确标注未做引用比对，避免拿 rc=0 当证据。
                print("🎉 [OK] 推送命令返回 0（远端探测失败，未做引用比对，"
                      "请用 git ls-remote 自行确认）")
            else:
                print(f"🎉 [OK] 成功推送至个人私有 Git 仓库！(Commit: {commit_sha})")
        else:
            print(f"⚠️ [WARN] 私有远端推送提示: {redact_for_notify(push_err or push_out, 300)}")
            print("   💡 提示: 请确保已为私有远端配置好 SSH 密钥或凭据认证。")
            # --auto 的 stdout 被扔进 DEVNULL，错误只 print 就被吞了：
            # 必须同时进 stderr（落到 sync_auto.log），否则事后完全查不出为什么没推上去。
            print(f"[!] push 失败详情: {redact_for_notify(push_err or push_out, 300)}",
                  file=sys.stderr, flush=True)
            _set_sync_state("失败：推送到私有远端未成功")
    else:
        print("💡 [提示] 当前尚未配置私有远端 Git 地址 (可通过 --set-remote <url> 绑定)。本地私有版本已提交就绪。")
        _set_sync_state("完成：未配置私有远端，仅本地提交")

    # 本轮到底有没有「新东西」上云。并发调用会派生多个 --auto 子进程，后到的那些
    # 通常什么都不用推；如果它们也各写一条 journal + 回执，9 次调用能造出 9 次
    # 一模一样的提交与 9 行日志，把真正的记录淹没在噪音里。
    did_work = bool(has_changes or ahead > 0 or _remote_moved)
    if push_success and remote_url and not did_work:
        print("[*] 本轮没有新内容上云（并发调用的后到者），不写回执")
        _set_sync_state("无变更：没有需要上传的新内容")
        return True

    # 操作日志：拉取/推送是「上传技能到私有库」这条链路的落点，无论有没有改动都记一笔，
    # 否则「今天没同步」与「同步了但没东西可传」在事后看起来一模一样。
    journal_record(
        "repo.push",
        ok=bool(push_success or (not remote_url and remote_state != "error")),
        commit=commit_sha or None,
        files=len(staged),
        pushed=push_success,
        remote=(remote_display(remote_url) or None),
        message=redact_for_notify(message, 200),
        # 账本会进私有库并被同步，所以与通知同口径处理：远端只留主机、错误先脱敏。
        error=(redact_for_notify((push_err or push_out), 300)
               if ((remote_url or remote_state == "error") and not push_success) else None),
    )

    # 项目登记：把「推到了哪个 GitHub 库、哪个 commit」回填给本轮动过的项目。
    #
    # 回填严格排在推送成功之后：推送失败还写 pushed，接手方会以为云端已经有这份
    # 事实，于是按「去私有库拉一下就有」去做，结果什么也拉不到。
    # 登记库自己的失败绝不影响同步结果（它只是个索引，同步已经完成了）。
    if push_success and remote_url:
        try:
            import project_registry
            receipt = project_registry.flush_push(
                repo=(remote_display(remote_url) or None), branch="main", commit=commit_sha, until=staged_at)
            if receipt.get("pushed_projects"):
                print(f"[OK] 项目登记：{receipt['pushed_projects']} 个项目的推送回执已记录")
        except Exception as _e:
            print(f"[WARN] 项目登记回执写入失败（同步本身已成功）: {redact_for_notify(_e, 300)}")

        # 回执这段落盘必然让工作区再脏一次（journal 一条 + registry 事件/索引若干）。
        # 不补这一步，就只剩「数据上去了、回执留在本机」，本机与 origin 永远差几行。
        # 只补一轮，且只认回执前缀 —— 不是「脏就无限补轮」，这是一次收尾。
        #
        # 已知且有意接受的边界：若并发方在本轮 staged_at 之后写入了 registry 事件，
        # 它会被这一轮补轮**连数据一起**推上去，而 flush_push 的水位停在 staged_at，
        # 于是这条事件「已在云端、但本轮没有 push 回执」。下一轮的 flush_push 会补上
        # （条件 last_at > 水位且 <= 下一轮 until）——即：**数据不滞后，回执最多滞后
        # 一轮**。要做到零滞后，就得在推完补轮后再写一次回执、再推一次，形成自激循环；
        # 这条边界比多一个无限补轮更划算。
        _flush_receipts_commit(commit_sha)

    # 消息通知：只有「真的推上去了」或「本来就没配远端」才说「已同步」。
    # 原来无条件写「同步完成」，push 失败时照发——使用者看到「已同步」就不会再去
    # 检查云端，而那条记录根本不存在（与 rc 口径自相矛盾）。
    # 「读不出远端」不等于「没配远端」：那种情况下本轮什么都没推，不能报已同步。
    _sync_ok = bool(push_success or (not remote_url and remote_state != "error"))
    if notify and has_changes:
        try:
            from notify_push import broadcast_message
            # 标题与正文都来自纯函数 build_sync_notification：两个分支都脱敏（远端
            # URL 可能内嵌凭据、git 错误可能回显令牌），失败分支不说「已同步」。
            title, desp = build_sync_notification(
                message=message, commit_sha=commit_sha, remote_url=remote_url,
                sync_ok=_sync_ok, push_err=push_err or "", push_out=push_out or "")
            _rep = broadcast_message(title=title, desp=desp, tags="私有同步|进化")
            # 渠道级失败只记在返回值里、且明细打在 stdout —— 而 --auto 模式下 stdout
            # 是给调用方解析的 JSON，等于被丢弃。这里把失败数单独转到 stderr，
            # 才不会出现「以为通知发出去了、其实一个渠道都没送到」。
            try:
                _rep_d = _rep if isinstance(_rep, dict) else {}
                _failed = int(_rep_d.get("failed_count") or 0)
                _active = int(_rep_d.get("total_active_channels") or 0)
                _skipped = bool(_rep_d.get("skipped"))
            except Exception:
                _failed = 0
                _active = 0
                _skipped = False
            if _failed:
                try:
                    print("[!] 同步通知有 %d 个渠道发送失败（同步结论不受影响）"
                          % _failed, file=sys.stderr, flush=True)
                except Exception:
                    pass
            elif _active == 0 and not _skipped:
                # 「通知开着、配置里却没有任何已启用且能匹配上的渠道」→ 0 成功 0 失败，
                # 看起来像检查通过，实际一条都没发。
                try:
                    print("[!] 同步通知没有任何可用渠道（一条都没发出；"
                          "请检查 notifications.channels 与各渠道 enabled）",
                          file=sys.stderr, flush=True)
                except Exception:
                    pass
        except Exception as _ne:
            # 通知失败不得影响同步结论，但不能静默：否则「没收到通知」会被当成「没同步」。
            try:
                print("[!] 同步通知发送失败（同步结论不受影响）：%s: %s"
                      % (type(_ne).__name__, _ne), file=sys.stderr, flush=True)
            except Exception:
                pass

    # 有配远端但 push 失败时必须返回 False：旧实现无条件 return True，
    # 于是 `sync_evolution.py -m ...` 在推送失败时仍以 rc=0 退出，
    # 自动化把「没推上去」当成「推好了」（agy 第 55 轮 High #8）。
    if push_success:
        _set_sync_state("已推送")
    elif remote_state == "error":
        _set_sync_state("失败：无法读取私有远端配置（未推送、未确认云端状态）")
    elif not remote_url:
        _set_sync_state("完成：未配置私有远端，仅本地提交")
    return bool(push_success or (not remote_url and remote_state != "error"))


# 推送回执落在这些前缀下：journal（repo.push 记录）与 registry（推送回执事件/索引）。
# 收尾补轮只认它们，别的一律不碰 —— 这是「不越过本轮的边界」的机械判据。
RECEIPT_PREFIXES = ("journal/", "registry/")


def _flush_receipts_commit(base_commit: str = "") -> bool:
    """把「推送回执」这类由本轮自己写出来的脏数据再推一次（有界：一轮、只认回执路径）。

    为什么非要这一步：回执只能在 push **成功之后**写——推送失败还写 pushed，接手方
    会以为云端已有这份事实，按「去私有库拉一下就有」去做，结果拉不到。于是推送成功
    那一刻工作区必然又脏，而它承载的正是「这批事件已经上云」这一事实本身，留在本机
    就是账实不符（实测本机 40 行 / origin 39 行，差的恰是回执）。

    边界：只提交 journal/ 与 registry/ 前缀下的改动；一旦出现别的路径就整轮放弃，
    留给下一轮正常同步带走 —— 绝不顺手把这轮之外的别人数据一起提交。
    """
    try:
        # 关着记忆同步时，memory/ 的脏改动不算「非回执改动」，也不进这次补轮：
        # 否则一个改了记忆文件的用户会永远等不到回执上云（补轮每轮都整轮放弃）。
        memory_on = memory_sync_enabled()
        code, out, _ = _status_porcelain(memory_on)
        if code != 0:
            return False
        paths = []
        for line in out.splitlines():
            if not line.strip():
                continue
            # 不能按固定偏移切 `line[3:]`：run_git_cmd 对 stdout 做了整串 strip，
            # 首行的前导状态空格会被吃掉（`" M journal/x"` → `"M journal/x"`），
            # 于是 line[3:] 得到 `ournal/x` —— 前缀判据立刻失效，回执补轮被误跳过
            # （实测：日志里出现「还有 1 个非回执改动（ournal/… 等）」）。
            parts = line.strip().split(None, 1)
            if len(parts) < 2:
                continue
            p = parts[1]
            if " -> " in p:            # 重命名只认目标路径
                p = p.split(" -> ")[-1]
            p = p.strip().strip('"').replace("\\", "/")
            if p:
                paths.append(p)
        if not paths:
            return True                # 本来就没脏：本轮已经干净
        bad = [p for p in paths if not p.startswith(RECEIPT_PREFIXES)]
        if bad:
            print(f"[*] 回执补轮跳过：还有 {len(bad)} 个非回执改动（{bad[0]} 等），留待下一轮")
            return False
        # 只暂存回执两个前缀：显式 pathspec 而不是 add -A —— 万一 status 与 add 之间
        # 又落进了别的路径（并发写记忆/事件），也不会被顺手带上云端。
        run_git_cmd(["add", "-A", "--", "journal", "registry"], EVOLUTION_DIR)
        code, _c, err = run_git_cmd(
            ["commit", "-m", "chore: push receipts for %s" % (base_commit or "HEAD")],
            EVOLUTION_DIR)
        if code != 0:
            print(f"[WARN] 回执提交失败（数据已上云，回执留待下一轮）: {redact_for_notify(err, 300)}",
                  file=sys.stderr, flush=True)
            return False
        code, p_out, p_err = run_git_cmd(["push", "-u", "origin", "main"], EVOLUTION_DIR)
        if code != 0 and os.environ.get("AUTO_SKILLS_SYNC_NO_REBASE", "") != "1":
            if _pull_rebase() == 0:
                code, p_out, p_err = run_git_cmd(
                    ["push", "-u", "origin", "main"], EVOLUTION_DIR)
        if code != 0:
            print(f"[WARN] 回执推送失败（下一轮会再带上）: {redact_for_notify(p_err or p_out, 300)}",
                  file=sys.stderr, flush=True)
            return False
        print("[OK] 推送回执已补轮上云（本机与 origin 已齐平）")
        return True
    except Exception as _e:  # noqa: BLE001
        print(f"[WARN] 回执补轮异常（数据已上云，回执留待下一轮）: {redact_for_notify(_e, 300)}",
              file=sys.stderr, flush=True)
        return False


AUTO_SYNC_LOCK = "auto_sync.lock"
AUTO_SYNC_TTL = 180  # 秒：锁比这更老就视为上一轮已死，可重入
# 撞锁后的有界等待参数。等待总上限必须明显小于 TTL：等到的若是一个死进程留下的锁，
# TTL 未到就抢不走，白等到超时。90s / 5s = 最多重试 18 次。
AUTO_SYNC_WAIT_MAX = 90.0
AUTO_SYNC_WAIT_POLL = 5.0


def _pid_alive(pid: int) -> bool:
    """只读探测进程是否还活着（用于提前回收崩溃进程留下的锁）。

    为什么不用 `os.kill(pid, 0)`：在 Windows 上 os.kill 除 CTRL_C/CTRL_BREAK 外
    一律走 TerminateProcess —— 那会真的把持锁进程杀掉。这里改用 OpenProcess +
    GetExitCodeProcess，纯只读。打不开句柄（别的用户/提权进程/权限不足）时保守
    当作「还活着」，宁可多等一轮，也不误抢别人的锁。
    """
    if not pid:
        return True
    try:
        if os.name == "nt":
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                # OpenProcess 失败要分两种情况，混为一谈会让这个探测彻底失效：
                #   · ERROR_INVALID_PARAMETER(87)：pid 不存在（进程已退出）→ 确实死了；
                #   · ERROR_ACCESS_DENIED(5)：进程存在但打不开（别的用户/提权）→ 当活着。
                # 复查实测踩过：一律 return True 时，崩溃的 --auto 留下的锁要等满
                # 180s TTL 才能回收，期间所有等锁者都白等到超时。
                err = k32.GetLastError()
                return err != 87
            try:
                code = ctypes.c_ulong()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return True
                return code.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        os.kill(int(pid), 0)          # POSIX：信号 0 只做存在性检查
        return True
    except PermissionError:
        # POSIX：进程存在但不属于本用户（EPERM）——那是「活着但打不开」，
        # 与 Windows 的 ERROR_ACCESS_DENIED 同义。判成死会误抢别人正在用的锁。
        return True
    except Exception:
        return False


def _acquire_auto_sync_lock() -> Optional[str]:
    """原子地拿上传锁：拿到返回本次 token，拿不到返回 None。

    必须用 O_CREAT|O_EXCL：「先 exists() 再 write_text()」那种写法两路 agent
    同一毫秒都会以为自己是第一个，于是并发出两个 git push 抢 index.lock，全失败。

    锁内容 {pid, token, ts}：
      · token 让释放者校验所有权 —— 超时退出或被强杀的旧进程不能删掉新进程的锁；
      · 空文件/半截文件不算「已过期」：刚 O_EXCL 创建、还没写进内容的那个窗口里，
        按 mtime 给 5 秒宽限，否则第二个进程会立刻把第一把锁抢走；
      · 崩溃残留靠 TTL 过期回收，最长挡 AUTO_SYNC_TTL 秒（不设 pid 探测：
        os.kill(pid, 0) 在 Windows 上会真的 TerminateProcess，太危险）。
    """
    lock = EVOLUTION_DIR / AUTO_SYNC_LOCK
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        return None
    now = datetime.now().timestamp()
    token = "%d-%d-%s" % (os.getpid(), int(now * 1000), uuid.uuid4().hex[:8])
    payload = json.dumps({"pid": os.getpid(), "token": token, "ts": now})
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            holder = {}
            try:
                raw = lock.read_text(encoding="utf-8").strip()
                if raw:
                    holder = json.loads(raw)
            except Exception:
                holder = {}
            if not isinstance(holder, dict):
                holder = {}
            try:
                started = float(holder.get("ts") or 0)
            except Exception:
                started = 0.0
            if not started:
                try:
                    age = now - lock.stat().st_mtime
                except Exception:
                    age = AUTO_SYNC_TTL + 1
                if age < 5:
                    return None       # 别人刚创建、还没写内容，让给它
                started = 0.0         # 陈旧空文件：按过期处理
            if now - started < AUTO_SYNC_TTL:
                # 持锁进程已经死了就立刻回收，不必等满 TTL：否则这 TTL 秒内所有
                # 等锁的 --auto 子进程会一个个等到 AUTO_SYNC_WAIT_MAX 超时放弃，
                # 那正是「本轮没上云」的来源。pid 探测失败时保守返回 True。
                try:
                    hpid = int(holder.get("pid") or 0)
                except Exception:
                    hpid = 0
                if hpid and not _pid_alive(hpid):
                    try:
                        lock.unlink()
                    except Exception:
                        return None
                    continue
                return None           # 上一轮还在跑，本轮跳过（不是失败）
            try:
                lock.unlink()
            except Exception:
                return None
            continue
        except Exception:
            return None
        try:
            os.write(fd, payload.encode("utf-8"))
        except Exception:
            pass
        finally:
            try:
                os.close(fd)
            except Exception:
                pass
        return token
    return None


def _acquire_auto_sync_lock_wait(max_wait: float = AUTO_SYNC_WAIT_MAX,
                                 poll: float = AUTO_SYNC_WAIT_POLL) -> str:
    """有界等待抢锁：撞锁不再等于「这一轮不上云」。

    背景（实测）：并发两条调用各自派生子进程，先到的持锁推送，后到的直接
    `return False` —— 那一轮的数据留在本机，只能寄望「将来某次无关调用顺带推走」；
    若它恰好是最后一轮就永远不上云（本项目一次 3 并发实测滞留 6 行，靠一个外部
    无关调用的巧合才拉齐）。等待发生在 detached 的 --auto 子进程里，调用方早已
    返回，所以这里等多久都不伤调用方——只要不越过锁 TTL。
    """
    deadline = time.time() + max(0.0, float(max_wait))
    token = _acquire_auto_sync_lock()
    if token:
        return token
    while time.time() < deadline:
        time.sleep(max(0.5, float(poll)))
        token = _acquire_auto_sync_lock()
        if token:
            return token
    return ""


def release_auto_sync_lock(token: str) -> None:
    """只释放自己持有的锁：token 对不上就不动。"""
    if not token:
        return
    lock = EVOLUTION_DIR / AUTO_SYNC_LOCK
    try:
        raw = lock.read_text(encoding="utf-8").strip()
        holder = json.loads(raw) if raw else {}
    except Exception:
        return
    if not isinstance(holder, dict) or holder.get("token") != token:
        return
    try:
        lock.unlink()
    except Exception:
        pass


def auto_sync_private_evolution(reason: str = "invoke") -> bool:
    """每轮调用后自动上传私有库（用户 2026-11-30 要求：调用每轮都要上传）。

    返回「是否已派生出一次上传」，不代表上传成功——真正的成功由 --auto 子进程
    写 repo.push 操作日志来证明。

    四条硬约束，缺一条就会伤到调用方：
      1. 绝不在此线程里跑 git：本函数在 route / nm_register 的关键路径上，
         route 的 stdout 是 JSON 契约，任何阻塞或打印都会毁掉调用方。
      2. 隔离环境一律不推：测试会把 AUTO_SKILLS_DB_ISOLATE / _STATS_DIR /
         _JOURNAL_DIR 指到临时目录，那时推上去的是别人的真实私有库。
      3. 同一时刻只允许一个上传：**由子进程自己抢锁**（`_acquire_auto_sync_lock_wait`）。
         早先是「父进程抢锁、把 token 交给子进程」，可锁里记的是**父进程** pid，而调用方
         典型形状是一次 CLI 调用——派生子进程后立刻退出，下一个调用者据此把这条锁判成
         「已死」并抢走，两个 `git push` 并行（实测：持锁子进程仍在跑时抢锁成功）。
         中间试过「派生后把持有者 pid 改写成子进程」，但 Popen 与改写之间的窗口、以及
         环境里残留/伪造 AUTO_SYNC_TOKEN 的路径都能绕过锁。现在父进程**完全不碰锁**：
         锁只由真正干活的子进程创建与释放，「锁里那个 pid 死没死」与「有没有人在上传」
         永远指向同一个进程，也不再有任何需要父进程归还的锁。
    """
    log = None
    try:
        # 隔离信号一个都不能漏：漏一个就把测试数据写进真私有库并推上 GitHub。
        # REGISTRY_DIR 尤其危险 —— _test_registry.py 只隔离它，却会真跑 route。
        # 这五个都是**路径型**变量：非空即代表被隔离。
        for env in ("AUTO_SKILLS_DB_ISOLATE", "AUTO_SKILLS_STATS_DIR",
                    "AUTO_SKILLS_JOURNAL_DIR", "AUTO_SKILLS_REGISTRY_DIR",
                    "AUTO_SKILLS_MEMORY_DIR"):
            if (os.environ.get(env) or "").strip():
                return False
        # SYNC_DISABLE 是**开关型**变量，必须按真值判、不能按「非空即真」：
        # 显式写 `AUTO_SKILLS_SYNC_DISABLE=0`（或 false/off）的意思是「明确没禁用」，
        # 当成禁用等于让一个 false 静默关掉上传，事后完全看不出为什么没同步。
        if str(os.environ.get("AUTO_SKILLS_SYNC_DISABLE") or "").strip().lower() in (
                "1", "true", "yes", "on", "y"):
            return False
        _bg_url, _bg_state = _probe_private_remote()
        if _bg_state == "error":
            # 读不出远端 ≠ 没配远端：静默 return 会让调用方以为「没有需要上传的内容」。
            # 日志与 stderr 两处都要留：日志给人事后查，stderr 给本轮调用方当场看见
            # （stdout 是调用方的 JSON 契约，不能碰）。
            try:
                with open(EVOLUTION_DIR / "sync_auto.log", "a", encoding="utf-8") as _lg:
                    _lg.write("[!] 无法读取私有远端配置，本轮未派生上传（%s）\n"
                             % datetime.now().isoformat(timespec="seconds"))
            except Exception:
                pass
            note_optional_failure("私有库同步调度", OSError("无法读取私有远端配置"))
            return False
        if not _bg_url:
            return False
        # 父进程不抢锁、也不把任何 token 交给子进程（见 docstring 第 3 条）：
        # 抢不到锁**不再**等于「本轮不上云」——子进程自己等锁，它是 detached 的，
        # 等待不占调用方一点时间（实测 3 并发曾滞留 6 行，靠无关调用巧合才拉齐）。
        kwargs = {
            "cwd": str(SCRIPT_DIR),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "close_fds": True,
        }
        log = open(EVOLUTION_DIR / "sync_auto.log", "a", encoding="utf-8")
        kwargs["stderr"] = log
        kwargs["env"] = dict(os.environ)
        if os.name == "nt":
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP：父进程立刻返回，
            # 子进程不继承控制台，也不会被调用方的退出带走。
            kwargs["creationflags"] = 0x00000008 | 0x00000200
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--auto"], **kwargs)
        return True
    except Exception as error:
        # 这里没有锁要归还：父进程从头到尾没碰过 auto_sync.lock。
        note_optional_failure("私有库同步调度", error)
        return False
    finally:
        # 子进程拿到的是自己的句柄副本，父进程这里必须关，否则每次调用漏一个 fd
        # （常驻调用方会慢慢攒到句柄上限）。
        if log is not None:
            try:
                log.close()
            except Exception:
                pass


def print_status():
    ensure_private_git_repo()
    remote = get_private_remote_url()
    code, head, _ = run_git_cmd(["rev-parse", "--short", "HEAD"], EVOLUTION_DIR)
    code, st, _ = _status_porcelain(memory_sync_enabled(), short=True)

    cs_dir = EVOLUTION_DIR / "custom_skills"
    custom_skills = [d.name for d in cs_dir.iterdir() if d.is_dir() and not d.name.startswith(".")] if cs_dir.exists() else []

    print("\n" + "=" * 70)
    print("🧬 auto-skills 用户个人私有进化 Git 仓库状态")
    print("=" * 70)
    print(f"- 本地私有目录 : {EVOLUTION_DIR}")
    print(f"- 当前分支版本 : main ({head or '初始'})")
    print(f"- 私有远端仓库 : {remote_display(remote) or '<未配置私有远端 (仅本地跟踪)>'}")
    print(f"- 自定义技能数 : {len(custom_skills)} 个 ({', '.join(custom_skills) or '暂无'})")
    print(f"- 待暂存/改动  : {len(st.splitlines()) if st.strip() else 0} 处改动")
    print("=" * 70)
    print("💡 常用命令：")
    print("  - 绑定私有库: python scripts/sync_evolution.py --set-remote 'git@github.com:user/my-skills.git'")
    print("  - 拉取私有库: python scripts/sync_evolution.py --pull")
    print("  - 一键提交推送: python scripts/sync_evolution.py -m '同步新增的私有技能与笔记'")
    print("  - 状态查验: python scripts/sync_evolution.py --status\n")


# --auto 的唯一结论来源：由 sync_private_evolution 在各出口显式写下，
# 而不是靠事后匹配输出文本（「成功推送」与「无待提交改动」在无变更轮次会同时出现，
# 谁先命中谁错）。
_AUTO_SYNC_STATE = ""


def _set_sync_state(text: str) -> None:
    global _AUTO_SYNC_STATE
    _AUTO_SYNC_STATE = text


def _first_reason(text: str) -> str:
    """从被捕获的 stderr 里取第一条诊断的可读正文（压进同一行状态用）。"""
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        for _p in ("[WARN]", "[!]", "[ERROR]", "[FAIL]"):
            if s.startswith(_p):
                return s[len(_p):].strip()[:120]
        return s[:120]
    return ""


def main():
    parser = argparse.ArgumentParser(description="auto-skills 用户个人私有进化仓库自动同步与 Git 推送引擎")
    parser.add_argument("--status", action="store_true", help="查看私有进化仓库状态与远端配置")
    parser.add_argument("--pull", action="store_true", help="从私有远端拉取最新技能与配置（多端回收）")
    parser.add_argument("--set-remote", help="设置或更新私有 Git 远端仓库 URL (可传 '' 清除)")
    parser.add_argument("-m", "--message", default="chore: sync user private evolution assets", help="提交信息")
    parser.add_argument("--no-notify", action="store_true", help="不发送多渠道广播通知")
    parser.add_argument("--auto", action="store_true",
                        help="内部：每轮调用后的静默上传（不打印不通知，结束释放锁）")

    args = parser.parse_args()

    if args.set_remote is not None:
        set_private_remote_url(args.set_remote)
        sys.exit(0)

    if args.status:
        print_status()
        sys.exit(0)

    if args.pull:
        ok = pull_private_evolution()
        sys.exit(0 if ok else 1)

    if args.auto:
        # 每轮调用后的静默上传：失败只留痕，绝不打断调用方；无论成败都要放锁，
        # 而且只放自己那把（token 校验），否则超时退出的旧进程会删掉新进程的锁。
        #
        # 锁**只在这里拿**：不读环境里的 token。早先父进程抢锁再把 token 通过环境交给
        # 子进程，于是 `AUTO_SYNC_TOKEN=bogus python sync_evolution.py --auto` 就能完全
        # 跳过抢锁直接推送（独立复查指出），而残留的旧 token 也会造成同样的无锁并发。
        token = _acquire_auto_sync_lock_wait()
        if not token:
            print("[auto] 本轮跳过：等锁超时，未上传（数据仍在工作区）",
                  file=sys.stderr, flush=True)
            sys.exit(0)
        try:
            # 数据先推一次；回执（journal 的 repo.push + flush_push 的 registry 事件）
            # 只能在 push 成功之后写，所以由 sync_private_evolution 内部再做一次
            # 「只认回执路径」的收尾提交 —— 否则回执永远留在本机，「每轮都推」
            # 就名不副实（本机数据与 origin 长期差几行，账实不符）。
            #
            # 退出码合同不变（--auto 恒 0：它是后台派生的尽力而为工作），但**结果必须
            # 留痕**：本进程的 stdout 被父进程接到 DEVNULL，只有 stderr 会落进
            # .evolution/sync_auto.log。此前返回值被直接丢弃，于是「无变更」「提交失败」
            # 「推送失败」在日志里长得一模一样（都只有一片空白），事后完全查不出
            # 这一轮到底推没推上去。2026-12 按评审意见补。
            _buf, _errbuf = io.StringIO(), io.StringIO()
            try:
                # 两路都要抓：rebase 守卫等诊断写的是 stderr，只抓 stdout 会让它们
                # 原样漏进日志，再被汇总成一句错的「推送失败」。
                with contextlib.redirect_stdout(_buf), contextlib.redirect_stderr(_errbuf):
                    _ok = sync_private_evolution(
                        message="chore: auto sync after invoke", notify=False)
            except Exception as _e:
                _r = _first_reason(_errbuf.getvalue())
                print("[auto] 本轮失败：同步异常 %s%s"
                      % (type(_e).__name__, ("｜" + _r) if _r else ""),
                      file=sys.stderr, flush=True)
            else:
                _state = _AUTO_SYNC_STATE or ("已推送" if _ok else "失败：未知原因")
                if not _ok or _state.startswith(("失败", "跳过")):
                    _r = _first_reason(_errbuf.getvalue())
                    if _r:
                        _state = "%s｜%s" % (_state, _r)
                # 自动模式只输出一条状态：多行会掩盖「本轮到底成没成」。
                print("[auto] 本轮%s" % _state, file=sys.stderr, flush=True)
        finally:
            release_auto_sync_lock(token)
        sys.exit(0)

    # 默认执行同步：必须把结果映射到退出码（同 --pull 的写法）
    _ok = sync_private_evolution(message=args.message, notify=not args.no_notify)
    sys.exit(0 if _ok else 1)


if __name__ == "__main__":
    main()
