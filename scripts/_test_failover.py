#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证断线、熔断、恢复和补传。默认只用临时 SQLite。

可选的 --live-mysql 需显式配置专用测试库，使用独立标记并只清理本轮记录。
不拷贝用户工作区，不读取日常落库凭据，不访问任何备用地址。
"""
import os
from pathlib import Path
import sys
import time


SRC = Path(__file__).resolve().parents[1]
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  —— {detail}" if detail else ""))


def _live_config():
    """No fallback to application credentials or config files."""
    prefix = "AUTO_SKILLS_TEST_MYSQL_"
    keys = ("HOST", "USER", "PASSWORD", "DATABASE")
    if not all(os.environ.get(prefix + key, "").strip() for key in keys):
        return None
    port = int(os.environ.get(prefix + "PORT", "3306"))
    if not 1 <= port <= 65535:
        raise ValueError("invalid test port")
    return {"enabled": True, "type": "mysql", "host": os.environ[prefix + "HOST"],
            "user": os.environ[prefix + "USER"], "password_env": prefix + "PASSWORD",
            "dbname": os.environ[prefix + "DATABASE"], "port": port,
            "failover": {"enabled": True, "breaker_threshold": 3, "spool_enabled": True}}


def run_live():
    import tempfile
    import uuid
    from contextlib import closing
    from unittest.mock import patch

    try:
        cfg = _live_config()
    except ValueError:
        print("[ERROR] 端口设置无效")
        return 2
    if cfg is None:
        print("[SKIP] 需显式提供 AUTO_SKILLS_TEST_MYSQL_HOST、USER、PASSWORD、DATABASE 四项测试环境变量")
        return 3

    import db_sync as ds
    if ds.pymysql is None:
        print("[SKIP] 缺少 PyMySQL")
        return 3
    if os.environ.get(ds.ISOLATE_ENV):
        print("[SKIP] 隔离环境禁止访问实际数据库")
        return 3

    # Use a unique exact marker, so simultaneous runs never delete each other's rows.
    mark = "FAILOVER-" + uuid.uuid4().hex
    labels = tuple(mark + "-" + s for s in "ABCDE")
    trace = mark + "-TRACE"
    params = ",".join(["%s"] * len(labels))
    audit_where = f" FROM router_audit_logs WHERE query_text IN ({params})"
    trace_where = " FROM tool_execution_traces WHERE user_query=%s"
    raw = ds._get_db_connection_raw

    def connect_existing(timeout=8, **kwargs):
        # Never create a missing database during this test.
        return raw(timeout=timeout, read_only=True)

    def setting(key, default=None):
        if key in ("database.auto_cleanup_expired_traces", "database.reuse_connection"):
            return False
        return default

    def record(label):
        return ds.record_router_audit_db(label, {"task_tier": "FAST_PATH", "pipeline": []},
                                         "FAILOVER-PROBE")

    def count(cursor, where, values):
        cursor.execute("SELECT COUNT(*)" + where, values)
        return cursor.fetchone()[0]

    results.clear()
    with tempfile.TemporaryDirectory(prefix="as-mysql-") as tmp, \
            patch.object(ds, "db_config", return_value=cfg), \
            patch.object(ds, "_state_dir", return_value=Path(tmp)), \
            patch.object(ds.config_manager, "get_value", side_effect=setting), \
            patch.object(ds, "_get_db_connection_raw", side_effect=connect_existing), \
            patch.object(ds, "_notify") as notification:
        ds.close_db_pool()
        try:
            with closing(connect_existing()) as verify, verify.cursor() as cur:
                # Both tables must already exist in the dedicated test schema.
                if count(cur, audit_where, labels) or count(cur, trace_where, (trace,)):
                    print("[ERROR] 测试标识冲突，未写入")
                    return 1
                try:
                    with patch.object(ds, "_get_db_connection_raw", side_effect=ConnectionError("fixture")) as down:
                        for label in labels[:4]:
                            check("断线时落库返回失败", record(label) is False)
                        check("第 3 次失败触发熔断", down.call_count == 3 and ds.health_state()["breaker_open"])
                        check("熔断期间只暂存工具轨迹", not ds.record_tool_trace_db(
                            "auto-skills", "FailoverProbe", user_query=trace) and down.call_count == 3)
                        check("断线时保留四条路由和一条轨迹", ds.spool_count() == 5)
                        check("同一次熔断只触发一次回调", notification.call_count == 1)
                    health = ds._load_health()
                    health["breaker_open_until"] = time.time() - 1
                    ds._save_health(health)
                    check("恢复后写入本轮记录", record(labels[4]) is True)
                    check("积压已回放", ds.spool_count() == 0)
                    cur.execute("SELECT query_text" + audit_where + " ORDER BY query_text", labels)
                    check("五条路由各写入一次", tuple(row[0] for row in cur.fetchall()) == labels)
                    check("工具轨迹写入一次", count(cur, trace_where, (trace,)) == 1)
                    check("空队列补传不会重复写入", ds.spool_replay(limit=20) == (0, 0))
                finally:
                    cur.execute("DELETE" + audit_where, labels)
                    cur.execute("DELETE" + trace_where, (trace,))
                    check("本轮临时记录已清理", not count(cur, audit_where, labels)
                          and not count(cur, trace_where, (trace,)))
        except Exception as exc:
            print(f"[ERROR] 独立 MySQL 测试未完成 ({type(exc).__name__})，请核对本轮标识 {mark}")
            return 1
        finally:
            ds.close_db_pool()
    print("MySQL: %d/%d PASS" % (sum(bool(ok) for _, ok, _ in results), len(results)))
    return 0 if results and all(ok for _, ok, _ in results) else 1


def run_offline():
    """在全新 SQLite 目录复现断线、熔断和补传，期间不读取任何账户或数据库密码。"""
    import contextlib
    import io
    import sqlite3
    from unittest.mock import patch

    sys.path.insert(0, str(SRC / "scripts"))
    from _test_isolation import isolate_database
    path = isolate_database("failover").parent / "state #中文" / "records.sqlite"
    os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(path)
    import db_sync as ds

    def query(sql):
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute(sql).fetchall()

    def plan(label):
        return {"query": label, "task_tier": "FAST_PATH", "pipeline": [],
                "primary_focus": "fixture-" + label}

    def replay_error(*args, **kwargs):
        raise ConnectionError("offline test")

    # 必须同时查 API 返回值与磁盘。只断言没有异常会让空跑也算作成功。
    def inspect_readonly(point):
        files = {p: p.read_bytes() for p in path.parent.rglob("*") if p.is_file()}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = ds.print_db_status()
            healthy = ds.print_db_doctor()
        check(point + " 只读状态可查", ok is True and healthy is True, out.getvalue()[-100:])
        check(point + " 读操作没有写库或改状态",
              files == {p: p.read_bytes() for p in path.parent.rglob("*") if p.is_file()})
        return out.getvalue()

    results.clear()
    try:
        with patch.object(ds, "_notify") as notify:
            inspect_readonly("初始化前")
            check("缺库查询不创建目录", not path.parent.exists())
            with patch.object(ds, "_get_db_connection_raw", side_effect=replay_error) as connect:
                for label in "ABCD":
                    check("断线时调用者获知失败 " + label, ds.record_router_audit_db(label, plan(label)) is False)
                check("第三次失败熔断，第四次不再尝试建连",
                      connect.call_count == 3 and ds.health_state()["breaker_open"])
                check("单次熔断只触发一次告警回调", notify.call_count == 1)
                check("断线时保留位置参数与关键字参数",
                      not ds.record_tool_trace_db("fixture", "case", user_query="trace-A")
                      and ds.spool_count() == 5 and connect.call_count == 3)
                check("断线期没有写入数据库", not path.exists())
            health = ds._load_health()
            health["breaker_open_until"] = time.time() - 1
            ds._save_health(health)
            check("恢复后提交新记录", ds.record_router_audit_db("E", plan("E")) is True)
            check("待补传队列已清空", ds.spool_count() == 0)
            check("恢复后历史错误不再计为当前错误", ds.health_state()["last_error_is_current"] is False)
            check("A 到 E 各写入一次，自动派发不记录原文",
                  query("SELECT primary_focus,query_text FROM router_audit_logs ORDER BY primary_focus") ==
                  [("fixture-" + label, "") for label in "ABCDE"])
            check("关键字参数补传可回读",
                  query("SELECT user_query FROM tool_execution_traces") == [("trace-A",)])
            ds.close_db_pool()
            check("手动补传对空队列幂等", ds.spool_replay(limit=5) == (0, 0))
            check("隔离库显示正确引擎", "SQLite" in inspect_readonly("恢复后"))
            with contextlib.closing(sqlite3.connect(path)) as conn:
                conn.execute("UPDATE tool_execution_traces SET created_at='2000-01-01 00:00:00'")
                conn.commit()
            check("过期轨迹清理报告真实行数", ds.cleanup_expired_traces(30, force=True) == 1
                  and ds.op_result("cleanup")["state"] == ds.OP_DONE)
            check("清理后目标表可回读且为空", query("SELECT COUNT(*) FROM tool_execution_traces") == [(0,)])
            ds.close_db_pool()
            # 关流不会消耗队列。重新启用后，只重放一次。
            check("手动补传准备", ds.spool_add("router_audit", "record_router_audit_db", ("F", plan("F")),
                                            {}, ConnectionError("fixture")))
            old = ds._spool_file().read_bytes()
            with patch.object(ds, "is_db_enabled", return_value=False):
                check("停用保留原队列", ds.spool_replay() == (0, 0) and ds._spool_file().read_bytes() == old)
            check("手动补传仅写一条", ds.spool_replay() == (1, 0) and ds.spool_count() == 0 and
                  query("SELECT count(*) FROM router_audit_logs WHERE primary_focus='fixture-F' AND query_text=''") == [(1,)])
    finally:
        ds.close_db_pool()
    failed = [name for name, ok, _ in results if not ok]
    print("SQLite offline: %d/%d PASS" % (len(results) - len(failed), len(results)))
    return 1 if failed else 0


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="数据库暂存和恢复回归，默认仅使用临时 SQLite")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--offline", action="store_true", help="使用本地 SQLite 和断线模拟，默认模式")
    modes.add_argument("--live-mysql", action="store_true", help="连接已明确配置的测试 MySQL，写入并清理测试记录")
    if parser.parse_args().live_mysql:
        sys.exit(run_live())
    sys.exit(run_offline())
