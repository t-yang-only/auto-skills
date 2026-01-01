#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""容错层验收：在隔离副本里模拟「数据库不可用 → 熔断 → 恢复 → 自动补传」。

不碰真实技能目录：整份拷到临时目录改配置，但补传目标是真实 MySQL，
用 FAILOVER-TEST 前缀标记，测完按前缀删干净。
"""
import atexit
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SRC = Path(__file__).resolve().parent.parent   # 仓库根：从本文件位置推导，不写死绝对路径
TESTROOT = Path(tempfile.gettempdir()) / "as-failover-test"
MARK = "FAILOVER-TEST"
DEAD_HOST = "10.255.255.1"          # 黑洞地址：连不上，且会一直等到超时


def _load_mysql_creds():
    """从技能配置读凭据（不硬编码——本文件在公开仓库里）。

    只用日常落库子账户 auto_agent：它有 SELECT/DELETE 权限，够本测试核验与清理。
    """
    sys.path.insert(0, str(SRC / "scripts"))
    import config_manager
    db = config_manager.get_value("database", {}) or {}
    pw = db.get("password") or ""
    pf = db.get("password_file")
    if not pw and pf:
        p = Path(pf)
        if not p.is_absolute():
            p = SRC / pf
        pw = p.read_text(encoding="utf-8").strip()
    if not pw:
        env = db.get("password_env")
        pw = os.environ.get(env, "") if env else ""
    if not pw:
        raise SystemExit("拿不到数据库密码：检查 database.password_file 指向的文件 或 database.password_env")
    return dict(host=db.get("host"), port=int(db.get("port") or 3306),
                user=db.get("user"), password=pw, db=db.get("dbname"))


REAL_MYSQL = _load_mysql_creds()

results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  —— {detail}" if detail else ""))


def prep():
    if TESTROOT.exists():
        shutil.rmtree(TESTROOT, ignore_errors=True)
    shutil.copytree(SRC, TESTROOT, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    # .evolution 需要单独处理：真源里它可能是 Junction（分发快照会把它指回
    # 真源），而 copytree 不跟随 Junction，隔离副本里就得不到 config.yaml
    # 与凭据（实测报 FileNotFoundError: .../.evolution/config.yaml）。
    # 测试要动的是数据库 host 与 spool 状态，这些都在 .evolution 下，
    # 所以这里显式把它做成**独立副本**（不是链接），避免测试写到真源。
    _src_evo = SRC / ".evolution"
    _dst_evo = TESTROOT / ".evolution"
    if _src_evo.exists() and not _dst_evo.exists():
        shutil.copytree(_src_evo, _dst_evo, symlinks=False,
                        ignore=shutil.ignore_patterns("__pycache__", "dist"))
    # 凭据也在 config/ 下，同样可能是指向真源的硬链接——隔离副本里必须是
    # 独立文件，否则测试改配置会波及真源
    # gateway.token / gateway.url 已于 2026-11-12 删除，只剩 db.password 需要隔离
    for _rel in ("config/db.password",):
        _s, _d = SRC / _rel, TESTROOT / _rel
        if _s.exists():
            _d.parent.mkdir(parents=True, exist_ok=True)
            if _d.exists():
                _d.unlink()
            shutil.copy2(_s, _d)
    for d in ("db_spool",):
        p = TESTROOT / ".evolution" / d
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
    for f in ("db_health.json",):
        p = TESTROOT / ".evolution" / f
        if p.exists():
            p.unlink()
    # 落库总开关必须显式开回来：本回归测的是「落库容错层」——熔断、暂存、补传，
    # 前提就是落库开着。主仓可以把 database.enabled 关掉（2026-11-30 本机改为
    # 只保留「上传 GitHub 私有库」，不再落 MySQL），但那份配置不该让这条测试
    # 变成一堆假红。副本是完全独立的，改这里不影响真源。
    _cfg = TESTROOT / ".evolution" / "config.yaml"
    if _cfg.exists():
        import re as _re
        _txt = _cfg.read_text(encoding="utf-8")
        _m = _re.search(r"(?m)^database:\s*$", _txt)
        if _m:
            # 只在 database: 段内动手 —— notifications.enabled / failover.enabled
            # 同样是 "enabled:"，按缩进全局替换会一并改坏。
            _s = _m.end()
            _nxt = _re.search(r"(?m)^[A-Za-z_][\w-]*:\s*$", _txt[_s:])
            _e = _s + (_nxt.start() if _nxt else len(_txt) - _s)
            _seg, _n = _re.subn(r"(?m)^(\s+)enabled:\s*\S+", r"\1enabled: true", _txt[_s:_e], count=1)
            if _n:
                _cfg.write_text(_txt[:_s] + _seg + _txt[_e:], encoding="utf-8")
    print(f"  隔离副本 -> {TESTROOT}")


def set_host(host):
    """改 .evolution/config.yaml 的 database.host（权威覆盖层）"""
    p = TESTROOT / ".evolution" / "config.yaml"
    txt = p.read_text(encoding="utf-8")
    import re
    txt2, n = re.subn(r"(?m)^(\s*)host:\s*\S+", lambda m: f"{m.group(1)}host: {host}", txt, count=1)
    if n == 0:
        m = re.search(r"(?m)^(database:\s*)$", txt)
        txt2 = txt[:m.end()] + f"\n  host: {host}" + txt[m.end():]
    p.write_text(txt2, encoding="utf-8")
    return host


def run(snippet):
    """在隔离副本里跑一段代码，返回 (stdout, 耗时)

    **只返回最后一行 JSON**，不是整段 stdout：被测的落库函数会往 stdout 打提示
    （典型的是 cleanup_expired_traces 的「30天滚动清理…已清理 N 条」横幅，由
    record_tool_trace_db 内部调用）。原来这里直接把整段 stdout 交给 json.loads，
    横幅一出现就 JSONDecodeError，表现为**时红时绿**——它是否出现取决于
    db_cleanup.json 的 3600 秒节流窗口是否刚好过期（2026-11-30 实测踩到：
    同一份代码前一次红、后一次 12/12）。横幅不是协议内容，不该参与解析。
    """
    t0 = time.time()
    r = subprocess.run([sys.executable, "-c", snippet], cwd=str(TESTROOT / "scripts"),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    out = r.stdout.strip()
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return line, time.time() - t0, r.returncode
    return out, time.time() - t0, r.returncode


SNIPPET_CALL = """
import sys, json, time
sys.path.insert(0, '.')
import db_sync
t0 = time.time()
try:
    ok = db_sync.record_router_audit_db({mark!r} + '-{n}', {{'task_tier':'T1','tier_reason':'r','primary_focus':'f','pipeline':[]}}, 'FAILOVER-PROBE')
    err = ''
except Exception as e:
    ok, err = False, type(e).__name__ + ': ' + str(e)[:80]
print(json.dumps({{'ok': bool(ok), 'call_seconds': round(time.time() - t0, 2), 'err': err}}))
"""

SNIPPET_TRACE = """
import sys, json, time
sys.path.insert(0, '.')
import db_sync
t0 = time.time()
ok = db_sync.record_tool_trace_db('auto-skills', 'FailoverProbe', action='execute',
                                  user_query={mark!r} + '-TRACE', project_root='test-project')
print(json.dumps({{'ok': bool(ok), 'call_seconds': round(time.time() - t0, 2)}}))
"""

SNIPPET_HEALTH = """
import sys, json
sys.path.insert(0, '.')
import db_sync
h = db_sync.health_state()
h['count'] = db_sync.spool_count()
print(json.dumps(h, ensure_ascii=False))
"""

SNIPPET_FLUSH = """
import sys, json
sys.path.insert(0, '.')
import db_sync
ok, bad = db_sync.spool_replay(limit=1000)
print(json.dumps({'ok': ok, 'bad': bad, 'left': db_sync.spool_count()}))
"""


def spool_items():
    p = TESTROOT / ".evolution" / "db_spool" / "pending.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def mysql(sql, fetch=False):
    import pymysql
    c = pymysql.connect(host=REAL_MYSQL["host"], port=REAL_MYSQL["port"],
                        user=REAL_MYSQL["user"], password=REAL_MYSQL["password"],
                        database=REAL_MYSQL["db"], charset="utf8mb4", autocommit=True,
                        connect_timeout=20)
    cur = c.cursor()
    cur.execute(sql)
    r = cur.fetchall() if fetch else cur.rowcount
    c.close()
    return r


_CLEANED = False


def _cleanup():
    """删除测试数据与隔离副本。

    幂等：正常收尾与 atexit 都会调，重复调用只跑一次。之所以放进 atexit，是因为本
    测试要写真实 MySQL（补传链路只能拿真库验），任何中途异常退出（子进程超时 / 断言
    炸 / Ctrl+C）都必须把 FAILOVER-TEST 前缀的行清掉，否则生产库会带着脏数据过夜。
    强杀（SIGKILL）绕过一切钩子，那种情况只能靠开跑前的幂等清场兜底 —— 2026-11-14
    实测：一次人工 kill 就让 5 行 FAILOVER-PROBE 留在了生产库。
    """
    global _CLEANED
    if _CLEANED:
        return
    _CLEANED = True
    print("\n【清理】删除测试数据与隔离副本")
    try:
        d1 = mysql(f"DELETE FROM router_audit_logs WHERE query_text LIKE '{MARK}%'")
        d2 = mysql(f"DELETE FROM tool_execution_traces WHERE user_query LIKE '{MARK}%'")
        print(f"  已删 router_audit {d1} 条 / tool_trace {d2} 条")
    except Exception as e:
        print(f"  库残留清理失败（{type(e).__name__}: {e}），下次开跑会自动清")
    shutil.rmtree(TESTROOT, ignore_errors=True)
    print(f"  已删隔离副本 {TESTROOT}")


def main():
    print("=" * 72)
    print("  容错层验收：模拟数据库不可用 → 熔断 → 恢复 → 自动补传")
    print("=" * 72)

    # 环境前置：本用例拿 DEAD_HOST 当「库不可用」的替身，前提是它对 TCP 完全黑洞。
    # 一旦机器上有 TUN / 透明代理对任意地址都接受连接（实测：TUN 抢占默认路由后，
    # 10.255.255.1:<任意端口> 也“连得上”），pymysql 就会卡在 MySQL 握手上，整个用例挂住
    # 十几分钟且**没有任何输出**——2026-11-30 实测过一次，只能靠看进程才反应过来。
    # 宁可在这里 3 秒判死并说清原因，也不要让后来的人对着不动的终端猜。
    # 返回 2 表示「环境不满足、本用例未执行」，与「跑过但不通过（1）」区分开。
    try:
        with socket.create_connection((DEAD_HOST, int(REAL_MYSQL["port"])), timeout=3):
            pass
    except OSError:
        pass                                   # 连不上＝预期
    else:
        port = REAL_MYSQL["port"]
        print(f"\n[SKIP] 环境不满足，本用例未执行（exit=2）")
        print(f"       {DEAD_HOST}:{port} 竟然能建立 TCP 连接，而本用例要求它对连接")
        print(f"       完全黑洞。否则 pymysql 会卡在 MySQL 握手上，表现为长时间挂住。")
        print(f"       常见原因：TUN 模式 / 透明代理对任意目标都接受连接。")
        print(f"       处理：关掉 TUN（或改用真正不可达的地址）后重跑。")
        return 2

    prep()
    atexit.register(_cleanup)   # 任何退出路径都清场（强杀除外，靠开跑前幂等清场兜）

    # 上一轮若被中断（子进程超时 / 断网 / Ctrl+C），结尾的清理不会执行，
    # 残留的 A/B/C/D/E 会让本轮「5 条」这条断言直接变红，而且红得没有信息量
    # （2026-11-13 实测：一次 180s 超时让下一轮报「实际 10 条」）。
    # 开跑前按同一前缀清场，本测试才是幂等的。
    try:
        stale_r = mysql(f"DELETE FROM router_audit_logs WHERE query_text LIKE '{MARK}%'")
        stale_t = mysql(f"DELETE FROM tool_execution_traces WHERE user_query LIKE '{MARK}%'")
        if (isinstance(stale_r, int) and stale_r > 0) or (isinstance(stale_t, int) and stale_t > 0):
            print(f"[i] 清掉上一轮中断残留：router_audit {stale_r} 条 / tool_trace {stale_t} 条")
    except Exception as e:
        print(f"[i] 开跑前清场跳过（{type(e).__name__}: {e}）")

    # ---------------------------------------------------------- 阶段 1：库不可用
    print("\n【阶段 1】把 database.host 指向黑洞地址，模拟库不可用")
    set_host(DEAD_HOST)
    out, dt, rc = run(SNIPPET_CALL.format(mark=MARK, n="A"))
    r1 = json.loads(out)
    check("落库调用不抛异常（主流程不被炸）", r1.get("ok") is False,
          f"输出={out}")

    items = spool_items()
    check("失败记录已本地暂存", len(items) == 1, f"pending.jsonl 有 {len(items)} 条")
    if items:
        it = items[0]
        check("暂存内容可回放（含函数名与参数）",
              it.get("fn") == "record_router_audit_db" and it.get("args", [None])[0].startswith(MARK),
              f"fn={it.get('fn')} args[0]={str(it.get('args', [''])[0])[:40]}")

    # ---------------------------------------------------------- 阶段 2：熔断
    print("\n【阶段 2】累计 3 次失败触发熔断，第 4 次应快速失败")
    run(SNIPPET_CALL.format(mark=MARK, n="B"))
    out_c, _, _ = run(SNIPPET_CALL.format(mark=MARK, n="C"))
    rc_ = json.loads(out_c)
    out_h, _, _ = run(SNIPPET_HEALTH)
    h = json.loads(out_h)
    check("第 3 次失败后熔断器打开", bool(h.get("breaker_open")),
          f"consecutive_failures={h.get('consecutive_failures')} open={h.get('breaker_open')} "
          f"剩余={h.get('breaker_remaining_seconds')}s")

    out_d, _, _ = run(SNIPPET_CALL.format(mark=MARK, n="D"))
    r4 = json.loads(out_d)
    base = rc_.get("call_seconds", 8.0)
    check("熔断后快速失败（不再等连接超时）", r4.get("call_seconds", 99) < 1.0,
          f"熔断前单次 {base}s → 熔断后 {r4.get('call_seconds')}s"
          + (f"；错误={r4.get('err')}" if r4.get('err') else ""))

    out_h2, _, _ = run(SNIPPET_HEALTH)
    h2 = json.loads(out_h2)
    check("暂存累积不丢（4 次失败 → 4 条）", h2.get("count") == 4, f"pending={h2.get('count')}")

    # ---------------------------------------------------------- 阶段 3：恢复
    print("\n【阶段 3】恢复真实地址 + 清熔断，验证自动补传")
    set_host(REAL_MYSQL["host"])
    hp = TESTROOT / ".evolution" / "db_health.json"
    if hp.exists():
        hp.unlink()
    out_ok, dt_ok, _ = run(SNIPPET_CALL.format(mark=MARK, n="E"))
    r5 = json.loads(out_ok)
    check("库恢复后正常落库", r5.get("ok") is True, f"{out_ok}")

    out_h3, _, _ = run(SNIPPET_HEALTH)
    h3 = json.loads(out_h3)
    check("库恢复后自动回灌暂存（pending 归零）", h3.get("count") == 0,
          f"pending={h3.get('count')} 上次补传={h3.get('last_replay_result', '')}")

    # ---------------------------------------------------------- 阶段 4：落库确认
    print("\n【阶段 4】确认补传的记录真的进了 MySQL")
    n_router = mysql(f"SELECT COUNT(*) FROM router_audit_logs WHERE query_text LIKE '{MARK}%'", fetch=True)[0][0]
    check("router_audit 5 条全部入库（A/B/C/D/E）", n_router == 5, f"实际 {n_router} 条")
    n_trace = 0
    try:
        n_trace = mysql(f"SELECT COUNT(*) FROM tool_execution_traces WHERE user_query LIKE '{MARK}%'", fetch=True)[0][0]
    except Exception as e:
        check("tool_execution_traces 查询", False, str(e)[:80])

    # ---------------------------------------------------------- 阶段 5：复杂参数
    print("\n【阶段 5】带 kwargs 的落库函数（tool_trace）在库挂掉时也应暂存")
    set_host(DEAD_HOST)
    if hp.exists():
        hp.unlink()
    run(SNIPPET_TRACE.format(mark=MARK))
    items2 = spool_items()
    tr = [i for i in items2 if i.get("fn") == "record_tool_trace_db"]
    check("kwargs 形式的记录也能暂存", len(tr) == 1,
          f"kwargs keys={list(tr[0]['kwargs'].keys())[:5] if tr else '—'}")
    set_host(REAL_MYSQL["host"])
    if hp.exists():
        hp.unlink()
    out_fl, _, _ = run(SNIPPET_FLUSH)
    fl = json.loads(out_fl)
    check("手动补传 --flush-spool 生效", fl.get("ok", 0) >= 1 and fl.get("left") == 0, f"{fl}")
    n_trace2 = mysql(f"SELECT COUNT(*) FROM tool_execution_traces WHERE user_query LIKE '{MARK}%'", fetch=True)[0][0]
    check("tool_trace 记录入库", n_trace2 >= 1, f"实际 {n_trace2} 条")

    # ---------------------------------------------------------- 清理
    _cleanup()

    print("\n" + "=" * 72)
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"  验收：{passed}/{len(results)} 通过")
    for n, ok, d in results:
        if not ok:
            print(f"    ✗ {n} —— {d}")
    print("=" * 72)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
