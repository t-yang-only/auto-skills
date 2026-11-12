#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试隔离：把「落库」与「操作日志」都重定向到临时目录，绝不写生产库/真实日志。

为什么需要这个文件
==================
2026-11-12 实测：跑一轮回归会把探针行直接写进生产 auto_skills 库——库里已积
161 条自测轨迹，外加一条永不释放的 T-SMOKE 任务（id=80，state=IN_PROGRESS）。
不隔离的代价是每次回归都往生产库灌垃圾，且这些行混在真实业务数据里分不出来。

同一天稍晚，同一个错误换了个地方复发：`_test_obsidian_import.py` 跑 5 次，
就往来要跨端同步的 `journal/ops-<主机>.jsonl` 写了 5 条假的 `skill.download`。
**凡是「测试会写到真实落点」的地方，都要有同一套隔离闸门**，所以本文件同时管两件事。

用法（必须在 import db_sync / op_journal / 起子进程之前调用）：

    from _test_isolation import isolate_database, isolate_journal
    isolate_database("smoke")      # 设置 AUTO_SKILLS_DB_ISOLATE
    isolate_journal("smoke")       # 设置 AUTO_SKILLS_JOURNAL_DIR
    # 此后本进程与它起的子进程，落库写临时 SQLite、日志写临时目录

机制分别是 db_sync.db_config() 与 op_journal.journal_dir()：读到环境变量就改指
临时位置。所以隔离不需要改任何配置文件，进程结束（甚至崩溃）即自动失效。

刻意不做的事：不改 .evolution/config.yaml、不动 database.enabled 的生产值。
因测试崩掉而让生产落库静默停摆，比多几行探针数据糟得多。
"""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

ENV = "AUTO_SKILLS_DB_ISOLATE"
JOURNAL_ENV = "AUTO_SKILLS_JOURNAL_DIR"

_state = {"dir": None, "path": None}
_jstate = {"dir": None}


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


def isolate_journal(tag: str = "test") -> Path:
    """把操作日志指向临时目录并返回该目录。重复调用幂等。"""
    if _jstate["dir"] is not None:
        return _jstate["dir"]

    d = Path(tempfile.mkdtemp(prefix="autoskills-journal-%s-" % tag))
    _jstate["dir"] = d
    os.environ[JOURNAL_ENV] = str(d)
    atexit.register(cleanup)
    return d


def cleanup():
    """删除临时目录并清掉环境变量（atexit 自动执行，也可手动调）。"""
    d = _state["dir"]
    jd = _jstate["dir"]
    _state["dir"] = None
    _state["path"] = None
    _jstate["dir"] = None
    os.environ.pop(ENV, None)
    os.environ.pop(JOURNAL_ENV, None)
    for path in (d, jd):
        if path is not None:
            shutil.rmtree(str(path), ignore_errors=True)


if __name__ == "__main__":
    # 自检：设完之后 db_sync / op_journal 看到的落点必须指向临时位置，且生产配置未被修改
    import sys

    p = isolate_database("selfcheck")
    jd = isolate_journal("selfcheck")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import db_sync
    import op_journal

    cfg = db_sync.db_config()
    print("isolated db path  :", p)
    print("isolated journal  :", op_journal.journal_dir())
    print("db_config         :", cfg)
    print("is_db_enabled     :", db_sync.is_db_enabled())
    ok = (
        str(cfg.get("sqlite_path")) == str(p)
        and cfg.get("type") == "sqlite"
        and db_sync.is_db_enabled()
        and db_sync.is_stream_enabled("tool_execution_traces")
        and str(op_journal.journal_dir()) == str(jd)
    )
    print("\nRESULT: %s" % ("PASS" if ok else "FAIL"))
    sys.exit(0 if ok else 1)
