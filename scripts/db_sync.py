#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
db_sync.py — auto-skills 数据库存储与全链路自动落库引擎 (v3.0)
====================================================================
按数据库配置选用 MySQL 或 SQLite。六条业务流覆盖任务认领、任务完成、技能台账、
路由审计、工具执行和参考文献。补传回执单独保存，查询与预演不会触发补传。

常用命令
    --doctor                  检查配置、连接、熔断与积压
    --status --strict         查询表计数，查询失败时返回非零
    --sync-skills --dry-run   核对待同步技能范围
    --init-db                 创建缺少的表
    --flush-spool             尝试重放队列
"""

import os
import re
import sys
import json
import argparse
import ast
import hashlib
import math
import uuid
import threading
import tempfile
import stat
import contextlib
import time
from pathlib import Path
from datetime import datetime
from contextlib import closing
from typing import Dict, List, Any, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent

if __package__:
    from . import config_manager
    from .runtime_io import (
        EvolutionRootError, checked_isolation_state, checked_jsonl_opener, configure_cli_streams, file_lock,
        is_link_stat, log_db_error, print_text, strict_json_load, validate_evolution_root,
    )
else:
    if str(SCRIPT_DIR) not in sys.path and not any(
            isinstance(entry, str) and Path(os.path.abspath(entry)) == SCRIPT_DIR for entry in sys.path):
        sys.path.insert(0, str(SCRIPT_DIR))
    import config_manager
    from runtime_io import (
        EvolutionRootError, checked_isolation_state, checked_jsonl_opener, configure_cli_streams, file_lock,
        is_link_stat, log_db_error, print_text, strict_json_load, validate_evolution_root,
    )

try:
    import pymysql
except ImportError:
    pymysql = None


# ==============================================================================
# 配置解析：连接方式 / 凭据来源 / 分项开关
# ==============================================================================

#: 分项开关名 -> 落库目标表（配置项 database.streams.<名>）
STREAM_TABLES = {
    "task_claim": "nm_tasks",
    "task_done": "nm_work_logs",
    "tool_trace": "tool_execution_traces",
    "router_audit": "router_audit_logs",
    "skill_registry": "skill_registry",
    "academic_references": "academic_references",
}


# ------------------------------------------------------------------------------
# CLI 结果层。同一个 int / bool 返回值表达不了「合法零项 / 按配置停用 / 真的失败」
# 这三种状态，而内部旁路调用方只能拿到返回值（且绝不允许抛异常拖慢主流程）。
# 所以在不改任何内部签名的前提下，另外给 CLI 记一份显式结果。
# 2026-12 按评审意见补：此前 --sync-skills 失败、--cleanup-traces 连接失败、
# --import-refs 抛异常都只会打印 [OK] 并返回 0。
# ------------------------------------------------------------------------------
_LAST_OP = threading.local()
OP_DONE = "done"
OP_NOOP = "noop"
OP_DISABLED = "disabled"
OP_THROTTLED = "throttled"
OP_FAILED = "failed"


def _set_op_result(op: str, state: str, detail: str = "") -> None:
    vars(_LAST_OP)[op] = {"state": state, "detail": detail}


def op_result(op: str) -> Dict[str, Any]:
    """本线程上一次操作的结果。没有记录时返回 unknown。"""
    return dict(vars(_LAST_OP).get(op, {"state": "unknown", "detail": ""}))


# 测试隔离闸门：测试脚本设这个环境变量指向一个临时 SQLite 文件后，本进程
# 及其子进程的全部落库都改写到该文件，绝不触碰生产库。
ISOLATE_ENV = "AUTO_SKILLS_DB_ISOLATE"


# 常见的「把它当布尔开关用」的写法。它不是开关：值是路径，不是真假。
# 单独识别出来给针对性提示 —— 否则调用方只看得到「必须是绝对路径」，仍然不知道
# 该怎么改（实测：codex 在某个大型编辑器项目的会话里把它设成 "1"，
# 从 2026-11-20 起横跨 10 天、20 次落库全被拒，每次都只留下这一句）。
_BOOLEANISH_ISOLATE = {"1", "0", "true", "false", "yes", "no", "on", "off"}


def _isolation_path() -> Optional[Path]:
    """隔离库路径；未启用隔离返回 None，取值不合法直接抛。

    必须是绝对路径：相对路径会被解析到当前工作目录，从而在仓库根造出
    `<值>`（sqlite 文件）与 `state/`（健康态）——2026-11-14 实测把值误设成 "1"
    就发生了，而隔离闸门本该保证「绝不触碰工作区」。

    报错信息必须带上「该怎么办」：这个变量由调用方（测试脚本 / 外部 Agent）
    设置，只拒绝而不指引的话，同一处误用会长期复发。
    """
    iso = os.environ.get(ISOLATE_ENV, "").strip()
    if not iso:
        return None
    p = Path(iso)
    if p.is_absolute():
        return p

    hint = (
        f"正确做法二选一：① 要临时隔离（跑回归不碰生产库）就把 {ISOLATE_ENV} "
        f'设成临时目录下的绝对路径，例如 PowerShell：'
        f'$env:{ISOLATE_ENV} = Join-Path $env:TEMP "iso.db"；'
        f"② 不需要隔离就删掉这个环境变量：Remove-Item Env:{ISOLATE_ENV}"
    )
    if iso.lower() in _BOOLEANISH_ISOLATE:
        raise ValueError(
            f"{ISOLATE_ENV} 不是布尔开关，它的值必须是「隔离用 SQLite 文件的绝对路径」；"
            f"当前值 {iso!r} 看起来是把它当成开关用了。{hint}"
        )
    raise ValueError(
        f"{ISOLATE_ENV} 必须是绝对路径（通常指向临时目录下的 *.db），"
        f"当前值 {iso!r} 是相对路径，会在工作目录里制造垃圾文件。{hint}"
    )


def db_config() -> Dict[str, Any]:
    """当前 database 配置段（永远返回 dict）。

    测试隔离：环境变量 AUTO_SKILLS_DB_ISOLATE 指向一个 SQLite 文件时，配置被
    进程内覆写成该文件（enabled 强制 True、六条流全开）。failover 不覆盖，
    保持默认开启——否则「写库失败进本地暂存」这类能力在回归里就测不到了。

    为什么用环境变量而不是「临时改 database.enabled」：改生产配置文件有一旦测试
    中途崩溃就把落库**静默关掉**的风险，而环境变量只作用于本进程及其子进程，
    进程结束即失效，不残留、不改任何配置文件。
    """
    iso = _isolation_path()
    if iso is not None:
        return {
            "enabled": True,
            "type": "sqlite",
            "sqlite_path": str(iso),
            "streams": {},
        }
    return _persistent_config()[0]


def _persistent_config() -> tuple[dict, str | None]:
    """配置或部署身份失效时关闭旁路。不可回落到随安装包带来的旧连接。"""
    try:
        with config_manager.read_only_config(quiet=True):
            local_only, issue = config_manager.deployment_write_scope()
            if issue:
                return {}, issue
            cfg, issue = config_manager.read_value_status("database", {})
            if issue or not isinstance(cfg, dict):
                return {}, issue or "INVALID_DATABASE"
            if local_only and not config_manager.copy_database_safe(cfg):
                return {}, "UNSAFE_COPY_STORAGE"
            return cfg, None
    except (Exception, SystemExit):
        return {}, "CONFIG_UNAVAILABLE"


def _probe_sqlite_path() -> Optional[Path]:
    """探测使用只读连接，路径解析与实际写入保持一致。"""
    cfg = db_config()
    if str(cfg.get("type", "mysql")).strip().lower() != "sqlite":
        return None
    return _sqlite_path(cfg)


def _storage_path(path: Path, *, directory: bool = False) -> Path:
    """允许尚未生成的本地文件，拒绝目录跳转、设备和共享同一文件的其他入口。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    valid = (stat.S_ISDIR(info.st_mode) if directory
             else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    if is_link_stat(info) or not valid:
        raise OSError("数据库和运行状态需要独立的普通文件与目录")
    return path


def _sqlite_path(cfg: Dict[str, Any]) -> Path:
    custom = str(cfg.get("sqlite_path") or "").strip()
    path = Path(custom) if custom else Path(".evolution") / "auto_skills.db"
    if not path.is_absolute():
        path = SKILL_ROOT / path
    root = SKILL_ROOT / ".evolution"
    if path.is_relative_to(root):
        relative = path.relative_to(root)
        if ".." in relative.parts or not relative.parts:
            raise OSError("请使用私有目录内的数据库文件或显式指定外部位置")
        path = _evolution_dir()
        for part in relative.parts[:-1]:
            path = _storage_path(path / part, directory=True)
        path /= relative.name
    else:
        _storage_path(path.parent, directory=True)
    _storage_path(path)
    for suffix in ("-journal", "-wal", "-shm"):
        _storage_path(Path(str(path) + suffix))
    return path


def _enabled(value: Any) -> bool:
    """只有显式开启值才生效。配置中带引号的 "false" 同样关闭。"""
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "on", "1"}
    return value is True or (type(value) is int and value == 1)


def _configured(cfg) -> bool:
    return (isinstance(cfg, dict) and bool(cfg) and _enabled(cfg.get("enabled", True)) and
            str(cfg.get("type", "mysql")).strip().lower() in {"mysql", "sqlite"})


def is_db_enabled() -> bool:
    """空配置或显式关闭时停用。老版非空配置可以省略 enabled。"""
    return _configured(db_config())


def is_stream_enabled(stream: str) -> bool:
    """未列出的项保持历史默认值，有显式值时按开关解析。"""
    cfg = db_config()
    if not _configured(cfg):
        return False
    streams = cfg.get("streams", {})
    return isinstance(streams, dict) and _enabled(streams.get(stream, True))


def _resolve_password(cfg: Dict[str, Any]) -> str:
    """按 password_env -> password_file -> password 的顺序解析密码。

    刻意不内置任何默认凭据：配置缺失时报错停下，而不是悄悄用某个账号连上。
    password_file 可写相对技能根目录的相对路径（如 .evolution/secrets/db.password）。
    """
    env_name = str(cfg.get("password_env") or "").strip()
    if env_name:
        val = os.environ.get(env_name)
        if not val:
            raise RuntimeError(
                "database.password_env 指向环境变量 %s，但它为空或未设置" % env_name
            )
        return val.strip()

    rel = str(cfg.get("password_file") or "").strip()
    if rel:
        p = Path(rel)
        if not p.is_absolute():
            p = SKILL_ROOT / rel
        if not p.is_file():
            raise RuntimeError("database.password_file 指向的 %s 不存在" % p)
        return p.read_text(encoding="utf-8").strip()

    val = str(cfg.get("password") or "").strip()
    if val:
        return val

    raise RuntimeError(
        "数据库密码未配置。请在 config/config.yaml 的 database 段设置 password_file"
        "（推荐，该文件必须加进 .gitignore），或 password_env，或 password。"
    )



# ==============================================================================
# SQLite 方言适配（本机及隔离测试共用）
# ==============================================================================
#
# 为什么要把方言差异收在连接层：落库 SQL 全库只有一份（写的是 pymysql 方言）。
# 若为 sqlite 另写一套，两份 SQL 必然各自漂移——改了一边忘了另一边，而失败又
# 被上层 except 吞掉，症状会是「隔离库零行、生产库正常」，极难发现。

_MYSQL_UPSERT = "ON DUPLICATE KEY UPDATE"
_MYSQL_VALUES_COL = re.compile(r"VALUES\(\s*`([A-Za-z0-9_]+)`\s*\)")


def _sqlite_adapt_sql(sql: str) -> str:
    """把一条 MySQL 方言 DML 改写成 sqlite3 可执行的等价语句。

    只处理本库实际用到的三处差异：

    1. 位置占位符 ``%s`` → ``?``（本库落库语句里没有 ``%`` 字面量，替换安全；
       用 LIKE 的语句都走参数绑定，不拼串）；
    2. ``ON DUPLICATE KEY UPDATE`` → ``ON CONFLICT DO UPDATE SET``
       （sqlite 3.35+ 允许省略冲突目标，与 MySQL 的"任意唯一键冲突即更新"等价）；
    3. 更新子句里的 ``VALUES(`col`)`` → ``excluded.`col```。
    """
    if "%s" in sql:
        sql = sql.replace("%s", "?")
    if _MYSQL_UPSERT in sql:
        sql = sql.replace(_MYSQL_UPSERT, "ON CONFLICT DO UPDATE SET")
        sql = _MYSQL_VALUES_COL.sub(r"excluded.`\1`", sql)
    # 保留期清理用的是 MySQL 的 DATE_SUB(NOW(), INTERVAL n DAY)。不改写它
    # 也能跑（异常被 record_tool_trace_db 的 try/except 吞掉），但那样每次写
    # 轨迹都会静默失败一次——隔离库就少了一条"和真库一样会清理过期行"的语义。
    if "DATE_SUB(NOW(), INTERVAL ? DAY)" in sql:
        sql = sql.replace("DATE_SUB(NOW(), INTERVAL ? DAY)",
                          "datetime('now', '-' || ? || ' days')")
    return sql


def _sqlite_adapt_ddl(sql: str) -> List[str]:
    """把一条 MySQL 建表语句改写成 sqlite 可执行的语句序列。

    MySQL 把索引写在表定义里，sqlite 必须单独 CREATE INDEX；
    ``BIGINT AUTO_INCREMENT PRIMARY KEY`` 在 sqlite 里必须写成
    ``INTEGER PRIMARY KEY AUTOINCREMENT``（类型名必须是 INTEGER 才能自增）；
    ``ON UPDATE CURRENT_TIMESTAMP`` 与 ``ENGINE=...COLLATE=...`` 无对应物。

    索引不直接丢掉：隔离库虽然只有几十行，但"静默丢索引"属于不该有的语义
    损失，而且一旦将来有人拿它做少量性能验证，缺索引会让结论失真。
    """
    m = re.match(
        r"\s*CREATE TABLE IF NOT EXISTS\s+(`?[A-Za-z0-9_]+`?)\s*\((.*)\)\s*ENGINE=[^;]*;?\s*$",
        sql, re.S)
    if not m:
        return [sql]                      # 不是本库认识的建表语句，原样交给 sqlite
    table, body = m.group(1), m.group(2)
    body = body.replace("BIGINT AUTO_INCREMENT PRIMARY KEY",
                        "INTEGER PRIMARY KEY AUTOINCREMENT")
    body = body.replace(
        "DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP",
        "DATETIME DEFAULT CURRENT_TIMESTAMP")

    indexes: List[str] = []

    def _drop_plain_key(mm):
        indexes.append("CREATE INDEX IF NOT EXISTS `%s` ON %s (%s);"
                       % (mm.group(1), table, mm.group(2)))
        return ""

    # 先摘「非 UNIQUE 的 KEY」：它们的方括号内容要换到独立的 CREATE INDEX 里。
    # 顺序不能反——`,\s*KEY` 不会误伤 `, UNIQUE KEY`（逗号后是 UNIQUE 不是 KEY）。
    body = re.sub(r",\s*KEY\s+`([A-Za-z0-9_]+)`\s*\(([^)]*)\)",
                  _drop_plain_key, body)
    body = re.sub(r",\s*UNIQUE KEY\s+`([A-Za-z0-9_]+)`\s*\(([^)]*)\)",
                  lambda mm: ",\n            UNIQUE (%s)" % mm.group(2), body)
    body = re.sub(r",\s*$", "", body.rstrip())      # 摘掉尾部逗号
    return ["CREATE TABLE IF NOT EXISTS %s (%s);" % (table, body)] + indexes


#: 全部落库表名（由 STREAM_TABLES 推导，避免两处清单各自漂移）
_TABLE_NAMES = tuple(sorted(set(STREAM_TABLES.values())))

#: 落库文本列的物理宽度（与建表 DDL 一致）。
# MySQL 严格模式下超宽直接抛 DataError(1406)，整条记录掉进 dead.jsonl 再也补不回来。
# 2026-11-14 实测：5 条死信全部卡在这里——`client` 收过 34 字符的工作目录（列只有 32），
# `tools_called` 收过长工具链（列只有 255）。这些是「描述/标签」列，截断比丢整条好。
# `task_id` 这类标识列故意不进表：截断会破坏主键语义，超长应当显式失败。
_COL_MAXLEN = {
    "task_name": 255,
    "holder_id": 64,
    "agent_id": 64,
    "client": 32,
    "status": 32,
    "project_root": 255,
    "skills_used": 255,
    "mcps_used": 255,
    "tools_called": 255,
}


def _notice(message: str, *, file=None) -> None:
    """进度消息不能让已经提交的操作被误判为失败，也不能阻断失败事件入队。"""
    with contextlib.suppress(OSError, ValueError):
        print_text(message, file=file)


def _fit(col: str, value):
    """按目标列宽截断文本；超宽时往 stderr 留痕（stdout 是给调用方读的 JSON 通道）。"""
    if not isinstance(value, str):
        return value
    limit = _COL_MAXLEN.get(col)
    if not limit or len(value) <= limit:
        return value
    _notice(f"[!] {col} 超列宽 {limit}，已截断 {len(value)}→{limit}", file=sys.stderr)
    return value[:limit]


def _ensure_isolated_schema(conn, sqlite_file: Path) -> None:
    """本机 SQLite 及隔离测试建连时补齐表。

    为什么兜底放在连接层，而不是让每个测试自己 init：
    ``AUTO_SKILLS_DB_ISOLATE`` 是环境变量，会被子进程原样继承；但子进程里没有
    人调 ``isolate_database()``（那是父进程做的事），自然也没人建表。2026-11-13
    实测：``_test_registry.py`` 用子进程跑 ``auto_router.py route``，隔离库是空
    文件，于是 ``router_audit_logs`` / ``tool_execution_traces`` 每次都是
    ``no such table``——异常被 except 吞掉、测试照绿，只在真实
    ``db_sync_errors.log`` 里留下噪音。放在这里，父进程、子进程、以后新增的
    隔离测试全部自动覆盖。

    失败必须抛出（不吞）：隔离库没就绪时，「写库成功」类断言全是假的。
    """
    # 文件可在同一路径被轮换。仅在取得新连接时核实一次，复用连接不重复建表。
    # 在当前连接建表，避免递归取连接，在表还没建好时就提前触发队列补传。
    try:
        cur = conn.cursor()
        try:
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            have = {str(row[0]) for row in cur.fetchall()}
        finally:
            cur.close()
        missing = [n for n in (*_TABLE_NAMES, "db_replay_receipts") if n not in have]
        if missing:
            _create_tables(conn, is_mysql=False)
            _notice("[iso] 隔离库补建缺失表：%s -> %s"
                  % (",".join(missing), sqlite_file), file=sys.stderr)
    except BaseException:
        conn.close()
        raise


class _SnapshotBusy(OSError):
    """The local read-only probe cannot certify a stable, self-contained SQLite file."""


def _sqlite_probe(path: Path):
    """只检查静止的单文件快照，不在工作目录生成 WAL 或更新共享内存。

    SQLite 的 mode=ro 仍可能创建 -wal 和 -shm。immutable 连接不读取外部日志，
    因此只有检查前后都没有日志且主文件未变化，才能使用本次读取结果。
    """
    import sqlite3

    def snapshot():
        for suffix in ("-journal", "-wal", "-shm"):
            try:
                Path(str(path) + suffix).lstat()
            except FileNotFoundError:
                continue
            raise _SnapshotBusy
        row = _storage_path(path).lstat()
        return row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns, row.st_ctime_ns

    before = snapshot()

    class _Probe(sqlite3.Connection):
        finished = False

        def close(self):
            super().close()
            if not self.finished:
                self.finished = True
                if snapshot() != before:
                    raise _SnapshotBusy

    conn = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, factory=_Probe)
    try:
        # sqlite_version() 只查询引擎，不能确认指定文件是可读的数据库。
        conn.execute("PRAGMA schema_version").fetchone()
        return conn
    except BaseException:
        conn.close()
        raise


def _get_db_connection_raw(timeout: int = 8, *, read_only: bool = False):
    """
    根据配置获取数据库连接对象。

    注意：调用方应先用 is_stream_enabled() 判断该不该落库，再连。这里再兜一层，
    是为了防止「关掉数据库后仍有代码直接连库」——那会静默落到 SQLite 分支上去。
    """
    if not is_db_enabled():
        raise RuntimeError(
            "数据库已关闭（database.enabled=false 或 database.type=disabled）。"
            "调用方应先判断 is_stream_enabled()，不要直接连库。"
        )
    db_cfg = db_config()
    db_type = str(db_cfg.get("type", "mysql")).strip().lower()

    if db_type == "mysql":
        if not pymysql:
            raise RuntimeError("未安装 pymysql 驱动，请先运行: pip install pymysql cryptography")

        # 刻意不写默认值：配置缺失就报错，绝不静默连到某个账号上。
        host = str(db_cfg.get("host") or "").strip()
        port = int(db_cfg.get("port") or 3306)
        user = str(db_cfg.get("user") or "").strip()
        dbname = str(db_cfg.get("dbname") or "auto_skills").strip()
        password = _resolve_password(db_cfg)
        if not host or not user:
            raise RuntimeError(
                "数据库未配置完整：config/config.yaml 的 database 段需要 host 与 user"
            )

        if not dbname or len(dbname) > 64 or any(ord(char) < 32 for char in dbname):
            raise ValueError("database.dbname 无效")
        options = dict(host=host, port=port, user=user, password=password,
                       charset="utf8mb4", connect_timeout=timeout,
                       read_timeout=timeout, write_timeout=timeout, autocommit=True)
        try:
            return pymysql.connect(database=dbname, **options)
        except pymysql.err.OperationalError as exc:
            if read_only or not exc.args or exc.args[0] != 1049:
                raise
            # 仅写入流程可以在首次连接时建库。标识符按 MySQL 反引号规则引用。
            quoted = dbname.replace(chr(96), chr(96) * 2)
            with closing(pymysql.connect(**options)) as temp_conn, temp_conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{quoted}` "
                            "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
            return pymysql.connect(database=dbname, **options)
    elif db_type == "sqlite":
        # SQLite 与 MySQL 一样默认单语句自动提交，多步操作显式开启事务。
        import sqlite3

        class _CursorCtx:
            """sqlite 游标垫片：补 pymysql 的协议，并在执行前做方言改写。

            两点缺一不可：
            · `with conn.cursor() as cur:` —— sqlite3.Cursor 没有 __enter__，
              不垫垫片就以 TypeError 收场；而且 __enter__ 必须返回**改写过的
              自身**，返回原生游标会让下面的 execute 改写被静默绕过。
            · execute/executemany 一律经 _sqlite_adapt_sql。
            """
            __slots__ = ("_c",)

            def __init__(self, c):
                self._c = c

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self._c.close()
                return False

            def execute(self, sql, params=None):
                if params is None:
                    return self._c.execute(_sqlite_adapt_sql(sql))
                return self._c.execute(_sqlite_adapt_sql(sql), params)

            def executemany(self, sql, seq):
                return self._c.executemany(_sqlite_adapt_sql(sql), seq)

            def __getattr__(self, name):
                return getattr(self._c, name)

        class _SqliteConnection(sqlite3.Connection):
            def begin(self):
                self.execute("BEGIN")

            def cursor(self, *args, **kwargs):
                return _CursorCtx(super().cursor(*args, **kwargs))

            def ping(self, reconnect=True):
                """接口对齐：pymysql 有 ping()，sqlite3 没有。

                连接池闲置超过 30s 会调它探活（_POOL_IDLE_PING_AFTER 分支），
                --doctor 的自检也依赖同一套接口。不给这个方法，切到 sqlite 后
                这些路径会以 AttributeError 收场。本地文件库不存在「连接被
                服务端断开」，no-op 即可。
                """
                return None

        sqlite_file = _sqlite_path(db_cfg)
        if read_only:
            # 不初始化架构，不创建文件。URI 转义保护文件名中的空格、问号与井号。
            return _sqlite_probe(sqlite_file)
        sqlite_file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(sqlite_file), factory=_SqliteConnection,
                               isolation_level=None)
        # 隔离库的建表由连接层兜底：子进程只继承环境变量，没人调 init。
        _ensure_isolated_schema(conn, sqlite_file)
        return conn
    raise ValueError("database.type 仅支持 mysql、sqlite 或 disabled")


def init_database_tables(verbose: bool = True):
    """初始化数据表结构。

    ``verbose=False`` 供隔离库兜底路径使用：那里由连接层调用，多打一行
    stdout 会污染 CLI 输出（agent 读的是 stdout，JSON 结果就打在它上面）。
    """
    # 不在建表之前消费尚未补传的记录。
    with closing(_get_db_connection_raw()) as conn:
        _create_tables(conn, is_mysql=hasattr(conn, "server_version") or "pymysql" in str(type(conn)))
    if verbose:
        _notice("[OK] 数据库表结构初始化/验证完成 "
              "(nm_tasks, nm_work_logs, tool_execution_traces, skill_registry, "
              "router_audit_logs, academic_references, db_replay_receipts)！")
    return True


def _create_tables(conn, *, is_mysql: bool) -> None:
    """只用传入的连接建表，不运行连接池、健康状态或补传逻辑。"""
    tables_sql = [
        # 回执仅存随机事件与负载的组合摘要，队列确认持久化后即可清理。
        """
        CREATE TABLE IF NOT EXISTS `db_replay_receipts` (
            `event_key` CHAR(64) PRIMARY KEY,
            `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
        """,
        # 1. nm_tasks: 多 Agent 认领与排他锁表
        """
        CREATE TABLE IF NOT EXISTS `nm_tasks` (
            `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
            `task_id` VARCHAR(64) NOT NULL,
            `task_name` VARCHAR(255) NOT NULL,
            `holder_id` VARCHAR(64) NOT NULL,
            `client` VARCHAR(32) NOT NULL,
            `status` VARCHAR(32) NOT NULL DEFAULT 'IN_PROGRESS',
            `claimed_at` DATETIME NOT NULL,
            `expires_at` DATETIME NOT NULL,
            `expires_at_ts` DOUBLE NOT NULL,
            `files_involved` TEXT,
            `project_root` VARCHAR(255),
            `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY `uk_task_id` (`task_id`),
            KEY `idx_status` (`status`),
            KEY `idx_expires` (`expires_at_ts`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        """,
        # 2. nm_work_logs: 工作登记总表与详细日志
        """
        CREATE TABLE IF NOT EXISTS `nm_work_logs` (
            `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
            `task_id` VARCHAR(64) NOT NULL,
            `agent_id` VARCHAR(64) NOT NULL,
            `client` VARCHAR(32) NOT NULL,
            `task_name` VARCHAR(255) NOT NULL,
            `changes_summary` TEXT,
            `api_changes` TEXT,
            `files_modified` TEXT,
            `skills_used` VARCHAR(255),
            `mcps_used` VARCHAR(255),
            `tools_called` VARCHAR(255),
            `start_time` DATETIME,
            `done_time` DATETIME,
            `status` VARCHAR(32) NOT NULL DEFAULT 'COMPLETED',
            `raw_journal` LONGTEXT,
            `project_root` VARCHAR(255),
            `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
            KEY `idx_task_id` (`task_id`),
            KEY `idx_agent_id` (`agent_id`),
            KEY `idx_created_at` (`created_at`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        """,
        # 3. skill_registry: 技能资产权威台账
        """
        CREATE TABLE IF NOT EXISTS `skill_registry` (
            `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
            `skill_name` VARCHAR(128) NOT NULL,
            `scope` VARCHAR(32) NOT NULL DEFAULT 'public', -- public / custom
            `category` VARCHAR(64) NOT NULL,
            `description` TEXT,
            `path` VARCHAR(255),
            `has_skill_md` TINYINT(1) DEFAULT 1,
            `version` VARCHAR(32) DEFAULT '1.0.0',
            `last_synced` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY `uk_skill_scope` (`skill_name`, `scope`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        """,
        # 4. router_audit_logs: 调度器请求审计流水线轨迹
        """
        CREATE TABLE IF NOT EXISTS `router_audit_logs` (
            `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
            `query_text` TEXT NOT NULL,
            `task_tier` VARCHAR(32) NOT NULL,
            `tier_reason` VARCHAR(255),
            `primary_focus` VARCHAR(128),
            `pipeline_json` JSON,
            `caller_agent` VARCHAR(64),
            `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
            KEY `idx_tier` (`task_tier`),
            KEY `idx_created_at` (`created_at`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        """,
        # 5. academic_references: 参考文献定义库
        """
        CREATE TABLE IF NOT EXISTS `academic_references` (
            `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
            `ref_index` INT NOT NULL,
            `raw_citation` TEXT NOT NULL,
            `title` VARCHAR(500),
            `author_or_org` VARCHAR(255),
            `pub_date` VARCHAR(64),
            `url` VARCHAR(1000),
            `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY `uk_ref_index` (`ref_index`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        """,
        # 6. tool_execution_traces: 工具链调用轨迹。
        # 这张表原先**没有建表语句**（只存在于生产库与 record_tool_trace_db 的
        # INSERT 里），后果是：任何新建库 / 隔离库都缺它，而写入失败被 except
        # 吞掉 → 表现为「工具轨迹功能没坏，但库里没有新行」。补上它是隔离库能
        # 端到端验证的一条前提（生产库已有此表，IF NOT EXISTS 对它是 no-op）。
        """
        CREATE TABLE IF NOT EXISTS `tool_execution_traces` (
            `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
            `trace_id` VARCHAR(64) NOT NULL,
            `task_id` VARCHAR(64),
            `agent_name` VARCHAR(64),
            `client` VARCHAR(32),
            `user_query` TEXT,
            `stage` VARCHAR(64),
            `skill_name` VARCHAR(128),
            `tool_name` VARCHAR(128),
            `action` VARCHAR(64),
            `input_params` TEXT,
            `output_summary` TEXT,
            `status` VARCHAR(32),
            `error_message` TEXT,
            `duration_ms` INT,
            `lessons_learned` TEXT,
            `project_root` VARCHAR(500),
            `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY `uk_trace_id` (`trace_id`),
            KEY `idx_trace_task` (`task_id`),
            KEY `idx_trace_created` (`created_at`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
        """
    ]

    with conn.cursor() as cur:
        for sql in tables_sql:
            if is_mysql:
                cur.execute(sql)
            else:
                # sqlite：一条 MySQL 建表语句要展开成 CREATE TABLE + 若干
                # CREATE INDEX（sqlite 没有表内索引声明），见 _sqlite_adapt_ddl。
                for stmt in _sqlite_adapt_ddl(sql):
                    cur.execute(stmt)


# ==============================================================================
# 自动落库 API
# ==============================================================================

def _reserve_delivery(conn, key: str) -> bool:
    """在业务写入的同一事务中确认投递。队列重写失败后可以安全重试。"""
    with conn.cursor() as cur:
        try:
            cur.execute("SELECT 1 FROM db_replay_receipts WHERE event_key=%s", (key,))
        except Exception as exc:
            if not (exc.args and exc.args[0] == 1146):
                raise
            # 旧 MySQL 用户可能没有 DDL 权限。只在显式初始化时添加表。
            if not _REPLAY_GUARD.get("legacy"):
                _notice("[!] 未发现补传回执表，本次保留旧版重试行为。"
                      "请运行 db_sync.py --init-db 以启用事务去重。", file=sys.stderr)
                _REPLAY_GUARD["legacy"] = True
            return True
        if cur.fetchone() is not None:
            return False
        cur.execute("INSERT INTO db_replay_receipts (event_key) VALUES (%s)", (key,))
        return True


@contextlib.contextmanager
def _write_connection(*, stream: str = "", atomic: bool = False):
    """多步操作和补传使用事务。已确认的事件返回 None，异常连接直接丢弃。"""
    delivery = _REPLAY_GUARD.get("delivery")
    key = delivery[1] if delivery and delivery[0] == stream else None
    atomic = atomic or key is not None
    conn = get_db_connection()
    try:
        if atomic:
            conn.begin()
        pending = key is None or _reserve_delivery(conn, key)
        yield conn if pending else None
        if atomic:
            conn.commit()
        if key is not None and not _REPLAY_GUARD.get("legacy"):
            _REPLAY_GUARD["confirmed"].append(key)
    except BaseException:
        if atomic:
            with contextlib.suppress(Exception):
                conn.rollback()
        with contextlib.suppress(Exception):
            if isinstance(conn, _PooledConnection):
                conn.really_close()
            else:
                conn.close()
        raise
    else:
        conn.close()


def _task_identity(column: str, value):
    """标识列过长时保留可读前缀和全串摘要，避免相同前缀的路径或成员混为一人。"""
    limit = _COL_MAXLEN[column]
    if not isinstance(value, str) or len(value) <= limit:
        return value
    tail = hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]
    _notice(f"[!] {column} 超过 {limit} 字符，使用前缀和摘要标识。", file=sys.stderr)
    return value[:limit - len(tail) - 1] + "~" + tail


def _store_claim(conn, claim: dict, project: str, action: str) -> bool:
    """先插入或锁住原记录，再在同一事务内核对归属。业务锁始终以项目文件为准。"""
    task = claim["task_id"]
    holder = _task_identity("holder_id", claim["holder_id"])
    started = claim["claimed_at"]
    expiry = claim.get("expires_at_ts", 0)
    status = "RELEASED" if action == "release" else _fit("status", claim.get("status", "IN_PROGRESS"))
    name = _fit("task_name", claim.get("task_name"))
    client = _fit("client", claim.get("client"))
    files = json.dumps(claim.get("files", []), ensure_ascii=False)
    replay = bool(_REPLAY_GUARD.get("delivery"))
    mysql = hasattr(conn, "server_version")
    # 在主键存在时不覆盖任何字段。MySQL 锁定已有行，SQLite 获得写锁。
    insert = ("INSERT INTO nm_tasks (task_id,task_name,holder_id,client,status,claimed_at,"
              "expires_at,expires_at_ts,files_involved,project_root) "
              "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ")
    insert += "ON DUPLICATE KEY UPDATE id=id" if mysql else "ON CONFLICT(task_id) DO NOTHING"
    with conn.cursor() as cur:
        cur.execute(insert, (task, name, holder, client, status, started, claim["expires_at"], expiry, files, project))
        created = cur.rowcount == 1
        if not created:
            cur.execute("SELECT task_id,project_root,holder_id,claimed_at,expires_at_ts,status "
                        "FROM nm_tasks WHERE task_id=%s" + (" FOR UPDATE" if mysql else ""), (task,))
            old_task, root, owner, claimed, previous_expiry, previous_status = cur.fetchone()
            if old_task != task or (root or "") != project:
                _notice("[!] 任务编号与已有项目登记冲突，已保留现有状态。请为项目使用唯一任务编号。", file=sys.stderr)
                # 旧队列中的永久冲突应确认消费，避免反复写入。
                return replay
            start = datetime.fromisoformat(str(started))
            previous_start = datetime.fromisoformat(str(claimed))
            same = previous_start == start and owner == holder
            # 同一秒可能多次接管，各客户端的编号分别递增，不能按编号排序。
            # 旧版直接调用允许显式替换。旧队列没有交接证据时保留在任者。
            prior = claim.get("previous_holder_ids")
            successor = not replay
            if "previous_holder_ids" in claim:
                successor = isinstance(prior, list) and any(
                    isinstance(item, str) and _task_identity("holder_id", item) == owner for item in prior
                )
            if (previous_start > start
                    or (action != "claim" and not same and not isinstance(prior, list))
                    or (previous_start == start and owner != holder and not successor)
                    or (same and previous_status in ("COMPLETED", "RELEASED"))
                    or (same and action != "release" and float(previous_expiry) > float(expiry))):
                if replay:
                    _notice("[SKIP] 迟到的认领与当前登记不符，已保留现有状态。", file=sys.stderr)
                return True
            if not same:
                # 同一轮的续期或释放可能先于积压认领到达。交接可核实时一并更新持有者。
                action = "claim"
        if created or replay or action == "claim":
            # 本机先落锁、再在锁外登记。完成可能早于初次认领，也可能早于补传。
            cur.execute("SELECT 1 FROM nm_work_logs WHERE task_id=%s AND HEX(task_id)=HEX(%s) "
                        "AND HEX(agent_id)=HEX(%s) AND HEX(COALESCE(project_root,''))=HEX(%s) "
                        "AND status='COMPLETED' AND done_time >= %s LIMIT 1",
                        (task, task, holder, project, started))
            if cur.fetchone() is not None:
                status = "COMPLETED"
        if created:
            if status == "COMPLETED":
                cur.execute("UPDATE nm_tasks SET status='COMPLETED' WHERE task_id=%s", (task,))
        elif action == "release":
            cur.execute("UPDATE nm_tasks SET status=%s WHERE task_id=%s", (status, task))
        elif action == "renew":
            cur.execute("UPDATE nm_tasks SET status=%s,expires_at=%s,expires_at_ts=%s WHERE task_id=%s",
                        (status, claim["expires_at"], expiry, task))
        else:
            cur.execute("UPDATE nm_tasks SET task_name=%s,holder_id=%s,client=%s,status=%s,"
                        "claimed_at=%s,expires_at=%s,expires_at_ts=%s,files_involved=%s WHERE task_id=%s",
                        (name, holder, client, status, started, claim["expires_at"], expiry, files, task))
    return True


def record_task_claim_db(claim_info: Dict[str, Any], project_root: str = "", *, action: str = "claim") -> bool:
    """登记认领、续期或释放。只允许传送台账字段，租约凭据不得进入离线队列。"""
    if not is_stream_enabled("task_claim") or action not in ("claim", "renew", "release"):
        return False
    keys = ("task_id", "task_name", "holder_id", "client", "status", "claimed_at", "expires_at",
            "expires_at_ts", "files", "previous_holder_ids")
    if not isinstance(claim_info, dict):
        return False
    payload = {key: claim_info[key] for key in keys if key in claim_info}
    try:
        with _write_connection(stream="task_claim", atomic=True) as conn:
            if conn is None:
                return True
            project = _task_identity("project_root", str(project_root))
            return _store_claim(conn, payload, project, action)
    except Exception as e:
        _notice(f"[!] 自动落库 nm_tasks 提示: {_error_label(e)}", file=sys.stderr)
        _spool_on_failure("task_claim", "record_task_claim_db",
                          (payload, project_root), {"action": action} if action != "claim" else {}, e)
        return False


def record_task_done_db(done_info: Dict[str, Any], project_root: str = "") -> bool:
    """自动将任务完成与日志存入数据库"""
    if not is_stream_enabled("task_done") or not isinstance(done_info, dict):
        return False
    keys = ("task_id", "holder_id", "client", "task_name", "changes", "api", "files", "skills",
            "mcps", "tools", "start_time", "claimed_at", "done_time", "journal")
    done_info = {key: done_info[key] for key in keys if key in done_info}
    try:
        with _write_connection(stream="task_done", atomic=True) as conn:
            if conn is None:
                return True
            tid = done_info.get("task_id")
            # 旧任务的日志仍需保留，但不能将已接管的任务或其他项目结案。
            project = _task_identity("project_root", str(project_root))
            holder = _task_identity("holder_id", done_info.get("holder_id"))
            started = done_info.get("start_time", done_info.get("claimed_at"))
            with conn.cursor() as cur:
                # 项目路径与持有者按原始字节核对，避免 MySQL 默认排序规则忽略大小写。
                update = ("UPDATE nm_tasks SET status='COMPLETED' WHERE task_id=%s "
                          "AND HEX(task_id)=HEX(%s) AND HEX(COALESCE(project_root,''))=HEX(%s) "
                          "AND status='IN_PROGRESS'")
                params = [tid, tid, project]
                if holder:
                    update += " AND HEX(holder_id)=HEX(%s)"
                    params.append(holder)
                if started:
                    update += " AND claimed_at=%s"
                    params.append(started)
                elif done_info.get("done_time"):
                    update += " AND claimed_at<=%s"
                    params.append(done_info["done_time"])
                if holder or not _REPLAY_GUARD.get("delivery"):
                    # 兼容直接调用的旧接口。积压里缺少持有者时只保存日志。
                    cur.execute(update, tuple(params))

                # 2. 写入 nm_work_logs
                sql = """
                INSERT INTO `nm_work_logs`
                    (`task_id`, `agent_id`, `client`, `task_name`, `changes_summary`, `api_changes`, `files_modified`,
                     `skills_used`, `mcps_used`, `tools_called`, `start_time`, `done_time`, `status`, `raw_journal`, `project_root`)
                VALUES
                    (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                """
                cur.execute(sql, (
                    tid,
                    holder or "NM-AUTO",
                    _fit("client", done_info.get("client", "CODE")),
                    _fit("task_name", done_info.get("task_name", tid)),
                    done_info.get("changes", ""),
                    done_info.get("api", ""),
                    done_info.get("files", ""),
                    _fit("skills_used", done_info.get("skills", "nm-skills")),
                    _fit("mcps_used", done_info.get("mcps", "")),
                    _fit("tools_called", done_info.get("tools", "")),
                    started,
                    done_info.get("done_time", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                    "COMPLETED",
                    done_info.get("journal", ""),
                    project
                ))
        return True
    except Exception as e:
        _notice(f"[!] 自动落库 nm_work_logs 提示: {_error_label(e)}", file=sys.stderr)
        _spool_on_failure("task_done", "record_task_done_db",
                          (done_info, project_root), {}, e)
        return False


def _error_label(exc: BaseException) -> str:
    """驱动异常可能含地址、账号、SQL 和绑定值。保留类型及可供排查的错误号。"""
    if isinstance(exc, _SnapshotBusy):
        return "SQLite 有 WAL、回滚日志或并发变更，请等待数据库空闲后重试，勿删除日志"
    number = exc.args[0] if exc.args and type(exc.args[0]) is int else None
    name = type(exc).__name__
    if number is not None and 0 <= number <= 99999:
        return f"{name} ({number})"
    return name


def _log_db_error(where: str, exc: BaseException) -> None:
    """
    落库失败必须留痕。

    此前所有调用点都写成 `try: ... except Exception: pass`，于是「没报错」被
    当成「在写」——2026-09 就是因此让 record_tool_trace_db 长期无人调用而无人
    发现。这里统一写到 .evolution/db_sync_errors.log：stdout 保持干净（agent 在
    读 stdout），但失败可追溯。
    """
    # 隔离时日志与临时库的状态文件同目录。
    log_db_error(where, RuntimeError(_error_label(exc)), _state_dir)


@contextlib.contextmanager
def trace_tool(skill_name: str, tool_name: str, action: str = "execute",
               user_query: str = "", stage: str = "execution",
               input_params: Any = None, project_root: str = "",
               client: str = "CODE", summary: str = ""):
    """
    把一次工具链调用记进 `tool_execution_traces`（自动测耗时、自动判成败）。

        with db_sync.trace_tool("nm-skills", "nm_register", "claim",
                                user_query=q, stage="coordination") as t:
            ...
            t["summary"] = "任务 T-1 已锁定"

    函数体抛异常也会落库（status=FAILED 且带错误原文），然后原样抛出。
    """
    t0 = time.time()
    box = {"summary": summary, "status": "SUCCESS", "error": ""}
    try:
        yield box
    except Exception as ex:
        box["status"] = "FAILED"
        box["error"] = f"{type(ex).__name__}: {ex}"
        raise
    finally:
        try:
            record_tool_trace_db(
                skill_name, tool_name, action=action, user_query=user_query,
                stage=stage, input_params=input_params,
                output_summary=box["summary"], status=box["status"],
                error_message=box["error"],
                duration_ms=int((time.time() - t0) * 1000),
                project_root=project_root, client=client)
        except Exception as ex:
            _log_db_error(f"trace_tool:{tool_name}.{action}", ex)


def trace_call(skill_name: str, tool_name: str, action: str = "execute",
               **kw) -> bool:
    """一次性记录（无需测耗时的场景）。落库失败只留痕，不打断调用方。"""
    try:
        return record_tool_trace_db(skill_name, tool_name, action=action, **kw)
    except Exception as ex:
        _log_db_error(f"trace_call:{tool_name}.{action}", ex)
        return False


def record_tool_trace_db(
    skill_name: str,
    tool_name: str,
    action: str = "execute",
    task_id: Optional[str] = None,
    user_query: str = "",
    stage: str = "execution",
    input_params: Any = None,
    output_summary: str = "",
    status: str = "SUCCESS",
    error_message: str = "",
    duration_ms: int = 0,
    lessons_learned: str = "",
    project_root: str = "",
    client: str = "CODE"
) -> bool:
    """
    全自动落库：将单次工具链调用和执行过程沉淀至 `tool_execution_traces` 表
    """
    if not is_stream_enabled("tool_trace"):
        return False

    # 旧队列没有额外标志。重放时也按当前配置处理自动派发，显式 trace 保持原约定。
    if (skill_name == "auto-skills" and tool_name == "auto_router" and action == "route_dispatch"
            and db_config().get("capture_route_context") is not True):
        user_query = project_root = output_summary = error_message = lessons_learned = ""
        mode = input_params.get("mode") if isinstance(input_params, dict) else None
        input_params = {"mode": mode} if mode in ("auto", "fast", "full", "find") else None

    # 首次或按配置执行 30 天超期数据滚动清理
    if _enabled(config_manager.get_value("database.auto_cleanup_expired_traces", True)):
        try:
            cleanup_expired_traces(days=config_manager.get_value("database.retention_days", 30))
        except Exception:
            pass

    trace_id = f"TR-{int(time.time())}-{uuid.uuid4().hex[:6].upper()}"

    try:
        with _write_connection(stream="tool_trace") as conn:
            if conn is None:
                return True
            sql = """
            INSERT INTO `tool_execution_traces`
                (`trace_id`, `task_id`, `agent_name`, `client`, `user_query`, `stage`,
                 `skill_name`, `tool_name`, `action`, `input_params`, `output_summary`,
                 `status`, `error_message`, `duration_ms`, `lessons_learned`, `project_root`)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
            """
            params_json = json.dumps(input_params, ensure_ascii=False) if input_params is not None else None
            with conn.cursor() as cur:
                cur.execute(sql, (
                    trace_id, task_id, "auto-skills", client, user_query[:1000] if user_query else "",
                    stage, skill_name, tool_name, action, params_json,
                    output_summary[:2000] if output_summary else "",
                    status, error_message[:1000] if error_message else "",
                    duration_ms, lessons_learned[:1000] if lessons_learned else "",
                    str(project_root)
                ))
        return True
    except Exception as e:
        # 不打断工具链主执行，但必须留痕（见 _log_db_error）
        _spool_on_failure("tool_trace", "record_tool_trace_db", (), {
            "skill_name": skill_name, "tool_name": tool_name, "action": action,
            "task_id": task_id, "user_query": user_query, "stage": stage,
            "input_params": input_params, "output_summary": output_summary,
            "status": status, "error_message": error_message, "duration_ms": duration_ms,
            "lessons_learned": lessons_learned, "project_root": project_root, "client": client,
        }, e)
        return False


def cleanup_expired_traces(days: int = 30, force: bool = False) -> int:
    """30 天滚动清理过期工具链调用轨迹，防止数据库膨胀。

    按时间节流：默认**每小时最多跑一次**（force=True 可强制）。
    为什么要节流：本函数原先每次 record_tool_trace_db 都无条件调用一次，
    而它自己会建立一条数据库连接并执行 DELETE。于是一次 route 调用要建
    三条连接（清理 + 审计 + 轨迹），实测单次连接约 300ms，白白多花
    ~300ms；而"清理过期行"是维护动作，按小时做一次完全够用。
    节流状态写在 .evolution/db_cleanup.json（每次调用都是新进程，内存态无效）。
    """
    if not is_db_enabled():
        _set_op_result("cleanup", OP_DISABLED, "database.enabled=false")
        return 0

    if isinstance(days, str) and re.fullmatch(r"[0-9]{1,7}", days.strip()):
        days = int(days.strip())
    if type(days) is not int or days <= 0:
        _set_op_result("cleanup", OP_FAILED, "保留天数必须为正整数")
        return 0

    _now = time.time()
    if not force:
        try:
            _st = _storage_path(_state_dir() / "db_cleanup.json")
            if _st.exists():
                _last = float(_read_state(_st).get("last_run", 0))
                if _now - _last < 3600:
                    _set_op_result("cleanup", OP_THROTTLED, "距上次清理不足 3600 秒")
                    return 0
        except Exception:
            pass  # 状态文件坏了就照常清理，不影响主流程

    try:
        with _write_connection() as conn:
            sql = "DELETE FROM `tool_execution_traces` WHERE `created_at` < DATE_SUB(NOW(), INTERVAL %s DAY);"
            with conn.cursor() as cur:
                _ret = cur.execute(sql, (days,))
                if isinstance(_ret, int) and not isinstance(_ret, bool):
                    affected = _ret
                else:
                    # pymysql 的 execute() 返回受影响行数；隔离模式走 sqlite3 时返回的是
                    # Cursor 本身（行数在 rowcount 上）。按 int 直接用会让下面的
                    # `affected > 0` 抛 TypeError，把「清理成功」记成 OP_FAILED。
                    _rc = getattr(cur, "rowcount", None)
                    affected = int(_rc) if isinstance(_rc, int) and _rc >= 0 else 0
        # 清理成功才写节流时间戳。
        # 落点必须与上面读取节流时一致（_state_dir）——原先这里写死
        # SKILL_ROOT/.evolution，于是隔离测试读的是临时目录、写的却是真实目录：
        # 真源 db_cleanup.json 被测试改写，而测试自己的节流状态永远是空的
        # （读完即空 → 每次都真去删库）。2026-11-30 评审抓出这处不对称。
        try:
            _st = _storage_path(_state_dir() / "db_cleanup.json")
            _atomic_text(_st, json.dumps({"last_run": _now, "last_affected": affected}))
        except Exception:
            pass
        if affected > 0:
            # 必须走 stderr：stdout 是本仓库的 JSON 通道（auto_router route 的计划、
            # trace 的结果都打在上面，见 auto_router.py:922 / :735），多一行横幅就
            # 让调用方的 json.loads 直接炸。这条也是 _test_isolation「建表提示不许进
            # stdout」那条断言的同一条纪律。2026-11-30 实测：_test_failover 阶段 5
            # 就因为它按 stdout 解析而被这条横幅打红（且只在 3600 秒节流过期后的第一次
            # 运行出现，表现为随机红）。
            _notice(f"[*] 【滚动清理】已成功清理 {affected} 条超过 {days} 天的历史工具调用轨迹。",
                  file=sys.stderr)
        _set_op_result("cleanup", OP_DONE if affected else OP_NOOP,
                       "affected=%d" % affected)
        return affected
    except Exception as e:
        _set_op_result("cleanup", OP_FAILED, _error_label(e))
        return 0


def _route_summary(plan: dict) -> dict:
    """仅投影路由标识和步骤。禁止把完整计划、提问或本机路径复制到离线队列。"""
    def label(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value) else ""

    steps = plan.get("pipeline")
    return {
        "task_tier": label(plan.get("task_tier")) or "UNKNOWN",
        "primary_focus": label(plan.get("primary_focus")),
        "pipeline": [
            {"order": i, "skill": label(step.get("skill")), "stage": label(step.get("stage"))}
            for i, step in enumerate(steps if isinstance(steps, list) else [])
            if isinstance(step, dict)
        ],
    }


def record_router_audit_db(query: str, plan: Dict[str, Any], caller: str = "CODE",
                           *, automatic: bool = False) -> bool:
    """自动派发默认只保存结构化摘要。旧队列中的完整计划同样按当前设置重审。"""
    if not is_stream_enabled("router_audit"):
        return False
    automatic = automatic or (isinstance(plan, dict) and "query" in plan)
    if automatic and db_config().get("capture_route_context") is not True:
        query = ""
        plan = _route_summary(plan if isinstance(plan, dict) else {})
    try:
        with _write_connection(stream="router_audit") as conn:
            if conn is None:
                return True
            sql = """
            INSERT INTO `router_audit_logs`
                (`query_text`, `task_tier`, `tier_reason`, `primary_focus`, `pipeline_json`, `caller_agent`)
            VALUES
                (%s, %s, %s, %s, %s, %s);
            """
            pipeline_str = json.dumps(plan.get("pipeline", []), ensure_ascii=False)
            with conn.cursor() as cur:
                cur.execute(sql, (
                    query,
                    plan.get("task_tier", "UNKNOWN"),
                    plan.get("tier_reason", ""),
                    plan.get("primary_focus", ""),
                    pipeline_str,
                    caller
                ))
        return True
    except Exception as e:
        # 静默不阻塞主调用，但失败要留底并可补传
        _spool_on_failure("router_audit", "record_router_audit_db",
                          (query, plan, caller), {"automatic": True} if automatic else {}, e)
        return False


def _skill_content_version(skill_md: Path, *, fingerprint_only: bool = False) -> str:
    """给一份 SKILL.md 一个可比的版本标记。

    为什么需要它：`skill_registry.version` 有 `DEFAULT '1.0.0'`，而旧版同步 SQL
    **根本不写这一列**——于是 27 行全是 1.0.0，看起来"版本一致"，实际是"从没记过"。
    实测该表从 2026-09-19 之后就没再同步过，而 tools/ 已从 27 个长到 47 个。

    取值顺序：
      1. frontmatter 里的 version（含 metadata 下的缩进写法），如 100x 的 "0.1.2"；
      2. 没有版本号的，用内容指纹 `content-<sha256 前 8 位>`。
         这类 skill 上游不给版本号，哈希至少能让"内容改过了"在库里可见——
         比恒定的 1.0.0 有信息量。
    缺失文件显示 unknown。读取失败或文件异常时，调用方会在同步前中止。
    私有技能只导出内容指纹，不从正文中提取可包含自定义文本的版本标签。
    """
    try:
        with open(skill_md, "r", encoding="utf-8", errors="replace", opener=checked_jsonl_opener) as src:
            text = src.read()
    except FileNotFoundError:
        return "unknown"
    if fingerprint_only:
        return "content-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    head = text[:4000]
    for line in head.splitlines():
        s = line.strip()
        if s.startswith("version:"):
            v = s.split(":", 1)[1].strip().strip('"').strip("'")
            if v:
                return v[:32]
        if s.startswith("x-version:"):
            v = s.split(":", 1)[1].strip().strip('"').strip("'")
            if v:
                return v[:32]
    return "content-" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:8]


def _skill_rows(include_custom: bool) -> list[tuple]:
    """在尝试连库之前验证整份清单。路径由已核实的根目录和单段名称生成。"""
    sources = [(SKILL_ROOT / "tools", "public", "tools")]
    if include_custom:
        sources.append((_evolution_dir() / "custom_skills", "custom", ".evolution/custom_skills"))
    rows = []
    for root, scope, prefix in sources:
        _storage_path(root, directory=True)
        try:
            data = _read_state(root / "registry.json")
        except FileNotFoundError:
            continue
        if not isinstance(data, dict) or not isinstance(data.get("tools"), dict):
            raise ValueError("无效的技能台账")
        for name, info in data["tools"].items():
            if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name)
                    or name.endswith(".") or not isinstance(info, dict)):
                raise ValueError("请检查技能目录名称和元数据")
            category = info.get("category", "general")
            description = info.get("description", "") if scope == "public" else ""
            if (not isinstance(category, str) or not re.fullmatch(r"[\w.-]{1,64}", category)
                    or not isinstance(description, str)):
                raise ValueError("请检查技能分类和说明")
            directory = _storage_path(root / name, directory=True)
            source = directory / "SKILL.md"
            version = _skill_content_version(source, fingerprint_only=(scope == "custom"))
            rows.append((name, scope, category, description, f"{prefix}/{name}", int(source.is_file()), version))
    return rows


def _custom_allowed() -> bool:
    return db_config().get("include_custom_skills") is True


@config_manager.read_only_config()
def preview_skill_import() -> bool:
    """只读预演，不连接数据库、不记录失败事件、不回显内容。"""
    try:
        include_custom = _custom_allowed()
        rows = _skill_rows(include_custom)
        public = sum(row[1] == "public" for row in rows)
        _notice(f"[PLAN] public={public} custom={len(rows) - public} "
              f"include_custom_skills={'on' if include_custom else 'off'} "
              f"stream={'on' if is_stream_enabled('skill_registry') else 'off'}")
        return True
    except (OSError, ValueError, RecursionError) as exc:
        _notice(f"[FAIL] 无法核对技能台账（{_error_label(exc)}），请检查目录和登记文件。", file=sys.stderr)
        return False


def sync_skills_registry_to_db(*, include_custom: bool | None = None) -> int:
    """默认只同步公开技能。重放需同时满足原事件范围和当前设置。"""
    if not is_stream_enabled("skill_registry"):
        _set_op_result("sync_skills", OP_DISABLED, "skill_registry 流未启用")
        return 0
    if include_custom is None:
        # 旧版积压没有范围标识，不能在后来打开私有同步时自动扩大范围。
        include_custom = not _REPLAY_GUARD["running"]
    include_custom = include_custom is True and _custom_allowed()
    try:
        rows = _skill_rows(include_custom)
    except (OSError, ValueError, RecursionError) as exc:
        _set_op_result("sync_skills", OP_FAILED, _error_label(exc))
        _notice(f"[!] 请检查技能台账和文件链接（{_error_label(exc)}），尚未连接数据库。", file=sys.stderr)
        return 0
    if not rows:
        _set_op_result("sync_skills", OP_NOOP, "count=0")
        return 0
    try:
        with _write_connection(stream="skill_registry", atomic=True) as conn:
            if conn is None:
                return 1
            count = 0
            sql = """
            INSERT INTO `skill_registry`
                (`skill_name`, `scope`, `category`, `description`, `path`, `has_skill_md`, `version`)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                `category`=VALUES(`category`),
                `description`=VALUES(`description`),
                `path`=VALUES(`path`),
                `has_skill_md`=VALUES(`has_skill_md`),
                `version`=VALUES(`version`),
                `last_synced`=CURRENT_TIMESTAMP;
            """
            with conn.cursor() as cur:
                for row in rows:
                    cur.execute(sql, row)
                    count += 1
        _set_op_result("sync_skills", OP_DONE if count else OP_NOOP, "count=%d" % count)
        return count
    except Exception as e:
        _set_op_result("sync_skills", OP_FAILED, _error_label(e))
        _notice(f"[!] 同步技能台账至数据库失败: {_error_label(e)}", file=sys.stderr)
        _spool_on_failure("skill_registry", "sync_skills_registry_to_db", (),
                          {"include_custom": include_custom}, e)
        return 0


def _reference_list(raw: bytes, *, json_file: bool) -> list[str]:
    """只提取静态引用数组，绝不导入或执行来源文件。"""
    text = raw.decode("utf-8-sig")
    if json_file:
        items = strict_json_load(text)
        if isinstance(items, dict):
            items = items.get("references")
    else:
        names = {}
        for node in ast.parse(text).body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = (node.target,)
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and re.fullmatch(r"references(?:_\d+)?", target.id):
                    if target.id in names:
                        raise ValueError("多次定义 references 数组")
                    names[target.id] = node.value
        ordered = ("references_100", "references_85", "references", *sorted(names))
        value = next((names[k] for k in ordered if k in names), None)
        if not isinstance(value, (ast.List, ast.Tuple)):
            raise ValueError("请提供静态 references 数组或 JSON 文件")
        items = ast.literal_eval(value)
    if not isinstance(items, (list, tuple)) or any(not isinstance(i, str) or not i.strip() for i in items):
        raise ValueError("参考文献必须是非空字符串的数组")
    return list(items)


def _import_refs_raw(ref_file_path: str, *, expected_digest: str | None = None) -> int:
    """导入静态数组。重放时只接受原文件的同一版本。"""
    if not is_stream_enabled("academic_references"):
        _set_op_result("import_refs", OP_DISABLED, "academic_references 流未启用")
        return 0
    try:
        p = Path(ref_file_path).resolve(strict=True)
        with p.open("rb") as file:
            raw = file.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("参考文献文件超过 8 MiB")
        digest = hashlib.sha256(raw).hexdigest()
        if expected_digest is not None and digest != expected_digest:
            _set_op_result("import_refs", OP_FAILED, "暂存后来源已变化，请复核后手动导入")
            return 0
        ref_list = _reference_list(raw, json_file=p.suffix.lower() == ".json")
    except (OSError, UnicodeError, TypeError, ValueError, SyntaxError, RecursionError, RuntimeError) as exc:
        _set_op_result("import_refs", OP_FAILED,
                       f"{type(exc).__name__}，请检查文件路径与格式（静态 references 字符串数组或 JSON）")
        return 0
    if not ref_list:
        _set_op_result("import_refs", OP_NOOP, "references 为空")
        if not _REPLAY_GUARD["running"]:
            _notice("[SKIP] 参考文献数组为空，未写入任何行。")
        return 0
    try:
        with _write_connection(stream="academic_references", atomic=True) as conn:
            if conn is None:
                return 1
            sql = """
            INSERT INTO `academic_references`
                (`ref_index`, `raw_citation`, `title`, `author_or_org`, `pub_date`, `url`)
            VALUES
                (%s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                `raw_citation`=VALUES(`raw_citation`),
                `title`=VALUES(`title`),
                `author_or_org`=VALUES(`author_or_org`),
                `pub_date`=VALUES(`pub_date`),
                `url`=VALUES(`url`);
            """
            inserted = 0
            with conn.cursor() as cur:
                for idx, item in enumerate(ref_list, 1):
                    raw = str(item).strip()
                    # 提取序号如 [1]
                    idx_match = re.match(r"^\[(\d+)\]", raw)
                    real_idx = int(idx_match.group(1)) if idx_match else idx

                    # 提取 URL
                    url_match = re.search(r"https?://[^\s\]]+", raw)
                    url = url_match.group(0) if url_match else ""

                    # 提取 作者与标题: [1] 中共中央、国务院. 关于锚定...[EB/OL]. 2026-02-03.
                    body = re.sub(r"^\[\d+\]\s*", "", raw)
                    parts = body.split(". ", 1)
                    author = parts[0].strip() if len(parts) > 1 else ""
                    remainder = parts[1] if len(parts) > 1 else parts[0]

                    title_match = re.search(r"^(.*?)(?:\[|\.|$)", remainder)
                    title = title_match.group(1).strip() if title_match else remainder[:100]

                    # 提取日期
                    date_match = re.search(r"\b(20\d{2}(?:-\d{2}-\d{2}|年\d{1,2}月|\b))", remainder)
                    pub_date = date_match.group(1) if date_match else ""

                    cur.execute(sql, (real_idx, raw, title, author, pub_date, url))
                    inserted += 1

    except Exception as exc:
        saved = _spool_on_failure("academic_references", "_import_refs_raw",
                                  (str(p),), {"expected_digest": digest}, exc)
        _set_op_result("import_refs", OP_FAILED, _error_label(exc) + ("，已写入本地暂存" if saved else ""))
        return 0
    if not _REPLAY_GUARD["running"]:
        _notice(f"[OK] 已写入 {inserted} 条参考文献。")
    _set_op_result("import_refs", OP_DONE, "inserted=%d" % inserted)
    return inserted


def import_academic_references_file(ref_file_path: str) -> int:
    return _import_refs_raw(ref_file_path)


@config_manager.read_only_config()
def print_db_status() -> bool:
    """只读返回连通性与表行数，同时维护历史布尔返回值及 op_result 接口。"""
    if not is_db_enabled():
        print("[SKIP] 落库已按配置停用（database.enabled=false），未连接数据库。")
        _set_op_result("status", OP_NOOP, "database.enabled=false")
        return True
    try:
        sqlite_file = _probe_sqlite_path()
        if sqlite_file is not None and not sqlite_file.exists():
            print("[SKIP] SQLite 库尚未创建，未连接、未建表。")
            _set_op_result("status", OP_NOOP, "isolated db absent")
            return True
        # 绕过池、熔断状态更新和暂存补传。探测失败也要释放连接。
        engine = "SQLite" if sqlite_file is not None else "MySQL"
        counts, failures = {}, []
        with closing(_get_db_connection_raw(read_only=True)) as conn, closing(conn.cursor()) as cur:
            if sqlite_file is not None:
                cur.execute("SELECT sqlite_version(), 'sqlite', 'n/a'")
            else:
                cur.execute("SELECT VERSION(), DATABASE(), CURRENT_USER()")
            version, db, user = cur.fetchone()
            for stream, table in STREAM_TABLES.items():
                try:
                    cur.execute(f"SELECT COUNT(*) FROM {table}")
                    counts[table] = cur.fetchone()[0]
                except Exception as exc:
                    if not is_stream_enabled(stream):
                        counts[table] = "（该落库流未启用）"
                    else:
                        counts[table] = "查询失败"
                        failures.append(f"{table}: {_error_label(exc)}")
        print("=" * 70)
        print("auto-skills 数据库存储状态")
        print(f"- 数据库引擎 : {engine} {version}")
        print(f"- 当前数据库 : {db}")
        print(f"- 数据库用户 : {user}")
        print("-" * 70)
        for table, count in counts.items():
            value = f"{count} 条记录" if isinstance(count, int) else count
            print(f"  • {table:<24}: {value}")
        print("=" * 70)
        if failures:
            for item in failures:
                print(f"[FAIL] 表读数失败 {item}", file=sys.stderr)
            _set_op_result("status", OP_FAILED, " / ".join(failures)[:300])
            return False
        _set_op_result("status", OP_DONE, "tables=%d" % len(counts))
        return True
    except Exception as exc:
        print(f"[ERROR] 数据库连接失败: {_error_label(exc)}", file=sys.stderr)
        _set_op_result("status", OP_FAILED, _error_label(exc))
        return False


# ==============================================================================
# 容错层：熔断器 + 本地暂存(outbox) + 自动补传
# ------------------------------------------------------------------------------
# 落库是【旁路】。数据库不可用时，既不能丢数据，也不能拖慢 agent。三条不变量：
#   1. 落库失败绝不抛到调用方——主流程永远不受数据库影响；
#   2. 失败的记录本地留底，库恢复后自动补传（不丢数据）；
#   3. 库不可用时不得反复等待连接超时——连续失败即熔断，冷却期内快速失败。
# 状态一律落盘（.evolution/）：auto-skills 每次调用都是新进程，内存态无效。
# 开关全部在 database.failover 段，可整体关闭。
# ==============================================================================

import time as _time

_FAILOVER_MARK = "failover-v1"
class _ThreadValues(dict):
    """The worker may exit without calling close_db_pool()."""
    def __del__(self):
        raw = self.get("conn")
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass


class _ThreadState(threading.local):
    """线程独立的连接池和重放状态。保留原先的键值访问方式。"""
    def __init__(self, **initial):
        self.data = _ThreadValues(initial)

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def get(self, key, default=None):
        return self.data.get(key, default)

    def update(self, **kwargs):
        self.data.update(kwargs)


_REPLAY_GUARD = _ThreadState(running=False)


class DatabaseUnavailable(RuntimeError):
    """数据库当前不可用（已关闭 / 连接失败 / 熔断器打开）。"""


def _failover_cfg() -> Dict[str, Any]:
    """database.failover 段配置（永远返回 dict）"""
    fo = db_config().get("failover", {}) or {}
    return fo if isinstance(fo, dict) else {}


def _fo_get(key: str, default):
    value = _failover_cfg().get(key, default)
    if type(default) is bool:
        return _enabled(value)
    if type(default) not in (int, float):
        return value
    # 错误的数值选项不能递归打断熔断处理，也不能触发即时丢弃。
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    minimum = 1 if key in ("max_attempts", "breaker_threshold", "breaker_cooldown_seconds") else 0
    if not math.isfinite(number) or number < minimum or number > 1e12:
        return default
    if key in ("replay_interval_seconds", "spool_max_age_days"):
        return number
    return int(number) if number.is_integer() else default


def _evolution_dir() -> Path:
    """仅在共享快照的链接与真源布局相符时使用源私有目录，查询不建目录。"""
    try:
        return validate_evolution_root(SKILL_ROOT / ".evolution")
    except EvolutionRootError as exc:
        raise OSError("请从源码运行 --check-deploy 核对私有目录") from exc


def _state_dir() -> Path:
    """开启测试隔离时，所有状态与错误日志也只能落在隔离文件同级的 state/。"""
    iso = _isolation_path()
    if iso is None:
        return _evolution_dir()
    try:
        return checked_isolation_state(iso)
    except ValueError as exc:
        raise OSError("请核对数据库的隔离路径") from exc


def _health_file() -> Path:
    return _storage_path(_state_dir() / "db_health.json")


def _queue_path(name: str) -> Path:
    directory = _storage_path(_state_dir() / "db_spool", directory=True)
    return _storage_path(directory / name)


def _spool_file() -> Path:
    return _queue_path("pending.jsonl")


def _dead_file() -> Path:
    return _queue_path("dead.jsonl")


def _read_state(path: Path):
    with open(path, "r", encoding="utf-8-sig", opener=checked_jsonl_opener) as src:
        return strict_json_load(src.read())


def _read_health(path: Path) -> Dict[str, Any]:
    # Only a missing file is a fresh counter. An inaccessible existing record
    # must not be replaced with the first event of a new counter.
    try:
        h = _read_state(path)
    except FileNotFoundError:
        return {}
    if not isinstance(h, dict):
        raise ValueError("数据库状态应为对象")
    for key in ("consecutive_failures", "breaker_open_until", "last_replay_at"):
        v = h.get(key)
        if type(v) not in (int, float) or not 0 <= v < 1e16:
            h.pop(key, None)
    if "last_error" in h:
        value = h["last_error"]
        if isinstance(value, str) and value:
            label = value.partition(":")[0]
            h["last_error"] = (label if re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]{0,60}(?: \([0-9]{1,5}\))?", label) else "DatabaseError")
        else:
            h.pop("last_error", None)
    return h


def _load_health(*, diagnostic: bool = False) -> Dict[str, Any]:
    try:
        path = _health_file()
        # A cooperating reader must close the Windows handle before a writer
        # replaces the status file. A cold status check creates nothing.
        with file_lock(path, existing_only=True):
            state = _read_health(path)
    except Exception:
        return {"health_issue": "unavailable"} if diagnostic else {}
    if not diagnostic:
        return state
    # Legacy files can carry free-form errors or application-specific fields.
    # Diagnostics only need the validated counters, timestamps and replay totals.
    visible = {key: state[key] for key in ("consecutive_failures", "breaker_open_until",
                                           "last_replay_at", "last_error") if key in state}
    for key in ("last_ok_at", "last_error_at", "last_error_resolved_at",
                "breaker_opened_at", "last_replay_at_human"):
        value = state.get(key)
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", value):
            visible[key] = value
    result = state.get("last_replay_result")
    if isinstance(result, str) and re.fullmatch(r"补传成功 \d+ 条，失败 \d+ 条，仍待补 \d+ 条", result):
        visible["last_replay_result"] = result
    return visible


def _text_stamp(path: Path):
    try:
        info = _storage_path(path).lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _atomic_text(path: Path, text: str) -> None:
    _storage_path(path.parent, directory=True)
    before = _text_stamp(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    parent = _storage_path(path.parent, directory=True).stat()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".", suffix=".tmp")
    temporary = Path(tmp)
    initial = os.fstat(fd)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        expected = _text_stamp(temporary)
        if expected is None or not os.path.samestat(initial, temporary.lstat()):
            raise OSError("临时状态文件已改变")
        # An unrelated Windows reader can briefly deny a rename. Never repeat
        # the caller's transaction or overwrite an edit made during the wait.
        deadline = _time.monotonic() + 0.5
        delay = 0.002
        while True:
            if (not os.path.samestat(parent, _storage_path(path.parent, directory=True).stat())
                    or _text_stamp(temporary) != expected or _text_stamp(path) != before):
                raise OSError("状态文件或目录发生变化，请重新核对")
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    raise
                _time.sleep(min(delay, remaining))
                delay = min(0.013, delay * 1.6)
    finally:
        with contextlib.suppress(FileNotFoundError):
            if (os.path.samestat(parent, _storage_path(path.parent, directory=True).stat())
                    and os.path.samestat(initial, temporary.lstat())):
                os.unlink(tmp)


def _save_health(h: Dict[str, Any]) -> None:
    try:
        path = _health_file()
        with file_lock(path):
            _atomic_text(path, json.dumps(h, ensure_ascii=False, indent=2))
    except Exception as exc:
        _notice("[!] 熔断器状态写入失败，后续进程可能重复等待连接超时（%s）" % type(exc).__name__, file=sys.stderr)


def _update_health(change) -> bool:
    """锁住读改写周期。只有本次写入成功，才允许发出状态变化通知。"""
    try:
        path = _health_file()
        with file_lock(path):
            h = _read_health(path)
            change(h)
            _atomic_text(path, json.dumps(h, ensure_ascii=False, indent=2))
        return True
    except Exception as exc:
        _notice("[!] 熔断器状态更新失败，后续进程可能重复等待连接超时（%s）" % type(exc).__name__, file=sys.stderr)
        return False


def _notify(title: str, body: str) -> None:
    """熔断打开时的告警。best-effort：任何失败都不得影响主流程。

    ⚠️ 「不得影响主流程」不等于「静默」（2026-10-01 修）：
    熔断打开正是最需要使用者知道的时刻，而这里一旦推送失败就一声不吭，
    使用者看到的是「功能没生效但没有任何信号」。改为 best-effort 继续，
    但失败必须打到 stderr。
    """
    def _emit(msg: str) -> None:
        """诊断输出：stderr 为 None（pythonw 无控制台）或写不进去都不能逸出。"""
        try:
            if sys.stderr is None:
                return
            print(msg, file=sys.stderr, flush=True)
        except Exception:
            pass

    try:
        if (_isolation_path() is not None or _failover_cfg().get("notify_on_breaker") is not True
                or config_manager.deployment_write_scope() != (False, None)):
            return
        if __package__:
            from .notify_push import resolve_notify_policy
        else:
            from notify_push import resolve_notify_policy
        allowed, channels = resolve_notify_policy()
        if not allowed or (channels is not None and "serverchan" not in channels):
            return
        cfg, issue = config_manager.read_value_status("notifications", {})
        if issue or not isinstance(cfg, dict):
            # 开关开着、配置却坏了：这本身就是「你以为会告警、其实不会」，
            # 静默 return 等于让使用者永远查不出原因。
            raise RuntimeError("notifications 配置不是对象，取不到 SendKey（告警不会发出）")
        key = (cfg.get("serverchan_sendkey") or "").strip()
        if not key:
            raise RuntimeError("熔断告警已开启但未配置 notifications.serverchan_sendkey（告警不会发出）")
        import decimal
        import urllib.error
        import urllib.parse
        import urllib.request
        data = urllib.parse.urlencode({"title": title, "desp": body}).encode("utf-8")
        req = urllib.request.Request(
            f"https://sctapi.ftqq.com/{key}.send", data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        # 绝不跟随重定向：POST 被 302 成 GET 后，正文根本没送到端点，而最终 200
        # 会让「告警没发出」看起来像送达（codex 第 9 轮实测）。
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, _req, _fp, _code, _msg, _hdrs, _newurl):
                # 返回 None 让标准库抛 HTTPError（它带着响应对象，我们的 except 会关闭）。
                return None

        _opener = urllib.request.build_opener(_NoRedirect)
        try:
            _resp = _opener.open(req, timeout=8)
        except urllib.error.HTTPError as _he:
            try:
                _he.close()
            except Exception:
                pass
            raise RuntimeError("HTTP 错误 %s（告警未确认送达）" % _he.code) from None
        try:
            _status = getattr(_resp, "status", None)
            if _status is None or int(_status) != 200:
                raise RuntimeError("HTTP 状态 %s（只接受明确的 200）" % _status)
            _raw = _resp.read(65537)
            if len(_raw) > 65536:
                raise RuntimeError("回执长度超过限制")
        finally:
            try:
                _resp.close()
            except Exception:
                pass
        # 只 read() 不看内容等于没送达确认：Server酱 的失败是 HTTP 200 + 业务码非 0，
        # 坏字节/网关错误页同样不会抛异常。必须严格解码、解析并把非 0 码说清楚，
        # 否则「告警推送失败」与「告警已送达」在使用者眼里没有区别。
        #
        # 为什么逐个校验每个出现过的确认码、而不是取第一个：`.get(k, 默认值)` 只在
        # **键不存在**时才回退，`{"code":0,"errno":12}` 里前面的成功码会把后面的失败
        # 码整个盖掉；`{"code":null,...}` 同理（键在、值为 null）。而 `{}` 这种一个码
        # 都没有的响应，恰恰是「无法确认送达」——不能当成成功。
        try:
            _text = _raw.decode("utf-8")
        except UnicodeDecodeError:
            raise RuntimeError("响应不是合法 UTF-8") from None
        if _text.startswith("\ufeff"):     # 带 BOM 的 JSON 不是「非法响应」，先去掉
            _text = _text[1:]
        import json as _json

        def _no_consts(_name):
            raise ValueError("非标准 JSON 常量: %s" % _name)

        def _no_dup_keys(_pairs):
            # `{"code":12,"code":0}` 在 JSON 里是合法但语义未定义：Python 取后者，
            # 于是失败码被成功码覆盖 —— 必须当成「响应不可信」而不是挑一个信。
            _seen = set()
            for _k, _v in _pairs:
                if _k in _seen:
                    raise ValueError("响应含重复键: %s" % _k)
                _seen.add(_k)
            return dict(_pairs)

        try:
            _obj = _json.loads(
                _text, parse_constant=_no_consts, object_pairs_hook=_no_dup_keys,
                # Decimal 而不是 float：`1e-400` 会被浮点下溢成 0.0，让一个天文数字
                # 以外的「正值」冒充成功码。
                parse_float=decimal.Decimal, parse_int=decimal.Decimal)
        except ValueError:
            raise RuntimeError("响应不是可确认的 JSON") from None
        if not isinstance(_obj, dict):
            raise RuntimeError("响应不是 JSON 对象（前 80 字符）：%r" % _text[:80])
        _codes = [(k, _obj[k]) for k in ("code", "errno", "err_code") if k in _obj]
        if not _codes:
            raise RuntimeError("响应缺少确认码，无法确认送达（前 80 字符）：%r" % _text[:80])
        _checked = 0
        for _k, _v in _codes:
            if _v is None or (isinstance(_v, str) and not _v.strip()):
                continue                    # 空值＝该渠道没填这个码，跳过
            _checked += 1
            if isinstance(_v, bool):
                _ok = False                 # True/False 都不是确认码
            elif isinstance(_v, decimal.Decimal):
                _ok = (_v == 0)             # 精确比较：0 / 0.0 成功，1e-400 失败
            elif isinstance(_v, str):
                _ok = _v.strip() in ("0", "0.0")
            else:
                _ok = False
            if not _ok:
                raise RuntimeError("服务端拒绝：%s=%s message=%s"
                                   % (_k, _v, _obj.get("message") or _obj.get("errmsg") or ""))
        if _checked == 0:
            # 键都在、值全是 null/空串：一个确认码都没有 → 无法确认送达，
            # 不能因为「键存在」就当成成功。
            raise RuntimeError("响应里的确认码全为空值，无法确认送达（前 80 字符）：%r"
                               % _text[:80])
    except Exception as e:
        # stderr 本身也可能写不进去（被关闭/重定向到坏管道，或 pythonw 下为 None）。
        # 诊断输出失败绝不能反过来把主流程打断 —— 这是 best-effort 的最后一道边界。
        _emit("[!] 熔断告警推送失败（主流程不受影响），请检查通知设置与连通性。"
              + _error_label(e))


# ---------------------------------------------------------------- 健康状态

@config_manager.read_only_config()
def health_state() -> Dict[str, Any]:
    """给 --doctor / --status 用的健康快照"""
    h = _load_health(diagnostic=True)
    now = _time.time()
    until = float(h.get("breaker_open_until") or 0)
    h["breaker_open"] = until > now
    h["breaker_remaining_seconds"] = max(0, int(until - now))
    h.setdefault("consecutive_failures", 0)
    h["spool_pending"] = spool_count()
    h["spool_dead"] = _count_lines(_dead_file())
    h["failover_enabled"] = bool(_fo_get("enabled", True))
    # 判活只认 current_state：last_error 是历史记录，不代表「现在处于故障」。
    # 恢复判定用时间戳先后，不依赖 last_error_resolved_at —— 后者只在「新建连接成功」
    # 时才会写，连接池命中时根本不走那条路径（2026-11-14 实测：库早就恢复了，doctor
    # 仍显示「当前仍失败」，因为池里那条连接一直活着、从未触发 _health_record_success）。
    _ok_at = str(h.get("last_ok_at") or "")
    _err_at = str(h.get("last_error_at") or "")
    # 同一秒内连接可能先失败后恢复。时间相等时以连续失败计数判定先后。
    _recovered = bool(_ok_at and _err_at and
                      (_ok_at > _err_at or
                       (_ok_at == _err_at and not h["consecutive_failures"])))
    h["last_error_recovered"] = bool(h.get("last_error")) and _recovered
    h["current_state"] = (
        "unknown" if h.get("health_issue")
        else "breaker_open" if h["breaker_open"]
        else ("degraded" if int(h.get("consecutive_failures") or 0) > 0 else "ok")
    )
    h["last_error_is_current"] = bool(h.get("last_error")) and not _recovered
    # 停用是**配置状态**，不是故障：consecutive_failures / last_error 都是停用前
    # （或别的调用方）留下的历史，照常报 degraded 会让使用者以为库坏了。
    if not is_db_enabled():
        h["current_state"] = "disabled"
        h["last_error_is_current"] = False
    return h


def _health_record_success() -> None:
    def update(h):
        h["consecutive_failures"] = 0
        h["breaker_open_until"] = 0
        h["last_ok_at"] = datetime.now().isoformat(timespec="seconds")
        if h.get("last_error"):
            h["last_error_resolved_at"] = h["last_ok_at"]
    _update_health(update)


def _health_record_failure(exc: BaseException) -> None:
    threshold = int(_fo_get("breaker_threshold", 3))
    cooldown = int(_fo_get("breaker_cooldown_seconds", 120))
    opened = []

    def update(h):
        n = int(h.get("consecutive_failures") or 0) + 1
        h["consecutive_failures"] = n
        h["last_error"] = _error_label(exc)
        h["last_error_at"] = datetime.now().isoformat(timespec="seconds")
        if n >= threshold and float(h.get("breaker_open_until") or 0) <= _time.time():
            h["breaker_open_until"] = _time.time() + cooldown
            h["breaker_opened_at"] = h["last_error_at"]
            opened.append(n)

    if _update_health(update) and opened:
        try:
            backlog = str(spool_count())
        except OSError:
            backlog = "未知"
        # 告警只报告数量和错误类型。
        _notify("auto-skills 落库熔断",
                f"连续 {opened[0]} 次连接失败，暂停 {cooldown} 秒。\n"
                f"错误类型 {type(exc).__name__}，待补传 {backlog} 条。")


def _count_lines(p: Path) -> int:
    try:
        with open(p, "rb", opener=checked_jsonl_opener) as f:
            return sum(1 for line in f if line.strip())
    except FileNotFoundError:
        return 0


def spool_count() -> int:
    return _count_lines(_spool_file())


def _append_jsonl(p: Path, obj: Dict[str, Any]) -> None:
    line = (json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    with file_lock(p):
        with open(p, "a+b", opener=checked_jsonl_opener) as handle:
            if handle.seek(0, os.SEEK_END):
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    line = b"\n" + line
            if handle.write(line) != len(line):
                raise OSError("写入暂存记录不完整")
            handle.flush()
            os.fsync(handle.fileno())


def spool_add(stream: str, fn_name: str, args, kwargs, error: BaseException) -> bool:
    """校验容量和追加使用同一个锁。补传中的新记录留到下一轮。"""
    if not _fo_get("enabled", True) or not _fo_get("spool_enabled", True):
        return False
    rec = {"at": datetime.now().isoformat(timespec="seconds"), "stream": stream,
           "fn": fn_name, "args": list(args or []), "kwargs": dict(kwargs or {}),
           "event_id": uuid.uuid4().hex, "attempts": 0, "error": _error_label(error)}
    try:
        limit = int(_fo_get("spool_max_records", 2000))
        path = _spool_file()
        with file_lock(path):
            if spool_count() >= limit:
                raise RuntimeError(f"暂存已满（{limit} 条），本次未能保存新记录")
            _append_jsonl(path, rec)
        return True
    except Exception as exc:
        _log_db_error("spool_add", exc)
        return False


def _spool_on_failure(stream: str, fn_name: str, args, kwargs, exc: BaseException) -> bool:
    _log_db_error(fn_name, exc)
    # 正在重放的失败项由调用者在原位置增加次数，不能另起相同记录。
    return not _REPLAY_GUARD["running"] and spool_add(stream, fn_name, args, kwargs, exc)


def _read_spool(*, strict: bool = False) -> List[Dict[str, Any]]:
    """诊断可以展示可读记录，任何涉及重写的操作遇到坏行必须保留原文件。"""
    out = []
    seen = set()
    bad = 0
    try:
        with open(_spool_file(), "rb", opener=checked_jsonl_opener) as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    item = strict_json_load(line.decode("utf-8"))
                    if (not isinstance(item, dict) or not isinstance(item.get("fn"), str)
                            or not isinstance(item.get("stream", ""), str)
                            or not isinstance(item.get("args", []), list)
                            or not isinstance(item.get("kwargs", {}), dict)
                            or type(item.get("attempts", 0)) is not int
                            or item.get("attempts", 0) < 0):
                        raise ValueError("无效的暂存记录")
                    if "event_id" in item:
                        event = item["event_id"]
                        if not isinstance(event, str) or not re.fullmatch("[a-f0-9]{32}", event) or event in seen:
                            raise ValueError("暂存记录标识无效或重复")
                        seen.add(event)
                    # 读到不完整的 Unicode 或非有限数时，同样禁止覆盖文件。
                    if strict:
                        json.dumps(item, ensure_ascii=False, allow_nan=False).encode("utf-8")
                    out.append(item)
                except (ValueError, RecursionError, OverflowError):
                    bad += 1
    except FileNotFoundError:
        return []
    except OSError as exc:
        if strict:
            raise
        _log_db_error("_read_spool", exc)
    if bad:
        msg = "暂存队列有 %d 行无法解析，原文件已保留。文件：%s" % (bad, _spool_file())
        _notice("[!] " + msg, file=sys.stderr)
        if strict:
            raise ValueError("暂存文件含损坏记录")
    return out


def _write_spool(items: List[Dict[str, Any]]) -> None:
    path = _spool_file()
    with file_lock(path):
        _atomic_text(path, "".join(json.dumps(it, ensure_ascii=False, allow_nan=False) + "\n" for it in items))


def _queue_snapshot():
    with file_lock(_spool_file()):
        items = _read_spool(strict=True)
        # 老格式队列没有标识。先持久化标识，随后才能跨进程识别同一笔重试。
        migrated = False
        for item in items:
            if "event_id" not in item and is_stream_enabled(item.get("stream", "")):
                item["event_id"] = uuid.uuid4().hex
                migrated = True
        if migrated:
            _write_spool(items)
        return items


def _event_key(item: dict) -> str:
    payload = [item["event_id"], item.get("stream"), item["fn"], item.get("args"), item.get("kwargs")]
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _archive_dead(items):
    """若死信已追加但主队列未成功切换，重试时保留唯一一份。"""
    if not items:
        return
    path = _dead_file()
    with file_lock(path):
        todo = {row["event_id"]: row for row in items}
        if path.exists():
            with open(path, "rb", opener=checked_jsonl_opener) as src:
                for line in src:
                    try:
                        row = strict_json_load(line.decode("utf-8"))
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(row, dict) and isinstance(row.get("event_id"), str):
                        key = row["event_id"]
                        if key in todo:
                            if _event_key(row) != _event_key(todo[key]):
                                raise ValueError("死信标识对应不同记录")
                            todo.pop(key)
        for row in todo.values():
            _append_jsonl(path, row)


def _commit_queue(original, remaining, dead):
    """补传期间写入者可以继续追加。只替换已处理的前缀，保留其余记录。"""
    path = _spool_file()
    with file_lock(path):
        latest = _read_spool(strict=True)
        if latest[:len(original)] != original:
            raise RuntimeError("暂存队列已变化，未覆盖新内容")
        _archive_dead(dead)
        if original != remaining:
            _write_spool(remaining + latest[len(original):])


def _consumer_lock():
    # 生产者只拿 pending 锁。消费者按 consumer → pending 的固定顺序取锁。
    return file_lock(_spool_file().with_name("consumer"), timeout=10.0)


def spool_purge_expired() -> int:
    days = float(_fo_get("spool_max_age_days", 7))
    if days <= 0 or not is_db_enabled() or not _spool_file().is_file():
        return 0
    with _consumer_lock():
        items = _queue_snapshot()
        cutoff = datetime.now().timestamp() - days * 86400
        keep, dropped = [], []
        for it in items:
            try:
                ts = datetime.fromisoformat(it.get("at", "")).timestamp()
            except (ValueError, TypeError, OverflowError, OSError):
                ts = _time.time()
            if ts < cutoff and is_stream_enabled(it.get("stream", "")):
                dropped.append(dict(it, dead_reason="expired"))
            else:
                keep.append(it)
        if dropped:
            _commit_queue(items, keep, dropped)
            _log_db_error("spool_purge_expired",
                          RuntimeError(f"{len(dropped)} 条暂存超过 {days} 天，已移入 dead.jsonl"))
        return len(dropped)


def _replay_handlers():
    """队列只接受六个已声明的数据流及其对应函数。"""
    return {"task_claim": record_task_claim_db, "task_done": record_task_done_db,
            "tool_trace": record_tool_trace_db, "router_audit": record_router_audit_db,
            "skill_registry": sync_skills_registry_to_db, "academic_references": _import_refs_raw}


_REPLAY_NAMES = {stream: fn.__name__ for stream, fn in _replay_handlers().items()}


def _retire_deliveries(keys):
    """仅在本地队列提交成功后释放短期回执。清理失败不会重投业务数据。"""
    if not keys:
        return
    try:
        with _write_connection(atomic=True) as conn, conn.cursor() as cursor:
            for start in range(0, len(keys), 300):
                chunk = keys[start:start + 300]
                markers = ",".join(["%s"] * len(chunk))
                cursor.execute(f"DELETE FROM db_replay_receipts WHERE event_key IN ({markers})", tuple(chunk))
    except Exception as exc:
        _log_db_error("receipt_cleanup", exc)


def spool_replay(limit: int = 50) -> tuple:
    """单消费者补传。读写异常时保留队列并返回失败，禁止把未确认的补传报告为成功。"""
    if not is_db_enabled() or _REPLAY_GUARD["running"]:
        return (0, 0)
    if type(limit) is not int or limit <= 0:
        return (0, 0)
    _REPLAY_GUARD.update(running=True, confirmed=[], delivery=None, legacy=False)
    try:
        if not _spool_file().exists():
            return (0, 0)
        with _consumer_lock():
            items = _queue_snapshot()
            maximum = int(_fo_get("max_attempts", 5))
            handlers = _replay_handlers()
            replayed = failed = 0
            keep, dead = [], []
            for item in items:
                stream = item.get("stream")
                if replayed + failed >= limit or (stream and not is_stream_enabled(stream)):
                    keep.append(item)
                    continue
                fn = handlers.get(stream)
                if fn is None or item["fn"] != _REPLAY_NAMES.get(stream):
                    dead.append(dict(item, dead_reason="unknown_fn"))
                    failed += 1
                    continue
                _REPLAY_GUARD["delivery"] = (stream, _event_key(item))
                try:
                    ok = bool(fn(*(item.get("args") or []), **(item.get("kwargs") or {})))
                except Exception as exc:
                    _log_db_error("replay:" + stream, exc)
                    ok = False
                finally:
                    _REPLAY_GUARD["delivery"] = None
                if ok:
                    replayed += 1
                    continue
                retry = dict(item, attempts=item.get("attempts", 0) + 1)
                if retry["attempts"] >= maximum:
                    dead.append(dict(retry, dead_reason="max_attempts"))
                else:
                    keep.append(retry)
                failed += 1
            _commit_queue(items, keep, dead)
            _retire_deliveries(_REPLAY_GUARD["confirmed"])
            return replayed, failed
    except Exception as exc:
        _log_db_error("spool_replay", exc)
        _notice("[!] 暂存补传未能确认，原队列已保留。请检查本地日志。", file=sys.stderr)
        return (0, 1)
    finally:
        _REPLAY_GUARD.update(running=False, confirmed=[], delivery=None, legacy=False)


def _maybe_replay() -> None:
    """库刚连上时顺手补传。节流 + 防重入（补传本身会再进 get_db_connection）。"""
    if (_REPLAY_GUARD["running"] or not _fo_get("enabled", True)
            or not _fo_get("spool_enabled", True) or not _fo_get("replay_batch", 50)):
        return
    try:
        if spool_count() == 0:
            return
    except OSError as exc:
        # 一个不可访问的暂存队列不应中断本次已建立的数据库连接。
        _log_db_error("_maybe_replay", exc)
        return
    h = _load_health()
    interval = float(_fo_get("replay_interval_seconds", 60))
    if _time.time() - float(h.get("last_replay_at") or 0) < interval:
        return
    # 这里**绝不能**预置 _REPLAY_GUARD["running"]：spool_replay() 入口正是靠这个
    # 标志防重入，预置之后它立刻 return (0, 0)，自动补传整条路径变成空转
    # （agy 第 58 轮 critical B1 实测：rows_inserted=0 / spool_left=1 /
    #  "补传成功 0 条，仍待补 1 条"，且 last_replay_at 仍被刷新，后续 interval 内
    #  连重试都不会发生）。防重入由两处保证：上面那行 running 检查（外层调用方）
    # 与 spool_replay 自己的 try/finally。
    try:
        spool_purge_expired()
        ok, bad = spool_replay(limit=int(_fo_get("replay_batch", 50)))
        result = f"补传成功 {ok} 条，失败 {bad} 条，仍待补 {spool_count()} 条"
        _update_health(lambda state: state.update(
            last_replay_at=_time.time(),
            last_replay_at_human=datetime.now().isoformat(timespec="seconds"),
            last_replay_result=result))
    except Exception as e:
        _log_db_error("_maybe_replay", e)


# ---------------------------------------------------------------- 连接复用
#
# 为什么需要（2026-10-02 实测）：
#   新建一次 MySQL 连接 = 1065~1640ms（跨境 TCP + MySQL 握手 + 认证）
#   复用连接上的一条查询 = 180ms（≈ RTT）
#   而 auto_router 一次路由分发要写 2 条库（router_audit + tool_trace），
#   也就是 2 次完整握手 ≈ 2.7s —— 占路由全程 3.0s 的 90%+。
#   复用一个连接即可省下其中一次握手（1.1~1.6s）。
#
# close() 归还当前线程的可用连接。多步操作显式提交或回滚。
# 发生异常时 _write_connection 丢弃底层连接，下一次写入重新建连。
#
# 存活检查只在「闲置超过阈值」时做：
#   热路径是 取→用→还，间隔毫秒级，连接不可能失效，ping 就是白花一个 RTT；
#   长驻进程（定时器/看门狗）闲置久了才需要确认，那时一个 RTT 可以接受。
_POOL = _ThreadState(conn=None, idle_since=0.0, key=None)
_POOL_IDLE_PING_AFTER = 30.0     # 闲置超过 30s 才 ping 存活


def _reuse_enabled() -> bool:
    """连接复用开关（database.reuse_connection，默认 true）。

    留这个开关是为了出问题时能一行配置回退到「每次都新建连接」的老行为，
    不必改代码。
    """
    try:
        return bool(config_manager.get_value("database.reuse_connection", True))
    except Exception:
        return True


def _connection_identity():
    """只绑定进程、数据库实例和文件身份，不存储连接密码。"""
    cfg = db_config()
    if str(cfg.get("type", "mysql")).strip().lower() == "sqlite":
        path = _sqlite_path(cfg)
        try:
            info = path.stat()
            identity = (info.st_dev, info.st_ino)
        except OSError:
            identity = None
        return os.getpid(), "sqlite", os.path.normcase(str(path)), identity
    return (os.getpid(), "mysql", cfg.get("host"), cfg.get("port"), cfg.get("user"), cfg.get("dbname"))


class _PooledConnection:
    """借用一个连接。关闭后与底层对象脱钩，异常退出时不把坏连接归还。"""
    __slots__ = ("_raw", "_key", "_owner")

    def __init__(self, raw, key=None):
        object.__setattr__(self, "_raw", raw)
        object.__setattr__(self, "_key", _connection_identity() if key is None else key)
        object.__setattr__(self, "_owner", threading.get_ident())

    def _active(self):
        if self._raw is None:
            raise RuntimeError("连接已归还")
        if self._owner != threading.get_ident() or self._key[0] != os.getpid():
            raise RuntimeError("连接仅可在原进程和线程使用")
        return self._raw

    def __getattr__(self, name):
        return getattr(self._active(), name)

    def __setattr__(self, name, value):
        setattr(self._active(), name, value)

    def __enter__(self):
        self._active()
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.close()
        else:
            self.really_close()
        return False

    def close(self):
        if self._raw is None:
            return
        raw = self._active()
        object.__setattr__(self, "_raw", None)
        if _reuse_enabled() and _POOL["conn"] is None:
            _POOL.update(conn=raw, idle_since=_time.time(), key=self._key)
        else:
            with contextlib.suppress(Exception):
                raw.close()

    def really_close(self):
        if self._raw is not None:
            raw = self._active()
            object.__setattr__(self, "_raw", None)
            raw.close()


def _acquire_pooled():
    raw = _POOL["conn"]
    if raw is None:
        return None
    key = _POOL["key"]
    idle = _time.time() - _POOL["idle_since"]
    _POOL.update(conn=None, idle_since=0.0, key=None)
    try:
        if _reuse_enabled() and key == _connection_identity():
            if idle > _POOL_IDLE_PING_AFTER:
                raw.ping(reconnect=False)
            return _PooledConnection(raw, key)
    except Exception:
        pass
    with contextlib.suppress(Exception):
        raw.close()
    return None


def close_db_pool() -> None:
    """释放当前线程唯一的闲置连接。"""
    raw = _POOL.get("conn")
    _POOL.update(conn=None, idle_since=0.0, key=None)
    if raw is not None:
        with contextlib.suppress(Exception):
            raw.close()


def get_db_connection(timeout: int = 8):
    """带熔断的数据库连接（可选进程内复用）。

    与原始实现的差别有二：
    1) 熔断打开时立即抛 DatabaseUnavailable，不再发起 TCP 连接 ——
       「库挂了不能拖慢 agent」的关键，没有它每次落库都要干等 8 秒超时。
    2) 连接复用（database.reuse_connection，默认 true）—— 见下方 _PooledConnection。
    """
    if not is_db_enabled():
        raise DatabaseUnavailable("数据库已关闭（database.enabled=false 或 type=disabled）")

    if _fo_get("enabled", True):
        snapshot = _load_health()
        until = float(snapshot.get("breaker_open_until") or 0)
        now = _time.time()
        if until > now:
            raise DatabaseUnavailable(
                f"熔断器打开中（剩余 {int(until - now)}s）—— 上次错误："
                f"{snapshot.get('last_error', '')[:150]}")

    pooled = _acquire_pooled()
    if pooled is not None:
        return pooled

    try:
        conn = _get_db_connection_raw(timeout=timeout)
    except Exception as e:
        _health_record_failure(e)
        raise

    _health_record_success()
    _maybe_replay()          # 库刚恢复，顺手把暂存回灌
    if _reuse_enabled():
        return _PooledConnection(conn)
    return conn


@config_manager.read_only_config()
def print_db_doctor() -> bool:
    """落库健康自检：开关 / 连通性 / 熔断 / 暂存积压。"""
    print("=" * 70)
    print("  auto-skills 落库健康自检")
    print("=" * 70)
    cfg = db_config()
    print(f"  enabled            : {cfg.get('enabled')}")
    print(f"  type               : {cfg.get('type')}")
    print("  分项开关           : ", end="")
    print(", ".join(f"{s}={'on' if is_stream_enabled(s) else 'off'}" for s in STREAM_TABLES))
    print(f"  failover.enabled   : {_fo_get('enabled', True)}")
    print(f"  breaker_threshold  : {_fo_get('breaker_threshold', 3)} 次"
          f"  cooldown={_fo_get('breaker_cooldown_seconds', 120)}s")

    try:
        _health_file()
        h = health_state()
        if h.get("health_issue"):
            print("[FAIL] 无法核实 db_health.json。请保留原件并检查内容格式、访问权限及占用情况。",
                  file=sys.stderr)
            return False
        pending, dead = _spool_file(), _dead_file()
    except OSError as exc:
        print(f"[FAIL] 无法核实本地状态或队列（{_error_label(exc)}），请核对私有目录、文件链接及权限。",
              file=sys.stderr)
        return False
    print("-" * 70)
    state_text = "已停用（database.enabled=false）" if h["current_state"] == "disabled" else h["current_state"]
    print(f"  当前状态           : {state_text}")
    print(f"  熔断器             : {'【打开】剩余 ' + str(h['breaker_remaining_seconds']) + 's' if h['breaker_open'] else '正常（闭合）'}")
    print(f"  连续失败次数       : {h.get('consecutive_failures', 0)}")
    print(f"  上次成功           : {h.get('last_ok_at', '—')}")
    _lerr = h.get("last_error") or ""
    if _lerr:
        if h["current_state"] == "disabled":
            _tag = "（历史，落库已停用）"
        else:
            _tag = "（当前仍失败）" if h.get("last_error_is_current") else "（历史，之后已成功恢复）"
        print(f"  上次失败           : {h.get('last_error_at', '—')}{_tag}  {_lerr[:90]}")
    else:
        print("  上次失败           : —")
    print(f"  上次补传           : {h.get('last_replay_at_human', '—')}  {h.get('last_replay_result', '')}")
    print(f"  暂存待补传         : {h['spool_pending']} 条   （{pending}）")
    print(f"  暂存已放弃         : {h['spool_dead']} 条   （{dead}）")

    print("-" * 70)
    if not is_db_enabled():
        # 关闭落库是一个**有意的配置状态**，不是故障。这里如果照常去连、再报
        # 「连接失败」，以后每次自检都像又坏了，反而会把真正的连接问题盖掉。
        print("  实时连通性         : 已停用（database.enabled=false，按配置跳过连接）")
        print("=" * 70)
        return True
    try:
        sqlite_file = _probe_sqlite_path()
        if sqlite_file is not None and not sqlite_file.exists():
            print("  实时连通性         : 跳过（SQLite 库尚未创建，未连接、未建表）")
            print("=" * 70)
            return True
        with closing(_get_db_connection_raw(read_only=True)) as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT sqlite_version()" if sqlite_file is not None else "SELECT VERSION()")
            ver = cur.fetchone()[0]
        print(f"  实时连通性         : OK（服务端 {ver}）")
        conn_ok = True
    except Exception as e:
        print(f"  实时连通性         : 失败 —— {_error_label(e)}")
        conn_ok = False
    print("=" * 70)
    return bool(conn_ok)


def main():
    parser = argparse.ArgumentParser(
        description="auto-skills 数据库存储与全链路自动落库引擎",
        epilog=(
            "⚠️ 只读的是 --test / --status / --doctor（以及不带参数）。\n"
            "   其余都会改动数据库或本地文件，其中 --cleanup-traces 会**删除**历史轨迹行。\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--test", action="store_true", help="测试数据库连接与版本信息（只读）")
    action.add_argument("--init-db", action="store_true", help="[写] 初始化创建全部数据表结构")
    action.add_argument("--status", action="store_true", help="查看数据库记录概况（只读）")
    parser.add_argument("--strict", action="store_true",
                        help="配合 --status：落库已启用但查询失败时返回非零（供健康门禁使用）")
    action.add_argument("--sync-skills", action="store_true", help="[写] 同步技能台账，默认仅公开技能")
    parser.add_argument("--dry-run", action="store_true", help="配合 --sync-skills 只读预演范围和条数")
    action.add_argument("--import-refs", help="[写] 导入 JSON 或 Python 中的静态 references 数组，不执行来源文件")

    action.add_argument("--doctor", action="store_true", help="落库健康自检：开关/连通性/熔断/暂存积压（只读）")
    action.add_argument("--flush-spool", action="store_true", help="[写] 手动补传本地暂存的失败记录")
    action.add_argument("--cleanup-traces", type=int, nargs="?", const=30, default=None,
                        help="[写·会删行] 执行指定天数(默认30天)滚动清理过期工具调用轨迹")

    args = parser.parse_args()
    if args.dry_run and not args.sync_skills:
        parser.error("--dry-run 仅适用于 --sync-skills")
    if args.strict:
        if (args.init_db or args.sync_skills or args.import_refs is not None or args.doctor
                or args.flush_spool or args.cleanup_traces is not None or args.test):
            parser.error("--strict 仅适用于 --status")
        args.status = True
    if args.import_refs is not None and not args.import_refs.strip():
        parser.error("--import-refs 需要参考文献文件路径")

    try:
        isolated = _isolation_path()
    except ValueError:
        parser.error(f"{ISOLATE_ENV} 需要临时 SQLite 文件的绝对路径，不能填写布尔开关。")
    if isolated is None:
        _, issue = _persistent_config()
        if issue:
            print(f"[FAIL] 无法核实落库配置或安装来源（{issue}）。请核对配置并从源码运行 "
                  "python scripts/wizard_setup.py --check-deploy。", file=sys.stderr)
            sys.exit(1)

    if args.doctor:
        if not print_db_doctor():
            print("[FAIL] 落库自检未通过，详见上方信息。", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    if args.flush_spool:
        if not is_db_enabled():
            # 不能静默返回 (0,0)：那样会打印「补传完成：成功 0 条」，看着像「没有
            # 积压」，而真相是「按配置停用了、积压原样未动」。这两种状态必须能区分，
            # 否则下次真出问题时，用户会以为库是空的。
            print("[SKIP] 落库已按配置停用（database.enabled=false），暂存未重放、未消耗。")
            print(f"       当前积压 {spool_count()} 条，放弃 {_count_lines(_dead_file())} 条。")
            print("       如需补传：先把 .evolution/config.yaml 的 database.enabled 临时改回 true，再执行本命令。")
            sys.exit(0)
        ok, bad = spool_replay(limit=100000)
        remaining = spool_count()
        dead = _count_lines(_dead_file())
        if bad:
            # 有坏条时不能打「完成」：这句话此前配着退出码 1 一起出现，
            # 而读日志的人只看得到「补传完成」。
            print(f"[FAIL] 补传未完成：成功 {ok} 条，本次失败/转入死信 {bad} 条，"
                  f"仍待补 {remaining} 条，放弃 {dead} 条。", file=sys.stderr)
            print("       失败原因见上；超过重试上限的记录会进 dead.jsonl。",
                  file=sys.stderr)
            sys.exit(1)
        print(f"[OK] 补传完成：成功 {ok} 条，仍待补 {remaining} 条，放弃 {dead} 条。")
        sys.exit(0)

    if args.cleanup_traces is not None:
        affected = cleanup_expired_traces(days=args.cleanup_traces)
        r = op_result("cleanup")
        if r["state"] == OP_DISABLED:
            print("[SKIP] 落库已按配置停用（database.enabled=false），未连接数据库、未删除任何行。")
            sys.exit(0)
        if r["state"] == OP_THROTTLED:
            print(f"[SKIP] 滚动清理按小时节流，本次未运行（{r['detail']}）；未删除任何行。")
            sys.exit(0)
        if r["state"] == OP_FAILED:
            print(f"[FAIL] 滚动清理失败，本次未删除任何行：{r['detail']}", file=sys.stderr)
            sys.exit(1)
        print(f"[OK] 滚动清理完成，删除了 {affected} 条过期轨迹。")
        sys.exit(0)

    if args.test:
        # 状态接口统一记录本次查询结果。
        print_db_status()
        if op_result("status")["state"] == OP_FAILED:
            print("[FAIL] 数据库连接或查询失败（--test 需要一次真实读数）。", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    if args.init_db:
        if not is_db_enabled():
            print("[SKIP] 落库已停用，未连接数据库或初始化表结构。")
            sys.exit(0)
        try:
            init_database_tables()
        except Exception as exc:
            print(f"[FAIL] 初始化失败（{_error_label(exc)}），请核对目标、配置和建表权限。",
                  file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    if args.sync_skills:
        if args.dry_run:
            sys.exit(0 if preview_skill_import() else 1)
        cnt = sync_skills_registry_to_db()
        r = op_result("sync_skills")
        if r["state"] == OP_DISABLED:
            print("[SKIP] skill_registry 落库已停用"
                  "（database.enabled=false 或 streams.skill_registry=false），未同步。")
            sys.exit(0)
        if r["state"] == OP_FAILED:
            print(f"[FAIL] 技能台账同步失败，未写入任何行：{r['detail']}", file=sys.stderr)
            sys.exit(1)
        if cnt == 0:
            print("[SKIP] 台账里没有可同步的技能条目（合法零项）。")
            sys.exit(0)
        print(f"[OK] 已将 {cnt} 个技能元数据同步至数据库！")
        sys.exit(0)

    if args.import_refs:
        if not is_stream_enabled("academic_references"):
            print("[SKIP] academic_references 落库已停用"
                  "（database.enabled=false 或 streams.academic_references=false），未导入。")
            sys.exit(0)
        import_academic_references_file(args.import_refs)
        if op_result("import_refs")["state"] == OP_FAILED:
            _d = op_result("import_refs")["detail"]
            # 只有真走了落库失败（写了暂存）才提 --flush-spool；文件/模块本身的问题
            # 根本没进暂存，再提示「已暂存」就是谎报。
            _hint = ("（记录已暂存，恢复后可用 --flush-spool 补传）"
                     if "已写入本地暂存" in _d else "")
            print(f"[FAIL] 参考文献入库失败：{_d}{_hint}", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    if args.status or len(sys.argv) == 1:
        print_db_status()
        if args.strict and op_result("status")["state"] == OP_FAILED:
            print("[FAIL] --strict：落库已启用但状态查询失败。", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    configure_cli_streams()
    try:
        main()
    except OSError as exc:
        print(f"[FAIL] 无法核实存储状态（{_error_label(exc)}），请核对目录、文件链接及权限。",
              file=sys.stderr)
        sys.exit(1)
    finally:
        # main() 各分支都走 sys.exit()，SystemExit 也会经过 finally ——
        # 这里统一把池中连接真正关掉，不留半开连接。
        close_db_pool()
