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
REGISTRY_ENV = "AUTO_SKILLS_REGISTRY_DIR"

_state = {"dir": None, "path": None}
_jstate = {"dir": None}
_rstate = {"dir": None}
_coord_env = {}


def git_fixture_diagnostic(result) -> str:
    """Report a local Git setup error without copying paths or arbitrary stderr."""
    text = result.stderr or ""
    if not result.returncode:
        return ""
    if "NtCreateDirectoryObject(" in text and "0xc0000022" in text.lower():
        return "[git_runtime_denied]"
    return f"Git fixture exit={result.returncode}"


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


def isolate_registry(tag: str = "test") -> Path:
    """把项目登记库指向临时目录并返回该目录。重复调用幂等。

    为什么它比前两者更要紧：登记库落在 `.evolution/registry/`，而 `.evolution/`
    是**要推到 GitHub 私有库**的。漏了隔离，一次回归就会给跨端共享的登记库灌进
    一个假项目（还带主机名与路径），别的机器拉到之后会把它当成真项目去接手。
    """
    if _rstate["dir"] is not None:
        return _rstate["dir"]

    d = Path(tempfile.mkdtemp(prefix="autoskills-registry-%s-" % tag))
    _rstate["dir"] = d
    os.environ[REGISTRY_ENV] = str(d)
    atexit.register(cleanup)
    return d


def isolate_coordination(tag: str = "test") -> None:
    """协调测试统一使用临时登记、任务库、日志和统计，关闭自动同步。"""
    for key in ("AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_SYNC_DISABLE"):
        _coord_env.setdefault(key, os.environ.get(key))
    isolate_registry(tag)
    db = isolate_database(tag)
    isolate_journal(tag)
    os.environ["AUTO_SKILLS_STATS_DIR"] = str(db.parent / "stats")
    os.environ["AUTO_SKILLS_SYNC_DISABLE"] = "1"


def make_directory_link(link: Path, target: Path, *, require_junction: bool = True) -> bool:
    """Windows 建真实 junction，POSIX 建相对 symlink。允许测试指定悬空目标与环。

    只关心链接语义的用例可传 require_junction=False，Windows 缺原生 API 时改建 symlink。
    """
    try:
        check_identity = target.exists()
        if os.name == "nt":
            import _winapi
            junction = getattr(_winapi, "CreateJunction", None)
            if junction is None:
                if require_junction:
                    return False
                link.symlink_to(os.path.abspath(target), target_is_directory=True)
                return link.is_symlink() and (not check_identity or link.samefile(target))
            # Windows 需要真实目标目录。悬空测试先临时创建，联接成功后移除空目录。
            # 自环需要在同一父目录建临时联接，再将联接改名。
            pending = link
            missing = not os.path.lexists(target)
            if missing:
                if not target.parent.resolve(strict=True).is_relative_to(Path(tempfile.gettempdir()).resolve()):
                    return False
                if link == target:
                    import uuid
                    pending = link.with_name(".loop-" + uuid.uuid4().hex)
                target.mkdir()
            try:
                junction(os.path.abspath(target), os.path.abspath(pending))
            finally:
                if missing:
                    target.rmdir()
            if pending != link:
                pending.rename(link)
            if link.is_symlink() or getattr(link.lstat(), "st_reparse_tag", None) != 0xA0000003:
                return False
        else:
            link.symlink_to(os.path.relpath(target, link.parent), target_is_directory=True)
            if not link.is_symlink():
                return False
        return not check_identity or link.samefile(target)
    except (OSError, NotImplementedError):
        return False


def remove_directory_link(link: Path) -> None:
    """只移除测试创建的链接本身，保留实际目标。"""
    if link.is_symlink():
        link.unlink()
    elif os.name == "nt" and os.path.lexists(link) and getattr(link.lstat(), "st_reparse_tag", 0) == 0xA0000003:
        link.rmdir()
    elif os.path.lexists(link):
        raise OSError("拒绝删除非目录链接")


def cleanup():
    """删除临时目录并清掉环境变量（atexit 自动执行，也可手动调）。"""
    d = _state["dir"]
    jd = _jstate["dir"]
    rd = _rstate["dir"]
    _state["dir"] = None
    _state["path"] = None
    _jstate["dir"] = None
    _rstate["dir"] = None
    os.environ.pop(ENV, None)
    os.environ.pop(JOURNAL_ENV, None)
    os.environ.pop(REGISTRY_ENV, None)
    for key, value in _coord_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    _coord_env.clear()
    for path in (d, jd, rd):
        if path is not None:
            shutil.rmtree(str(path), ignore_errors=True)


if __name__ == "__main__":
    # 自检两件事，缺一不可：
    #   [1] 落点：设完之后 db_sync / op_journal 看到的落点必须指向临时位置，
    #       且生产配置一个字节都没改；
    #   [2] 端到端：隔离库**真的收到了行**。
    #
    # 为什么 [2] 必须存在：2026-11-12 之前 sqlite 分支因三个独立原因（%s 占位符、
    # MySQL 方言、无 commit 导致 close 时回滚）一行都写不进，而"隔离配好了"看起来
    # 完全正常 —— 于是所有自称"已隔离、可放心跑"的测试其实什么都没验证，异常还被
    # 收进 dead.jsonl。隔离闸门自己必须证明它挡在了真东西前面。
    import sqlite3
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import db_sync
    import op_journal

    FAILS = []

    def ck(name, cond, detail=""):
        print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                               "" if cond else "   <- %s" % (detail,)))
        if not cond:
            FAILS.append(name)

    p = isolate_database("selfcheck")
    jd = isolate_journal("selfcheck")

    cfg = db_sync.db_config()
    print("isolated db path  :", p)
    print("isolated journal  :", op_journal.journal_dir())
    print("db_config         :", cfg)
    print("is_db_enabled     :", db_sync.is_db_enabled())

    print("\n[1] 落点")
    ck("db_config 指向临时 sqlite",
       str(cfg.get("sqlite_path")) == str(p) and cfg.get("type") == "sqlite")
    ck("隔离下库与流均开启（否则写不进去，[2] 会假绿）",
       # 流名是 STREAM_TABLES 的**键**（"tool_trace"），不是它映射到的表名
       # （"tool_execution_traces"）。原先传的是表名，streams.get() 取不到就按
       # 默认 True 返回，这条断言因此恒真、等于没测（2026-11-30 评审抓出）。
       db_sync.is_db_enabled() and db_sync.is_stream_enabled("tool_trace"))
    ck("日志落点指向临时目录", str(op_journal.journal_dir()) == str(jd))

    print("\n[1.5] 连接层兜底（子进程只继承环境变量、没人调 init 也不能缺表）")
    # 2026-11-13 修：兜底原先落在每个测试脚本自己调 init 上，而**子进程**拿不到
    # 「父进程调过 isolate_database」这件事，于是隔离库是空文件、router_audit /
    # tool_trace 两条流每次 no such table，异常被 except 吞掉、测试照绿。现在
    # schema 由连接层保证（db_sync._ensure_isolated_schema），这里守的就是它：
    # 一次 init 都不调，直接取连接，六张表必须已就位。
    _c = db_sync.get_db_connection()
    _c.close()
    _probe = sqlite3.connect(str(p))
    try:
        _have = {r[0] for r in _probe.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        _probe.close()
    ck("未调 init 也有六张表", set(db_sync._TABLE_NAMES) <= _have,
       "缺: %s" % (set(db_sync._TABLE_NAMES) - _have))
    # 建表提示不许进 stdout：stdout 是 agent 读的 JSON 通道（auto_router route
    # 的判定结果就打在上面），多一行就破坏解析。原来这里是一个恒真的占位
    # 断言（等于没测），改成真的拦截 stdout 看有没有混进去。
    import contextlib as _ctx
    import io as _io
    _so = _io.StringIO()
    with _ctx.redirect_stdout(_so):
        db_sync.init_database_tables(verbose=False)
    ck("verbose=False 时建表提示不进 stdout", _so.getvalue().strip() == "",
       "stdout=%r" % _so.getvalue()[:80])

    # 失败留痕同样必须隔离：_log_db_error 原先写死 .evolution，隔离库里的失败
    # 被记进真实日志，真实日志因此全是测试噪音（2026-11-13 的 50 行即此来源）。
    _real_log = Path(__file__).resolve().parent.parent / ".evolution" / "db_sync_errors.log"
    _mk = "isolation-selfcheck-probe"
    _before_real = _real_log.read_text(encoding="utf-8").count(_mk) if _real_log.exists() else 0
    db_sync._log_db_error(_mk, RuntimeError("private driver message"))
    _after_real = _real_log.read_text(encoding="utf-8").count(_mk) if _real_log.exists() else 0
    _iso_log = Path(db_sync._state_dir()) / "db_sync_errors.log"
    _diagnostic = _iso_log.read_text(encoding="utf-8") if _iso_log.exists() else ""
    ck("错误日志落在隔离目录且不记录驱动原文",
       _mk in _diagnostic and "private driver message" not in _diagnostic, str(_iso_log))
    ck("真实错误日志未被写入", _after_real == _before_real,
       "%d → %d 次" % (_before_real, _after_real))

    print("\n[2] 端到端写入（隔离库必须真的收到行）")
    ck("建表成功", db_sync.init_database_tables())

    claim = {
        "task_id": "ISO-SELFCHECK-1", "task_name": "selfcheck", "holder_id": "ME",
        "client": "CODE", "status": "IN_PROGRESS",
        "claimed_at": "2026-11-12 10:00:00", "expires_at": "2026-11-12 10:45:00",
        "expires_at_ts": 1762922700, "files": ["a.py"],
    }
    ck("流 task_claim 写入", db_sync.record_task_claim_db(claim, r"D:\selfcheck"))

    # upsert 语义：同一 task_id 再写一次，应当更新而不是新增一行
    claim2 = dict(claim, task_name="selfcheck-updated", holder_id="ME2")
    ck("流 task_claim 幂等 upsert", db_sync.record_task_claim_db(claim2, r"D:\selfcheck"))
    ck("流 task_done 写入",
       db_sync.record_task_done_db({"task_id": "ISO-SELFCHECK-1",
                                    "task_name": "selfcheck", "changes": "done"},
                                   r"D:\selfcheck"))
    ck("流 tool_trace 写入",
       db_sync.record_tool_trace_db("selfcheck-skill", "selfcheck-tool",
                                    task_id="ISO-SELFCHECK-1",
                                    output_summary="ok"))
    ck("流 router_audit 写入",
       db_sync.record_router_audit_db("selfcheck query",
                                      {"task_tier": "LIGHT", "pipeline": []}, "CODE"))
    ck("流 skill_registry 写入", db_sync.sync_skills_registry_to_db() > 0)

    ref_mod = p.parent / "refs_selfcheck.py"
    ref_mod.write_text(
        "references_100 = [\n"
        "    '[1] A. Author. Selfcheck title one. Journal, 2020.',\n"
        "    '[2] B. Author. Selfcheck title two. 2021.',\n"
        "]\n", encoding="utf-8")
    ck("流 academic_references 写入",
       db_sync.import_academic_references_file(str(ref_mod)) > 0)

    TABLES = ("nm_tasks", "nm_work_logs", "tool_execution_traces",
              "router_audit_logs", "skill_registry", "academic_references")
    conn = sqlite3.connect(str(p))
    counts = {}
    for t in TABLES:
        try:
            counts[t] = conn.execute("select count(*) from `%s`" % t).fetchone()[0]
        except Exception as e:
            counts[t] = "ERR %s: %s" % (type(e).__name__, e)
    conn.close()
    print("  row counts        :", counts)

    ck("六张表都建出来了且有行", all(isinstance(v, int) and v >= 1
                                     for v in counts.values()), counts)
    ck("upsert 未产生重复行（nm_tasks 恰 1 行）", counts.get("nm_tasks") == 1, counts)
    ck("没有死信（写失败会落进 dead.jsonl）",
       not (p.parent / "state" / "db_spool" / "dead.jsonl").exists())

    print("\nRESULT: %s" % ("PASS" if not FAILS else "FAIL %s" % FAILS))
    sys.exit(0 if not FAILS else 1)
