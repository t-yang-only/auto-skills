#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""nm_register 全部子命令的冒烟测试 —— 最广也最快的一层回归守卫。

为什么需要
==========
其余测试各自盯着一个契约（互斥、并发、失败容错…），但没有一条覆盖
「每个子命令还能不能跑」。

2026-10-02 我改了 FileMutex、把落库移出临界区、改了 gc 的过期判据、
调了 claim/done 的结构 —— 这些改动横跨几乎所有子命令，而当时唯一的
验证是「跑一下看看吧」。这个文件把那次的临时检查固定下来。

它盯三件事，都是 agent 日常真正会踩的：
  1. **不能有裸 traceback**。子命令抛栈对使用者毫无帮助，等于没做错误处理。
  2. **退出码要能区分结果**。`check-file` 有冲突必须非零（否则调用方会
     以为可以安全编辑），无冲突必须为零。
  3. **正向路径要有可读的输出**，不能静默成功。

刻意不写死输出文案的全文，只断言「含某个关键标记」与「退出码」——
文案会改，行为契约不该跟着漂。
"""
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import time
import subprocess
import sys
import tempfile
from pathlib import Path

from _test_isolation import isolate_coordination

# 统一隔离所有旁路写入，子进程也继承禁用自动同步的配置。
isolate_coordination("cli-smoke")

SCRIPT = Path(__file__).resolve().parent / "nm_register.py"
PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           ("  —— " + str(detail)[:150]) if (detail and not ok) else ""))


def invoke(root, args, timeout=90, *, root_first=False):
    # 工作目录永远指向临时目录。即使 --root 出现回归，也不能污染当前项目。
    argv = [sys.executable, str(SCRIPT)]
    if args and not root_first:
        argv += [args[0], "--root", str(root), *args[1:]]
    else:
        argv += ["--root", str(root), *args]
    with tempfile.TemporaryDirectory() as cwd:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        if (Path(cwd) / "agent_word").exists():
            check("--root 指到错误工作目录", False, args[:1])
    return p


def run(root, args, timeout=90):
    p = invoke(root, args, timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def claim_json(root, tid, *more, root_first=False):
    args = ["claim", "--json", "--task", "任务|含表格字符", "--task-id", tid, *more]
    p = invoke(root, args, root_first=root_first)
    try:
        result = json.loads(p.stdout)
    except (ValueError, TypeError):
        result = {}
    check("claim --json 仅输出一份结果且退出码匹配",
          bool(result) and result.get("success") is (p.returncode == 0)
          and p.returncode in (0, 1) and "Traceback" not in p.stderr,
          "rc=%s" % p.returncode)
    return result


def check_read_only_views(root):
    """冷查询不能建台账。已有工作区也不应因查询创建临时锁或改写文件。"""
    queries = (["board"], ["whoami"], ["log", "--limit", "1"],
               ["check-file", "--files", "alpha.py"])
    for args in queries:
        fresh = root / args[0]
        fresh.mkdir()
        code, text = run(fresh, args)
        check(f"初次 {args[0]} 零写入", code == 0 and not list(fresh.iterdir()) and bool(text.strip()))
    missing = root / "typo"
    code, text = run(missing, queries[-1])
    check("项目路径不存在时无法确认，不创建误拼的目录",
          code == 4 and not missing.exists() and "可安全编辑" not in text)

    old = root / "legacy"
    agent = old / "agent_word"
    locks = agent / ".locks"
    locks.mkdir(parents=True)
    claim = {"holder_id": "OLD-001", "task_id": "LEGACY", "files": ["alpha.py"],
             "task_name": "旧任务", "expires_at_ts": time.time() + 1800}
    (locks / "task_LEGACY.json").write_text(json.dumps(claim), encoding="utf-8")
    (agent / "工作登记表.md").write_text("early-record\nlast-record\n", encoding="utf-8")
    board = agent / "任务认领表.md"
    board.write_text("stale-board", encoding="utf-8")

    def fingerprint():
        return {path.relative_to(old): (path.stat().st_mtime_ns, path.stat().st_ino,
                                        None if path.is_dir() else path.read_bytes())
                for path in old.rglob("*")}

    for phase in ("旧工作区", "已启用协调守卫"):
        before = fingerprint()
        for args, rc, marker in zip(queries, (0, 0, 0, 1),
                                    ("| LEGACY |", "[LEGACY]", "last-record", "LEGACY")):
            code, text = run(old, args)
            check(f"{phase} {args[0]} 读取实时状态且不写入",
                  code == rc and marker in text and "early-record" not in text and fingerprint() == before)
        previous = board.stat()
        code, text = run(old, ["board", "--refresh"])
        if phase == "旧工作区":
            check("显式刷新仅更新派生看板", code == 0 and "| LEGACY |" in text
                  and "| LEGACY |" in board.read_text(encoding="utf-8")
                  and not (agent / "工作日志.md").exists())
        else:
            check("相同看板显式刷新不会重写",
                  code == 0 and os.path.samestat(previous, board.stat())
                  and previous.st_mtime_ns == board.stat().st_mtime_ns)

    bad = root / "invalid" / "agent_word"
    bad.mkdir(parents=True)
    (bad / ".locks").write_text("placeholder", encoding="utf-8")
    code, text = run(bad.parent, queries[-1])
    check("锁路径被文件占用时仍返回无法确认且不改动占位内容",
          code == 4 and "可安全编辑" not in text
          and (bad / ".locks").read_text(encoding="utf-8") == "placeholder")
    for limit in ("0", "-1"):
        code, text = run(old, ["log", "--limit", limit])
        check(f"拒绝会意外显示全量登记的 --limit {limit}",
              code == 2 and "early-record" not in text and "last-record" not in text)


def check_expiry_views(root):
    """旧脚本会将显示截止时间向下截整分钟，实际租期以进程共同使用的时间戳为准。"""
    path = root / "agent_word" / ".locks" / "task_CLOCK.json"
    path.parent.mkdir(parents=True)
    ts = int(time.time()) + 1800.375
    stale = "1999-12-31 23:59:58"
    expected = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    data = {"task_id": "CLOCK", "task_name": "旧任务", "holder_id": "NM-OLD-100",
            "client": "OLD", "files": "legacy.py", "expires_at": stale, "expires_at_ts": ts,
            "lease_id": "fixture-clock-token"}
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    for args, code in ((["board"], 0), (["whoami"], 0), (["check-file", "--files", "legacy.py"], 1)):
        rc, text = run(root, args)
        check(f"{args[0]} 用本地时区展示真实截止时间且不改原锁",
              rc == code and expected in text and stale not in text and path.read_bytes() == before)
    for tid, more, status in (("CLOCK", ("--client", "OTHER"), "BLOCKED_BY_OTHER_AGENT"),
                              ("CLOCK", ("--client", "OLD"), "LEASE_REQUIRED"),
                              ("DIFFERENT", ("--files", "legacy.py"), "FILE_CONFLICT")):
        result = claim_json(root, tid, *more)
        message = result.get("message", "")
        check(f"认领受阻 {status} 给出同一份截止时间，不暴露持有者租约",
              result.get("status") == status and result.get("expires_at") == expected
              and result.get("expires_at_ts") == ts and expected in message and stale not in message
              and data["lease_id"] not in json.dumps(result) and path.read_bytes() == before)

    data["expires_at_ts"] = "not-a-timestamp"
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    for args, code in ((["board"], 0), (["whoami"], 0), (["check-file", "--files", "legacy.py"], 4)):
        rc, text = run(root, args)
        check(f"{args[0]} 坏时间戳不按过期显示，也不采信旧时间文本",
              rc == code and "无法确认" in text and "已超时" not in text
              and stale not in text and path.read_bytes() == before, f"rc={rc} {text[:100]}")
    environment = dict(os.environ, PYTHONUTF8="0")
    environment.pop("PYTHONIOENCODING", None)
    for encoding in ("utf-8", "gbk"):
        if encoding == "gbk":
            environment["PYTHONIOENCODING"] = encoding
        redirected = subprocess.run([sys.executable, str(SCRIPT), "check-file", "--files", "legacy.py"],
                                    cwd=root, env=environment, capture_output=True, timeout=90)
        check(f"重定向诊断信息时 stderr 使用 {encoding}", redirected.returncode == 4
              and "无法确认" in redirected.stderr.decode(encoding, errors="replace") and path.read_bytes() == before)
    machine = subprocess.run([sys.executable, str(SCRIPT), "claim", "--task", "异常时间",
                              "--task-id", "CLOCK", "--json"], cwd=root, env=environment,
                             capture_output=True, timeout=90)
    check("显式 GBK 不改变 JSON 的 UTF-8 输出", machine.returncode == 4
          and "无法确认" in machine.stdout.decode("utf-8", errors="replace") and path.read_bytes() == before)
    denied = invoke(root, ["claim", "--task", "异常时间", "--task-id", "CLOCK", "--json"])
    payload = json.loads(denied.stdout)
    check("坏时间戳导致无法确认，不会让 JSON 客户端误认租约失效",
          denied.returncode == 4 and payload.get("status") == "FILE_CONFLICT_UNCONFIRMED"
          and "expires_at" not in payload and "expires_at_ts" not in payload
          and path.read_bytes() == before)


def check_lifecycle(root):
    """新旧锁、任务重领、含竖线的单元格与可读时间都由真实 CLI 往返。"""
    tid = "T#REPEAT"
    d = root / "agent_word"
    reg = d / "工作登记表.md"
    lock = d / ".locks" / ("task_%s.json" % tid)
    first = claim_json(root, tid, "--files", "first.py", root_first=True)
    lease = first.get("lease_id")
    check("前置 --root + JSON 得到可用租约", bool(lease) and lock.is_file())
    if not lease or not lock.is_file():
        return

    def rows():
        return [x for x in reg.read_text(encoding="utf-8").splitlines() if "| %s |" % tid in x]

    before = lock.read_bytes()
    check("认领 JSON 同时提供本地显示时间和精确到期时间戳",
          first.get("expires_at_ts") == json.loads(before)["expires_at_ts"]
          and first.get("expires_at") == json.loads(before)["expires_at"])
    denied = claim_json(root, tid)
    check("同标签无标识不能抢走新锁", denied.get("status") == "LEASE_REQUIRED"
          and lease not in json.dumps(denied) and lock.read_bytes() == before)
    for action in ("renew", "done", "release"):
        args = [action, "--task-id", tid]
        if action == "done":
            args += ["--changes", "不应提交"]
        for trial in ([], ["--lease", "wrong"]):
            rc, out = run(root, args + trial)
            check("%s 拒绝%s标识且保留原锁" % (action, "错误" if trial else "缺失"),
                  rc == 1 and "Traceback" not in out and lease not in out
                  and lock.read_bytes() == before)
    second = claim_json(root, tid, "--lease", lease, "--ttl", "1")
    saved = json.loads(lock.read_text(encoding="utf-8"))
    check("有效续领复用租约、编号、原文件清单和原始认领时间，且不缩短租期",
          second.get("lease_id") == lease and second.get("agent_id") == first.get("agent_id")
          and saved["files"] == ["first.py"] and saved["claimed_at"] == json.loads(before)["claimed_at"]
          and saved["expires_at_ts"] >= json.loads(before)["expires_at_ts"])
    check("续领只维护一行", len(rows()) == 1 and "first.py" in rows()[0])
    rc, out = run(root, ["renew", "--task-id", tid, "--extend", "10", "--lease", lease])
    current = json.loads(lock.read_text(encoding="utf-8"))
    check("续期显示和时间戳一致", rc == 0 and current["expires_at_ts"] == saved["expires_at_ts"] + 600
          and current["expires_at"] == time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(current["expires_at_ts"])))

    rc, out = run(root, ["done", "--task-id", tid, "--changes", "第一轮|完成", "--lease", lease])
    history = rows()
    check("done 精确结束含转义竖线的任务并保留文件", rc == 0 and not lock.exists()
          and len(history) == 1 and r"任务\|含表格字符" in history[0] and r"第一轮\|完成" in history[0]
          and "first.py" in history[0] and history[0].endswith("| 已完成 |"))
    rc, out = run(root, ["done", "--task-id", tid, "--changes", "无效重放", "--lease", lease])
    check("回放 done 不改写历史", rc == 1 and history == rows())
    retry = claim_json(root, tid, "--files", "second.py")
    if not retry.get("lease_id"):
        check("同号再领新一轮", False)
        return
    takeover = claim_json(root, tid, "--force")
    new_lease = takeover.get("lease_id")
    check("同标签接管更换标识和编号", bool(new_lease)
          and new_lease not in (retry["lease_id"], lease)
          and takeover.get("agent_id") != retry.get("agent_id"))
    if not new_lease:
        return
    rc, out = run(root, ["renew", "--task-id", tid, "--lease", retry["lease_id"]])
    check("接管后旧标识失效", rc == 1 and "Traceback" not in out and lock.exists())
    rc, out = run(root, ["done", "--task-id", tid, "--changes", "第三轮", "--lease", new_lease])
    final = rows()
    check("重领与接管保留每一轮历史，完成只改末行",
          rc == 0 and len(final) == 3 and final[:1] == history and "接管" in final[1]
          and "第三轮" in final[-1] and "进行中" not in "".join(final))

    # 旧版锁确实没有 lease_id，已开始的项目无需伪造租约即可收尾。
    for action in ("done", "release"):
        old = claim_json(root, tid, "--files", "old.py")
        if not old.get("success"):
            check("旧锁装置可创建", False)
            return
        data = json.loads(lock.read_text(encoding="utf-8"))
        data.pop("lease_id")
        lock.write_text(json.dumps(data), encoding="utf-8")
        rc, _ = run(root, ["renew", "--task-id", tid])
        check("旧版无标识锁仍能续期", rc == 0 and lock.exists())
        args = [action, "--task-id", tid]
        if action == "done":
            args.extend(["--changes", "旧任务收尾"])
        rc, out = run(root, args)
        check("旧版无标识锁仍能 %s" % action, rc == 0 and not lock.exists() and "Traceback" not in out)

    # 不让疑似文件名的异常入参或损坏的锁产生假成功。
    rc, out = run(root, ["claim", "--task-id", "not/a-task", "--task", "无效标识"])
    check("任务编号不是路径", rc != 0 and "Traceback" not in out)
    rc, out = run(root, ["check-file", "--files", " , "])
    check("空清单不承诺安全编辑", rc != 0 and "可安全编辑" not in out)
    lock.write_text("{", encoding="utf-8")
    rc, out = run(root, ["check-file", "--files", "first.py"])
    check("锁无法确认时返回 4 并保留原文件", rc == 4 and "可安全编辑" not in out
          and lock.read_text(encoding="utf-8") == "{")
    lock.unlink()


def check_invalid_roots(root, env):
    """拼错项目路径时，直接脚本和路由入口都必须在台账、数据库和同步前拒绝。"""
    occupied = root / "file"
    occupied.write_bytes(b"preserve")
    env = dict(env, HOME=str(root), USERPROFILE=str(root),
               GIT_TRACE2_EVENT=(root / "git-trace.json").as_posix())
    cases = [
        ("claim", "--json", "--task-id", "typo", "--task", "测试"),
        ("check-file", "--files", "a.py"),
        ("renew", "--task-id", "typo"), ("release", "--task-id", "typo"),
        ("done", "--task-id", "typo", "--changes", "测试"), ("gc",),
        ("board", "--refresh"), ("whoami",), ("log",),
    ]

    def fingerprint():
        return {p.relative_to(root): (p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_size)
                for p in root.rglob("*")}

    for script in ("nm_register.py", "auto_router.py"):
        for i, args in enumerate(cases):
            missing = f"missing-{script}-{i}/nested"
            for value in ((missing, "file", "") if i < 2 else (missing,)):
                argv = [*args, "--root", value]
                if script == "nm_register.py" and value == "file":
                    argv = ["--root", value, *args]
                before = fingerprint()
                result = subprocess.run(
                    [sys.executable, "-B", str(root / "scripts" / script), *argv],
                    cwd=root, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=90)
                ok = result.returncode == 4 and "--root" in result.stdout + result.stderr
                if args[0] == "claim":
                    try:
                        body = json.loads(result.stdout)
                    except ValueError:
                        body = {}
                    ok = (ok and body.get("success") is False and body.get("status") == "IO_ERROR"
                          and body.get("task_id") == "TYPO" and "lease_id" not in body)
                check(f"{script} {args[0]} 拒绝项目路径 {value!r} 且不写入",
                      ok and "Traceback" not in result.stderr and fingerprint() == before)


def check_copy_registration():
    """复现旧安装中副本继承外置数据库的情形。环境隔离始终生效。"""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        project = home / "project"
        project.mkdir()
        copy = home / ".codex" / "skills" / "auto-skills"
        scripts = copy / "scripts"
        scripts.mkdir(parents=True)
        for module in SCRIPT.parent.glob("*.py"):
            if not module.name.startswith("_test_"):
                shutil.copyfile(module, scripts / module.name)
        (copy / "SKILL.md").write_text("---\nname: auto-skills\n---\n", encoding="utf-8")
        (copy / "config").mkdir()
        legacy = home / "old.sqlite"
        vault = copy / ".evolution"
        base_config = {"is_configured": True, "database": {
            "enabled": True, "type": "sqlite", "sqlite_path": str(legacy)}}
        (copy / "config/config.yaml").write_text(json.dumps(base_config), encoding="utf-8")
        env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, AUTO_SKILLS_SYNC_DISABLE="1",
                   AUTO_SKILLS_DB_ISOLATE=str(legacy), AUTO_SKILLS_REGISTRY_DISABLE="0",
                   AUTO_SKILLS_REGISTRY_DIR=str(vault / "registry"),
                   AUTO_SKILLS_STATS_DIR=str(vault / "stats"), AUTO_SKILLS_JOURNAL_DIR=str(vault / "journal"))
        # 禁用自动同步会让真实引擎很快返回。另观察调用本身，以免误把受环境保护当作产品已跳过。
        observe = """
import runpy, sys
def watch(frame, event, arg):
    if event == "call" and frame.f_code.co_name in ("maybe_auto_sync", "auto_sync_private_evolution"):
        print("UNEXPECTED_SYNC", file=sys.stderr)
sys.path.insert(0, "scripts")
sys.setprofile(watch)
runpy.run_path(sys.argv.pop(1), run_name="__main__")
"""

        def action(entry, *args):
            return subprocess.run([sys.executable, "-B", "-c", observe, "scripts/" + entry + ".py",
                                   *args, "--root", str(project)], env=env, cwd=copy, timeout=90,
                                  capture_output=True, encoding="utf-8", errors="replace")

        def cycle(entry, close):
            claim = action(entry, "claim", "--json", "--task-id", "COPY", "--task", "副本登记")
            try:
                lease = json.loads(claim.stdout).get("lease_id")
            except ValueError:
                return False
            if not lease or claim.returncode:
                return False
            extra = ["--changes", "已测试"] if close == "done" else ["--reason", "交接"]
            finish = action(entry, close, "--lease", lease, "--task-id", "COPY", *extra)
            return (finish.returncode == 0 and "UNEXPECTED_SYNC" not in claim.stderr + finish.stderr
                    and not (project / "agent_word/.locks/task_COPY.json").exists()
                    and (project / "agent_word/工作登记表.md").is_file())

        check("未确认副本直调仅处理项目台账",
              cycle("nm_register", "done") and not vault.exists() and not legacy.exists())
        check("未确认副本经路由交接也不初始化私有区",
              cycle("auto_router", "release") and not vault.exists() and not legacy.exists())
        vault.mkdir(exist_ok=True)
        settings = vault / "config.yaml"
        settings.write_text("is_configured: true\n", encoding="utf-8")
        check("副本仍继承外置 SQLite 时不记录或调度同步",
              cycle("nm_register", "done") and not legacy.exists() and list(vault.iterdir()) == [settings])
        local = vault / "local.sqlite"
        env["AUTO_SKILLS_DB_ISOLATE"] = str(local)
        settings.write_text("is_configured: true\ndatabase: {enabled: true, type: sqlite, "
                            "sqlite_path: .evolution/local.sqlite}\n", encoding="utf-8")
        success = cycle("auto_router", "done")
        if importlib.util.find_spec("yaml"):
            check("已确认副本只做本地登记，仍不调度同步",
                  success and local.is_file() and not legacy.exists()
                  and any((vault / "registry").rglob("events-*.jsonl")))
        else:
            check("缺 YAML 依赖时副本只处理项目台账",
                  success and not local.exists() and not legacy.exists())


def _db_rows(database, sql, params):
    conn = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _check_lease_updates(project, database, cli):
    """通过真实 CLI 与隔离 SQLite 核对续期和释放，不能把过期状态留给旁路读者。"""
    tid = "MIRROR"
    path = project / "agent_word" / ".locks" / "task_MIRROR.json"
    sql = ("SELECT holder_id, claimed_at, expires_at, expires_at_ts, status "
           "FROM nm_tasks WHERE task_id=? AND project_root=?")
    params = (tid, str(project.resolve()))
    p = cli("claim", "--json", "--task-id", tid, "--task", "检查登记", "--files", "module.py")
    if p.returncode or not path.is_file():
        check("数据库镜像前置认领失败", False, p.returncode)
        return
    initial = json.loads(path.read_bytes())
    lease = json.loads(p.stdout)["lease_id"]
    renewed = cli("renew", "--task-id", tid, "--lease", lease, "--extend", "1")
    now = json.loads(path.read_bytes())
    expected = (initial["holder_id"], initial["claimed_at"], now["expires_at"], initial["expires_at_ts"] + 60)
    check("续期同步新的截止时间和原认领时间", renewed.returncode == 0
          and now["expires_at_ts"] == expected[3] and _db_rows(database, sql, params) == [(*expected, "IN_PROGRESS")])
    released = cli("release", "--task-id", tid, "--lease", lease)
    check("释放记录与本地解锁一致，保留该轮持有者和时间",
          released.returncode == 0 and not path.exists()
          and _db_rows(database, sql, params) == [(*expected, "RELEASED")])
    check("续期与释放数据库不含租约标识", lease.encode("ascii") not in database.read_bytes())


def _check_done_start_time(project, database, cli):
    """用真实隔离库验证历史锁，锁与登记行的取时在旧版可能相差一秒。"""
    agent = project / "agent_word"
    reg = agent / "工作登记表.md"
    claimed = "2025-04-03 02:01:00"
    entered = "2025-04-03 02:01:01"
    holder = "NM-LEGACY-007"
    for tid, stamp, owner, status, expected in (
            ("START-LOCK", claimed, holder, "进行中", claimed),
            ("START-ROW", None, holder, "进行中", entered),
            ("START-INVALID", "2025-02-30 00:00:00", holder, "进行中", entered),
            ("REISSUE-LOCK", claimed, holder, "进行中", claimed),
            ("REISSUE-ROW", None, holder, "进行中", entered),
            ("START-OTHER", None, "NM-LEGACY-008", "进行中", None),
            ("START-HISTORY", None, holder, "已完成", None),
            ("START-UNKNOWN", None, None, None, None)):
        data = {"task_id": tid, "task_name": "旧任务", "holder_id": holder, "client": "LEGACY",
                "files": [], "expires_at_ts": time.time() + 600}
        if stamp is not None:
            data["claimed_at"] = stamp
        lock = agent / ".locks" / f"task_{tid}.json"
        lock.write_text(json.dumps(data), encoding="utf-8-sig")
        if owner:
            row = (owner, tid, "LEGACY", "旧任务", "", "", "", "", "", "", entered, "", status)
            with reg.open("a", encoding="utf-8") as stream:
                stream.write("| " + " | ".join(row) + " |\n")
        lease_args = ()
        if tid.startswith("REISSUE-"):
            # 同一编号的别轮记录在后面。补发租约只能参照本轮仍在进行的那一行。
            with reg.open("a", encoding="utf-8") as stream:
                for who, task, state in (("NM-LEGACY-008", tid, "进行中"),
                                         (holder, tid + "-OTHER", "进行中"),
                                         (holder, tid, "已完成")):
                    other = (who, task, "LEGACY", "其他记录", "", "", "", "", "", "", claimed, "", state)
                    stream.write("| " + " | ".join(other) + " |\n")
            result = cli("claim", "--task-id", tid, "--task", "续领", "--client", "LEGACY", "--json")
            saved = json.loads(lock.read_bytes())
            db = _db_rows(database, "SELECT holder_id, claimed_at FROM nm_tasks WHERE task_id=?", (tid,))
            check(f"{tid} 补发租约不重置认领时间",
                  result.returncode == 0 and saved.get("lease_id") and saved.get("holder_id") == holder
                  and saved.get("claimed_at") == expected and db == [(holder, expected)])
            lease_args = ("--lease", saved.get("lease_id", ""))
        done = cli("done", "--task-id", tid, "--changes", "归档", *lease_args)
        rows = _db_rows(database, "SELECT start_time, done_time FROM nm_work_logs WHERE task_id=?", (tid,))
        check(f"{tid} 归档采用原始认领时间，未知时留空",
              done.returncode == 0 and not lock.exists() and len(rows) == 1
              and rows[0][0] == expected and rows[0][1] and rows[0][1] != expected, rows)


def check_package_mode():
    """仅 --help 不会触发延迟导入，须验证模块模式下真实认领和登记。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        copied = root / "scripts"
        copied.mkdir()
        for module in SCRIPT.parent.glob("*.py"):
            if not module.name.startswith("_test_"):
                shutil.copyfile(module, copied / module.name)
        (copied / "__init__.py").touch()
        project = root / "project"
        project.mkdir()
        env = dict(os.environ, AUTO_SKILLS_REGISTRY_DIR=str(root / "registry"),
                   AUTO_SKILLS_REGISTRY_DISABLE="0", AUTO_SKILLS_SYNC_DISABLE="1",
                   AUTO_SKILLS_STATS_DIR=str(root / "stats"),
                   AUTO_SKILLS_JOURNAL_DIR=str(root / "journal"),
                   AUTO_SKILLS_DB_ISOLATE=str(root / "probe.db"))
        env.pop("PYTHONPATH", None)
        check_invalid_roots(root, env)
        probe = ("import sys; sys.path.insert(0, 'scripts/../scripts'); "
                 "old = (list(sys.path), sys.stdout.encoding, sys.stderr.encoding); "
                 "import nm_register; "
                 "assert old == (sys.path, sys.stdout.encoding, sys.stderr.encoding)")
        imported = subprocess.run([sys.executable, "-B", "-c", probe], cwd=root,
                                  env=dict(env, PYTHONIOENCODING="gbk"), capture_output=True, timeout=30)
        check("顶层导入不重复添加同一脚本目录或修改输出编码",
              imported.returncode == 0 and not list(project.iterdir()))

        def cli(*args):
            return subprocess.run([sys.executable, "-B", "-m", "scripts.nm_register",
                                   *args, "--root", str(project)], cwd=root, env=env,
                                  capture_output=True, encoding="utf-8", errors="replace", timeout=90)

        p = cli("claim", "--json", "--task-id", "MODULE", "--task", "模块调用")
        try:
            result = json.loads(p.stdout)
        except ValueError:
            result = {}
        lease = result.get("lease_id")
        check("模块模式下认领返回 JSON 租约", p.returncode == 0 and bool(lease))
        if not lease:
            return
        end = cli("done", "--task-id", "MODULE", "--lease", lease, "--changes", "模块调用完成")
        events = [json.loads(line) for file in (root / "registry").rglob("events-*.jsonl")
                  for line in file.read_text(encoding="utf-8").splitlines() if line]
        check("模块入口的延迟导入可用，实际写入 claim 和 done",
              end.returncode == 0 and [event.get("stage") for event in events] == ["claim", "done"]
              and not (root / ".evolution" / "db_sync_errors.log").exists())
        written = b"\n".join(file.read_bytes() for file in root.rglob("*")
                             if file.is_file() and file.suffix in (".jsonl", ".md", ".db"))
        check("租约标识未出现在登记、统计或日志中",
              bool(events) and lease.encode("ascii") not in written and lease not in p.stderr + end.stderr)
        _check_done_start_time(project, root / "probe.db", cli)
        _check_lease_updates(project, root / "probe.db", cli)


def _skip_exit(reason):
    """前置条件缺失 → 判据未执行，三态退出。

    旧写法是 print 一行 [SKIP] + RESULT: SKIP + return 0：门禁把 rc=0
    读成「通过」，而实际上一条判据都没跑。现在默认 rc=3（NOT PASS），
    只有显式加 --allow-skip 才按放行处理。
    """
    print("\nRESULT: NOT PASS（判据未执行）")
    if "--allow-skip" in sys.argv:
        print("  [WARN] --allow-skip：按放行处理（%s）" % reason)
        return 0
    print("  NOT PASS: %s —— 判据未执行，不计入通过"
          "（确认本机确实无法满足可加 --allow-skip 放行）" % reason)
    return 3


def main():
    if not SCRIPT.exists():
        print("  [SKIP] 找不到 %s" % SCRIPT)
        return _skip_exit("找不到 %s" % SCRIPT)

    with tempfile.TemporaryDirectory() as tmp:
        # 每轮唯一：登记的锁是持久的，写死任务号会让「上轮失败 → 本轮必红」自我传染。
        tid = "T-SMOKE-%d" % os.getpid()
        # 装置：先认领一个任务，后续子命令才有东西可操作
        rc, out = run(tmp, ["claim", "--task-id", tid,
                            "--task", "冒烟测试用任务",
                            "--client", "S", "--files", "scripts/smoke_target.py"])
        check("装置：claim 成功（否则后续判据不具判别力）",
              rc == 0 and "认领成功" in out, "rc=%s" % rc)

        # 租约：claim 打印 `lease=<id>`，renew/release 必须把它传回去。
        # client 只是标签，不能证明持有权——不传就会被拒（这条守卫一度是红的：
        # 租约上线后用例仍按旧 CLI 调用，等于续约/释放两件事长期没被验证过）。
        _lm = re.search(r"lease=([0-9A-Za-z._\-]+)", out)
        lease = _lm.group(1) if _lm else ""
        check("claim 输出 lease_id（renew/release 依赖它）", bool(lease), out[-200:])

        cases = [
            # (名称, 参数, 期望rc, 必须出现的标记)
            ("board 能列出看板", ["board"], 0, "看板"),
            ("whoami 能报当前身份", ["whoami"], 0, "agent_word"),
            ("log 能列工作日志", ["log", "--limit", "5"], 0, "登记"),
            ("renew 能续租", ["renew", "--task-id", tid,
                             "--extend", "10", "--lease", lease], 0, "续期"),
            ("gc 能跑（无可清理时也要正常收尾）", ["gc"], 0, "僵尸锁"),
            ("check-file 检出已占用文件", ["check-file",
                                        "--files", "scripts/smoke_target.py"], 1, "冲突"),
            ("check-file 对空闲文件放行", ["check-file",
                                        "--files", "scripts/definitely_free.py"], 0, "检查通过"),
            ("release 能释放", ["release", "--task-id", tid,
                              "--lease", lease], 0, "释放"),
        ]

        for name, args, want_rc, marker in cases:
            rc, out = run(tmp, args)
            check(name, rc == want_rc and marker in out,
                  "rc=%s(期望%s) 含'%s'=%s" % (rc, want_rc, marker, marker in out))

            check("%s 不抛裸 traceback" % name,
                  "Traceback (most recent call last)" not in out,
                  out[-160:] if "Traceback" in out else "")

        # 重复操作：同一任务连释放两次，第二次应明确说「无活跃锁」而非报错
        rc, out = run(tmp, ["release", "--task-id", tid, "--lease", lease])
        check("重复释放给出明确提示（幂等、不崩）",
              rc == 0 and ("并无活跃锁" in out or "已释放" in out),
              "rc=%s %s" % (rc, out.strip()[:100]))

        # 无参数运行：应给帮助而不是静默退出或抛栈
        rc, out = run(tmp, [])
        check("无参数运行给出帮助（不静默、不抛栈）",
              "usage" in out.lower() and "Traceback" not in out,
              "rc=%s 输出长度=%d" % (rc, len(out)))

    with tempfile.TemporaryDirectory() as tmp:
        check_lifecycle(Path(tmp))

    with tempfile.TemporaryDirectory() as tmp:
        check_read_only_views(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        check_expiry_views(Path(tmp))

    check_package_mode()
    check_copy_registration()

    # ── CLI 契约：--help 必须可调用且**零副作用**（2026-10-02 新增） ──
    # 由来：审计 CLI 可调用性时用 `--help` 逐个探，结果
    # `pull_persona_traits.py` 把 `--help` 当成"知识库路径"参数、**真的跑了一次
    # 人格特性拉取并覆写缓存**；`hk_link_live.py` 也照跑了一次自检。
    # 「探索即执行」与此前修过的「写操作没有标记」是同一类问题：
    # 使用者（人或 agent）看一眼用法，不该产生任何后果。
    #
    # 判据必须锚**副作用**而不是 rc —— 只看 rc 的话，"跑了一遍还给 0" 会假绿。
    ROOT_HERE = Path(__file__).resolve().parent.parent
    WATCH = [ROOT_HERE / ".evolution" / "profile",
             ROOT_HERE / ".evolution"]

    def _snap():
        """快照「可能被副作用改到」的文件 → (路径, mtime_ns, size)。"""
        out = {}
        for d in WATCH:
            if not d.exists():
                continue
            for f in d.rglob("*"):
                if f.is_file():
                    try:
                        st = f.stat()
                        out[str(f)] = (st.st_mtime_ns, st.st_size)
                    except OSError:
                        pass
        return out

    import glob as _glob
    entries = []
    for _p in sorted(_glob.glob(str(ROOT_HERE / "scripts" / "*.py"))):
        _n = Path(_p).name
        if _n.startswith("_test_"):
            continue
        try:
            if "__main__" in Path(_p).read_text(encoding="utf-8"):
                entries.append(_p)
        except OSError:
            pass

    bad_rc, dirty = [], []
    sub_env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    for _p in entries:
        before = _snap()
        r = subprocess.run([sys.executable, _p, "--help"],
                           cwd=str(ROOT_HERE), env=sub_env,
                           capture_output=True, encoding="utf-8",
                           errors="replace", timeout=90)
        after = _snap()
        if r.returncode != 0:
            bad_rc.append("%s(rc=%s)" % (Path(_p).name, r.returncode))
        if before != after:
            changed = [Path(k).name for k in set(before) | set(after)
                       if before.get(k) != after.get(k)]
            dirty.append("%s→%s" % (Path(_p).name, changed[:3]))

    check("扫到了 CLI 入口（否则本条不具判别力）", len(entries) > 0,
          "扫到 %d 个" % len(entries))
    check("每个 CLI 入口 `--help` 都以 rc=0 退出", not bad_rc, bad_rc)
    check("每个 CLI 入口 `--help` 都**不产生副作用**（文件未被改写）",
          not dirty, dirty)

    # ── 通知契约：给人看的通知必须简洁（2026-10-02 新增） ──
    # 见 SKILL.md 7.4。通知是给人看的，混进机器细节的后果是"人干脆不读了"——
    # 那比不发还糟。判据锚**可见内容**（字符数/行数/不该出现的形态），
    # 不锚实现细节（改模板措辞不该让判据变红，超出长度才该）。
    import importlib.util as _ilu
    _np = None
    try:
        _spec = _ilu.spec_from_file_location(
            "_np_probe", str(ROOT_HERE / "scripts" / "notify_push.py"))
        _np = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_np)
    except Exception as e:
        check("能加载 notify_push（否则通知契约不具判别力）", False,
              "%s: %s" % (type(e).__name__, e))

    if _np is not None:
        _cap = {}
        # 拦下真正的发送，只看它**准备发什么**
        _np.broadcast_message = lambda title, desp, tags=None, target_channel=None: (
            _cap.update(t=title, d=desp) or {"ok": True})
        _np.notify_task_complete(
            task_name="契约探针",
            project_name="probe",
            summary="这是一段特意写得很长的说明文字，用来验证通知正文会被截断。" * 4,
            deliverables=["第一条交付物", "第二条交付物", "第三条不该出现"],
            git_commit="abcdef1234567890",
        )
        _d = _cap.get("d", "")
        check("通知正文 ≤280 字符（超了人就不读了）", len(_d) <= 280,
              "%d 字符" % len(_d))
        check("通知正文 ≤5 行", len(_d.splitlines()) <= 5,
              "%d 行" % len(_d.splitlines()))
        _bad = [k for k in ("## ", "**", "```", "自动化广播", "SUCCESS") if k in _d]
        check("通知正文不含重标题/加粗/代码块/固定签名/恒真状态行",
              not _bad, _bad)
        check("通知正文确实有内容（判据不恒绿）", len(_d.strip()) > 0,
              "%d 字符" % len(_d))

    print()
    total = len(PASS) + len(FAIL)
    print("RESULT: %s (%d/%d)" % ("ALL_PASS" if not FAIL else "HAS_FAIL",
                                  len(PASS), total))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
