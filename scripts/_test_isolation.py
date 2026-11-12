#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试隔离：把落库重定向到临时 SQLite，绝不写生产库。

为什么需要这个文件
==================
2026-11-12 实测：跑一轮回归会把探针行直接写进生产 auto_skills 库——库里已积
161 条自测轨迹，外加一条永不释放的 T-SMOKE 任务（id=80，state=IN_PROGRESS）。
不隔离的代价是每次回归都往生产库灌垃圾，且这些行混在真实业务数据里分不出来。

用法（必须在 import db_sync / 起子进程之前调用）：

    from _test_isolation import isolate_database
    isolate_database("smoke")      # 设置 AUTO_SKILLS_DB_ISOLATE
    # 此后本进程与它起的子进程，落库都写临时文件

机制在 db_sync.db_config()：读到 AUTO_SKILLS_DB_ISOLATE 就把配置覆写成
「sqlite + 该路径 + 六条流全开 + failover 关闭」。所以隔离不需要改任何配置文件，
进程结束（甚至崩溃）即自动失效。

刻意不做的事：不改 .evolution/config.yaml、不动 database.enabled 的生产值。
因测试崩掉而让生产落库静默停摆，比多几行探针数据糟得多。
"""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

ENV = "AUTO_SKILLS_DB_ISOLATE"

_state = {"dir": None, "path": None}


def isolate_database(tag: str = "test") -> Path:
    """把落库指向临时 SQLite 并返回该文件路径。重复调用幂等。"""
    if _state["path"] is not None:
        return _state["path"]

    d = Path(tempfile.mkdtemp(prefix="autoskills-db-%s-" % tag))
    p = d / "isolated.db"
    _state["dir"] = d
    _state["path"] = p
    os.environ[ENV] = str(p)
    atexit.register(cleanup)
    return p


def cleanup():
    """删除临时目录并清掉环境变量（atexit 自动执行，也可手动调）。"""
    d = _state["dir"]
    _state["dir"] = None
    _state["path"] = None
    os.environ.pop(ENV, None)
    if d is not None:
        shutil.rmtree(str(d), ignore_errors=True)


if __name__ == "__main__":
    # 自检：设完之后 db_sync 看到的配置必须指向临时文件，且生产配置未被修改
    import sys

    p = isolate_database("selfcheck")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import db_sync

    cfg = db_sync.db_config()
    print("isolated path :", p)
    print("db_config     :", cfg)
    print("is_db_enabled :", db_sync.is_db_enabled())
    ok = (
        str(cfg.get("sqlite_path")) == str(p)
        and cfg.get("type") == "sqlite"
        and db_sync.is_db_enabled()
        and db_sync.is_stream_enabled("tool_execution_traces")
    )
    print("\nRESULT: %s" % ("PASS" if ok else "FAIL"))
    sys.exit(0 if ok else 1)
