#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
db_sync.py — auto-skills 数据库存储与全链路自动落库引擎 (v3.0)
====================================================================
功能：
1. 支持 MySQL (如 MySQL 8.4) 与 SQLite 双模存储；
2. 自动建表并维护四张核心表：
   - `nm_tasks`: 多 Agent 任务排他认领记录与租约锁状态
   - `nm_work_logs`: 任务执行完成详细工作日志与改动清单
   - `skill_registry`: 公开与自安装私有技能台账与元数据
   - `router_audit_logs`: 路由器意图路由判定与流水线调用轨迹
   - `academic_references`: 参考文献与知识库引文数据
3. 读写 `config/config.yaml` 或 `.evolution/config.yaml` 中的 `database` 字段；
4. 提供 CLI 命令：
   - `--test`：测试数据库连接与版本
   - `--init-db`：初始化创建数据库表结构
   - `--sync-all`：将当前本地 agent_word/、registry 与 router 记录全量同步存入数据库
   - `--status`：查看数据库中记录概览
"""

import os
import re
import sys
import json
import argparse
import contextlib
import time
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent

try:
    import config_manager
except ImportError:
    sys.path.insert(0, str(SCRIPT_DIR))
    import config_manager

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
_LAST_OP: Dict[str, Dict[str, Any]] = {}
OP_DONE = "done"
OP_NOOP = "noop"
OP_DISABLED = "disabled"
OP_THROTTLED = "throttled"
OP_FAILED = "failed"


def _set_op_result(op: str, state: str, detail: str = "") -> None:
    _LAST_OP[op] = {"state": state, "detail": detail}


def op_result(op: str) -> Dict[str, Any]:
    """上一次操作的结果；没有记录就报 unknown，绝不默认成成功。"""
    return _LAST_OP.get(op, {"state": "unknown", "detail": ""})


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
    cfg = config_manager.get_value("database", {}) or {}
    return cfg if isinstance(cfg, dict) else {}


def _isolation_active() -> bool:
    """当前进程是否跑在隔离 SQLite 上（决定探测 SQL 用 MySQL 还是 SQLite 那套）。"""
    try:
        return _isolation_path() is not None
    except Exception:
        return False


def is_db_enabled() -> bool:
    """总开关：database.enabled=false 或 database.type=disabled 时，任何表都不写。"""
    cfg = db_config()
    val = cfg.get("enabled", True)
    if val is None:
        val = True
    if not val:
        return False
    return str(cfg.get("type", "mysql")).strip().lower() != "disabled"


def is_stream_enabled(stream: str) -> bool:
    """分项开关：database.streams.<name>=false 可单独关掉一类落库。

    未配置的项一律按开启处理（保证旧配置文件行为不变）。
    """
    if not is_db_enabled():
        return False
    streams = db_config().get("streams") or {}
    if not isinstance(streams, dict):
        return True
    val = streams.get(stream, True)
    return True if val is None else bool(val)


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
# SQLite 方言适配（只服务测试隔离替身，见 _get_db_connection_raw 的 else 分支）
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


# 隔离库 schema 就绪缓存：sqlite 文件路径 -> 已确认建表。
# 取连接是热路径，没必要每次都查 sqlite_master。
_SCHEMA_READY = set()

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


def _fit(col: str, value):
    """按目标列宽截断文本；超宽时往 stderr 留痕（stdout 是给调用方读的 JSON 通道）。"""
    if not isinstance(value, str):
        return value
    limit = _COL_MAXLEN.get(col)
    if not limit or len(value) <= limit:
        return value
    print(f"[!] {col} 超列宽 {limit}，已截断 {len(value)}→{limit}"
          f"（完整值见 spool/dead 备份）", file=sys.stderr)
    return value[:limit]


def _ensure_isolated_schema(conn, sqlite_file: Path) -> None:
    """隔离库缺表就补建（只服务 AUTO_SKILLS_DB_ISOLATE 的 sqlite 连接）。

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
    key = str(sqlite_file)
    if key in _SCHEMA_READY:
        return
    # 先占位再建表：init_database_tables() 内部会再取一次连接，不留占位会递归。
    _SCHEMA_READY.add(key)
    try:
        cur = conn.cursor()
        try:
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            have = {str(row[0]) for row in cur.fetchall()}
        finally:
            cur.close()
        missing = [n for n in _TABLE_NAMES if n not in have]
        if missing:
            init_database_tables(verbose=False)
            print("[iso] 隔离库补建缺失表：%s -> %s"
                  % (",".join(missing), sqlite_file), file=sys.stderr)
    except BaseException:
        _SCHEMA_READY.discard(key)      # 失败不留「已就绪」的假标记
        raise


def _get_db_connection_raw(timeout: int = 8):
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
    db_type = db_cfg.get("type", "mysql").lower()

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

        # 先尝试连指定数据库，不存在则先建
        try:
            conn = pymysql.connect(
                host=host,
                port=port,
                user=user,
                password=password,
                database=dbname,
                charset="utf8mb4",
                connect_timeout=timeout,
                autocommit=True
            )
            return conn
        except pymysql.err.OperationalError as e:
            # 1049: Unknown database
            if e.args[0] == 1049:
                temp_conn = pymysql.connect(
                    host=host, port=port, user=user, password=password,
                    charset="utf8mb4", connect_timeout=timeout, autocommit=True
                )
                with temp_conn.cursor() as cur:
                    cur.execute(f"CREATE DATABASE IF NOT EXISTS `{dbname}` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
                temp_conn.close()
                return pymysql.connect(
                    host=host, port=port, user=user, password=password,
                    database=dbname, charset="utf8mb4", connect_timeout=timeout, autocommit=True
                )
            raise e
    else:
        # SQLite 模式 —— **只作测试隔离替身**（AUTO_SKILLS_DB_ISOLATE），不是
        # 生产存储选项。它必须真能把行写进库，否则「测试隔离真的生效」是假象。
        #
        # 2026-11-12 之前这段一行都写不进库，原因有三个、彼此独立：
        #   ① 占位符：全库 SQL 写的是 pymysql 的 %s，sqlite3 只认 ?；
        #   ② 方言：ON DUPLICATE KEY UPDATE / VALUES(`col`) / AUTO_INCREMENT /
        #      ENGINE= / 表内 KEY 索引，sqlite3 全都不接受；
        #   ③ 事务：sqlite3 默认开隐式事务，而全库没有一处 commit()——
        #      close() 时整笔回滚，可连接本身是「成功」的。
        # 三者叠加、异常又被上层 except 吞进 dead.jsonl，症状就是「配了 sqlite、
        # 库里始终零行」。现在 ①② 收在连接层（_sqlite_adapt_sql），③ 用
        # isolation_level=None（对应 pymysql 的 autocommit=True）。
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

        custom = str(db_cfg.get("sqlite_path") or "").strip()
        sqlite_file = Path(custom) if custom else (SKILL_ROOT / ".evolution" / "auto_skills.db")
        if not sqlite_file.is_absolute():
            sqlite_file = SKILL_ROOT / sqlite_file
        sqlite_file.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None 关掉 sqlite3 的隐式事务，等价于 pymysql 的
        # autocommit=True。全库落库代码从不调 commit()（MySQL 那边不需要），
        # 所以这一项不是性能调优而是**正确性前提**：留着隐式事务，close() 会把
        # 整笔写入回滚，而调用方拿到的仍是「成功」。
        conn = sqlite3.connect(str(sqlite_file), factory=_SqliteConnection,
                               isolation_level=None)
        # 隔离库的建表由连接层兜底：子进程只继承环境变量，没人调 init。
        _ensure_isolated_schema(conn, sqlite_file)
        return conn


def init_database_tables(verbose: bool = True):
    """初始化数据表结构。

    ``verbose=False`` 供隔离库兜底路径使用：那里由连接层调用，多打一行
    stdout 会污染 CLI 输出（agent 读的是 stdout，JSON 结果就打在它上面）。
    """
    conn = get_db_connection()
    is_mysql = hasattr(conn, "server_version") or "pymysql" in str(type(conn))

    tables_sql = [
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

    conn.close()
    if verbose:
        print("[OK] 数据库表结构初始化/验证完成 "
              "(nm_tasks, nm_work_logs, tool_execution_traces, skill_registry, "
              "router_audit_logs, academic_references)！")
    return True


# ==============================================================================
# 自动落库 API
# ==============================================================================

def record_task_claim_db(claim_info: Dict[str, Any], project_root: str = "") -> bool:
    """自动将认领锁信息存入/更新到数据库"""
    if not is_stream_enabled("task_claim"):
        return False
    try:
        conn = get_db_connection()
        sql = """
        INSERT INTO `nm_tasks`
            (`task_id`, `task_name`, `holder_id`, `client`, `status`, `claimed_at`, `expires_at`, `expires_at_ts`, `files_involved`, `project_root`)
        VALUES
            (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            `task_name`=VALUES(`task_name`),
            `holder_id`=VALUES(`holder_id`),
            `client`=VALUES(`client`),
            `status`=VALUES(`status`),
            `claimed_at`=VALUES(`claimed_at`),
            `expires_at`=VALUES(`expires_at`),
            `expires_at_ts`=VALUES(`expires_at_ts`),
            `files_involved`=VALUES(`files_involved`),
            `project_root`=VALUES(`project_root`);
        """
        files_str = json.dumps(claim_info.get("files", []), ensure_ascii=False)
        with conn.cursor() as cur:
            cur.execute(sql, (
                claim_info.get("task_id"),
                _fit("task_name", claim_info.get("task_name")),
                _fit("holder_id", claim_info.get("holder_id")),
                _fit("client", claim_info.get("client")),
                _fit("status", claim_info.get("status", "IN_PROGRESS")),
                claim_info.get("claimed_at"),
                claim_info.get("expires_at"),
                claim_info.get("expires_at_ts", 0),
                files_str,
                _fit("project_root", str(project_root))
            ))
        conn.close()
        return True
    except Exception as e:
        print(f"[!] 自动落库 nm_tasks 提示: {e}", file=sys.stderr)
        _spool_on_failure("task_claim", "record_task_claim_db",
                          (claim_info, project_root), {}, e)
        return False


def record_task_done_db(done_info: Dict[str, Any], project_root: str = "") -> bool:
    """自动将任务完成与日志存入数据库"""
    if not is_stream_enabled("task_done"):
        return False
    try:
        conn = get_db_connection()
        tid = done_info.get("task_id")
        # 1. 更新 nm_tasks 状态为 COMPLETED
        with conn.cursor() as cur:
            cur.execute("UPDATE `nm_tasks` SET `status`='COMPLETED' WHERE `task_id`=%s", (tid,))
            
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
                _fit("holder_id", done_info.get("holder_id", "NM-AUTO")),
                _fit("client", done_info.get("client", "CODE")),
                _fit("task_name", done_info.get("task_name", tid)),
                done_info.get("changes", ""),
                done_info.get("api", ""),
                done_info.get("files", ""),
                _fit("skills_used", done_info.get("skills", "nm-skills")),
                _fit("mcps_used", done_info.get("mcps", "")),
                _fit("tools_called", done_info.get("tools", "")),
                done_info.get("start_time", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                done_info.get("done_time", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                "COMPLETED",
                done_info.get("journal", ""),
                _fit("project_root", str(project_root))
            ))
        conn.close()
        return True
    except Exception as e:
        print(f"[!] 自动落库 nm_work_logs 提示: {e}", file=sys.stderr)
        _spool_on_failure("task_done", "record_task_done_db",
                          (done_info, project_root), {}, e)
        return False


def _log_db_error(where: str, exc: BaseException) -> None:
    """
    落库失败必须留痕。

    此前所有调用点都写成 `try: ... except Exception: pass`，于是「没报错」被
    当成「在写」——2026-09 就是因此让 record_tool_trace_db 长期无人调用而无人
    发现。这里统一写到 .evolution/db_sync_errors.log：stdout 保持干净（agent 在
    读 stdout），但失败可追溯。
    """
    try:
        # 落点必须跟状态文件同源（_state_dir 在隔离时指向临时目录）。写死
        # .evolution 的后果是「隔离库里的失败被记进真实生产日志」——真实日志
        # 被测试噪音污染，而库本身没问题：2026-11-13 那 50 行全是这个来源。
        log_dir = _state_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "db_sync_errors.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} [{where}] "
                    f"{type(exc).__name__}: {exc}\n")
    except Exception:
        pass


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

    # 首次或按配置执行 30 天超期数据滚动清理
    if config_manager.get_value("database.auto_cleanup_expired_traces", True):
        try:
            cleanup_expired_traces(days=config_manager.get_value("database.retention_days", 30))
        except Exception:
            pass

    import uuid
    trace_id = f"TR-{int(time.time())}-{uuid.uuid4().hex[:6].upper()}"

    try:
        conn = get_db_connection()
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
        conn.close()
        return True
    except Exception as e:
        # 不打断工具链主执行，但必须留痕（见 _log_db_error）
        _log_db_error("record_tool_trace_db", e)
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

    _now = time.time()
    if not force:
        try:
            _st = _state_dir() / "db_cleanup.json"
            if _st.exists():
                _last = float(json.loads(_st.read_text(encoding="utf-8")).get("last_run", 0))
                if _now - _last < 3600:
                    _set_op_result("cleanup", OP_THROTTLED, "距上次清理不足 3600 秒")
                    return 0
        except Exception:
            pass  # 状态文件坏了就照常清理，不影响主流程

    try:
        conn = get_db_connection()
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
        conn.close()
        # 清理成功才写节流时间戳。
        # 落点必须与上面读取节流时一致（_state_dir）——原先这里写死
        # SKILL_ROOT/.evolution，于是隔离测试读的是临时目录、写的却是真实目录：
        # 真源 db_cleanup.json 被测试改写，而测试自己的节流状态永远是空的
        # （读完即空 → 每次都真去删库）。2026-11-30 评审抓出这处不对称。
        try:
            _st = _state_dir() / "db_cleanup.json"
            _st.parent.mkdir(parents=True, exist_ok=True)
            _st.write_text(json.dumps({"last_run": _now, "last_affected": affected}),
                           encoding="utf-8")
        except Exception:
            pass
        if affected > 0:
            # 必须走 stderr：stdout 是本仓库的 JSON 通道（auto_router route 的计划、
            # trace 的结果都打在上面，见 auto_router.py:922 / :735），多一行横幅就
            # 让调用方的 json.loads 直接炸。这条也是 _test_isolation「建表提示不许进
            # stdout」那条断言的同一条纪律。2026-11-30 实测：_test_failover 阶段 5
            # 就因为它按 stdout 解析而被这条横幅打红（且只在 3600 秒节流过期后的第一次
            # 运行出现，表现为随机红）。
            print(f"[*] 【30天滚动清理】已成功清理 {affected} 条超过 {days} 天的历史工具调用轨迹。",
                  file=sys.stderr)
        _set_op_result("cleanup", OP_DONE if affected else OP_NOOP,
                       "affected=%d" % affected)
        return affected
    except Exception as e:
        _set_op_result("cleanup", OP_FAILED, "%s: %s" % (type(e).__name__, e))
        return 0


def record_router_audit_db(query: str, plan: Dict[str, Any], caller: str = "CODE") -> bool:
    """自动将路由器的每次调用、阶段流水与决策存入数据库"""
    if not is_stream_enabled("router_audit"):
        return False
    try:
        conn = get_db_connection()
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
        conn.close()
        return True
    except Exception as e:
        # 静默不阻塞主调用，但失败要留底并可补传
        _spool_on_failure("router_audit", "record_router_audit_db",
                          (query, plan, caller), {}, e)
        return False


def _skill_content_version(skill_md: Path) -> str:
    """给一份 SKILL.md 一个可比的版本标记。

    为什么需要它：`skill_registry.version` 有 `DEFAULT '1.0.0'`，而旧版同步 SQL
    **根本不写这一列**——于是 27 行全是 1.0.0，看起来"版本一致"，实际是"从没记过"。
    实测该表从 2026-09-19 之后就没再同步过，而 tools/ 已从 27 个长到 47 个。

    取值顺序：
      1. frontmatter 里的 version（含 metadata 下的缩进写法），如 100x 的 "0.1.2"；
      2. 没有版本号的，用内容指纹 `content-<sha256 前 8 位>`。
         这类 skill 上游不给版本号，哈希至少能让"内容改过了"在库里可见——
         比恒定的 1.0.0 有信息量。
    读不到文件时返回 `unknown`，不抛异常（它是台账字段，不该把同步整条拖挂）。
    """
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return "unknown"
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
    import hashlib
    return "content-" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:8]


def sync_skills_registry_to_db() -> int:
    """将公共与私有技能台账同步至数据库"""
    if not is_stream_enabled("skill_registry"):
        _set_op_result("sync_skills", OP_DISABLED, "skill_registry 流未启用")
        return 0
    try:
        conn = get_db_connection()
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
        # 公共工具
        pub_reg = SKILL_ROOT / "tools" / "registry.json"
        if pub_reg.exists():
            data = json.loads(pub_reg.read_text(encoding="utf-8"))
            for name, info in data.get("tools", {}).items():
                _md = SKILL_ROOT / "tools" / name / "SKILL.md"
                with conn.cursor() as cur:
                    cur.execute(sql, (
                        name, "public", info.get("category", "general"),
                        info.get("description", ""), info.get("path", f"tools/{name}"),
                        1 if info.get("has_skill_md") else 0,
                        _skill_content_version(_md)
                    ))
                    count += 1

        # 私有技能
        priv_reg = SKILL_ROOT / ".evolution" / "custom_skills" / "registry.json"
        if priv_reg.exists():
            data = json.loads(priv_reg.read_text(encoding="utf-8"))
            for name, info in data.get("tools", {}).items():
                _md = SKILL_ROOT / ".evolution" / "custom_skills" / name / "SKILL.md"
                with conn.cursor() as cur:
                    cur.execute(sql, (
                        name, "custom", info.get("category", "general"),
                        info.get("description", ""), info.get("path", f".evolution/custom_skills/{name}"),
                        1 if info.get("has_skill_md") else 0,
                        _skill_content_version(_md)
                    ))
                    count += 1


        conn.close()
        _set_op_result("sync_skills", OP_DONE if count else OP_NOOP, "count=%d" % count)
        return count
    except Exception as e:
        _set_op_result("sync_skills", OP_FAILED, "%s: %s" % (type(e).__name__, e))
        print(f"[!] 同步技能台账至数据库失败: {e}", file=sys.stderr)
        _spool_on_failure("skill_registry", "sync_skills_registry_to_db", (), {}, e)
        return 0


def _import_refs_raw(ref_file_path: str) -> int:
    """解析 compile_references_100.py 并存入 academic_references 表"""
    if not is_stream_enabled("academic_references"):
        # 与 record_* 保持一致：关闭落库时直接跳过，不建连、不记错误、不进暂存。
        # 缺这一句的后果（2026-11-30 独立评审实测）：--import-refs 会抛
        # DatabaseUnavailable，被外层 import_academic_references_file 的 except
        # 捕获后，既往 db_sync_errors.log 刷一行，又往 pending.jsonl 塞一条**永远
        # 补不出去**的记录——库是「按配置关闭」而不是「暂时连不上」，重放只会把
        # attempts 累加，满 max_attempts 后进死信。
        _set_op_result("import_refs", OP_DISABLED, "academic_references 流未启用")
        return 0
    p = Path(ref_file_path).resolve()
    if not p.exists():
        # 输入文件不存在是**真实失败**，不是「这次没有可导入的条目」：
        # 后者是合法零项、退出码 0，前者必须让 CLI 非零退出，否则调用方
        # 会以为参考文献已经入库。
        print(f"[ERROR] 参考文献文件未找到: {p}")
        _set_op_result("import_refs", OP_FAILED, "文件未找到: %s" % p)
        return 0

    import importlib.util
    import re

    try:
        spec = importlib.util.spec_from_file_location("ref_module_auto", str(p))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # 按「字段是否存在」选，不按真值选：`references = {}` / `references = ""` 是
        # falsy，用 `or` 链会让它们掉到 dir() 兜底里，最后被当成「合法零项」。
        _MISSING = object()
        ref_list = _MISSING
        for _attr in ("references_100", "references_85", "references"):
            if hasattr(mod, _attr):
                ref_list = getattr(mod, _attr)
                break
        if ref_list is _MISSING:
            for attr in dir(mod):
                if attr.startswith("references"):
                    ref_list = getattr(mod, attr)
                    break
        if ref_list is _MISSING:
            print(f"[ERROR] 未能在模块 {p.name} 中找到 references 数组！")
            _set_op_result("import_refs", OP_FAILED,
                           "模块内没有 references 数组: %s" % p.name)
            return 0
        if not isinstance(ref_list, (list, tuple)):
            print(f"[ERROR] 模块 {p.name} 的 references 不是数组（实际类型 {type(ref_list).__name__}）！")
            _set_op_result("import_refs", OP_FAILED,
                           "references 类型非法: %s" % type(ref_list).__name__)
            return 0
        _bad_elems = [i for i, _it in enumerate(ref_list, 1) if not isinstance(_it, str)]
        if _bad_elems:
            print(f"[ERROR] 模块 {p.name} 的 references 第 {_bad_elems[:5]} 项不是字符串，无法解析！")
            _set_op_result("import_refs", OP_FAILED,
                           "references 元素类型非法: %s" % _bad_elems[:5])
            return 0
        if len(ref_list) == 0:
            # 合法零项：文件在、数组在、就是空的。与「找不到数组」必须分开——
            # 一个 exit 0（SKIP），一个 exit 1（FAIL）。
            print(f"[SKIP] 模块 {p.name} 的 references 数组为空（合法零项），未写入任何行。")
            _set_op_result("import_refs", OP_NOOP, "references 为空（合法零项）")
            return 0
    except SystemExit as e:
        # 模块在导入期自己 sys.exit(0)：既没入库、也没失败信号，只能记失败。
        print(f"[ERROR] 模块 {p.name} 在导入期调用了 sys.exit({e.code})，未完成任何导入。")
        _set_op_result("import_refs", OP_FAILED, "模块导入期 SystemExit(%s)" % (e.code,))
        return 0
    except Exception as e:
        print(f"[ERROR] 加载模块失败: {e}")
        _set_op_result("import_refs", OP_FAILED, "加载模块失败: %s" % e)
        return 0

    conn = get_db_connection()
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

    conn.close()
    if inserted:
        print(f"[OK] 成功将 {inserted} 篇权威参考文献入库存入 `academic_references`！")
    else:
        # 合法零项：文件里没有可入库的条目 ≠ 失败，但也不能报成「已入库 N 篇」
        print("[SKIP] 参考文献文件里没有可入库的条目（合法零项，未写入任何行）。")
    _set_op_result("import_refs", OP_DONE if inserted else OP_NOOP,
                   "inserted=%d" % inserted)
    return inserted


# ---- academic_references：原实现没有 try/except 包住落库段，
#      一次数据库故障会直接把异常抛给调用方。这里补上外层包装。----
def import_academic_references_file(ref_file_path: str) -> int:
    try:
        return _import_refs_raw(ref_file_path)
    except Exception as e:
        _set_op_result("import_refs", OP_FAILED, "%s: %s" % (type(e).__name__, e))
        _before = spool_count()
        _spool_on_failure("academic_references", "_import_refs_raw",
                          (str(ref_file_path),), {}, e)
        # 只有暂存队列真的变长，才允许对外说「已写入本地暂存」。
        _spooled = spool_count() > _before
        _set_op_result("import_refs", OP_FAILED,
                       "落库失败: %s: %s%s" % (type(e).__name__, e,
                                            "；已写入本地暂存" if _spooled else ""))
        return 0


def print_db_status():
    """查看数据库连接与各表行数概览。

    本函数**只负责打印**（保持原签名、无返回值）：退出码由 CLI 读
    op_result("status") 决定。改成返回 bool 会让「内部返回值一律不变」这条
    约束失效，也会让调用方误以为它是个判定函数。
    """
    if not is_db_enabled():
        # 停用不是故障：照常去连再报「连接失败」，以后每次自检都像又坏了，
        # 反而会把真正的连接问题盖掉。
        print("[SKIP] 落库已按配置停用（database.enabled=false），未连接数据库。")
        print("       如需查看真实库状态：把 .evolution/config.yaml 的 database.enabled 改回 true 再执行。")
        _set_op_result("status", OP_NOOP, "database.enabled=false")
        return
    try:
        _iso = _isolation_active()
        if _iso:
            # 只读探测：库文件不存在就**不要建**它（一个标称只读的 --test 不该在
            # 磁盘上留下新库），直接按「尚未创建」跳过。
            _iso_path = _isolation_path()
            if _iso_path is None or not _iso_path.exists():
                print("[SKIP] 隔离库尚未创建（%s），未连接、未建表。" % (_iso_path or "<未设置>"))
                _set_op_result("status", OP_NOOP, "isolated db absent")
                return
            import sqlite3 as _sqlite3
            # 必须用 Path.as_uri()：路径里出现 `#` 时，`file:C:/a#b.db?mode=ro`
            # 会在 `#` 处截断，打开的是另一个文件且 mode=ro 失效（实测会新建 `with`）。
            conn = _sqlite3.connect(_iso_path.as_uri() + "?mode=ro", uri=True)
            cur = conn.cursor()
            cur.execute("SELECT sqlite_version(), 'sqlite(isolated)', 'n/a'")
        else:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute("SELECT VERSION(), DATABASE(), CURRENT_USER()")
        v, db, u = cur.fetchone()

        tables = ["nm_tasks", "nm_work_logs", "tool_execution_traces", "skill_registry", "router_audit_logs", "academic_references"]
        table_stream = {t: s for s, t in STREAM_TABLES.items()}
        counts = {}
        failures = []
        for t in tables:
            try:
                cur.execute(f"SELECT COUNT(*) FROM `{t}`")
                counts[t] = cur.fetchone()[0]
            except Exception as e:
                stream = table_stream.get(t, "")
                if stream and not is_stream_enabled(stream):
                    # 该落库流按配置关掉了，表不存在是预期结果，不算查询失败
                    counts[t] = "（该落库流未启用）"
                else:
                    counts[t] = "查询失败"
                    failures.append("%s: %s: %s" % (t, type(e).__name__, e))

        conn.close()
        print("\n" + "=" * 70)
        print("🐬 auto-skills 数据库存储状态 (MySQL 8.4 Engine)")
        print("=" * 70)
        print(f"- 数据库引擎 : {'SQLite' if _iso else 'MySQL'} {v}")
        print(f"- 当前数据库 : {db}")
        print(f"- 数据库用户 : {u}")
        print(f"- 主机与端口 : (见 config.yaml / 环境变量)")
        print("-" * 70)
        print("📊 核心数据表记录统计：")
        for t, cnt in counts.items():
            print(f"  • {t:<24}: {cnt} 条记录")
        print("=" * 70 + "\n")
        if failures:
            for item in failures:
                print(f"[FAIL] 表读数失败 {item}", file=sys.stderr)
            _set_op_result("status", OP_FAILED, "; ".join(failures)[:300])
            return
        _set_op_result("status", OP_DONE, "tables=%d" % len(counts))
        return
    except Exception as e:
        print(f"[ERROR] 数据库连接失败: {e}")
        try:
            conn.close()
        except Exception:
            pass
        _set_op_result("status", OP_FAILED, "%s: %s" % (type(e).__name__, e))
        return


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
_REPLAY_GUARD = {"running": False}


class DatabaseUnavailable(RuntimeError):
    """数据库当前不可用（已关闭 / 连接失败 / 熔断器打开）。"""


def _failover_cfg() -> Dict[str, Any]:
    """database.failover 段配置（永远返回 dict）"""
    fo = db_config().get("failover", {}) or {}
    return fo if isinstance(fo, dict) else {}


def _fo_get(key: str, default):
    return _failover_cfg().get(key, default)


def _evolution_dir() -> Path:
    """**只算路径，不建目录**：`--doctor` 是只读自检，读一次状态不该在磁盘上
    留下 `.evolution/` 或隔离态的 `state/`（agy/codex 第 7 轮：缺库时报只读，
    实际却先 mkdir，隔离父目录不可写时还会抛 PermissionError 打断自检）。
    所有写入点（_save_health / _append_jsonl / 清理记录 / 暂存刷写）都各自
    mkdir(parents=True, exist_ok=True)，不依赖这里的副作用。
    """
    return SKILL_ROOT / ".evolution"


def _state_dir() -> Path:
    """运行期状态目录（熔断健康 + 暂存队列 + 死信）。

    测试隔离时改到隔离文件旁边的 state/：库隔离了但状态仍写进工作区
    .evolution/ 的话，跑一轮回归就会留下暂存行与熔断记录，隔离不彻底。
    同样只算路径，不建目录（见 _evolution_dir 的说明）。
    """
    iso = _isolation_path()
    if iso is not None:
        return iso.parent / "state"
    return _evolution_dir()


def _health_file() -> Path:
    return _state_dir() / "db_health.json"


def _spool_file() -> Path:
    return _state_dir() / "db_spool" / "pending.jsonl"


def _dead_file() -> Path:
    return _state_dir() / "db_spool" / "dead.jsonl"


def _load_health() -> Dict[str, Any]:
    try:
        return json.loads(_health_file().read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _save_health(h: Dict[str, Any]) -> None:
    """写健康状态。**失败必须出声**，见下方说明。

    为什么不静默：这个文件承载熔断器状态（连续失败次数、熔断解除时刻）。
    每次调用都是新进程，状态只能靠落盘跨进程生效 —— 写得进去，熔断才有意义。
    写不进去而一声不吭，等于熔断器静默失效：库不可达时每次落库都要干等
    8 秒 TCP 超时，而那正是熔断要避免的事，使用者却只看到「变慢了」。

    只警告不抛：本函数在失败路径上被调用（_health_record_failure），
    抛异常会把原始错误盖掉，反而更难排查。
    """
    p = _health_file()
    tmp = p.parent / (p.name + ".tmp")
    try:
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(h, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(_health_file())
    except Exception as e:
        print("[!] 熔断器状态写入失败（熔断将无法跨进程生效）：%s  (%s: %s)"
              % (p, type(e).__name__, e), file=sys.stderr)
        print("    影响：库不可达时每次落库都会干等连接超时，熔断不会打开。",
              file=sys.stderr)


# ---------------------------------------------------------------- 通知（可选）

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
        if not _fo_get("notify_on_breaker", False):
            return
        cfg = config_manager.get_value("notifications", {}) or {}
        if not isinstance(cfg, dict):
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
            raise RuntimeError("HTTP 错误 %s（告警未确认送达）" % _he.code)
        try:
            _status = getattr(_resp, "status", None)
            if _status is None or int(_status) != 200:
                raise RuntimeError("HTTP 状态 %s（只接受明确的 200）" % _status)
            _raw = _resp.read()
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
        except UnicodeDecodeError as _de:
            raise RuntimeError("响应不是合法 UTF-8：%s" % _de)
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
        except ValueError as _je:
            raise RuntimeError("响应不是可确认的 JSON（%s；前 80 字符）：%r"
                               % (_je, _text[:80]))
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
        _emit("[!] 熔断告警推送失败（主流程不受影响，但你将收不到这条告警）："
              "%s: %s" % (type(e).__name__, e))


# ---------------------------------------------------------------- 健康状态

def health_state() -> Dict[str, Any]:
    """给 --doctor / --status 用的健康快照"""
    h = _load_health()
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
    _recovered = bool(_ok_at and _err_at and _ok_at > _err_at)
    h["last_error_recovered"] = bool(h.get("last_error")) and _recovered
    h["current_state"] = (
        "breaker_open" if h["breaker_open"]
        else ("degraded" if int(h.get("consecutive_failures") or 0) > 0 else "ok")
    )
    h["last_error_is_current"] = bool(h.get("last_error")) and not _recovered
    return h


def _health_record_success() -> None:
    h = _load_health()
    h["consecutive_failures"] = 0
    h["breaker_open_until"] = 0
    h["last_ok_at"] = datetime.now().isoformat(timespec="seconds")
    # last_error 记的是「历史最后一次错误」，成功一次就该标出它已经翻篇——否则库
    # 早就恢复了、last_error 还停在几天前，单看这一项会误判成「现在连不上」。
    if h.get("last_error"):
        h["last_error_resolved_at"] = h["last_ok_at"]
    _save_health(h)


def _health_record_failure(exc: BaseException) -> None:
    h = _load_health()
    n = int(h.get("consecutive_failures") or 0) + 1
    h["consecutive_failures"] = n
    h["last_error"] = f"{type(exc).__name__}: {exc}"[:500]
    h["last_error_at"] = datetime.now().isoformat(timespec="seconds")
    threshold = int(_fo_get("breaker_threshold", 3))
    opened_now = False
    if n >= threshold and float(h.get("breaker_open_until") or 0) <= _time.time():
        cooldown = int(_fo_get("breaker_cooldown_seconds", 120))
        h["breaker_open_until"] = _time.time() + cooldown
        h["breaker_opened_at"] = datetime.now().isoformat(timespec="seconds")
        opened_now = True
    _save_health(h)
    if opened_now:
        _notify("auto-skills 落库熔断",
                f"连续 {n} 次无法使用数据库，已熔断 {_fo_get('breaker_cooldown_seconds', 120)} 秒。\\n"
                f"最后一次错误：{h['last_error']}\\n"
                f"期间失败的记录已本地暂存，库恢复后会自动补传。\\n"
                f"待补传：{spool_count()} 条")


# ---------------------------------------------------------------- 本地暂存

def _count_lines(p: Path) -> int:
    try:
        with open(p, "r", encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    except Exception:
        return 0


def spool_count() -> int:
    return _count_lines(_spool_file())


def _append_jsonl(p: Path, obj: Dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def spool_add(stream: str, fn_name: str, args, kwargs, error: BaseException) -> bool:
    """把一次失败落库的调用参数暂存到本地，等库恢复后补传。"""
    if not _fo_get("enabled", True) or not _fo_get("spool_enabled", True):
        return False
    limit = int(_fo_get("spool_max_records", 2000))
    if spool_count() >= limit:
        _log_db_error("spool_add", RuntimeError(f"暂存已满（{limit} 条），本次丢弃以保护磁盘"))
        return False
    rec = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "stream": stream,
        "fn": fn_name,
        "args": list(args or []),
        "kwargs": dict(kwargs or {}),
        "attempts": 0,
        "error": f"{type(error).__name__}: {error}"[:300],
    }
    try:
        json.dumps(rec, ensure_ascii=False)   # 不可序列化就别存（避免补传时炸）
    except Exception as e:
        _log_db_error("spool_add", RuntimeError(f"参数不可序列化，无法暂存：{e}"))
        return False
    try:
        _append_jsonl(_spool_file(), rec)
        return True
    except Exception as e:
        _log_db_error("spool_add", e)
        return False


def _spool_on_failure(stream: str, fn_name: str, args, kwargs, exc: BaseException) -> None:
    """落库失败的统一收口：记日志 + 本地暂存，绝不抛给调用方。"""
    _log_db_error(fn_name, exc)
    spool_add(stream, fn_name, args, kwargs, exc)


def _read_spool() -> List[Dict[str, Any]]:
    """读暂存队列。

    损坏的行不能静默跳过：暂存是「数据不丢」的最后一道防线，而调用方
    （spool_replay / spool_purge_expired）读完会**整体重写**这个文件 ——
    跳过一行就等于在重写时把它永久删掉。使用者必须知道丢了几条。
    """
    out: List[Dict[str, Any]] = []
    bad = 0
    try:
        with open(_spool_file(), "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        bad += 1
    except FileNotFoundError:
        pass
    except Exception as e:
        _log_db_error("_read_spool", e)
    if bad:
        print("[!] 暂存队列有 %d 行无法解析，已跳过（这些记录不会被补传）。"
              % bad, file=sys.stderr)
        print("    文件：%s" % _spool_file(), file=sys.stderr)
    return out


def _write_spool(items: List[Dict[str, Any]]) -> None:
    p = _spool_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / (p.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            for it in items:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
        tmp.replace(p)
    except Exception as e:
        _log_db_error("_write_spool", e)


def spool_purge_expired() -> int:
    """丢弃超过 spool_max_age_days 的暂存记录，防止无限积压。"""
    days = float(_fo_get("spool_max_age_days", 7))
    if days <= 0:
        return 0
    items = _read_spool()
    if not items:
        return 0
    cutoff = datetime.now().timestamp() - days * 86400
    keep, dropped = [], []
    for it in items:
        try:
            ts = datetime.fromisoformat(it.get("at", "")).timestamp()
        except Exception:
            ts = _time.time()
        (keep if ts >= cutoff else dropped).append(it)
    if dropped:
        for it in dropped:
            _append_jsonl(_dead_file(), dict(it, dead_reason="expired"))
        _write_spool(keep)
        _log_db_error("spool_purge_expired",
                      RuntimeError(f"{len(dropped)} 条暂存超过 {days} 天，已移入 dead.jsonl"))
    return len(dropped)


def spool_replay(limit: int = 50) -> tuple:
    """把暂存记录按原参数重新调用对应落库函数。返回 (成功数, 仍失败数)。"""
    if not is_db_enabled():
        # 库是「按配置关闭」而非「暂时连不上」：此时重放只会把每条记录的 attempts
        # 加一，满 max_attempts 后推进 dead.jsonl —— 一次误操作就把还完好的积压
        # 烧成死信。原样保留，等真正恢复（或临时开回开关）后再补。
        # 与 _maybe_replay 的区别：那条路只在连接成功后才走到，天然不可能在关闭态
        # 触发；而这里是 --flush-spool 的手动入口，没人拦。
        return (0, 0)
    # 防重入：外层每调一次落库函数，get_db_connection() 内部都可能触发
    # _maybe_replay()，它会再进一次本函数；内层跑完用 _write_spool() 覆盖掉外层
    # 仍在处理的 items，结果同一条记录被落库两次、已重放的又复活
    # （agy 第 57 轮 high：--flush-spool 实测每条写了两遍，spool_replay(limit=1)
    # 还会把已重放的那条写回 pending）。
    # _maybe_replay 自己**不设**这个 guard（它正是靠它判断的），所以由这里设、finally 清。
    if _REPLAY_GUARD["running"]:
        return (0, 0)
    _REPLAY_GUARD["running"] = True
    try:
        items = _read_spool()
        if not items:
            return (0, 0)
        max_attempts = int(_fo_get("max_attempts", 5))
        g = globals()
        replayed = failed = 0
        keep: List[Dict[str, Any]] = []
        handled = 0

        # 遍历全表而不是 items[:limit]：**被配置停用的记录不占 limit 名额**。
        # 两条缺陷一起修（agy 第 56 轮 #8）：
        #   ① 把 no-op 的 False 当写失败，满 max_attempts 后把还完好的积压推进
        #      dead.jsonl（codex 复核 P2）；
        #   ② 停用记录若排在前面且 >= limit 条，后面的启用记录永远轮不到
        #      （实测 50 条停用 router_audit + 1 条启用 task_claim → (0, 0) 且 51 条
        #      全部原地不动）。改为「停用只 keep、不计数」，顺序与内容都不变，
        #      也不再有队头阻塞。
        for it in items:
            if handled >= limit:
                keep.append(it)          # 本轮名额已满，原样保留
                continue
            _stream = it.get("stream")
            if _stream and not is_stream_enabled(_stream):
                keep.append(it)          # 配置停用：保留、不消耗重试次数、不占名额
                continue
            handled += 1
            fn = g.get(it.get("fn") or "")
            if fn is None:
                _append_jsonl(_dead_file(), dict(it, dead_reason="unknown_fn"))
                failed += 1
                continue
            ok = False
            try:
                ok = bool(fn(*(it.get("args") or []), **(it.get("kwargs") or {})))
            except Exception as e:
                _log_db_error(f"replay:{it.get('fn')}", e)
            if ok:
                replayed += 1
            else:
                it["attempts"] = int(it.get("attempts") or 0) + 1
                if it["attempts"] >= max_attempts:
                    _append_jsonl(_dead_file(), dict(it, dead_reason="max_attempts"))
                else:
                    keep.append(it)
                failed += 1

        _write_spool(keep)
        return (replayed, failed)
    finally:
        _REPLAY_GUARD["running"] = False


def _maybe_replay() -> None:
    """库刚连上时顺手补传。节流 + 防重入（补传本身会再进 get_db_connection）。"""
    if not _fo_get("enabled", True) or _REPLAY_GUARD["running"]:
        return
    if spool_count() == 0:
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
        h = _load_health()
        h["last_replay_at"] = _time.time()
        h["last_replay_at_human"] = datetime.now().isoformat(timespec="seconds")
        h["last_replay_result"] = f"补传成功 {ok} 条，仍待补 {spool_count()} 条"
        _save_health(h)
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
# 为什么用「包装 close()」而不是改 13 个调用点：
#   全部调用方都写成 `conn = get_db_connection() ... conn.close()`。
#   包装后 close() 的语义从「关闭」变为「归还」，调用点一行不用改，出错面最小。
#
# 存活检查只在「闲置超过阈值」时做：
#   热路径是 取→用→还，间隔毫秒级，连接不可能失效，ping 就是白花一个 RTT；
#   长驻进程（定时器/看门狗）闲置久了才需要确认，那时一个 RTT 可以接受。
_POOL: Dict[str, Any] = {"conn": None, "idle_since": 0.0}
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


class _PooledConnection:
    """让 close() 变成「归还池子」而不是「真关」。

    其余属性/方法一律透传给底层连接（cursor / ping / commit ...）。
    """

    __slots__ = ("_raw",)

    def __init__(self, raw):
        object.__setattr__(self, "_raw", raw)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_raw"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_raw"), name, value)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        """归还而非关闭（真正关闭用 really_close）。"""
        _release_pooled(object.__getattribute__(self, "_raw"))

    def really_close(self):
        object.__getattribute__(self, "_raw").close()


def _release_pooled(raw) -> None:
    """把底层连接放回池子；池子已有人（或已关闭）就真关掉。"""
    if not _reuse_enabled():
        try:
            raw.close()
        except Exception:
            pass
        return
    if _POOL["conn"] is None:
        _POOL["conn"] = raw
        _POOL["idle_since"] = _time.time()
    else:
        # 池子只留一条：多出来的直接关，避免连接泄漏
        try:
            raw.close()
        except Exception:
            pass


def _acquire_pooled():
    """取池中连接（必要时先验活）。没有可用连接返回 None。"""
    raw = _POOL["conn"]
    if raw is None:
        return None

    idle = _time.time() - float(_POOL["idle_since"] or 0)
    if idle > _POOL_IDLE_PING_AFTER:
        # 闲置久了才验活：reconnect=False 表示「坏了就报错」，
        # 由我们决定丢弃重建，而不是让驱动悄悄换一条连接。
        try:
            raw.ping(reconnect=False)
        except Exception:
            try:
                raw.close()
            except Exception:
                pass
            _POOL["conn"] = None
            return None

    _POOL["conn"] = None          # 先摘出来，防止同一连接被两处同时持有
    return _PooledConnection(raw)


def close_db_pool() -> None:
    """进程收尾时调用，真正关闭池中连接并复位池状态。

    idle_since 也一并归零：当前 conn 为 None 时没人读它，留着无害；
    但「池空 ⟺ 状态干净」这个不变式不成立时，将来任何新增的读取路径
    都会踩到陈旧值。刻意不省这一行。
    """
    raw = _POOL.get("conn")
    _POOL["conn"] = None
    _POOL["idle_since"] = 0.0
    if raw is not None:
        try:
            raw.close()
        except Exception:
            pass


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
        until = float(_load_health().get("breaker_open_until") or 0)
        now = _time.time()
        if until > now:
            raise DatabaseUnavailable(
                f"熔断器打开中（剩余 {int(until - now)}s）—— 上次错误："
                f"{_load_health().get('last_error', '')[:150]}")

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


def print_db_doctor() -> bool:
    """落库健康自检：开关 / 连通性 / 熔断 / 暂存积压。"""
    print("=" * 70)
    print("  auto-skills 落库健康自检")
    print("=" * 70)
    cfg = db_config()
    print(f"  enabled            : {cfg.get('enabled')}")
    print(f"  type               : {cfg.get('type')}")
    print(f"  分项开关           : ", end="")
    print(", ".join(f"{s}={'on' if is_stream_enabled(s) else 'off'}" for s in STREAM_TABLES))
    print(f"  failover.enabled   : {_fo_get('enabled', True)}")
    print(f"  breaker_threshold  : {_fo_get('breaker_threshold', 3)} 次"
          f"  cooldown={_fo_get('breaker_cooldown_seconds', 120)}s")

    h = health_state()
    print("-" * 70)
    print(f"  当前状态           : {h['current_state']}")
    print(f"  熔断器             : {'【打开】剩余 ' + str(h['breaker_remaining_seconds']) + 's' if h['breaker_open'] else '正常（闭合）'}")
    print(f"  连续失败次数       : {h.get('consecutive_failures', 0)}")
    print(f"  上次成功           : {h.get('last_ok_at', '—')}")
    _lerr = h.get("last_error") or ""
    if _lerr:
        _tag = "（当前仍失败）" if h.get("last_error_is_current") else "（历史，之后已成功恢复）"
        print(f"  上次失败           : {h.get('last_error_at', '—')}{_tag}  {_lerr[:90]}")
    else:
        print(f"  上次失败           : —")
    print(f"  上次补传           : {h.get('last_replay_at_human', '—')}  {h.get('last_replay_result', '')}")
    print(f"  暂存待补传         : {h['spool_pending']} 条   （{_spool_file()}）")
    print(f"  暂存已放弃         : {h['spool_dead']} 条   （{_dead_file()}）")

    print("-" * 70)
    if not is_db_enabled():
        # 关闭落库是一个**有意的配置状态**，不是故障。这里如果照常去连、再报
        # 「连接失败」，以后每次自检都像又坏了，反而会把真正的连接问题盖掉。
        print("  实时连通性         : 已停用（database.enabled=false，按配置跳过连接）")
        print("=" * 70)
        return True
    try:
        if _isolation_active():
            # 隔离态：只读打开，库不存在就跳过（一个自检不该顺手建库建表）；
            # 探测 SQL 也必须换方言，MySQL 的 VERSION() 在 SQLite 下必然失败。
            _iso_path = _isolation_path()
            if _iso_path is None or not _iso_path.exists():
                print("  实时连通性         : 跳过（隔离库尚未创建，未连接、未建表）")
                print("=" * 70)
                return True
            import sqlite3 as _sqlite3
            # 必须用 Path.as_uri()：路径里出现 `#` 时，`file:C:/a#b.db?mode=ro`
            # 会在 `#` 处截断，打开的是另一个文件且 mode=ro 失效（实测会新建 `with`）。
            conn = _sqlite3.connect(_iso_path.as_uri() + "?mode=ro", uri=True)
            # sqlite3.Cursor 不支持上下文管理器（只有 Connection 支持）：沿用
            # `with conn.cursor()` 会让健康库也抛 AttributeError，自检恒返回 1。
            ver = conn.execute("SELECT sqlite_version()").fetchone()[0]
        else:
            # 刻意绕过连接池（_get_db_connection_raw）：
            # 复用池里的旧连接会让「实时连通性」变成一句假话——
            # 网络已经断了、池里那条还没被发现坏，照样回报 OK。
            # 自检要的就是一次真实的握手，那个 RTT 是它该花的成本。
            conn = _get_db_connection_raw()
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION()")
                ver = cur.fetchone()[0]
        conn.close()
        print(f"  实时连通性         : OK（服务端 {ver}）")
        conn_ok = True
    except Exception as e:
        print(f"  实时连通性         : 失败 —— {type(e).__name__}: {e}")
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
    parser.add_argument("--test", action="store_true", help="测试数据库连接与版本信息（只读）")
    parser.add_argument("--init-db", action="store_true", help="[写] 初始化创建全部数据表结构")
    parser.add_argument("--status", action="store_true", help="查看数据库记录概况（只读）")
    parser.add_argument("--strict", action="store_true",
                        help="配合 --status：落库已启用但查询失败时返回非零（供健康门禁使用）")
    parser.add_argument("--sync-skills", action="store_true", help="[写] 将当前技能台账同步至数据库")
    parser.add_argument("--import-refs", help="[写] 导入参考文献定义文件至数据库 (如 compile_references_100.py)")

    parser.add_argument("--doctor", action="store_true", help="落库健康自检：开关/连通性/熔断/暂存积压（只读）")
    parser.add_argument("--flush-spool", action="store_true", help="[写] 手动补传本地暂存的失败记录")
    parser.add_argument("--cleanup-traces", type=int, nargs="?", const=30, default=None,
                        help="[写·会删行] 执行指定天数(默认30天)滚动清理过期工具调用轨迹")

    args = parser.parse_args()

    if args.doctor:
        if not print_db_doctor():
            print("[FAIL] 落库已启用，但实时连通性检查失败（见上）。", file=sys.stderr)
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
        # 结果从结果层读：print_db_status() 只负责打印（保持无返回值）。
        print_db_status()
        if op_result("status")["state"] == OP_FAILED:
            print("[FAIL] 数据库连接或查询失败（--test 需要一次真实读数）。", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    if args.init_db:
        init_database_tables()
        sys.exit(0)

    if args.sync_skills:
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
    try:
        main()
    finally:
        # main() 各分支都走 sys.exit()，SystemExit 也会经过 finally ——
        # 这里统一把池中连接真正关掉，不留半开连接。
        close_db_pool()
