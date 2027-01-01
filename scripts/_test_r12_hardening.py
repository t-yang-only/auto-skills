#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 12 轮加固判据：协调锁回收 / 含 # 的任务 ID / 非法过期时间 / force 换租约。

只依赖标准库与 nm_register；全部在临时目录里跑，不碰真实台账。
"""
import contextlib
import io
import json
import os
from unittest import mock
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


def _notification_policy_checks(root):
    """仅在临时安装和假网络上验证通知开关、接收确认及并发修改。"""
    from concurrent.futures import ThreadPoolExecutor
    import config_manager as cm
    import notify_push as notify

    install = root / "notification-policy"
    primary = install / ".evolution/secrets/notify_channels.json"
    primary.parent.mkdir(parents=True)
    marker = "PRIVATE_FIXTURE_LABEL"
    cfg = notify.create_default_config("demo")
    cfg["channels"]["serverchan"]["name"] = marker
    cfg["future_option"] = "retained"
    source = json.dumps(cfg).encode()
    primary.write_bytes(source)
    fallback = install / "fallback.json"
    fallback.write_bytes(source)
    messages = io.StringIO()
    output = io.StringIO()
    with contextlib.ExitStack() as ctx:
        ctx.enter_context(mock.patch.object(notify, "SKILL_ROOT", install))
        ctx.enter_context(mock.patch.object(notify, "CONFIG_LOCATIONS", [primary, fallback]))
        ctx.enter_context(mock.patch.object(cm, "deployment_write_scope", return_value=(False, None)))
        value = ctx.enter_context(mock.patch.object(cm, "read_value_status"))
        direct = ctx.enter_context(mock.patch.object(notify.urllib.request, "urlopen",
                                                       side_effect=AssertionError("unexpected request")))
        opener = ctx.enter_context(mock.patch.object(notify.urllib.request, "build_opener"))
        response = opener.return_value.open.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'{"code":0}'
        ctx.enter_context(contextlib.redirect_stderr(messages))

        results = []
        with mock.patch.object(notify, "load_channels_config") as read, contextlib.redirect_stdout(output):
            for bad in (({}, "INVALID_OVERRIDE"), ({}, "MISSING_PYYAML"), ([], None),
                        ({"enabled": "false"}, None), ({"channels": 42}, None),
                        ({"channels": ["unknown"]}, None), ({"channels": ["  "]}, None),
                        RuntimeError(marker)):
                value.side_effect = bad if isinstance(bad, Exception) else None
                value.return_value = bad
                denied = notify.resolve_notify_policy() == (False, None)
                report = notify.broadcast_message("test", "body")
                results.append(denied and report["failed_count"] == 1 and report["skipped"])
            value.side_effect = None
            value.return_value = ({"enabled": False}, None)
            muted = notify.broadcast_message("test", "body")
        ck("策略不可用或配置无效时不读取渠道、不发送、不回显原文",
           all(results) and not read.called and not opener.called and marker not in messages.getvalue())
        ck("全局关闭保留静默语义", muted["skipped"] and muted["failed_count"] == 0)
        raw = io.BytesIO()
        with io.TextIOWrapper(raw, encoding="ascii", errors="strict", write_through=True) as strict:
            with contextlib.redirect_stderr(strict), contextlib.redirect_stdout(output):
                muted = notify.notify_task_complete("test")
            ck("宿主限制诊断编码时保留原流配置和静默结果",
               muted["skipped"] and muted["failed_count"] == 0 and raw.getvalue().isascii()
               and strict.encoding == "ascii" and strict.errors == "strict")

        with contextlib.redirect_stdout(output):
            value.return_value = ({"enabled": None, "channels": []}, None)
            report = notify.broadcast_message("test", "body")
            value.return_value = ({"channels": " serverchan,serverchan "}, None)
            selected = notify.resolve_notify_policy()
            filtered = notify.broadcast_message("test", "body")
            value.return_value = ({"channels": ["wecom"]}, None)
            blocked = notify.send_to_serverchan(cfg["channels"]["serverchan"], "test", "body")
            targeted = notify.broadcast_message("test", "body", target_channel="serverchan")
            after = notify.send_to_serverchan(cfg["channels"]["serverchan"], "test", "body")
        ck("默认兼容启用渠道，筛选去重且单次显式选择不影响后续调用",
           all(r["success_count"] == 1 for r in (report, filtered, targeted))
           and selected == (True, ["serverchan"]) and not blocked[0] and not after[0]
           and opener.return_value.open.call_count == 3 and marker not in str(report))
        value.side_effect = [({}, None), ({"enabled": False}, None)]
        with contextlib.redirect_stdout(output):
            changed = notify.broadcast_message("test", "body")
        ck("广播期间关闭通知时在提交 HTTP 前重新检查",
           changed["failed_count"] == 1 and opener.return_value.open.call_count == 3)
        value.side_effect = None
        value.return_value = ({}, None)
        opener.return_value.open.side_effect = OSError(marker)
        with contextlib.redirect_stdout(output):
            unavailable = notify.notify_task_complete("test")
        ck("通知失败不污染自动调用 stdout，不输出服务响应或私有名称",
           unavailable["failed_count"] == 1 and not output.getvalue()
           and marker not in messages.getvalue() and marker not in str(unavailable))

        dummy = {"sendkey": "demo", "webhook_url": "https://fixture.invalid",
                 "token": "demo", "bot_token": "demo", "chat_id": -100,
                 "device_key": "demo", "secret": ""}
        refused = []
        with mock.patch.object(notify, "http_post_json") as http:
            for text in (marker, json.dumps([marker]),
                         json.dumps({"errcode": 403, "code": 403, "ok": False, "msg": marker,
                                     "message": marker, "errmsg": marker, "description": marker})):
                http.return_value = (True, text)
                for cid in ("serverchan", "wecom", "feishu", "dingtalk", "pushplus", "telegram", "bark"):
                    http.reset_mock()
                    ok, msg = notify.DISPATCH_MAP[cid](dummy, "test", "body")
                    refused.append(not ok and marker not in msg and http.call_count == 1
                                   and http.call_args.kwargs.get("channel") == cid)
                    if cid == "pushplus":
                        refused.append(http.call_args.args[0] == "https://www.pushplus.plus/send")
                    if cid == "telegram":
                        refused.append(http.call_args.args[1]["chat_id"] == "-100")
        ck("七种渠道的拒绝与异常响应均不泄漏服务内容，内置 PushPlus 用 HTTPS", all(refused))
        ck("测试仅使用本机网络替身，无真实请求", not direct.called)

        malformed = b'{"channels":{},"channels":{}}'
        primary.write_bytes(malformed)
        duplicate = notify.load_channels_config()
        ck("重复字段不回退、不改写", duplicate.get("config_error")
           and not notify.save_channels_config(cfg) and primary.read_bytes() == malformed)
        excessive = b'{"channels":{},"extra":{"rate":-1e500}}'
        primary.write_bytes(excessive)
        ck("溢出数值不回退、不改写", notify.load_channels_config().get("config_error")
           and not notify.save_channels_config(cfg) and primary.read_bytes() == excessive)
        primary.unlink()
        os.link(fallback, primary)
        linked = notify.load_channels_config()
        ck("多重链接配置文件不能作为渠道来源或更新目标",
           linked.get("config_error") and not notify.toggle_channel("serverchan", False)
           and fallback.read_bytes() == source)
        primary.unlink()
        primary.write_bytes(source)

        save = notify.save_channels_config

        def delayed_write(data):
            time.sleep(0.015)
            return save(data)

        names = ("wecom", "feishu", "pushplus")
        with mock.patch.object(notify, "save_channels_config", delayed_write):
            with ThreadPoolExecutor(max_workers=len(names)) as workers:
                writes = list(workers.map(lambda channel: notify.toggle_channel(channel, True), names))
        saved = json.loads(primary.read_bytes())
        ck("并发修改渠道保留全部选择、未知字段及其他安装内容",
           all(writes) and all(saved["channels"][name]["enabled"] for name in names)
           and saved.get("future_option") == "retained" and fallback.read_bytes() == source)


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
        _out = se.mask_debug(_s, 300)
        ck("整段遮蔽 %s" % _s[:18], "DEMOONLY" not in _out, _out)
    _bs = "\\" * 3
    _multi = "{" + _bs + '"password' + _bs + '":' + _bs + '"first DEMOONLY' + _bs + '"' + "}"
    ck("整段遮蔽 三反斜杠转义",
       "DEMOONLY" not in se.mask_debug(_multi, 300))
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
        ck("脱敏 %s" % _s[:20], _mark not in se.mask_debug(_s, 300))
    ck("已闭合引号保留尾随文本",
       "tail" in se.mask_debug('token: "closed" tail', 300))
    ck("等号写法保留尾随文本",
       "tail" in se.mask_debug('token="closed" tail', 300))
    # 混排编码 @（%40 与 %2540 都在）解码后含空格：整条 URL 尾巴必须吞掉
    for _s in ("https://u:p%40LEAK%20TAIL%2540host/p",
               "https://u:p%2540LEAK%20TAIL%40host/p"):
        _o = se.mask_debug(_s, 300)
        ck("混排编码 userinfo %s" % _s[8:26], "LEAK" not in _o and "TAIL" not in _o, _o)
    # 已闭合的多行值：只遮值，保留同行尾文与后续正常行
    _o = se.mask_debug('token: "a\nb" tail\nNEXT_NORMAL', 300)
    ck("多行闭合值保留后续行", "NEXT_NORMAL" in _o and "tail" in _o, repr(_o))
    # 多重编码的未闭合引号：遮值但不吞后面的 key=value 行
    for _s in ("token: %2522DEMO\nNORMAL=ok", "token: %252522DEMO\nNORMAL=ok"):
        _o = se.mask_debug(_s, 300)
        ck("多重编码不吞正常行 %s" % _s[:14], "DEMO" not in _o and "NORMAL=ok" in _o, repr(_o))
    # 解码换行把 URL 切成两行、以及值续行（codex 第 9 轮）
    for _s in ("https://u:p%2540MARK%250ATAIL%40host/p\nKEEP=ok",
               "https://u:p%250AMARK%2540host/p\nKEEP=ok"):
        _o = se.mask_debug(_s, 300)
        ck("解码换行 URL %s" % _s[8:22], "MARK" not in _o and "TAIL" not in _o and "KEEP=ok" in _o, repr(_o))
    _o = se.mask_debug("token: %2522first%250AFRAGMENT=DEMO_VALUE\nKEEP=ok", 300)
    ck("编码换行值续行", "FRAGMENT" not in _o and "KEEP=ok" in _o, repr(_o))

    # 裸值（不带引号）同样会被编码换行切开：解码后第二行不是 kv 行，必须一起遮蔽；
    # 但下一条真赋值（KEEP=ok）必须留下 —— 两个方向都断言，否则「吞多了」看不出。
    for _s in ("token: A%0ASECRETTAIL", "token: A%250ASECRETTAIL"):
        _o = se.mask_debug(_s, 300)
        ck("裸值编码换行 %s" % _s[7:22], "SECRETTAIL" not in _o, repr(_o))
    _o = se.mask_debug("token: A%250ASECRETTAIL\nKEEP=ok", 300)
    ck("裸值编码换行不吞下一条赋值",
       "SECRETTAIL" not in _o and "KEEP=ok" in _o, repr(_o))
    _o = se.mask_debug('token: "first\nNEXT="ok"\nEND=ok', 300)
    ck("下一条赋值不当闭引号", "first" not in _o and 'NEXT="ok"' in _o and "END=ok" in _o, repr(_o))
    _o = se.mask_debug("token:\nKEEP=ok\nNEXT=ok", 300)
    ck("空值不吞下一行", "KEEP=ok" in _o and "NEXT=ok" in _o, repr(_o))
    # 裸值（无引号）的编码换行续行：%0A 之后的尾巴不能落成活文本（codex 第 10 轮 #6）
    for _s in ("token: DEMOBARE%0ABARETAIL\nKEEP=ok",
               "token: DEMOBARE%250ABARETAIL\nKEEP=ok"):
        _o = se.mask_debug(_s, 300)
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
        _o = se.mask_debug(_s, 400)
        ck("URL 凭据多段编码换行 %s" % _s[8:16],
           "ALPHA" not in _o and "BETA" not in _o and "GAMMA" not in _o, repr(_o))
    _o = se.mask_debug('{"token": "A%22MARK"}', 300)
    ck("解码引号不提前闭合", "MARK" not in _o, repr(_o))
    _o = se.mask_debug("https://host.example/repo?token=ALPHA%0AX=ONE%0AY=MARK", 300)
    ck("query 参数编码换行整段遮蔽", "MARK" not in _o and "ALPHA" not in _o, repr(_o))
    ck("escape_cell 吃掉回车", "\r" not in nm.escape_cell("alpha\rbeta | gamma"),
       repr(nm.escape_cell("alpha\rbeta | gamma")))
    # codex 第 25 轮：转义键名 + 键后真实换行 + 冒号（合法 JSON）
    import base64 as _b64v
    _hv = _b64v.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    _cases = [
        '{"pass\\u0077ord"\n: "SECRET_X"}',
        '{"pass\\u0077ord"\n: "%s.%s.%s"}' % (_hv, "e30", "c2ln"),
    ]
    for _s in _cases:
        ck("转义键名 + 换行冒号也隐去 %s" % _s[:16],
           se.redact_for_notify(_s, 300) == se._AMBIG_PLACEHOLDER,
           repr(se.redact_for_notify(_s, 300)))

    # codex 第 24 轮：JSON \uXXXX 转义藏住分隔符
    import base64 as _b64u
    _hu = _b64u.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    _esc = '{"session":"%s\\u002e%s\\u002e%s"}' % (_hu, "e30", "c2ln")
    ck("\u002e 分隔的 JWT 也隐去",
       se.redact_for_notify(_esc, 300) == se._AMBIG_PLACEHOLDER,
       repr(se.redact_for_notify(_esc, 300)))

    # codex 第 23 轮：JWE（第二段为空）也要判为凭据
    import base64 as _b64w
    _hj = _b64w.urlsafe_b64encode(
        b'{"alg":"dir","enc":"A256GCM"}').decode().rstrip("=")
    for _s in ("%s..aXY.aXY.dGFn" % _hj, '{"session": "%s..aXY.aXY.dGFn"}' % _hj):
        ck("JWE 空段也隐去 %s" % _s[:12],
           se.redact_for_notify(_s, 300) == se._AMBIG_PLACEHOLDER,
           repr(se.redact_for_notify(_s, 300)))

    # codex 第 22 轮：标点/括号/尾逗号/路径包着的 JWT
    import base64 as _b64k
    _jk = ("%s.e30.c2ln" % _b64k.urlsafe_b64encode(
        b'{"alg":"HS256"}').decode().rstrip("="))
    for _s in ('"%s"' % _jk, "(%s)" % _jk, "%s," % _jk,
               "https://example.invalid/build/%s" % _jk,
               '{"session": "%s"}' % _jk):
        ck("标点包裹的 JWT 也隐去 %s" % _s[:14],
           se.redact_for_notify(_s, 300) == se._AMBIG_PLACEHOLDER,
           repr(se.redact_for_notify(_s, 300)))

    # codex 第 21 轮：点号前缀不得让 JWT 漏判
    import base64 as _b64j
    _j = ("%s.e30.c2ln" % _b64j.urlsafe_b64encode(
        b'{"alg":"HS256"}').decode().rstrip("="))
    for _s in ("release." + _j, "https://example.invalid/build/session." + _j):
        ck("点号前缀下的 JWT 也隐去 %s" % _s[:16],
           se.redact_for_notify(_s, 300) == se._AMBIG_PLACEHOLDER,
           repr(se.redact_for_notify(_s, 300)))

    # codex 第 20 轮：头部 JSON 含空白的 JWT（base64 不以 eyJ 开头）
    import base64 as _b64t
    _spaced = "%s.e30.c2ln" % _b64t.urlsafe_b64encode(
        b'{ "alg": "HS256"}').decode().rstrip("=")  # 头部含空白的 JWT
    ck("非 eyJ 头的 JWT 也隐去",
       se.redact_for_notify(_spaced, 300) == se._AMBIG_PLACEHOLDER,
       repr(se.redact_for_notify(_spaced, 300)))

    # codex 第 19 轮：短载荷 JWT（payload = {} -> e30）
    for _s in ("eyJhbGciOiJIUzI1NiJ9.e30.c2ln",
               "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.e30.X"):
        _o = se.redact_for_notify(_s, 300)
        ck("短载荷 JWT 整条隐去 %s" % _s[:12], _o == se._AMBIG_PLACEHOLDER, repr(_o))

    # codex 第 18 轮：密钥材料形态（PEM / AWS / JWT）
    _pem = ("-----BEGIN PRIVATE KEY-----\n"
            "MC4CAQAwBQYDK2VwBCIEIBc2VjcmV0S2V5TWF0ZXJpYWxEZW1vT25seQ==\n"
            "-----END PRIVATE KEY-----")
    for _s in (_pem, "AKIAIOSFODNN7EXAMPLE", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc"):
        _o = se.redact_for_notify(_s, 400)
        ck("密钥材料整条隐去 %s" % _s[:14], _o == se._AMBIG_PLACEHOLDER, repr(_o))

    # codex 第 17 轮：所有 Unicode 行/段分隔符都要算行边界
    for _s in ("ordinary%E2%80%A8second field", "ordinary%E2%80%A9second field",
               "ordinary%0Bsecond field", "ordinary%0Csecond field",
               "ordinary%C2%85second field"):
        _o = se.redact_for_notify(_s, 300)
        ck("其它行分隔符也算边界 %s" % _s[8:20], _o == se._AMBIG_PLACEHOLDER, repr(_o))

    # codex 第 16 轮（PR #5）三条
    _o = se.redact_for_notify("status: failed\npass\nword=demo-value", 300)
    ck("换行拼开的键名也整条隐去", _o == se._AMBIG_PLACEHOLDER, repr(_o))
    _o = se.redact_for_notify("ordinary%0Dsecond field", 300)
    ck("CR 也算行边界", _o == se._AMBIG_PLACEHOLDER, repr(_o))
    for _u in ("https://demo..example/repo", "https://-demo.example/repo",
               "https://de\tmo.example/repo"):
        ck("无效主机名不输出 %s" % _u[8:20],
           "example" not in se.remote_display(_u), repr(se.remote_display(_u)))

    # codex 第 15 轮：判据漏口
    _o = se.redact_for_notify('{\n"access_token"\n: "demo-credential"\n}', 300)
    ck("跨行键名也判为凭据", _o == se._AMBIG_PLACEHOLDER, repr(_o))
    for _s in ("ordinary%0Dsecond field", "ordinary%FF", "ordinary%ZZ"):
        _o = se.redact_for_notify(_s, 300)
        ck("编码形态不外发解码结果 %s" % _s[:12],
           _o in (se._AMBIG_PLACEHOLDER, _s), repr(_o))
    ck("普通转义原样保留", se.redact_for_notify("done%20ok", 300) == "done%20ok",
       repr(se.redact_for_notify("done%20ok", 300)))
    for _u in ("https://first@DEMO/path@host.example/repo", "https://demo credential/path"):
        ck("远端主机不可判即隐去 %s" % _u[:18],
           "demo" not in se.remote_display(_u).lower(), repr(se.remote_display(_u)))

    # 外发契约（codex 第 14 轮裁决）：自由文本含凭据形态或编码边界不确定 -> 整条隐去
    for _s in ('token: "x" tail', "https://u:p@host.example/repo",
               "https://example.com/repo?token=ABC", "commit by ops@example.com",
               "token: DEMOBARE%0ABARETAIL\nKEEP=ok"):
        ck("外发整条隐去 %s" % _s[:16],
           se.redact_for_notify(_s, 400) == se._AMBIG_PLACEHOLDER,
           repr(se.redact_for_notify(_s, 400)))
    for _s in ("同步完成：无变更", "GitHub 返回 403 rate limited", "refactor: rename helper"):
        ck("干净文本原样外发 %s" % _s[:12],
           se.redact_for_notify(_s, 400) == _s, repr(se.redact_for_notify(_s, 400)))

    # 「句子里的邮箱」不是凭据形态：中文通知里 URL 后面跟邮箱时，fail-closed 会把整条
    # 消息换成占位符，人什么都看不到。六道闸全成立时只中和这一个 `@`（第 26 轮）。
    for _s in ("请参考 https://example.com/doc 这份文档。有问题联系 ops@example.com 处理。",
               "见 https://example.com/doc 这份说明。有问题联系 ops@example.com 处理。"):
        ck("句子里的邮箱照原样外发 %s" % _s[:12], se.redact_for_notify(_s, 400) == _s,
           repr(se.redact_for_notify(_s, 400)))
    # 反向：只要有一条闸不成立，仍旧整条隐去（下面每条各自只触发一道闸）
    for _s in ("见 https://example.com/doc 与 ops@example.com",
               "请先看 https://example.com/doc 这份说明。登录口令 admin/P@ssw0rd，联系 ops@corp.com",
               "https://密 X@a.co",
               "见 https://a.example/b 这份文档。\n有问题联系 ops@c.com",
               "http://a.co/密 。汉X@a.co",
               "见 https://a/b 这份文档。联系 ALPHA@internal/repo 处理",
               "同事 https://a/b 这份文档。联系 ops@x.com 与 ops@y.com",
               "参考 https://a/b 用户 admin:secret。联系 ops@c.com",
               "见 https://密 X 这份文档。联系 ops@c.com"):
        ck("其余 @ 仍旧整条隐去 %s" % _s[:12],
           se.redact_for_notify(_s, 400) == se._AMBIG_PLACEHOLDER,
           repr(se.redact_for_notify(_s, 400)))
    # 中和掉散文邮箱之后，消息会被原样外发 —— 所以「同行/同消息别处藏着凭据」必须
    # 各自仍整条隐去（这些是 PR 复核时列出的泄漏形状，全部实测为占位符）。
    for _i, _s in enumerate((
            "见 https://a/b 这份文档。联系 ops@x.com，口令 admin/P@ssw0rd",
            "见 https://a/b 这份文档。联系 ops@x.com\nhttps://u:p@host/x",
            "见 https://a/b 这份文档。联系 ops@x.com\npassword: hunter2",
            "见 https://a/b 这份文档。联系 ops%40x.com 口令 admin/P@ssw0rd",
            "见 https://a/b 这份文档。联系 ops@x.com 与 https://u:p@host",
            "见 https://a/b 这份文档。联系 ops@x.com 密@主机")):
        ck("中和之后别处凭据仍整条隐去 #%d" % _i,
           se.redact_for_notify(_s, 400) == se._AMBIG_PLACEHOLDER,
           repr(se.redact_for_notify(_s, 400)))

    # JWT 判据不能只看「base64 解出来以 { 开头」：`example` 解出来恰好是 `{\x16W`，
    # 那是随机字节不是 JSON，曾让含 example.com 的文本整条隐去。
    ck("普通单词不是 JWT", not se._looks_like_jwt("example.com"),
       repr(se._looks_like_jwt("example.com")))
    ck("普通主机名不触发隐去", se.redact_for_notify("参考 example.com 这份文档。", 400)
       == "参考 example.com 这份文档。",
       repr(se.redact_for_notify("参考 example.com 这份文档。", 400)))

    # agy 第 13 轮三条
    for _s in ("https://u:PART1%0APART2%40PART3%0APART4@host.example/repo",
               "https://u:p@PART1%0APART2%40PART3%0APART4@host.example/repo",
               "https://u:L1%0AL2%0AL3%0AL4%0AL5%0AL6%0AL7%0AL8@host.example/repo",
               "https://u:PART1%0Ahttp://fake%0ASECRET_TAIL@host.example/repo"):
        _o = se.mask_debug(_s, 400)
        ck("多段/多@/scheme 片段仍吞 %s" % _s[8:20],
           "PART1" not in _o and "PART4" not in _o and "SECRET_TAIL" not in _o
           and "L7" not in _o, repr(_o))
    _o = se.mask_debug('token: "A%22%20B\nSECRET_LEAK"', 300)
    ck("跨行编码引号不提前闭合", "SECRET_LEAK" not in _o and " B" not in _o, repr(_o))
    ck("多重编码远端地址整条隐去",
       "SECRET_USER" not in se.remote_display(
           "https://SECRET_USER/PRIV%25252525252540host.example/repo"),
       repr(se.remote_display("https://SECRET_USER/PRIV%25252525252540host.example/repo")))

    # codex 第 13 轮三条：收紧过度遮蔽
    _o = se.mask_debug('{"token":"demo","status":"failed"}', 300)
    ck("紧凑 JSON 保留后续字段",
       "demo" not in _o and '"status":"failed"' in _o, repr(_o))
    _o = se.mask_debug("https://example.com/repo\nstatus=failed\ncontact=ops@example.com", 400)
    ck("邮箱不当 URL 凭据",
       "status=failed" in _o and "ops@example.com" in _o, repr(_o))
    _o = se.mask_debug("https://u:p@example.com/repo\nstatus=failed\ncontact=ops@example.com", 400)
    ck("首行已完整时只遮首行",
       "status=failed" in _o and "ops@example.com" in _o, repr(_o))
    _o = se.mask_debug('token="demo" status=failed message=a%0Ab', 400)
    ck("同行别的字段的编码换行不连坐",
       "demo" not in _o and "status=failed" in _o and "message" in _o, repr(_o))

    # agy 第 12 轮两条回归
    _o = se.remote_display("https://user/PRIV@host.example/repo")
    ck("远端摘要隐藏 path 里的 @", "PRIV" not in _o and "user" not in _o, repr(_o))
    _o = se.mask_debug("https://u:p@ALPHA%0ABETA%0AGAMMA@host.example/repo", 400)
    ck("首行含 @ 也吞多段", "BETA" not in _o and "GAMMA" not in _o, repr(_o))

    # codex 第 12 轮三条
    for _s in ("https://u:DEMO_LEFT%0A%0ADEMO_RIGHT@example.com/repo",
               "https://u:DEMO_LEFT%0Afoo=DEMO_MID%0ADEMO_RIGHT@example.com/repo"):
        _o = se.mask_debug(_s, 400)
        ck("URL 空行/kv 形续行仍吞 %s" % _s[8:22],
           "DEMO_LEFT" not in _o and "DEMO_RIGHT" not in _o and "DEMO_MID" not in _o, repr(_o))
    _o = se.mask_debug('{"token":"A%22%20DEMO_TAIL"}', 300)
    ck("编码引号后跟空格不提前闭合", "DEMO_TAIL" not in _o, repr(_o))
    _o = se.mask_debug("https://example.com/?token=%22A%22%26DEMO_TAIL%22", 300)
    ck("query 编码引号不提前闭合", "DEMO_TAIL" not in _o, repr(_o))
    _o = se.mask_debug("https://example.com/?token=DEMO\nstatus=failed\nmessage=a%0Ab", 400)
    ck("编码换行不吞别的字段",
       "status=failed" in _o and "message" in _o and "DEMO" not in _o, repr(_o))

    # agy 第 11 轮：key 本身就是凭据参数名 + query 带引号形态
    for _s in ('key="SECRET_VAL"', "https://example.com/api?x=1&key=%22SECRET_VAL%22",
               'https://example.com/api?key=abc"SECRET_VAL'):
        _o = se.mask_debug(_s, 300)
        ck("key 参数遮蔽 %s" % _s[-24:], "SECRET_VAL" not in _o, repr(_o))
    # 十六进制数字本身被编码的换行
    for _s in ("token: DEMOBARE%25%30%41FRAGMENT=BARETAIL\nKEEP=ok",
               "token: %2522first%25%30%41FRAGMENT=DEMO_VALUE\nKEEP=ok"):
        _o = se.mask_debug(_s, 400)
        ck("编码十六进制的换行 %s" % _s[7:21],
           "FRAGMENT" not in _o and "BARETAIL" not in _o and "DEMO_VALUE" not in _o
           and "KEEP=ok" in _o, repr(_o))
    # 下一行用冒号赋值的键也算「新键」
    _o = se.mask_debug('token: "first\nNEXT: "ok"\nEND=ok', 300)
    ck("冒号键不当闭引号", "first" not in _o and 'NEXT: "ok"' in _o and "END=ok" in _o, repr(_o))
    # 转义形态值内部的「转义反斜杠 + 引号」
    _o = se.mask_debug('{\\"password\\":\\"a\\\\\\"b SECRET_TAIL\\"}', 300)
    ck("转义形态不吃一半", "SECRET_TAIL" not in _o, repr(_o))
    # 含 @ 的续行即使形似 kv 也要吞
    for _s in ("https://user:SECRET%0Ax=1@example.com/repo",
               "https://user:SECRET%0Aline1%0Aline2@example.com/repo"):
        _o = se.mask_debug(_s, 400)
        ck("kv 形续行仍吞 @ %s" % _s[8:20], "SECRET" not in _o, repr(_o))
    # 看板首列显示 task_id 而不是复合键（`TID1#task_TID1.json`）
    _good = locks / "task_TID1.json"
    _good.write_text(json.dumps({
        "task_id": "TID1", "task_name": "示例任务", "holder_id": "holder-a",
        "claimed_at": "2026-01-01 00:00:00", "expires_at": "2100-01-01 00:00:00",
        "expires_at_ts": 4102444800, "files": ["a.py"]}), encoding="utf-8")
    nm.refresh_board_markdown(nm.get_agent_paths(root)[0], locks)
    _bd = (nm.get_agent_paths(root)[0] / "任务认领表.md").read_text(
        encoding="utf-8", errors="replace")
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
        _seen.clear()
        gpn.git_commit_push_and_notify("simple fixture", project_name="sample project", tags="sample tag")
        ck("脱敏不可用时所有自由文本仅显示占位，不会重新导入绕过失败",
           "simple fixture" not in str(_seen) and "sample project" not in str(_seen)
           and "sample tag" not in str(_seen) and "隐去" in _seen.get("task_name", ""))
        gpn._redact_for_notify = _orig_redact

        _seen.clear()
        gpn.git_commit_push_and_notify("feat: 首行标题\n\n详细说明第二段", sendkey="SCTOKEN")
        ck("多行说明标题只取首行",
           "首行标题" in _seen.get("task_name", "") and "详细说明" not in _seen.get("task_name", ""),
           _seen.get("task_name"))
        ck("多行说明正文保留详情", "详细说明" in _seen.get("summary", ""), _seen.get("summary"))
        _seen.clear()
        log = io.StringIO()
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            gpn.git_commit_push_and_notify("fixture title\n" + _leak,
                                           project_name=_leak, tags=_leak)
        ck("通知附属字段与控制台均不回显自由文本中的私密值",
           "TAIL" not in str(_seen) + log.getvalue() and bool(_seen.get("summary")))
        _seen.clear()
        gpn.git_commit_push_and_notify("a" * 300)
        ck("标题留出项目名前缀的空间，正文比标题详细",
           0 < len(_seen["task_name"]) <= 140 and len(_seen["summary"]) > len(_seen["task_name"]))

        for command in ("status", "add", "commit", "push"):
            called = []

            def fail_one(argv):
                called.append(argv[1])
                return (1, "", "internal fixture") if argv[1] == command else _fake_run(argv)

            _seen.clear()
            gpn.run_cmd = fail_one
            outcome = gpn.git_commit_push_and_notify("fixture")
            ck("%s 失败不继续或发送成功通知" % command,
               not outcome and not _seen and called[-1] == command, called)
        _seen.clear()
        gpn.run_cmd = lambda cmd: (0, str(root / ".evolution"), "")
        ck("通用项目命令不会直接处理私有库",
           not gpn.git_commit_push_and_notify("fixture") and not _seen)
    finally:
        gpn.run_cmd = _orig_run
        gpn.notify_task_complete = _orig_notify
        gpn._redact_for_notify = _orig_redact

    import notify_push as notify
    config_root = root / "notify-fixture"
    primary = config_root / ".evolution/secrets/notify_channels.json"
    fallback = config_root / "fallback.json"
    with contextlib.ExitStack() as ctx:
        ctx.enter_context(mock.patch.object(notify, "SKILL_ROOT", config_root))
        ctx.enter_context(mock.patch.object(notify, "CONFIG_LOCATIONS", [primary, fallback]))
        ctx.enter_context(mock.patch.object(notify, "resolve_notify_policy", return_value=(True, None)))
        send = ctx.enter_context(mock.patch.object(notify, "broadcast_message", return_value={}))
        with contextlib.redirect_stdout(io.StringIO()):
            listed = notify.print_config_list()
        ck("查看通知配置不创建目录、配置或锁文件", listed and not config_root.exists())
        notify.notify_task_complete("sample", summary="x" * 300)
        ck("通知截断标记也计入字符预算", len(send.call_args.kwargs["desp"]) <= 280)
        send.reset_mock()
        primary.parent.mkdir(parents=True)
        primary.write_text("{incomplete", encoding="utf-8")
        fallback.write_text(json.dumps(notify.create_default_config()), encoding="utf-8")
        readonly = notify.load_channels_config()
        ck("现有通知配置损坏不改投其他渠道也不覆盖原文件",
           bool(readonly.get("config_error")) and primary.read_text() == "{incomplete")
        primary.write_text(json.dumps(notify.create_default_config()), encoding="utf-8")
        before = primary.read_bytes()
        with mock.patch.object(notify, "save_channels_config", return_value=False):
            res = notify.notify_task_complete("fixture", sendkey="fixture-selection")
            ck("覆盖配置失败不把任务通知发给旧渠道",
               not send.called and res["failed_count"] == 1 and primary.read_bytes() == before)
            ck("渠道设置未落盘时报告失败",
               not notify.set_channel_config("serverchan", "fixture-selection")
               and not notify.toggle_channel("serverchan", False))
        ck("渠道开关只写入示例配置", notify.toggle_channel("serverchan", False)
           and notify.load_channels_config()["channels"]["serverchan"]["enabled"] is False)
        with mock.patch.object(notify.os, "replace", side_effect=OSError("fixture")):
            ck("替换失败保留上次已保存配置且不留临时文件",
               not notify.toggle_channel("serverchan", True)
               and notify.load_channels_config()["channels"]["serverchan"]["enabled"] is False
               and not list(primary.parent.glob("*.tmp")))

    _notification_policy_checks(root)
    print("\nRESULT %s (%d fails)" % ("OK" if not FAILS else "FAILED", len(FAILS)))
    return 1 if FAILS else 0

if __name__ == "__main__":
    sys.exit(main())
