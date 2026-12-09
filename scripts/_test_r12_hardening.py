#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 12 轮加固判据：协调锁回收 / 含 # 的任务 ID / 非法过期时间 / force 换租约。

只依赖标准库与 nm_register；全部在临时目录里跑，不碰真实台账。
"""
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

# 隔离旁路：这三个模块一旦被真实导入，claim/done 会写 .evolution 下的登记、
# 技能统计与数据库失败记录（codex 第 3 轮 MED）。测试只验证锁与校验逻辑，
# 它们全部替换成空实现——判据运行的唯一副作用是临时目录。
# 静态隔离记号：账本落点指向临时目录（L10 要求「提及 nm_register 的套件」
# 必须自带隔离记号，空实现不是该门禁认可的隔离方式）。
os.environ["AUTO_SKILLS_STATS_DIR"] = str(
    Path(tempfile.mkdtemp(prefix="r12_stats_")) / "stats")
for _mod_name in ("db_sync", "project_registry", "skill_usage"):
    _stub = types.ModuleType(_mod_name)
    sys.modules[_mod_name] = _stub
sys.modules["db_sync"].record_task_claim_db = lambda *a, **k: None
sys.modules["db_sync"].record_task_done_db = lambda *a, **k: None
sys.modules["db_sync"].record_tool_trace_db = lambda *a, **k: None
sys.modules["project_registry"].detect_project = lambda *a, **k: None
sys.modules["project_registry"].hook_claim = lambda *a, **k: None
sys.modules["project_registry"].hook_release = lambda *a, **k: None
sys.modules["project_registry"].flush_push = lambda *a, **k: {}
sys.modules["skill_usage"].maybe_auto_sync = lambda *a, **k: None
sys.modules["skill_usage"].record_invocation = lambda *a, **k: None

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nm_register as nm

FAILS = []


def ck(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else " :: " + str(extra)))
    if not cond:
        FAILS.append(name)


def main():
    root = Path(tempfile.mkdtemp(prefix="r12_nm_"))
    _, locks = nm.get_agent_paths(root)
    locks.mkdir(parents=True, exist_ok=True)
    lk = locks / "task_coordination.lock"

    # 1) 空且很新的锁：绝不能因 None == None 被误删
    lk.write_text("", encoding="utf-8")
    try:
        with nm.FileMutex(lk, timeout=0.4):
            ck("空新锁未被抢走", False, "意外获得了锁")
    except TimeoutError:
        ck("空新锁未被抢走", True)
    ck("空新锁仍存在", lk.exists())

    # 2) 空且已老：按无主兜底回收
    old = time.time() - 120
    os.utime(str(lk), (old, old))
    try:
        with nm.FileMutex(lk, timeout=2.0):
            pass
        ck("老空锁被回收并获取", True)
    except TimeoutError as e:
        ck("老空锁被回收并获取", False, e)
    ck("释放后锁已删除", not lk.exists())

    # 3) 互斥仍然成立
    a = nm.FileMutex(lk, timeout=2.0)
    a.__enter__()
    try:
        b = nm.FileMutex(lk, timeout=0.3)
        try:
            b.__enter__()
            ck("并发互斥", False, "B 抢到了")
        except TimeoutError:
            ck("并发互斥", True)
        finally:
            if b.acquired:
                b.__exit__(None, None, None)
    finally:
        a.__exit__(None, None, None)

    # 4) 任务 ID 本身含 #：续领不得被自己挡成 FILE_CONFLICT
    r1 = nm.claim_task_atomic(root, "含井号任务", "C1", task_id="task_A#B",
                              files="x.py", ttl_minutes=30)
    ck("claim #1", r1.get("success") is True, r1)
    lease1 = r1.get("lease_id")
    r2 = nm.claim_task_atomic(root, "含井号任务", "C1", task_id="task_A#B",
                              files="x.py", ttl_minutes=30, lease=lease1)
    ck("含#任务可续领", r2.get("success") is True, r2)
    ck("续领复用租约", r2.get("lease_id") == lease1, (r2.get("lease_id"), lease1))

    # 5) force 接管必须换新租约（即使带着正确旧租约）
    r3 = nm.claim_task_atomic(root, "含井号任务", "C2", task_id="task_A#B",
                              files="x.py", ttl_minutes=30, force=True)
    ck("force 接管成功", r3.get("success") is True, r3)
    ck("force 换新租约", bool(r3.get("lease_id")) and r3.get("lease_id") != lease1,
       (r3.get("lease_id"), lease1))
    r4 = nm.claim_task_atomic(root, "含井号任务", "C2", task_id="task_A#B",
                              files="x.py", ttl_minutes=30, force=True,
                              lease=r3.get("lease_id"))
    ck("force+正确租约仍换新",
       r4.get("lease_id") not in (None, lease1, r3.get("lease_id")),
       (r4.get("lease_id"), r3.get("lease_id")))

    # 6) done / renew：非法 expires_at_ts 必须拒绝且不抛未捕获异常
    lockf = locks / "task_bad.json"
    for val, tag in ((float("nan"), "NaN"), ("oops", "字符串"), (None, "None")):
        lockf.write_text(json.dumps({"task_id": "BAD", "expires_at_ts": val,
                                     "files": []}), encoding="utf-8")
        try:
            ck("done 拒绝非法 ts(%s)" % tag,
               nm.complete_task_atomic(root, "BAD", "x") is False)
        except Exception as e:  # noqa: BLE001
            ck("done 拒绝非法 ts(%s)" % tag, False, "异常 %s" % e)
    lockf.write_text(json.dumps(["not", "dict"]), encoding="utf-8")
    try:
        ck("done 拒绝非对象锁", nm.complete_task_atomic(root, "BAD", "x") is False)
    except Exception as e:  # noqa: BLE001
        ck("done 拒绝非对象锁", False, "异常 %s" % e)

    lockf.write_text(json.dumps({"task_id": "BAD", "expires_at_ts": float("nan"),
                                 "files": []}), encoding="utf-8")
    try:
        ck("renew 拒绝 NaN", nm.renew_task_atomic(root, "BAD", 30) is False)
    except Exception as e:  # noqa: BLE001
        ck("renew 拒绝 NaN", False, "异常 %s" % e)

    # 7) 新建租约：超大 TTL 必须在写盘前被拒，不得抛 OverflowError/OSError
    try:
        lockf.unlink()          # 清掉上一段故意留的坏锁：它会让严格读取先行拦截
    except OSError:
        pass
    for ttl in (10 ** 30, 600_000_000, 0, -5):
        try:
            r = nm.claim_task_atomic(root, "ttl", "C1", task_id="TTL_BAD",
                                     files="", ttl_minutes=ttl)
            ck("拒绝非法 TTL %r" % (ttl,),
               r.get("success") is not True and r.get("status") == "INVALID_TTL", r)
        except Exception as e:  # noqa: BLE001
            ck("拒绝非法 TTL %r" % (ttl,), False, "异常 %r" % e)

    # 8) 释放：短暂守卫竞争必须重试成功；一直拿不到才保留锁
    rel = locks / "task_rel.json"
    m = nm.FileMutex(rel, timeout=1.0)
    m.__enter__()
    _real_guard = m._acquire_guard
    _calls = {"n": 0}

    def _flaky():
        _calls["n"] += 1
        return None if _calls["n"] <= 5 else _real_guard()

    m._acquire_guard = _flaky
    m.__exit__(None, None, None)
    ck("短暂竞争后仍释放", not rel.exists(), "guard calls=%d" % _calls["n"])

    rel.write_text("x", encoding="utf-8")
    m2 = nm.FileMutex(rel, timeout=1.0)
    m2.acquired = True
    m2._acquire_guard = lambda: None
    m2.__exit__(None, None, None)
    ck("无守卫时不删锁", rel.exists())

    # 9) 结构化脱敏：整段值（含空格 / 转义引号 / 逗号分号）
    import sync_evolution as se
    for _s in ('{"password":"first DEMOONLY"}',
               '{"password":"a\\"b DEMOONLY"}',
               '{\\"password\\":\\"first DEMOONLY\\"}',
               "token: first, DEMOONLY",
               "token:'first DEMOONLY'",
               'token: "a\\"b DEMOONLY"'):
        _out = se.redact_for_notify(_s, 300)
        ck("整段遮蔽 %s" % _s[:18], "DEMOONLY" not in _out, _out)
    _bs = "\\" * 3
    _multi = "{" + _bs + '"password' + _bs + '":' + _bs + '"first DEMOONLY' + _bs + '"' + "}"
    ck("整段遮蔽 三反斜杠转义",
       "DEMOONLY" not in se.redact_for_notify(_multi, 300))
    for _s, _mark in (
            ('{"Authorization": "Basic dXNlcjpwYXNz"}', "dXNlcjpwYXNz"),
            ("{'Authorization': 'Basic dXNlcjpwYXNz'}", "dXNlcjpwYXNz"),
            ('{"Authorization": "Bearer abc123"}', "abc123"),
            ('token: "first\nSECRET123', "SECRET123"),
            ('a:1 token: "unclosed\nSECRET999', "SECRET999"),
            ('%74%6f%6b%65%6e%3a%20%22x%0aSECRET5', "SECRET5"),
            ('token: %22first\nSEC_ENC', "SEC_ENC"),
            ('Authorization: "first\nSEC_AUTH"', "SEC_AUTH"),
            ('Authorization: "first\rSEC_CR"', "SEC_CR"),
            ('token: %25252522first\nSEC_4X', "SEC_4X"),
            ('https://user:secret%2FUSERINFO@example.invalid/p', "USERINFO"),
            ('https://user:secret%2FMARK@host token: "x\nSEC_COMBO', "MARK"),
            ('https://u:p?x=1&key=prefix%26QUERY_TAIL token: %22x\nSEC_Q', "QUERY_TAIL"),
            ('https://user:sec%2FMARK%40host token: "x\nSEC_U', "MARK"),
            ('token: \\"first\nSEC_ESC', "SEC_ESC"),
            ('https://user:p%40ss@host', "ss@host"),
            ('https://user:p%40ss%40host', "p%40"),
            ('https://user:p%2FSYNTH_DEPTH%2540host', "SYNTH_DEPTH")):
        ck("脱敏 %s" % _s[:20], _mark not in se.redact_for_notify(_s, 300))
    ck("已闭合引号保留尾随文本",
       "tail" in se.redact_for_notify('token: "closed" tail', 300))
    # 解码引号不提前闭合：值里带 `%22` 且后面还有内容时，尾巴不能留成明文。
    # （main 实测：`{"token":"A%22 TAIL"}` 曾输出 `{"token":*** TAIL"}`，泄漏 TAIL）
    for _s, _mark in (
            ('{"token":"A%22 TAIL"}', "TAIL"),
            ('{"token":"A%22%20TAIL"}', "TAIL"),
            ('{"password":"p%22 XYZ"}', "XYZ")):
        _o = se.redact_for_notify(_s, 300)
        ck("解码引号不提前闭合 %s" % _s[:18], _mark not in _o, repr(_o))
    # 反向控制组：真闭合的值后面紧跟的普通文本必须保留（防「修成吞太多」）
    for _s, _keep in (('token: "A" 后面是普通说明', "普通说明"),
                      ('token: "a b" tail', "tail")):
        _o = se.redact_for_notify(_s, 300)
        ck("闭合后文本保留 %s" % _s[:18], _keep in _o, repr(_o))
    ck("等号写法保留尾随文本",
       "tail" in se.redact_for_notify('token="closed" tail', 300))
    # 混排编码 @（%40 与 %2540 都在）解码后含空格：整条 URL 尾巴必须吞掉
    for _s in ("https://u:p%40LEAK%20TAIL%2540host/p",
               "https://u:p%2540LEAK%20TAIL%40host/p"):
        _o = se.redact_for_notify(_s, 300)
        ck("混排编码 userinfo %s" % _s[8:26], "LEAK" not in _o and "TAIL" not in _o, _o)
    # 已闭合的多行值：只遮值，保留同行尾文与后续正常行
    _o = se.redact_for_notify('token: "a\nb" tail\nNEXT_NORMAL', 300)
    ck("多行闭合值保留后续行", "NEXT_NORMAL" in _o and "tail" in _o, repr(_o))
    # 多重编码的未闭合引号：遮值但不吞后面的 key=value 行
    for _s in ("token: %2522DEMO\nNORMAL=ok", "token: %252522DEMO\nNORMAL=ok"):
        _o = se.redact_for_notify(_s, 300)
        ck("多重编码不吞正常行 %s" % _s[:14], "DEMO" not in _o and "NORMAL=ok" in _o, repr(_o))
    # 解码换行把 URL 切成两行、以及值续行（codex 第 9 轮）
    for _s in ("https://u:p%2540MARK%250ATAIL%40host/p\nKEEP=ok",
               "https://u:p%250AMARK%2540host/p\nKEEP=ok"):
        _o = se.redact_for_notify(_s, 300)
        ck("解码换行 URL %s" % _s[8:22], "MARK" not in _o and "TAIL" not in _o and "KEEP=ok" in _o, repr(_o))
    _o = se.redact_for_notify("token: %2522first%250AFRAGMENT=DEMO_VALUE\nKEEP=ok", 300)
    ck("编码换行值续行", "FRAGMENT" not in _o and "KEEP=ok" in _o, repr(_o))

    # 裸值（不带引号）同样会被编码换行切开：解码后第二行不是 kv 行，必须一起遮蔽；
    # 但下一条真赋值（KEEP=ok）必须留下 —— 两个方向都断言，否则「吞多了」看不出。
    for _s in ("token: A%0ASECRETTAIL", "token: A%250ASECRETTAIL"):
        _o = se.redact_for_notify(_s, 300)
        ck("裸值编码换行 %s" % _s[7:22], "SECRETTAIL" not in _o, repr(_o))
    _o = se.redact_for_notify("token: A%250ASECRETTAIL\nKEEP=ok", 300)
    ck("裸值编码换行不吞下一条赋值",
       "SECRETTAIL" not in _o and "KEEP=ok" in _o, repr(_o))
    _o = se.redact_for_notify('token: "first\nNEXT="ok"\nEND=ok', 300)
    ck("下一条赋值不当闭引号", "first" not in _o and 'NEXT="ok"' in _o and "END=ok" in _o, repr(_o))
    _o = se.redact_for_notify("token:\nKEEP=ok\nNEXT=ok", 300)
    ck("空值不吞下一行", "KEEP=ok" in _o and "NEXT=ok" in _o, repr(_o))
    # 裸值（无引号）的编码换行续行：%0A 之后的尾巴不能落成活文本（codex 第 10 轮 #6）
    for _s in ("token: DEMOBARE%0ABARETAIL\nKEEP=ok",
               "token: DEMOBARE%250ABARETAIL\nKEEP=ok"):
        _o = se.redact_for_notify(_s, 300)
        ck("裸值编码换行续行 %s" % _s[:18],
           "BARETAIL" not in _o and "KEEP=ok" in _o, repr(_o))
    ck("remote_display 隐藏编码 @",
       "SYNTH" not in se.remote_display('https://SYNTH_REMOTE_TOKEN%40host'))
    # codex 第 11 轮 5 条 FAIL 的回归
    _o = se.remote_display("https://u:p%40MARK%2Ftail@host.example/repo")
    ck("远端摘要不把密码当主机", "MARK" not in _o and "tail" not in _o, repr(_o))
    _o = se.remote_display("https://user:pass@host.example/repo")
    ck("远端摘要保留干净主机名", _o == "https://host.example", repr(_o))
    for _s in ("https://u:ALPHA%0ABETA%0AGAMMA@host.example/repo",
               "https://u:ALPHA%250ABETA%250AGAMMA%40host.example/repo"):
        _o = se.redact_for_notify(_s, 400)
        ck("URL 凭据多段编码换行 %s" % _s[8:16],
           "ALPHA" not in _o and "BETA" not in _o and "GAMMA" not in _o, repr(_o))
    _o = se.redact_for_notify('{"token": "A%22MARK"}', 300)
    ck("解码引号不提前闭合", "MARK" not in _o, repr(_o))
    _o = se.redact_for_notify("https://host.example/repo?token=ALPHA%0AX=ONE%0AY=MARK", 300)
    ck("query 参数编码换行整段遮蔽", "MARK" not in _o and "ALPHA" not in _o, repr(_o))
    ck("escape_cell 吃掉回车", "\r" not in nm.escape_cell("alpha\rbeta | gamma"),
       repr(nm.escape_cell("alpha\rbeta | gamma")))
    # agy 第 11 轮：key 本身就是凭据参数名 + query 带引号形态
    for _s in ('key="SECRET_VAL"', "https://example.com/api?x=1&key=%22SECRET_VAL%22",
               'https://example.com/api?key=abc"SECRET_VAL'):
        _o = se.redact_for_notify(_s, 300)
        ck("key 参数遮蔽 %s" % _s[-24:], "SECRET_VAL" not in _o, repr(_o))
    # 十六进制数字本身被编码的换行
    for _s in ("token: DEMOBARE%25%30%41FRAGMENT=BARETAIL\nKEEP=ok",
               "token: %2522first%25%30%41FRAGMENT=DEMO_VALUE\nKEEP=ok"):
        _o = se.redact_for_notify(_s, 400)
        ck("编码十六进制的换行 %s" % _s[7:21],
           "FRAGMENT" not in _o and "BARETAIL" not in _o and "DEMO_VALUE" not in _o
           and "KEEP=ok" in _o, repr(_o))
    # 下一行用冒号赋值的键也算「新键」
    _o = se.redact_for_notify('token: "first\nNEXT: "ok"\nEND=ok', 300)
    ck("冒号键不当闭引号", "first" not in _o and 'NEXT: "ok"' in _o and "END=ok" in _o, repr(_o))
    # 转义形态值内部的「转义反斜杠 + 引号」
    _o = se.redact_for_notify('{\\"password\\":\\"a\\\\\\"b SECRET_TAIL\\"}', 300)
    ck("转义形态不吃一半", "SECRET_TAIL" not in _o, repr(_o))
    # 含 @ 的续行即使形似 kv 也要吞
    for _s in ("https://user:SECRET%0Ax=1@example.com/repo",
               "https://user:SECRET%0Aline1%0Aline2@example.com/repo"):
        _o = se.redact_for_notify(_s, 400)
        ck("kv 形续行仍吞 @ %s" % _s[8:20], "SECRET" not in _o, repr(_o))
    # URL 后面跟邮箱：中文散文里的 @ 不是这个 URL 的 userinfo。旧行为把
    # ` 这份文档。有问题联系 ops@example.com 处理。` 整段吞掉，通知只剩半句，
    # 而这条 URL 本身并没有凭据 —— 判据就是「正文必须还在」。
    for _s, _keep in (
            ("请参考 https://example.com/doc 这份文档。有问题联系 ops@example.com 处理。",
             "处理。"),
            ("同事 ops@example.com 说过了，请参考 https://example.com/doc 这份文档。",
             "这份文档。")):
        _o = se.redact_for_notify(_s, 400)
        ck("散文里的邮箱不吞正文 %s" % _s[:10], _keep in _o, repr(_o))
    _plain = "请参考 https://example.com/doc 这份文档。有问题联系 ops@example.com 处理。"
    ck("换成散文判定的 URL 原样外发", se.redact_for_notify(_plain, 400) == _plain,
       repr(se.redact_for_notify(_plain, 400)))
    _two = "见 https://a.example/b 这份文档。\n有问题联系 ops@c.com"
    ck("两行中文第二行只有邮箱时原样保留", se.redact_for_notify(_two, 400) == _two,
       repr(se.redact_for_notify(_two, 400)))
    # 保守一侧：判不出「@ 属于邮箱」时仍旧整段吞（宁可少发正文，不可漏凭据）。
    for _s, _mark in (
            ("see https://example.com/doc then mail ops@example.com please", "then"),
            ("https://u:p with space@host/p 成功", "成功"),
            ("https://TOKEN@host/p 后面还有字", "后面"),
            ("访问 https://user:SECRET%40host.example/p 请查收", "SECRET"),
            ("访问 https://u:密码 123@host/doc 请查收", "密码"),
            ("请先看 https://example.com/doc 这份说明，登录口令 admin/P@ssw0rd，联系 ops@corp.com",
             "ssw0rd"),
            ("见 https://a/b 用户 admin:secret 联系 ops@c.com", "secret"),
            # 空格之后只有一个汉字/一个 ASCII 词：判不出口语散文，退回遮蔽
            ("见 https://example.com/doc 与 ops@example.com", "与 ops@example.com"),
            # 空白之前那段不像 URL（没有 . 也没有 /）：凭据本身带空格
            ("https://密 X 这份文档 联系 ops@c.com", "密 X"),
            ("https://a.co/密 X@a.co", "密 X"),
            # 下面四条各自只受一道闸保护：把句号塞进凭据区，其余闸都放过，就看那一道
            ("请先看 https://example.com/doc 这份说明。登录口令 admin/P@ssw0rd，联系 ops@corp.com",
             "ssw0rd"),
            ("见 https://a/b 用户 admin:secret。联系 ops@c.com", "secret"),
            ("见 https://密 X。文档 联系 ops@c.com", "密 X"),
            ("http://a.co/密 。汉X@a.co", "密 。汉"),
            ("见 https://a.example/b 这份文档。\nALPHA-BETA@internal/repo", "internal")):
        _o = se.redact_for_notify(_s, 400)
        ck("保守档仍遮 %s" % _s[:12], _mark not in _o, repr(_o))
    # 把中文/顿号/句号塞进 URL 路径再跟邮箱（codex 第 16 轮 1800 条交叉里的 20 条）：
    # 结构上过不去——凭据行前面没有句子上下文。
    for _proto in ("http", "HTTP", "ssh", "file", "git"):
        for _suf in ("a.co/密 ，汉X@a.co", "a.co/密 汉字X@a.co",
                     "a.co?q=密 ，汉X@a.co", "a.co?q=密 汉字X@a.co"):
            _s = "%s://%s" % (_proto, _suf)
            _o = se.redact_for_notify(_s, 400)
            ck("凭据行前面的中文不算散文 %s" % _s[:14], "***" in _o, repr(_o))
    # 解码会造出空白/换行：此时「凭据里的空格」与「散文里的空格」不可区分，
    # 一律退回整段吞（codex 第 13 轮构造的形状，每条在 main 上都是 https://***）。
    for _s, _mark in (
            ("https://密%20X@a.co", "密"),
            ("https://密%09X@a.co", "密"),
            ("https://u:X%0AY@a.co", "u:X"),
            ("https://a.co/密%20X@a.co", "密"),
            ("https://密%20X@a.co%0A密@主机", "密@"),
            ("https://密%20X@a.co，密@主机", "密@"),
            ("HTTP://密%20X@a.co", "密"),
            ("ssh://密%20X@a.co", "密"),
            ("file://密%20X@a.co", "密"),
            ("见 https://example.com/log 联系 dev@corp.com%0AALPHA-BETA@internal/repo", "internal"),
            ("https://密 X@a.co", "密 X"),
            ("https://密%E3%80%80X@a.co", "密"),
            ("https://密%C2%A0X@a.co", "密")):
        _o = se.redact_for_notify(_s, 400)
        ck("编码空白/换行后退回整段吞 %s" % _s[:14], _mark not in _o, repr(_o))
    # 看板首列显示 task_id 而不是复合键（`TID1#task_TID1.json`）。
    # 断言必须读回写出的文件：refresh_board_markdown 只写文件、没有返回值——
    # 第 12 轮改成取返回值后，这条在 main 上恒为假（假红），且引用了后方才创建的
    # task_badneighbor fixture。这里恢复成「造锁 → 刷新 → 读文件」。
    _board = nm.get_agent_paths(root)[0] / "任务认领表.md"
    _good = locks / "task_TID1.json"
    _good.write_text(json.dumps({
        "task_id": "TID1", "task_name": "示例任务", "holder_id": "holder-a",
        "claimed_at": "2026-01-01 00:00:00", "expires_at": "2100-01-01 00:00:00",
        "expires_at_ts": 4102444800, "files": ["a.py"]}), encoding="utf-8")
    nm.refresh_board_markdown(nm.get_agent_paths(root)[0], locks)
    _bd = _board.read_text(encoding="utf-8", errors="replace")
    _head = _bd.split("无法确认")[0]
    ck("看板首列不显示复合键",
       "| TID1 |" in _head and "task_TID1.json" not in _head, repr(_head[-160:]))
    _good.unlink()

    # 10) 邻锁坏字段（字符串/超大/布尔）不得让 board/whoami/check/gc 崩或误删
    _bad = locks / "task_badneighbor.json"
    _bad.write_text(json.dumps({"task_id": "BADN", "expires_at_ts": "oops",
                                "files": []}), encoding="utf-8")
    for _fn, _label in ((lambda: nm.refresh_board_markdown(nm.get_agent_paths(root)[0], locks), "board"),
                        (lambda: nm.cmd_whoami(root), "whoami"),
                        (lambda: nm.check_file_conflicts_atomic(root, "x.py"), "check")):
        try:
            _fn()
            ck("邻锁坏字段不崩 %s" % _label, True)
        except Exception as _e:  # noqa: BLE001
            ck("邻锁坏字段不崩 %s" % _label, False, repr(_e))
    _bad.write_text(json.dumps({"task_id": "BADN", "expires_at_ts": 10 ** 500,
                                "files": []}), encoding="utf-8")
    try:
        nm.clean_stale_locks(root)
        ck("gc 超大时间戳不崩", True)
    except Exception as _e:  # noqa: BLE001
        ck("gc 超大时间戳不崩", False, repr(_e))
    ck("gc 未误删新锁", _bad.exists())
    _null = locks / "task_nullfiles.json"
    _null.write_text(json.dumps({"task_id": "NULLF", "expires_at_ts": time.time() + 600,
                                 "files": None}), encoding="utf-8")
    try:
        nm.refresh_board_markdown(nm.get_agent_paths(root)[0], locks)
        ck("files:null 不打断看板", True)
    except Exception as _e:  # noqa: BLE001
        ck("files:null 不打断看板", False, repr(_e))

    # 11) 唯一一把锁内容不是对象：看板绝不能报「所有任务锁已释放」（codex 第 8 轮）
    _solo = Path(tempfile.mkdtemp(prefix="r12_solo_"))
    _sa, _sl = nm.get_agent_paths(_solo)
    _sl.mkdir(parents=True, exist_ok=True)
    (_sl / "task_BADONLY.json").write_text("[]", encoding="utf-8")
    try:
        nm.refresh_board_markdown(_sa, _sl)
        _board = (_sa / "任务认领表.md").read_text(encoding="utf-8")
        ck("非对象锁看板不报空闲",
           "当前无进行中任务" not in _board and "无法确认" in _board, _board[:200])
    except Exception as _e:  # noqa: BLE001
        ck("非对象锁看板不报空闲", False, repr(_e))


    # 12) 外发路径：提交说明进第三方推送前必须脱敏（PR #5）
    #     只在「通知文本」这一层脱敏不够——真正外发的是 git_push_notify 的
    #     task_name / summary，它原来把 commit_msg 原样交给了 Server酱。
    import importlib
    gpn = importlib.import_module("git_push_notify")
    _seen = {}
    _orig_run, _orig_notify = gpn.run_cmd, gpn.notify_task_complete
    _orig_redact = gpn._redact_for_notify

    def _fake_run(cmd):
        j = " ".join(cmd)
        if j.startswith("git status"):
            return 0, "M x.py", ""
        if j.startswith("git rev-parse"):
            return 0, "abc1234", ""
        if j.startswith("git branch"):
            return 0, "main", ""
        if j.startswith("git diff"):
            return 0, " 1 file changed, 2 insertions(+), 1 deletion(-)", ""
        return 0, "", ""

    try:
        gpn.run_cmd = _fake_run
        gpn.notify_task_complete = lambda **kw: _seen.update(kw)

        _leak = 'fix: {"token":"A%22 TAIL"}'
        gpn.git_commit_push_and_notify(_leak, sendkey="SCTOKEN")
        ck("外发正文已脱敏", "TAIL" not in _seen.get("summary", ""), _seen.get("summary"))
        ck("外发标题已脱敏", "TAIL" not in _seen.get("task_name", ""), _seen.get("task_name"))
        ck("外发保留改动概要", "改动：" in _seen.get("summary", ""), _seen.get("summary"))

        _seen.clear()
        _plain = "feat: 完成核心功能重构与模块优化"
        gpn.git_commit_push_and_notify(_plain, sendkey="SCTOKEN")
        ck("正常提交说明原样外发",
           _plain in _seen.get("summary", "") and _plain in _seen.get("task_name", ""),
           _seen.get("summary"))

        _seen.clear()
        gpn._redact_for_notify = None
        gpn.git_commit_push_and_notify(_leak, sendkey="SCTOKEN")
        ck("脱敏不可用时不外发明文", "TAIL" not in _seen.get("summary", ""), _seen.get("summary"))
        ck("脱敏不可用时标题也不外发", "TAIL" not in _seen.get("task_name", ""), _seen.get("task_name"))
        gpn._redact_for_notify = _orig_redact  # 复原：后面的多行用例要跑在正常脱敏下

        _seen.clear()
        gpn.git_commit_push_and_notify("feat: 首行标题\n\n详细说明第二段", sendkey="SCTOKEN")
        ck("多行说明标题只取首行",
           "首行标题" in _seen.get("task_name", "") and "详细说明" not in _seen.get("task_name", ""),
           _seen.get("task_name"))
        ck("多行说明正文保留详情", "详细说明" in _seen.get("summary", ""), _seen.get("summary"))
    finally:
        gpn.run_cmd = _orig_run
        gpn.notify_task_complete = _orig_notify
        gpn._redact_for_notify = _orig_redact

    print("\nRESULT %s (%d fails)" % ("OK" if not FAILS else "FAILED", len(FAILS)))
    return 1 if FAILS else 0

if __name__ == "__main__":
    sys.exit(main())
