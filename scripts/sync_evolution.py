#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_evolution.py — 审核私有库的同步范围，按需提交和推送。

只处理已初始化的独立仓库。同步前核对文件范围、内容、分支和未发布历史。
本机配置、凭据、运行状态和用户已暂存的改动保留原状。
自动同步需要当前仓库显式绑定远端并启用 auto_push。
只有远端确认新提交后才记推送回执。预览不写盘，也不访问远端。

用法示例：
    # 查看当前私有进化仓库状态与远端配置
    python scripts/sync_evolution.py --status
    python scripts/sync_evolution.py --plan --json
    python scripts/sync_evolution.py --explain PROJECT.md --json

    # 从私有库拉取另一台机器推送的合规内容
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
    from .runtime_io import configure_cli_streams, checked_jsonl_opener, file_lock, note_optional_failure, process_alive as _pid_alive
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path and not any(
            _os.path.normcase(_os.path.abspath(p)) == _os.path.normcase(_here)
            for p in _sys.path if isinstance(p, str)):
        _sys.path.insert(0, _here)
    from runtime_io import configure_cli_streams, checked_jsonl_opener, file_lock, note_optional_failure, process_alive as _pid_alive
if __package__:
    from . import private_sync_policy as policy
else:
    import private_sync_policy as policy

import json
import math
import time
import uuid
import argparse
import urllib.parse
import io
import contextlib
import subprocess
from pathlib import Path
from datetime import datetime
from typing import List, Any, Optional, Tuple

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


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"
_ENTRY_LAYOUT = Path(__file__).absolute().parent.parent


def _validate_entry() -> Path:
    """先验证入口再检查配置、Git、锁和日志。宿主目录链接由脚本真实路径定位快照。"""
    if _ENTRY_LAYOUT != SKILL_ROOT and os.path.normcase(_ENTRY_LAYOUT.parent.name) == ".dist":
        policy.validate_evolution_root(_ENTRY_LAYOUT / ".evolution")
    return policy.validate_evolution_root(EVOLUTION_DIR)


def _require_sync_entry() -> Path:
    root = _validate_entry()
    policy.require_outbound()
    return root


# 操作日志：日志模块缺失也不该让同步失败（一条记录 vs 一次同步，后者更重要）
try:
    if __package__:
        from .op_journal import (journal_file as local_journal_file,
                                 record as journal_record, summary_file as journal_file)
    else:
        from op_journal import (journal_file as local_journal_file,
                                record as journal_record, summary_file as journal_file)
except Exception:  # pragma: no cover - 仅在文件被拆散时发生
    def journal_record(*_a, **_k):
        return False

    def journal_file():
        return None

    def local_journal_file():
        return None


GIT_TIMEOUT = 90  # 秒：后台推送卡死时不能把锁和进程一起挂住


def run_git_cmd(args: List[str], cwd: Path) -> Tuple[int, str, str]:
    """跑一条 git 命令，永不抛异常。后台 --auto 场景下这三点不钉死就是挂死：

      · timeout：远端不可达或凭据要弹窗时 git 会一直等，不设超时等于永久占锁；
      · GIT_TERMINAL_PROMPT=0 / GCM_INTERACTIVE=never：非交互环境必须禁止弹窗询问；
      · CREATE_NO_WINDOW：子进程是 DETACHED_PROCESS，再起控制台程序会闪窗口。
    """
    env = policy.git_environment()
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
    "secrets/",
    "/config.yaml",
    "/memory/config.yaml",
    "/memory/projects/index.json",
    "/obsidian_sync/config.json",
    "/journal/local/",
    "/journal/ops-*.jsonl",
    "*.autoskills.guard",
    "/knowledge/*",
    "!/knowledge/approved/",
    "/knowledge/approved/*",
    "!/knowledge/approved/*.json",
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
    "registry/.local/",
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
    """仅供显式设置远端时初始化本地仓库。实际内容留给策略审核后的同步。"""
    try:
        _require_sync_entry()
        EVOLUTION_DIR.mkdir(parents=True, exist_ok=True)
        if not policy._check_root(EVOLUTION_DIR):
            code, _, _ = run_git_cmd(["init", "-b", "main"], EVOLUTION_DIR)
            if code:
                print("[ERROR] 初始化私有仓库失败", file=sys.stderr)
                return False
            if __package__:
                from .private_repo import _ensure_gitignore
            else:
                from private_repo import _ensure_gitignore
            if not _ensure_gitignore(EVOLUTION_DIR):
                return False
        return True
    except (OSError, policy.PolicyError):
        print("[ERROR] 无法访问私有仓库", file=sys.stderr)
        return False


def get_private_remote_url() -> str:
    return _probe_private_remote()[0]


def _probe_private_remote() -> Tuple[str, str]:
    """读私有远端配置，并把「未配置」与「读不出来」分开。

    `git config --get` 的退出码：0=有值、1=没有这个键（真的未配置）、其他=读取失败
    （仓库损坏、权限、config 语法错误）。旧实现把三者都当「未配置」，于是远端明明
    配着却读不出来时，会返回成功并公告「未配置私有远端，仅本地提交」——使用者
    以为内容只在本地，而云端那份可能才是权威。
    """
    try:
        _validate_entry()
    except policy.PolicyError:
        return "", "error"
    if not (EVOLUTION_DIR / ".git").exists():
        return "", "absent"
    code, out, err = run_git_cmd(["config", "--local", "--get", "remote.origin.url"], EVOLUTION_DIR)
    _val = (out or "").strip()
    if code == 0:
        return _val, ("configured" if _val else "absent")
    if code == 1 and not (err or "").strip():
        return "", "absent"
    return "", "error"


def set_private_remote_url(url: str) -> bool:
    url = url.strip()
    if url.startswith("-") or "\r" in url or "\n" in url:
        print("[ERROR] 无效的远端地址", file=sys.stderr)
        return False
    try:
        _require_sync_entry()
        if not url and not policy._check_root(EVOLUTION_DIR):
            print("[OK] 私有仓库未绑定远端。")
            return True
        with policy.repository_lock(EVOLUTION_DIR, AUTO_SYNC_WAIT_MAX):
            if url and not ensure_private_git_repo():
                return False
            return _set_remote_locked(url)
    except (OSError, policy.PolicyError):
        print("[ERROR] 无法锁定私有仓库，未修改远端", file=sys.stderr)
        return False


def _set_remote_locked(url: str) -> bool:
    current, state = _probe_private_remote()
    if state == "error":
        print("[ERROR] 无法读取现有远端配置，未改动", file=sys.stderr)
        return False
    if not url:
        if current and run_git_cmd(["remote", "remove", "origin"], EVOLUTION_DIR)[0]:
            print("[ERROR] 无法移除现有远端", file=sys.stderr)
            return False
        print("[OK] 私有仓库未绑定远端。")
        return True
    if current == url:
        print("[OK] 私有远端保持原设置")
        return True
    command = "set-url" if current else "add"
    code, _, _ = run_git_cmd(["remote", command, "origin", url], EVOLUTION_DIR)
    print("[ERROR] 设置私有远端失败" if code else "[OK] 私有远端已设置")
    return code == 0


def pull_private_evolution() -> bool:
    """显式拉取只做审核后的快进，不覆盖本机排除项或用户已有的改动。"""
    try:
        _require_sync_entry()
        if not policy._check_root(EVOLUTION_DIR):
            return _blocked("尚未初始化私有仓库，未拉取")
        with policy.repository_lock(EVOLUTION_DIR, AUTO_SYNC_WAIT_MAX):
            scope = _scope_now()
            result = policy.pull(EVOLUTION_DIR, scope, current_scope=_scope_now)
            if not result["ok"]:
                reasons = result.get("history_reasons", {})
                evidence = "、".join("%s %d" % item for item in sorted(reasons.items()))
                detail = result["reason"] + ("，" + evidence if evidence else "")
                hint = _POLICY_HINTS.get(result["reason"], "")
                return _blocked(("私有库拉取未完成（%s），未执行自动变基或暂存。%s" %
                                 (detail, hint)).rstrip())
            if not result["changed"]:
                print("[OK] 本地分支已包含远端的提交。")
                return True
            print("[OK] 私有库已快进，涉及 %d 个文件。" % result["files"])
            # 接收记录不再产生待发送内容。只查本机日志的状态，旧件和暂存由用户处理。
            try:
                entry = local_journal_file()
                if entry is not None and entry.parent == EVOLUTION_DIR / "journal" / "local":
                    rel = entry.relative_to(EVOLUTION_DIR).as_posix()
                    plan = policy.Plan(scope)
                    pending = policy._status_paths(EVOLUTION_DIR, plan, rel)
                    tracked = policy._git(EVOLUTION_DIR, "ls-files", "-z", "--", rel)[1]
                    if not plan.conflicts and not tracked and pending.get(rel, ("??", ""))[0] == "??":
                        if not journal_record("repo.pull", local_only=True, ok=True,
                                              before=result["before"] or None, after=result["after"],
                                              files=result["files"]):
                            print("[WARN] 已拉取，本机日志未更新", file=sys.stderr)
            except (policy.PolicyError, OSError, ValueError):
                print("[WARN] 已拉取，本机日志未更新", file=sys.stderr)
            return True
    except (policy.PolicyError, OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, policy.PolicyError) else type(exc).__name__
        return _blocked("无法检查私有仓库（%s），未拉取" % reason)


MEMORY_EXCLUDE_MARK = policy.MEMORY_EXCLUDE_MARK


def _stage_all(memory_sync_on: bool) -> bool:
    """供显式仅暂存操作使用，范围与正式提交流程一致。"""
    try:
        scope = policy.load_scope(EVOLUTION_DIR, memory=memory_sync_on)
        plan = policy.inspect(EVOLUTION_DIR, scope, tracked=False)
        if not plan.repository or plan.conflicts or plan.branch != "main":
            return False
        policy.stage(EVOLUTION_DIR, plan)
        return True
    except policy.PolicyError as exc:
        print("[!] 暂存未完成：%s" % exc, file=sys.stderr)
        return False


def _status_porcelain(memory_sync_on: bool, short: bool = False):
    """兼容旧调用，只汇报策略允许且尚未由用户暂存的变更。"""
    try:
        scope = policy.load_scope(EVOLUTION_DIR, memory=memory_sync_on)
        plan = policy.inspect(EVOLUTION_DIR, scope, tracked=False)
        if not plan.repository:
            return 1, "", "not-initialized"
        return 0, "\n".join((" D " if v is None else " M ") + k
                            for k, v in plan.selected.items()), ""
    except policy.PolicyError as exc:
        return 1, "", str(exc)


def _rebase_in_progress() -> bool:
    """只读判断人工变基状态，永远不自动中止或清理用户操作。"""
    code, out, _ = run_git_cmd(["rev-parse", "--git-dir"], EVOLUTION_DIR)
    if code != 0:
        return False
    gd = Path((out or "").strip())
    if not gd.is_absolute():
        gd = EVOLUTION_DIR / gd
    return (gd / "rebase-merge").exists() or (gd / "rebase-apply").exists()


def _pull_rebase() -> int:
    """旧接口保留整数退出码。实际走统一的审核与快进流程，保留本地工作树和暂存。"""
    return 0 if pull_private_evolution() else 1


def _memory_sync_status() -> Tuple[bool, str]:
    """预览与同步只读同一份记忆设置，诊断不经由全局输出流。"""
    try:
        root = _validate_entry()
        if __package__:
            from . import agent_memory
        else:
            import agent_memory
        return agent_memory.sync_config_status(root / "memory")
    except ImportError:
        return False, "memory-module-unavailable"
    except Exception:
        return False, "memory-config-unreadable"


def memory_sync_enabled() -> bool:
    """记忆只在当前私库下的设置明确启用时参与同步。"""
    return _memory_sync_status()[0]


def apply_memory_sync_policy() -> bool:
    """只维护本工具生成的排除块，不动独立 worktree 或用户规则。"""
    root = _require_sync_entry()
    enabled = memory_sync_enabled()
    try:
        policy.refresh_memory_exclude(root, enabled)
    except (OSError, policy.PolicyError) as exc:
        if isinstance(exc, policy.PolicyError) and str(exc) == "memory-filter-changed":
            raise
        print("[WARN] 本机忽略规则未更新。请核对 .git/info/exclude 和本机权限，"
              "本次仍按 Git 可见文件及同步范围审核。", file=sys.stderr)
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


def _private_message(text: str, limit: int = 800) -> str:
    """私库说明和通知先检查整段原文，避免截断后丢失路径或会话的判断依据。"""
    try:
        if policy.payload_reason("COMMIT_MESSAGE", text.encode("utf-8")):
            return "[含私有信息或无法核实，已隐去]"
        return redact_for_notify(text, limit)
    except Exception:
        return "[私有信息检查未完成，已隐去]"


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
    _msg = _private_message(message, 200)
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
         f"- **推送错误**：{_private_message(push_err or push_out or '未知')}\n"
         f"- **时间**：{_stamp}\n\n"
         f"*内容仅在本机，请修复远端认证后重跑*"),
    )


def _scope_now():
    return policy.load_scope(EVOLUTION_DIR, memory=memory_sync_enabled())


def _blocked(reason: str) -> bool:
    _set_sync_state("未同步：" + reason)
    print("[!] " + reason, file=sys.stderr, flush=True)
    return False


def sync_private_evolution(message: str = "chore: sync user private evolution assets",
                           notify: bool = True, *, auto: bool = False) -> bool:
    """同步现有私库。自动和手动入口共用同一进程锁与逐文件策略。"""
    _set_sync_state("")
    if auto and _auto_disabled():
        return _blocked("自动同步已关闭或当前为隔离环境")
    try:
        _require_sync_entry()
        if not policy._check_root(EVOLUTION_DIR):
            return _blocked("尚未初始化私有仓库，本轮未创建或上传")
        scope = policy.load_scope(EVOLUTION_DIR, memory=memory_sync_enabled())
        if auto and (not scope.auto_push or _auto_disabled()):
            return _blocked("自动同步已关闭或当前为隔离环境")
        with policy.repository_lock(EVOLUTION_DIR, AUTO_SYNC_WAIT_MAX):
            if _scope_now() != scope:
                return _blocked("等待期间同步配置已更改，本轮暂停")
            push_success = _sync_selected(scope, message, notify, auto)
    except policy.PolicyError as exc:
        return _blocked(_POLICY_HINTS.get(str(exc), "私库策略或 Git 检查未通过（%s）" % exc))
    except (ValueError, OSError) as exc:
        return _blocked("未能访问或锁定私有仓库（%s）" % type(exc).__name__)
    return push_success


def _sync_selected(scope, message, notify, auto):
    _require_sync_entry()
    remote_url, remote_state = _probe_private_remote()
    if remote_state == "error":
        return _blocked("无法读取远端配置，未提交或推送")
    if auto and not remote_url:
        return _blocked("尚未配置私有远端，未触发自动提交")
    # 审查前先确认工作分支，避免在错误分支上生成记忆快照。
    if policy._git(EVOLUTION_DIR, "symbolic-ref", "--quiet", "HEAD")[1].strip() != b"refs/heads/main":
        return _blocked("当前分支不是 main，未提交或推送")
    if policy._ongoing_operation(EVOLUTION_DIR):
        return _blocked("私有库有尚未结束的 Git 操作，本轮未提交或推送")
    if apply_memory_sync_policy() != scope.memory:
        return _blocked("记忆同步设置已变化，请重试")
    if scope.memory and policy.dirty_paths(EVOLUTION_DIR, "memory", scope=scope):
        print("[*] 记忆层存在本地变更，保留原文件并跳过外部快照。")
    elif scope.memory:
        try:
            if __package__:
                from .agent_memory import pull_from_dsh
            else:
                from agent_memory import pull_from_dsh
            stats = pull_from_dsh(journal=False)
            if stats.get("failed") or stats.get("agents_md") == "error":
                print("[WARN] 部分记忆快照未更新，继续审核其他已有文件", file=sys.stderr)
        except Exception as exc:
            print("[WARN] 快照未更新（%s），继续审核其他已有文件" % type(exc).__name__,
                  file=sys.stderr)

    staged_at = datetime.now().astimezone().isoformat(timespec="seconds")
    plan = policy.inspect(EVOLUTION_DIR, scope, tracked=False)
    if plan.conflicts or plan.branch != "main":
        return _blocked("工作分支不匹配或索引存在冲突")
    if plan.excluded:
        print("[*] 本轮另有 %d 项留在本机，含用户已暂存 %d 项。可用 --plan 查看原因。"
              % (sum(plan.excluded.values()), plan.prestaged))
    if remote_url:
        base = policy._reference(EVOLUTION_DIR, "refs/remotes/origin/main")
        if base and base != plan.head:
            if not plan.head or not policy._git(EVOLUTION_DIR, "merge-base", "--is-ancestor",
                                                plan.head, base, allow=(0, 1, 128))[0]:
                return _blocked("本机落后于已知的远端 main。请先用 --plan 核对待收资料，再显式 --pull")
            reviewed = policy.history(EVOLUTION_DIR, scope, plan.head, base)
            if reviewed["history_blocked"]:
                if "approval-changed" in reviewed["history_reasons"]:
                    return _blocked(_POLICY_HINTS["approval-changed"] + "可用 --plan 查看分类计数。")
                return _blocked("已有待推历史不符合当前策略或分支已分歧，历史未改写。请用 --plan 检查")
    else:
        base = ""
    expected_origin = None
    if remote_url and (plan.selected or (plan.head and plan.head != base)):
        if _probe_private_remote()[0] != remote_url:
            return _blocked("私有远端在等待期间已变更，本轮暂停")
        expected_origin = policy._origin(EVOLUTION_DIR)
    if _scope_now() != scope:
        return _blocked("审核期间同步设置已变化，本轮未提交或推送")
    safe_message = _private_message(message, 200)
    result = policy.commit(EVOLUTION_DIR, plan, safe_message)
    if not result["ok"]:
        reason = result["reason"]
        return _blocked("提交未完成（%s），未推送。%s" % (reason, _POLICY_HINTS.get(reason, "")))
    has_changes = result["committed"]
    if not has_changes and (not remote_url or not plan.head or plan.head == base):
        status = "无可同步的新内容，未连接远端"
        _set_sync_state(status)
        print("[*] " + status)
        return True
    commit_sha = _head_sha()
    push_success = False
    push_err = ""
    push_out = ""
    if not remote_url:
        _set_sync_state("仅本地提交，未配置私有远端")
        print("[*] 已完成本地提交，未配置私有远端")
        return True

    pushed = policy.push(EVOLUTION_DIR, scope, collect_receipts=True, current_scope=_scope_now,
                         expected_origin=expected_origin)
    push_success = pushed["pushed"]
    if push_success and not pushed["changed"]:
        _set_sync_state("已核对远端，没有新内容")
        print("[*] 已核对远端，没有新内容")
        return True
    if push_success:
        verified_head = pushed["_head"]
        if len(commit_sha or "") < 7 or not verified_head.startswith(commit_sha):
            commit_sha = verified_head[:12]
        print("[OK] 已核对远端 main 的新提交（%s）" % commit_sha)
        if pushed.get("_receipt_only"):
            _set_sync_state("已补推回执，无需重复记账")
            return True
        receipt_ok = True
        allowed = set()
        try:
            # 主提交推送期间用户可能编辑了工作树或另行暂存资料。
            plan.protected.update(policy.dirty_paths(EVOLUTION_DIR, "journal/v1", "registry/projects"))
            can_record = True
        except (policy.PolicyError, OSError, ValueError):
            can_record = receipt_ok = False
        try:
            entry = journal_file() if can_record else None
            rel = entry.relative_to(EVOLUTION_DIR).as_posix() if entry is not None else ""
            if rel and rel not in plan.protected:
                written = journal_record("repo.push", ok=True, commit=commit_sha, files=result["files"],
                                         pushed=True)
                if written and scope.sync_journal:
                    allowed.add(rel)
                receipt_ok = bool(written)
            elif scope.sync_journal:
                receipt_ok = False
        except (ValueError, OSError):
            receipt_ok = False
        if can_record and scope.sync_registry and pushed.get("_events"):
            try:
                if __package__:
                    from . import project_registry
                else:
                    import project_registry
                receipt = project_registry.flush_push(
                    repo=remote_display(remote_url), branch="main", commit=commit_sha,
                    until=staged_at, submitted_events=pushed["_events"], protected=plan.protected)
                receipt_ok = not receipt.get("incomplete") and receipt_ok
                for pid in receipt["pids"]:
                    prefix = "registry/projects/%s/%s/" % (pid[:2], pid)
                    folder = EVOLUTION_DIR / prefix
                    allowed.add(prefix + project_registry.receipt_event_path(folder).name)
                    if pid in receipt.get("profiles", ()):
                        allowed.add(prefix + "profile.md")
            except Exception as exc:
                print("[WARN] 项目回执尚未写入（%s）" % type(exc).__name__, file=sys.stderr)
                receipt_ok = False
        if allowed:
            receipt_ok = _flush_receipts_commit(
                commit_sha, allowed=allowed, expected_head=verified_head,
                initial_scope=scope, expected_origin=expected_origin) and receipt_ok
        if not receipt_ok:
            print("[WARN] 主提交已推送，部分回执未写入或仍在本机。可用 --plan 核对。",
                  file=sys.stderr)
        _set_sync_state("已推送" if receipt_ok else "主提交已推送，部分回执未写入或仍在本机")
    else:
        push_err = pushed.get("error") or "push-failed"
        _blocked("推送未完成（%s），保留本地提交。请通过 --plan 检查历史和分支。" % push_err)

    _sync_ok = push_success
    if notify and has_changes:
        try:
            if __package__:
                from .notify_push import broadcast_message
            else:
                from notify_push import broadcast_message
            # 标题与正文都来自纯函数 build_sync_notification：两个分支都脱敏（远端
            # URL 可能内嵌凭据、git 错误可能回显令牌），失败分支不说「已同步」。
            title, desp = build_sync_notification(
                message=safe_message, commit_sha=commit_sha, remote_url=remote_url,
                sync_ok=_sync_ok, push_err=push_err or "", push_out=push_out or "")
            _rep = broadcast_message(title=title, desp=desp, tags="私有同步|进化")
            # 同步和通知分别报告。渠道级失败只写 stderr，不改变 Git 结论。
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
                      % (type(_ne).__name__, "详情未显示"), file=sys.stderr, flush=True)
            except Exception:
                pass

    return bool(push_success)


def _flush_receipts_commit(base_commit: str = "", *, allowed=None, expected_head="",
                           initial_scope=None, expected_origin=None) -> bool:
    """限一次收尾，仍需完整策略审核，绝不接管用户暂存或混入其他类别。"""
    try:
        _require_sync_entry()
        scope = policy.load_scope(EVOLUTION_DIR, memory=memory_sync_enabled())
        plan = policy.inspect(EVOLUTION_DIR, scope, tracked=False)
        if not plan.repository or plan.branch != "main" or plan.conflicts:
            return False
        if initial_scope is not None and scope != initial_scope:
            return False
        if expected_head and expected_head != plan.head:
            return False
        if not plan.selected:
            return not allowed
        # 兼容旧调用者只接受当前提交对应的结构化回执，不能只看目录前缀。
        targets = set(plan.selected) if allowed is None else set(allowed)
        if targets.intersection(plan.protected):
            return False
        if not policy.receipt_batch(EVOLUTION_DIR, plan, base_commit, targets):
            return False
        # 补轮只允许在已发布的基础上追加回执。如果另一条本地提交抢先落地，
        # 不替其推送，交回下一轮完整同步。
        head = plan.head
        if not head or policy._reference(EVOLUTION_DIR, "refs/remotes/origin/main") != head:
            return False
        origin = policy._origin(EVOLUTION_DIR)
        if expected_origin is not None and origin != expected_origin:
            return False
        message = "chore: push receipts for %s" % head[:12]
        result = policy.commit(EVOLUTION_DIR, plan, message)
        if not result["ok"]:
            return False
        if not result["committed"]:
            return True
        sent = policy.push(EVOLUTION_DIR, scope, current_scope=_scope_now, expected_origin=origin)
        return bool(sent.get("pushed"))
    except (policy.PolicyError, OSError, ValueError) as exc:
        print("[WARN] 回执补轮未完成（%s）" % type(exc).__name__, file=sys.stderr)
        return False


AUTO_SYNC_LOCK = "auto_sync.lock"
AUTO_SYNC_TTL = 180  # 秒，仅无有效持有者 PID 的旧锁使用此期限
# 撞锁后的有界等待参数。等待总上限必须明显小于 TTL：等到的若是一个死进程留下的锁，
# TTL 未到就抢不走，白等到超时。90s / 5s = 最多重试 18 次。
AUTO_SYNC_WAIT_MAX = 90.0
AUTO_SYNC_WAIT_POLL = 5.0


_AUTO_LOCK_HINT = ("请核对 .evolution/auto_sync.lock 中的 pid、ts 与本机进程启动时间。"
                   "仅在确认自动同步进程均已停止后，将旧锁备份移出私有库，再运行 --status 检查。")


def _auto_lock_snapshot(path: Path):
    """旧进程也可能正在改锁。读取普通单链接文件，保留内容与文件身份用于复核。"""
    with open(path, "rb", opener=checked_jsonl_opener) as stream:
        before = os.fstat(stream.fileno())
        raw = stream.read(4097)
        if len(raw) > 4096 or len(raw) != before.st_size:
            raise OSError("自动同步锁大小异常")
    return raw, (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)


def _retire_auto_lock(path: Path, snapshot) -> bool:
    if _auto_lock_snapshot(path) != snapshot:
        return False
    path.unlink()
    return True


def _can_retire(snapshot, now: float) -> bool:
    raw, signature = snapshot
    try:
        holder = json.loads(raw)
    except (ValueError, RecursionError):
        holder = None
    if not isinstance(holder, dict):
        holder = {}
    pid = holder.get("pid")
    if isinstance(pid, str) and re.fullmatch(r"[0-9]{1,10}", pid):
        pid = int(pid)
    if type(pid) is int and 0 < pid <= 0xFFFFFFFF:
        # 权限不足或 PID 复用时不能只凭年龄抢锁。只在确认原持有者已退出时回收。
        return _pid_alive(pid) is False
    age = now - signature[-1] / 1e9
    try:
        started = float(holder.get("ts") or 0)
    except (ValueError, TypeError, OverflowError):
        started = 0.0
    # 旧版创建文件到填写内容之间有短暂空窗。损坏的空锁至少保留五秒。
    if not math.isfinite(started) or started <= 0:
        return age >= 5
    return (now - started if started <= now else age) >= AUTO_SYNC_TTL


def _acquire_auto_sync_lock() -> Optional[str]:
    """兼容原有 token 文件，创建、回收、释放均在短时内核锁中完成。"""
    try:
        lock = _require_sync_entry() / AUTO_SYNC_LOCK
        with file_lock(lock, timeout=0):
            now = time.time()
            token = "%d-%d-%s" % (os.getpid(), int(now * 1000), uuid.uuid4().hex[:8])
            payload = json.dumps({"pid": os.getpid(), "token": token, "ts": now}).encode("utf-8")
            if os.path.lexists(lock):
                snapshot = _auto_lock_snapshot(lock)
                if not _can_retire(snapshot, now) or not _retire_auto_lock(lock, snapshot):
                    return None
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
            fd = os.open(lock, flags, 0o600)
            created = None
            try:
                with os.fdopen(fd, "wb", buffering=0) as stream:
                    created = os.fstat(stream.fileno())
                    if os.write(stream.fileno(), payload) != len(payload):
                        raise OSError("自动同步锁未写完整")
            except OSError:
                # 仅清理本次创建且仍为本次数据前缀的半写文件，不删外部换手的新锁。
                partial = _auto_lock_snapshot(lock)
                if (created is not None and partial[1][:2] == (created.st_dev, created.st_ino)
                        and payload.startswith(partial[0])):
                    _retire_auto_lock(lock, partial)
                return None
            return token
    except (OSError, ValueError, policy.PolicyError):
        return None


def _acquire_auto_sync_lock_wait(max_wait: float = AUTO_SYNC_WAIT_MAX,
                                 poll: float = AUTO_SYNC_WAIT_POLL) -> str:
    """只在后台进程有界等待，轮询间隔不能超过剩余等待时间。"""
    deadline = time.monotonic() + max(0.0, float(max_wait))
    while True:
        token = _acquire_auto_sync_lock()
        if token:
            return token
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ""
        time.sleep(min(remaining, max(0.05, float(poll))))


def release_auto_sync_lock(token: str) -> None:
    """只释放自己仍持有的同一把锁。"""
    if not token:
        return
    try:
        lock = _validate_entry() / AUTO_SYNC_LOCK
        if not os.path.lexists(lock):
            return
        with file_lock(lock, timeout=1.0):
            snapshot = _auto_lock_snapshot(lock)
            holder = json.loads(snapshot[0])
            if isinstance(holder, dict) and holder.get("token") == token:
                _retire_auto_lock(lock, snapshot)
    except (OSError, ValueError, RecursionError, policy.PolicyError):
        pass


def _open_auto_log():
    path = _require_sync_entry() / "sync_auto.log"
    with file_lock(path, timeout=1):
        return open(path, "a", encoding="utf-8", opener=checked_jsonl_opener)


def _auto_disabled() -> bool:
    isolated = any((os.environ.get(key) or "").strip() for key in policy.ISOLATION_ENVS)
    return isolated or str(os.environ.get("AUTO_SKILLS_SYNC_DISABLE") or "").strip().lower() in (
        "1", "true", "yes", "on", "y")


def auto_sync_private_evolution(reason: str = "invoke") -> bool:
    """已配置的私有远端启用自动同步时，在调用后调度一次后台检查。

    返回「是否已派生出一次上传」，不代表上传成功——真正的成功由 --auto 子进程
    写 repo.push 操作日志来证明。

    只检查本机配置和本地 Git 远端绑定，不连接远端。隔离或未配置时不派生。
    实际执行者自行获取锁，避免父进程提前退出影响其他同步任务。
    """
    log = None
    try:
        if _auto_disabled():
            return False
        _require_sync_entry()
        if not policy.load_scope(EVOLUTION_DIR).auto_push:
            return False
        _bg_url, _bg_state = _probe_private_remote()
        if _bg_state == "error":
            # 读不出远端 ≠ 没配远端：静默 return 会让调用方以为「没有需要上传的内容」。
            # 日志与 stderr 两处都要留：日志给人事后查，stderr 给本轮调用方当场看见
            # （stdout 是调用方的 JSON 契约，不能碰）。
            try:
                with _open_auto_log() as _lg:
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
        log = _open_auto_log()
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


_ROOT_HINT = "请核对私有目录或从源码目录运行 wizard_setup.py --check-deploy，检查快照与链接。"
_GIT_READ_HINT = ("无法核对本地 Git 状态。请在私有库中运行 git --no-optional-locks status --short，"
                  "核对仓库、权限及索引后重试。")
_POLICY_HINTS = {
    "git-unavailable": "请检查 git --version 和本机 Git 的可用性，再重试只读检查。",
    "git-link": "仓库元数据目录是链接。请核对私有库来源与部署，保留现有文件。",
    "repository-unreadable": "无法读取仓库元数据。请核对本机 Git 文件和目录权限。",
    "wrong-repository": "请在私有目录运行 git rev-parse --show-toplevel，确认仓库根就是此目录。",
    "git-rev-parse-failed": _GIT_READ_HINT,
    "git-ls-files-failed": _GIT_READ_HINT,
    "git-status-failed": _GIT_READ_HINT,
    "incomplete-git-output": _GIT_READ_HINT,
    "invalid-git-status": _GIT_READ_HINT,
    "unexpected-git-status": _GIT_READ_HINT,
    "missing-branch-state": _GIT_READ_HINT,
    "invalid-git-path": "Git 文件清单含非 UTF-8 路径。请在本机核对路径编码，保留原件。",
    "local-copy": "当前是独立副本，仅保留本机内容。请从源码或已核实的分发快照运行同步。",
    "deployment-unavailable": _ROOT_HINT,
    "deployment-unverified": _ROOT_HINT,
    "evolution-link": _ROOT_HINT,
    "evolution-parent-link": _ROOT_HINT,
    "evolution-not-directory": _ROOT_HINT,
    "evolution-unavailable": _ROOT_HINT,
    "invalid-snapshot": _ROOT_HINT,
    "selected": "文件符合当前规则且有未暂存改动。用 --plan 核对整体计划。",
    "clean": "已跟踪且内容符合规则。文件没有改动，本次不重复提交。",
    "deletion": "已跟踪文件的删除符合当前规则。同步前请确认删除符合预期。",
    "missing": "没有找到文件或已跟踪的删除记录。请核对私有目录内的相对路径。",
    "invalid-path": "请给出私有目录内的单个相对路径，例如 PROJECT.md。",
    "path-mismatch": "请核对文件名大小写和目录层级，须与 Git 记录一致。",
    "no-repository": "此路径类型可以检查。本机尚未初始化私有仓库，本次未创建任何文件。",
    "ignored": "文件被本机 Git 忽略。请核对 .gitignore 和本地排除规则。",
    "memory-filter-pending": "本机仍有旧版记忆排除块。当前预览可能少算未跟踪的记忆文件。"
                             "执行 agent_memory.py config --set sync.enabled=true 刷新，再运行 --plan。",
    "memory-filter-unavailable": "无法核对本机记忆排除块，请检查 .git/info/exclude 及其读取权限。",
    "user-staged": "已由用户暂存，程序保留当前选择。请先完成本次手动提交或另行处理暂存。",
    "conflict": "此文件存在合并冲突，请先手动解决。",
    "local-config": "配置文件只留在本机。请在其他设备上单独配置。",
    "local-registry": "项目目录映射只留本机。可在目标项目中用 project_registry.py show 查阅本机登记。",
    "local-memory-index": ("记忆项目路径表只留在本机。换机后可用 agent_memory.py projects 确认项目 ID，"
                           "在项目目录运行 agent_memory.py bind . --id ID 关联原有记忆和归档。"),
    "legacy-registry-path": ("旧登记含本机定位。先运行 project_registry.py migrate-paths 查看 PID，"
                             "确认后用 project_registry.py migrate-paths --pid PID --apply 新建可携带摘要。"
                             "旧文件与 Git 历史保留。"),
    "local-private": "凭据和私密目录始终排除。已有文件、暂存和历史保持原状。",
    "local-knowledge": "仅已批准的正式条目可以同步。草稿、决策、索引与向量只留在本机。",
    "knowledge-off": "请先核对审批结果。需要共享时再显式启用 knowledge.sync_approved。",
    "knowledge-busy": "知识审核正在进行。请等审核或撤回完成后重新预览，再重试。",
    "knowledge-lock-unavailable": "无法锁定审批记录。请确认知识模块可用及知识目录正常，再重试。",
    "not-approved": "条目内容或标识未通过审批校验。请用知识库工具复核条目。",
    "withdrawn": ("该条目已有撤回或拒绝标记。请运行 python scripts/auto_router.py kb audit "
                  "--project 项目标识 --json 核对本机审批状态，保留原记录。"),
    "approval-changed": ("待推历史包含已变更或不再批准的知识版本。请核对当前审批、工作区、"
                         "暂存区及尚未发布的每个提交。旧正文仍在历史中，自动推送已暂停。"),
    "memory-off": "记忆同步尚未启用。确认有跨设备需求后再设置 memory/config.yaml 的 sync.enabled。",
    "registry-off": "本机已关闭项目登记同步。请核对 private_sync.sync_registry。",
    "journal-off": "本机已关闭回执同步。请核对 private_sync.sync_journal。",
    "stats-off": "本机已关闭统计同步。请核对 private_sync.sync_stats。",
    "handoffs-off": "交接摘要默认只留本机。需要共享时再启用 private_sync.sync_handoffs。",
    "handoff-artifact": "只有 handoffs 目录下的单层 Markdown 摘要可选。资料包与附件只留本机。",
    "local-journal": "操作明细与笔记只留本机。可用 op_journal.py --tail 查阅。",
    "legacy-journal": "旧版操作日志保留原位。可用 op_journal.py --tail 查询。",
    "journal-format": "新版回执只接受固定格式的结构化事件。请保留原件并核对写入来源。",
    "runtime": "运行状态、缓存、临时文件与备份只留本机。",
    "derived-cache": "派生缓存留在本机，其他设备按需重建。",
    "generated-index": "自动生成的工具索引只留本机，请检查对应技能文件。",
    "timeline-local": ("时间线包含仅限本机的内容或已关闭同步的数据源。请先备份手动编辑，"
                       "再运行 python scripts/private_repo.py timeline --for-sync 重建并用 "
                       "python scripts/sync_evolution.py --plan 预演。"),
    "link": "只允许单一普通文件。请检查链接、目录联接或重复硬链接。",
    "raw-prompt": "包含原始输入或对话。请另写必要的摘要，保留原件在本机。",
    "local-path": "检测到本机工作目录或个人主目录。请在共享副本中改用项目内的相对位置或不含本机定位的摘要。",
    "personal-contact": "检测到个人联系信息。请把原件保留在本机，在共享副本中用称谓代替具体地址。",
    "sensitive": "内容需要脱敏。请先核对并清理准备共享的副本。",
    "diagnostic": "诊断明细不参与同步。请另写不含原始日志的结论。",
    "binary": "只接受 UTF-8 文本，二进制附件请留在本机。",
    "invalid-record": "无法解析结构化记录。请核对格式和重复字段，不要覆盖原件。",
    "invalid-portable": "摘要字段或项目标识与原登记不一致。请保留副本并用 project_registry.py migrate-paths 核对。",
    "validator-missing": "请安装完整脚本和 requirements.txt 中的依赖，再次检查。",
    "validator-error": "审批校验未完成。请保留原件，用当前版本的知识库工具复核条目和依赖。",
    "validation-error": "内容检查未完成。请核对脚本版本和依赖，保留原件再重试。",
    "decision-unreadable": "无法核对审批决定。请检查本机审核记录及目录权限，再复核条目。",
    "file-changed": "检查期间文件发生变化。请等待写入完成并重新预览。",
    "oversize": "文件超过检查上限。请先按文件类型归档或拆分。",
    "oversize-record": "单行内容超过检查上限。请整理成较短的可核对记录。",
    "unreadable": "文件不可读，请核对访问权限后重试。",
    "config-dependency": "请用当前 Python 安装 requirements.txt 中的依赖后重试。",
    "config-invalid": "请核对本机配置的分组、重复键与布尔开关。配置未修改。",
    "config-link": "本机配置必须为独立普通文件。请核对配置位置及链接，保留原件。",
    "config-unreadable": "无法读取本机配置。请核对读取权限和 UTF-8 编码后重试。",
    "memory-directory": "记忆目录与当前私有库不一致。请核对 AUTO_SKILLS_MEMORY_DIR 指向。",
    "memory-config-location": "记忆配置位置异常。请确认其为独立普通文件，检查链接和目录权限。",
    "memory-config-unreadable": "无法读取记忆配置。请检查目录权限和 UTF-8 编码。",
    "memory-config-invalid": "记忆配置无效。请核对重复键和 sync.enabled，使用明确的 true 或 false。",
    "memory-module-unavailable": "无法加载记忆模块。请核对脚本版本及依赖后重试。",
    "not-allowed": "路径未列入同步范围。请核对目录、文件名和扩展名。",
}


_SCOPE_HINTS = {
    "memory": ("请核对记忆目录、文件名大小写和日期格式。项目内仅接受 MEMORY.md、KEY.md 及对应归档。"
               "手写说明及其它附件保留本机。"),
    "custom_skills": ("每个私有技能仅纳入 SKILL.md、README.md、LICENSE、references 下的 Markdown"
                      " 和 scripts 下的 py、js、mjs、ts、sh、ps1 文件。请核对相对层级和扩展名。"),
    "registry": "请核对项目登记工具生成的主机记录、项目分片和索引名。手写说明及附件只保留在本机。",
    "profile": "仅审核用户主动维护的 user_habits.yaml 偏好设置。请核对文件名和大小写。",
    "stats": "仅审核由工具生成的按主机分开的调用统计。请核对文件名与扩展名。",
    "journal": "仅审核版本化的操作摘要。请用 op_journal.py --paths 核对本机日志与回执位置。",
}


def print_explanation(relative: str, json_output=False) -> int:
    """只读解释单项范围，不回显正文、路径、凭据或远端地址。"""
    memory_issue = ""

    def read_memory_setting():
        nonlocal memory_issue
        enabled, memory_issue = _memory_sync_status()
        return enabled

    try:
        _validate_entry()
        report = policy.explain(EVOLUTION_DIR, relative, memory_enabled=read_memory_setting)
        report["ok"] = True
        reason = report["reason"]
    except policy.PolicyError as exc:
        reason = str(exc)
        report = {"ok": False, "error": reason, "remote_checked": False}
    report["hint"] = _POLICY_HINTS.get(reason, "无法确认此文件的入库状态。请核对本机配置与 Git 状态。")
    if reason == "not-allowed":
        category = relative.replace("\\", "/").removeprefix("./").split("/", 1)[0]
        report["hint"] = _SCOPE_HINTS.get(category, report["hint"])
    if report.get("history_scope") == "approved-path":
        # selected 只说明工作区资格。单条历史不能替代整个仓库的推拉审核。
        if report["history_reasons"]:
            blocker = next(iter(report["history_reasons"]))
            detail = "待推历史受阻（%s），整仓同步将暂停。" % blocker
        elif report["incoming_reasons"]:
            blocker = next(iter(report["incoming_reasons"]))
            detail = "待收历史受阻（%s），整仓快进将暂停。" % blocker
        elif report["incoming_changes"]:
            detail = "本机记录的待收历史包含此项。"
        elif report["history_changes"]:
            detail = "本机待推历史包含此项。"
        else:
            detail = "本机没有记录到此项的待收或待推变更。"
        report["history_hint"] = detail + "仅核对此项的本地引用，未连接远端。请用 --plan 检查整仓。"
    if memory_issue:
        report["memory_issue"] = memory_issue
        report["hint"] = ("" if reason == "memory-off" else report["hint"] + " ") + _POLICY_HINTS[memory_issue]
    if json_output:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        print(f"[{reason}] {report['hint']}", file=sys.stdout if report["ok"] else sys.stderr)
        if report.get("history_hint"):
            print(report["history_hint"])
        if report.get("tracked") and not report.get("selected") and reason != "clean":
            print("此项已被 Git 跟踪。同步策略不撤销跟踪，也不修改暂存和历史。")
    return 0 if report["ok"] else 1


def print_status(json_output=False) -> int:
    """只读：不建库、不写忽略规则、不刷新索引、不连接远端。"""
    try:
        _validate_entry()
        enabled, memory_issue = _memory_sync_status()
        scope = policy.load_scope(EVOLUTION_DIR, memory=enabled)
        status = policy.preview(EVOLUTION_DIR, scope)
        if memory_issue:
            status["memory_issue"] = memory_issue
        if status["repository"]:
            _, remote_state = _probe_private_remote()
            if remote_state == "error":
                raise policy.PolicyError("remote-config-error")
            status["remote_configured"] = remote_state == "configured"
        else:
            status["remote_configured"] = False
        status["remote_issue"] = ""
        if status["remote_configured"]:
            try:
                policy._origin(EVOLUTION_DIR)
            except policy.PolicyError as exc:
                status["remote_issue"] = str(exc)
        status["deployment_issue"] = policy.outbound_issue()
        status["auto_lock_present"] = os.path.lexists(EVOLUTION_DIR / AUTO_SYNC_LOCK)
        status["auto_ready"] = bool(status["auto_push"] and status["remote_configured"]
                                    and not status["deployment_issue"]
                                    and not status["remote_issue"] and not status["operation_pending"]
                                    and status["branch_main"] and not status["conflicts"]
                                    and not status["history_blocked"] and not status["incoming_commits"]
                                    and not _auto_disabled())
    except policy.PolicyError as exc:
        if json_output:
            print(json.dumps({"ok": False, "error": str(exc), "remote_checked": False,
                              "hint": _POLICY_HINTS.get(str(exc), _GIT_READ_HINT)}, ensure_ascii=False))
        else:
            print("[!] 无法读取私库计划（%s）" % exc, file=sys.stderr)
            print(_POLICY_HINTS.get(str(exc), _GIT_READ_HINT), file=sys.stderr)
        return 1
    if json_output:
        print(json.dumps(dict(status, ok=True), ensure_ascii=False, sort_keys=True))
        return 0
    if status["deployment_issue"]:
        print(_POLICY_HINTS[status["deployment_issue"]])
    if not status["repository"]:
        print("本机尚未初始化私有仓库，本次查询未创建文件。")
        return 0
    print("私有库同步预览（仅查看本地状态）")
    print("  分支 %s，远端%s。" % ("main" if status["branch_main"] else "非 main",
          "已配置" if status["remote_configured"] else "未配置"))
    print("  待提交 %(selected)d 项，含删除 %(deletions)d 项。留在本机 %(excluded)d 项，"
          "其中已暂存 %(prestaged)d 项。" % status)
    if status["categories"]:
        print("  本轮选中分组  " + "、".join("%s %d" % x for x in sorted(status["categories"].items())))
    groups = "、".join("%s %d" % x for x in sorted(status["tracked_categories"].items()))
    print("  符合范围的已跟踪路径 %d 项%s。此处按路径、类型和撤回标记统计，未逐项审核正文。"
          % (status["tracked_in_scope"], "（" + groups + "）" if groups else ""))
    print("  已跟踪且受排除规则保护 %(tracked_excluded)d 项，未撤销跟踪，未清理历史。" % status)
    print("  本机跟踪记录显示待推 %(pending_commits)d 个提交，待收 %(incoming_commits)d 个提交。"
          "本次未访问远端。" % status)
    for key, title in (("reasons", "排除原因"), ("tracked_reasons", "已跟踪排除原因"),
                       ("history_reasons", "待推历史暂停原因"), ("incoming_reasons", "待收历史暂停原因")):
        if status.get(key):
            print("  %s  " % title + "、".join("%s %d" % x for x in sorted(status[key].items())))
    if status["history_blocked"]:
        print("  暂停自动推送。请先核实本地未发布历史和远端分支，程序未重写提交。")
    if status["incoming_blocked"]:
        print("  远端历史有不符合本机策略的内容，快进已暂停。请在来源端核对相应类别，保留本机原件。")
    elif status["incoming_commits"]:
        print("  本机落后。核对本地改动后，可运行 sync_evolution.py --pull 显式快进。")
    reasons = set().union(*(status.get(k, {}) for k in
                            ("reasons", "tracked_reasons", "history_reasons", "incoming_reasons")))
    if status.get("memory_issue"):
        print("  " + _POLICY_HINTS[status["memory_issue"]])
    if status.get("memory_filter_issue"):
        print("  " + _POLICY_HINTS[status["memory_filter_issue"]])
    if "local-memory-index" in reasons:
        print("  " + _POLICY_HINTS["local-memory-index"])
    if "approval-changed" in reasons:
        print("  " + _POLICY_HINTS["approval-changed"])
    if "withdrawn" in reasons:
        print("  " + _POLICY_HINTS["withdrawn"])
    if "legacy-registry-path" in reasons:
        print("  " + _POLICY_HINTS["legacy-registry-path"])
    if "timeline-local" in reasons:
        print("  " + _POLICY_HINTS["timeline-local"])
    if "personal-contact" in reasons:
        print("  " + _POLICY_HINTS["personal-contact"])
    if "local-path" in reasons:
        print("  含本机定位的内容已保留在本机。可用 --explain 相对路径 核对单项规则。")
    if "legacy-journal" in reasons:
        print("  旧版操作日志保留原位，使用 op_journal.py --tail 查询。后续结构化回执仅写入 v1。")
    if "journal-format" in reasons:
        print("  结构化日志含不符合格式的记录。用 op_journal.py --paths 确认本机详情与回执位置。")
    if "remote-diverged" in reasons:
        print("  分支已分歧。请核对双方改动后手工整合，不会自动变基、清空暂存或覆盖历史。")
    if status["remote_issue"]:
        print("  私有远端配置不符合单一目标要求（%s），不会自动推送。" % status["remote_issue"])
    if status["auto_lock_present"]:
        print("  检测到自动同步锁。若持续存在，" + _AUTO_LOCK_HINT)
    if status["operation_pending"] or status["conflicts"] or not status["branch_main"]:
        print("  当前分支、冲突或未完成的 Git 操作尚不允许自动提交。")
    if not status["auto_push"]:
        print("  本机已关闭自动同步。")
    elif _auto_disabled():
        print("  当前环境暂停自动同步。")
    return 0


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
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--status", "--plan", action="store_true", help="只读查看同步范围及排除原因")
    action.add_argument("--explain", metavar="RELATIVE/PATH", help="只读解释单个私有库相对路径的入库规则")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出同步预览或单项说明")
    action.add_argument("--pull", action="store_true", help="审核远端新增提交并尝试快进本地 main")
    action.add_argument("--set-remote", help="设置私有 Git 远端，传空字符串清除")
    parser.add_argument("-m", "--message", help="提交信息")
    parser.add_argument("--no-notify", action="store_true", help="不发送多渠道广播通知")
    action.add_argument("--auto", action="store_true",
                        help="内部：每轮调用后的静默上传（不打印不通知，结束释放锁）")

    args = parser.parse_args()

    if args.explain is not None:
        if args.message is not None or args.no_notify:
            parser.error("--explain 仅支持相对路径和 --json")
        sys.exit(print_explanation(args.explain, json_output=args.json))
    if args.json and not args.status:
        parser.error("--json 需配合 --status、--plan 或 --explain 使用")
    if args.message is None:
        args.message = "chore: sync user private evolution assets"
    if args.set_remote is not None:
        sys.exit(0 if set_private_remote_url(args.set_remote) else 1)

    if args.status:
        sys.exit(print_status(json_output=args.json))

    if args.pull:
        ok = pull_private_evolution()
        sys.exit(0 if ok else 1)

    if args.auto:
        if _auto_disabled():
            print("[auto] 自动同步已关闭或当前为隔离环境，本轮跳过", file=sys.stderr)
            sys.exit(0)
        # 每轮调用后的静默上传：失败只留痕，绝不打断调用方；无论成败都要放锁，
        # 而且只放自己那把（token 校验），否则超时退出的旧进程会删掉新进程的锁。
        #
        # 锁**只在这里拿**：不读环境里的 token。早先父进程抢锁再把 token 通过环境交给
        # 子进程，于是 `AUTO_SYNC_TOKEN=bogus python sync_evolution.py --auto` 就能完全
        # 跳过抢锁直接推送（独立复查指出），而残留的旧 token 也会造成同样的无锁并发。
        try:
            _require_sync_entry()
        except policy.PolicyError:
            print("[auto] 无法确认私有目录，本轮跳过", file=sys.stderr)
            sys.exit(0)
        if not EVOLUTION_DIR.is_dir():
            print("[auto] 私有目录未初始化，本轮跳过", file=sys.stderr)
            sys.exit(0)
        token = _acquire_auto_sync_lock_wait()
        if not token:
            print("[auto] 本轮跳过。等锁超时，数据仍在工作区。" + _AUTO_LOCK_HINT,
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
                        message="chore: auto sync after invoke", notify=False, auto=True)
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
    json_output = ("--json" in sys.argv[1:]) and not any(
        flag in sys.argv[1:] for flag in ("-h", "--help"))
    configure_cli_streams(json_output=json_output)
    main()
