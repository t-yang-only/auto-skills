#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_project_registry.py — 项目登记库回归（含「自动登记」这条最难测的路径）
================================================================================

为什么不能只测 `register_event` 本身
------------------------------------
用户要的是「**每次调用 auto-skills 就自动登记**」。这句话的质量全在「自动」两个字上：
函数自己有 26 项断言全绿，但只要 `auto_router` / `nm_register` 里那行钩子写错位置、
或钩子把 stdout 弄脏、或钩子抛异常把 claim 带崩，功能照样等于没有。
所以本用例的重点是**从真实 CLI 入口进去**，再从登记库里看到事件：

  T5/T6 走子进程跑 `nm_register.py claim/done` 与 `auto_router.py route`，
  断言事件真的落到登记库、且 route 的 stdout 仍然是一个可 `json.loads` 的 JSON 文档。

三条只有本用例才守得住的约束
----------------------------
1. **不污染真实登记库**（T13）。`.evolution/registry/` 是要推到 GitHub 私有库的，
   漏了隔离就等于给跨端共享的索引里塞一个假项目，别的机器会照它去接手。
   所以除了「临时目录里有」的正向断言，还要有「真实目录里没有」的**负向断言**。
2. **钩子失败不能带崩主流程**（T11）。登记是附赠品：claim 必须先成功。
3. **stdout 是契约**（T6）。`route` 的 stdout 被调用方 `json.loads`；登记钩子
   只要多 print 一行，调用方立刻崩，而本机看起来「一切正常」。

跑法
----
    python scripts/_test_project_registry.py          # 全绿 exit=0
    python scripts/_test_project_registry.py --keep   # 保留临时目录便于查看产物
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _test_isolation import (isolate_database, isolate_journal, isolate_registry,  # noqa: E402
                             make_directory_link, remove_directory_link)

PROBE = "registry-probe-%s" % uuid.uuid4().hex[:10]

FAILS = []
CHECKS = 0
SKIPS = []


def ck(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           "" if cond else ("   <- %s" % (detail,))))
    if not cond:
        FAILS.append(name)


def skip(name, detail=""):
    """前置条件缺失（本机无法建 junction），判据未执行——独立记账并进退出码。

    以前这行只 print 一行 [SKIP]，尾部仍报 RESULT: PASS + return 0，
    等于把「没测」算成「通过」。
    """
    SKIPS.append(name if not detail else "%s  -- %s" % (name, detail))
    print("  [SKIP] %s%s" % (name, ("  -- " + detail) if detail else ""))


def section(title):
    print("\n%s" % title)


def _isolated_installation(tmp):
    """在空白临时目录运行产品脚本，不读取本机已有的项目或配置。"""
    install = tmp / "installation"
    scripts = install / "scripts"
    scripts.mkdir(parents=True)
    for src in SCRIPT_DIR.glob("*.py"):
        if not src.name.startswith("_test") and ".private." not in src.name and not src.is_symlink():
            shutil.copyfile(src, scripts / src.name)
    shutil.copyfile(SKILL_ROOT / "SKILL.md", install / "SKILL.md")
    evo = install / ".evolution"
    evo.mkdir()
    (evo / "config.yaml").write_text(
        "is_configured: true\ndatabase:\n  enabled: false\nnotifications:\n  enabled: false\n",
        encoding="utf-8")
    return scripts


def _registry_snapshot(registry):
    return {path.relative_to(registry).as_posix(): path.read_bytes()
            for path in registry.rglob("*") if path.is_file()}


def _sub(args, cwd, env_extra=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable] + args, cwd=str(cwd), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=180,
    )


def _git(args, cwd):
    return subprocess.run(["git"] + args, cwd=str(cwd),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace", timeout=60)


def _parallel_registration(pr, tmp, scripts):
    base = tmp / "shared-worker-registry"
    barrier = tmp / "parallel-ready"
    barrier.mkdir()
    env = {pr.REGISTRY_DIR_ENV: str(base), pr.ROTATE_ENV: "1",
           "TMP": str(tmp), "TEMP": str(tmp), "TMPDIR": str(tmp)}
    code = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import project_registry as reg
reg.host_key = lambda: "parallel"
reg.now_iso = lambda: "2030-01-01T12:00:00+00:00"
worker, gate = int(sys.argv[2]), Path(sys.argv[3])
for n in range(6):
    (gate / f"{n}-{worker}").touch()
    until = time.monotonic() + 30
    while len(list(gate.glob(f"{n}-*"))) < 3:
        if time.monotonic() > until:
            raise TimeoutError("worker barrier")
        time.sleep(0.01)
    alias = f"资料-{worker}-{n}"
    result = reg.register_event("note", project={"remote_normalized": "example.invalid/shared",
                                "name": f"设计-{worker}-{n}"}, aliases=[alias],
                                note=f"{n} 记录-{worker} 🐍 \u2028 末尾", task=f"round-{n}")
    if not result:
        raise RuntimeError("shared registration")
if not reg.register_event("note", project={"name": f"分支-{worker}",
                          "remote_normalized": f"example.invalid/separate-{worker}"}, note="独立记录"):
    raise RuntimeError("independent registration")
"""
    def run(worker):
        # 不同宿主客户端可能给相同登记库指定不同的临时目录。
        isolated = tmp / ("client-%d" % worker)
        isolated.mkdir()
        proc_env = dict(env, TMP=str(isolated), TEMP=str(isolated), TMPDIR=str(isolated))
        return _sub(["-B", "-X", "utf8", "-c", code, str(scripts), str(worker), str(barrier)], tmp, proc_env)
    with ThreadPoolExecutor(max_workers=3) as pool:
        children = list(pool.map(run, range(3)))
    ck("三个独立解释器均按轮次完成，对不同 PID 的登记没有阻塞",
       all(p.returncode == 0 for p in children), [(p.returncode, p.stderr[-180:]) for p in children])
    if any(p.returncode for p in children):
        return
    with mock.patch.dict(os.environ, {pr.REGISTRY_DIR_ENV: str(base)}), \
            mock.patch.object(pr, "host_key", return_value="parallel"):
        pid, shard = pr.pid_of("git:example.invalid/shared")
        folder = pr.project_dir_of(pid, shard)
        data = pr._load_project_json(folder)
        expected_aliases = {f"资料-{i}-{n}" for i in range(3) for n in range(6)}
        dirs = {path.name for path in pr._all_project_dirs()}
        indexed = [row.get("pid") for row in pr._read_jsonl_index("projects-*.jsonl")]
        ck("不同临时目录的客户端并发登记，项目索引按四个独立 PID 各一行",
           len(dirs) == len(indexed) == 4 and set(indexed) == dirs,
           (len(dirs), len(indexed), len(set(indexed))))
        ck("快照保留全部并发别名和名称",
           len(data.get("names", [])) == 18 and expected_aliases <= set(data.get("aliases", [])))
        aliases = [r.get("alias") for r in pr._read_jsonl_index("aliases-*.jsonl")
                   if r.get("pid") == pid and str(r.get("alias", "")).startswith("资料-")]
        ck("每个别名在检索索引中恰好出现一次",
           len(aliases) == 18 and set(aliases) == expected_aliases)
        files = pr._event_files(folder)
        events = pr._events_of(folder, full=True)
        ck("同秒 17 次轮转按数字递增，未截断 UTF-8、表情和 Unicode 行隔符",
           len(files) == 18 and len(events) == 18
           and [r["task"] for r in events] == [f"round-{i}" for i in range(6) for _ in range(3)]
           and {r["note"] for r in events} == {
               f"{n} 记录-{i} 🐍 \u2028 末尾" for n in range(6) for i in range(3)})
        ck("分片和归档都是可单独解析的完整事件流",
           all(len(path.read_bytes().rstrip(b"\n").split(b"\n")) == 1
               and json.loads(path.read_bytes())["pid"] == pid for path in files))
        snapshot = folder / "project.json"
        previous = folder / "project.json.broken-parallel"
        host = base / "hosts/parallel.json"
        damaged = {snapshot: b"{", previous: b"keep previous", host: b"{host"}
        for path, raw in damaged.items():
            path.write_bytes(raw)
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in damaged}
        ok = pr.register_event("note", project={"remote_normalized": "example.invalid/shared",
                                                "name": "新增"}, aliases=["新增别名"], note="追加后")
        ck("坏快照和旧备份保留原内容与时间戳，事件流仍可追加",
           ok and len(pr._events_of(folder, full=True)) == 19
           and before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in damaged if p.exists()})


def _registration_guard_checks(pr, tmp):
    root = tmp / "lock-registry"
    root.mkdir()
    elsewhere = tmp / "unrelated-locks"
    elsewhere.mkdir()
    with mock.patch.dict(os.environ, {pr.REGISTRY_DIR_ENV: str(root)}):
        for path in (root / ".local", root / ".local/locks"):
            path.parent.mkdir(exist_ok=True)
            if not make_directory_link(path, elsewhere):
                skip("无法建立登记锁目录链接")
                continue
            try:
                denied = False
                try:
                    with pr._registry_lock():
                        pass
                except (ValueError, OSError):
                    denied = True
                ck("拒绝链接的登记锁目录 " + path.name, denied and not list(elsewhere.iterdir()))
            finally:
                remove_directory_link(path)

        target = root / "events"
        old = pr._lock_path(target)
        # 仅取得旧版兼容锁。新客户端须按同一超时预算退出并释放第一把锁。
        with old.open("a+b") as fh:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            busy = False
            try:
                with pr._FileLock(target, timeout=0.08):
                    pass
            except TimeoutError as exc:
                busy = str(tmp) not in str(exc)
            ck("旧版仍在写入时新版正常超时且不回显临时目录", busy)

        def acquire():
            with pr._FileLock(target, timeout=1):
                return True

        with ThreadPoolExecutor(max_workers=1) as workers:
            ck("旧锁等待超时后另一个线程可获取两级锁", workers.submit(acquire).result())
        guard = next((root / ".local/locks").glob("*.autoskills.guard"))
        held = guard.stat()
        same = pr._FileLock(target, timeout=0.1)
        with same:
            nested = False
            try:
                with same:
                    pass
            except TimeoutError:
                nested = True
        ck("重复进入同一把锁不会丢失句柄，空守卫保留在本机",
           nested and os.path.samestat(held, guard.stat()) and not guard.read_bytes())


def _stream_checks(pr, tmp, scripts):
    sandbox = tmp / "encoding-registry"
    with mock.patch.dict(os.environ, {pr.REGISTRY_DIR_ENV: str(sandbox)}):
        with mock.patch.object(pr, "is_enabled", return_value=True):
            assert pr.register_event("note", project={"name": "中文测试",
                                     "remote_normalized": "example.invalid/demo"}, note="记录")
    env = {pr.REGISTRY_DIR_ENV: str(sandbox), "PYTHONIOENCODING": "ascii:replace"}
    before = _registry_snapshot(sandbox)
    snippet = """
import sys, importlib
prefix = sys.argv[1]
if not prefix:
    sys.path.insert(0, "scripts")
def settings():
    return [(s.encoding, s.errors) for s in (sys.stdout, sys.stderr)], list(sys.path)
old=settings()
for name in sys.argv[2:]:
    importlib.import_module(prefix+name)
    if settings()!=old:
        raise RuntimeError(name)
"""
    names = ["project_registry", "op_journal", "notify_push", "private_repo", "sync_evolution",
             "git_push_notify", "agent_memory", "init_evolution_vault", "pull_persona_traits",
             "obsidian_bridge"]
    if (scripts / "vector_store.py").is_file():
        names.insert(0, "vector_store")
    for prefix, mode in (("scripts.", "包"), ("", "直接")):
        probe = _sub(["-B", "-c", snippet, prefix, *names], scripts.parent, env)
        ck(mode + "导入不改变宿主的标准流编码、错误处理或搜索路径",
           probe.returncode == 0 and not probe.stdout and not probe.stderr, probe.stderr[-150:])
    cmd = [str(scripts / "project_registry.py"), "list"]
    plain = _sub(cmd, scripts.parent, env)
    encoded = _sub(cmd + ["--json"], scripts.parent, env)
    ck("普通 CLI 保留指定文本编码，JSON 输出始终 UTF-8",
       plain.returncode == encoded.returncode == 0 and plain.stdout.isascii()
       and "中文测试" in encoded.stdout and json.loads(encoded.stdout)[0]["name"] == "中文测试"
       and before == _registry_snapshot(sandbox))


def _rebuild_recovery(pr, tmp):
    root = tmp / "repair-sandbox"
    recovery = root / ".local/recovery"
    marker = "MALFORMED_PRIVATE_TEXT"
    raw = (marker + " 原损坏内容").encode("utf-8") + b"\xff"
    def cli(*args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr.main(["rebuild", *args])
        report = json.loads(out.getvalue())
        assert {"projects", "hosts", "scrubbed_events", "scrub_failed",
                "recovered_snapshots", "failed"} <= set(report)
        assert not any(item in out.getvalue() + err.getvalue() for item in (marker, str(root), root.name))
        return code, report

    with mock.patch.dict(os.environ, {pr.REGISTRY_DIR_ENV: str(root)}), \
            mock.patch.object(pr, "host_key", return_value="repair"):
        project = {"name": "原项目", "remote_normalized": "example.invalid/repair"}
        assert pr.register_event("note", project=project, note="恢复事件", aliases=["主别名"])
        folder = pr._all_project_dirs()[0]
        index = root / "index"
        before_index = _registry_snapshot(index)
        snap = folder / "project.json"
        snap.write_bytes(raw)
        adjacent = tmp / "linked-snapshot"
        os.link(snap, adjacent)
        code, result = cli()
        ck("损坏原件有额外硬链接时拒绝恢复，也不生成备份",
           code == 1 and result["failed"] and adjacent.read_bytes() == raw
           and snap.read_bytes() == raw and not recovery.exists())
        adjacent.unlink()
        elsewhere = tmp / "unrelated"
        elsewhere.mkdir()
        recovery.parent.mkdir(exist_ok=True)
        if make_directory_link(recovery, elsewhere):
            try:
                code, result = cli()
                ck("恢复目录异常链接不写入链接目标",
                   code == 1 and result["failed"] and snap.read_bytes() == raw
                   and not list(elsewhere.iterdir()))
            finally:
                remove_directory_link(recovery)
        else:
            skip("恢复目录异常链接", "本机无法建立真实目录链接")
        with mock.patch.object(pr, "_install_bytes_once", side_effect=PermissionError(str(root))):
            code, result = cli()
        ck("备份无法写入时保留损坏原件、正常索引和其他旧文件",
           code == 1 and result["failed"] and snap.read_bytes() == raw
           and not list(recovery.iterdir()) and before_index == _registry_snapshot(index))
        write = pr._atomic_write
        def fail_once(path, text):
            return False if path == snap else write(path, text)
        with mock.patch.object(pr, "_atomic_write", side_effect=fail_once):
            code, result = cli()
        copies = list(recovery.glob("*.json"))
        ck("备份后替换失败可重试，返回非零，原件未截断",
           code == 1 and result["failed"] and snap.read_bytes() == raw
           and len(copies) == 1 and copies[0].read_bytes() == raw)
        code, result = cli()
        ck("仅显式 rebuild 按事件恢复，重试只保留一份原始损坏字节",
           code == 0 and result["failed"] == 0 and result["recovered_snapshots"] == 1
           and json.loads(snap.read_bytes())["pid"] == folder.name
           and "主别名" in json.loads(snap.read_bytes())["aliases"]
           and copies == list(recovery.glob("*.json")) and copies[0].read_bytes() == raw)
        snapshot = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}
        code, result = cli()
        ck("重建重入不增备份，也不改无变化视图的时间戳",
           code == 0 and result["recovered_snapshots"] == 0
           and snapshot == {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()})
        original = pr._index_views
        alias = index / "aliases-repair.jsonl"
        added = b'{"alias":"concurrently-added"}\n'
        def extra_index_line(*args, **kwargs):
            body = original(*args, **kwargs)
            with alias.open("ab") as stream:
                stream.write(added)
            return body
        with mock.patch.object(pr, "_index_views", side_effect=extra_index_line):
            code, result = cli()
        ck("收集项目期间出现新索引记录，报告未完成且不覆盖该记录",
           code == 1 and result["failed"] and alias.read_bytes().endswith(added))
        event_path = pr._event_files(folder)[0]
        os.link(event_path, adjacent)
        code, result = cli()
        ck("事件文件身份异常时不从空事件重建",
           code == 1 and result["failed"] and snap.read_bytes() == snapshot[snap][1])
        adjacent.unlink()
        with event_path.open("ab") as stream:
            stream.write(b"{partial-line\n")
        code, result = cli("--scrub-events")
        ck("显式历史清理遇坏行汇报失败并保留该行",
           code == 1 and result["scrub_failed"] == 1 and result["failed"] >= 1
           and b"{partial-line\n" in event_path.read_bytes())

        # 显式清理只改变确实需要脱敏的记录。损坏部分不能被替换字符、重排或截断。
        good = b'\xef\xbb\xbf{ "stage" : "note", "extra": 1.25e-2 }\r\n\r\n'
        broken = (b'{"stage":"note","note":"first","note":"second"}\r\n'
                  b'{"stage":"note","name":"\xff"}\n{"n":1e500}\r\n'
                  b'{"note":"' + marker.encode("ascii") + b'"')
        original = good + broken
        event_path.write_bytes(original)
        state = (snap.read_bytes(), snap.stat().st_mtime_ns)
        baseline = _registry_snapshot(index)
        code, report = cli("--scrub-events")
        ck("不确定行按原字节保留，坏历史不会覆盖已有快照和索引",
           code == 1 and report["scrub_failed"] == 4 and report["scrubbed_events"] == 0
           and event_path.read_bytes() == original and _registry_snapshot(index) == baseline
           and state == (snap.read_bytes(), snap.stat().st_mtime_ns))
        row = {"stage": "note", "note": "长" * (pr._REDACT_MAX_CHARS + 1)}
        pending = json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\r\n"
        event_path.write_bytes(good + pending + broken)
        code, report = cli("--scrub-events")
        saved = event_path.read_bytes()
        ck("需脱敏行可单独更新，原有 BOM、空行、CRLF、坏行与无换行尾记录不变",
           code == 1 and report["scrub_failed"] == 4 and report["scrubbed_events"] == 1
           and saved.startswith(good) and saved.endswith(b"\r\n" + broken)
           and json.loads(saved[len(good):-len(broken)])["note"] == pr._WHOLE_HIDE
           and state == (snap.read_bytes(), snap.stat().st_mtime_ns))
        code, report = cli("--scrub-events")
        ck("再次显式清理不重复替换已处理的行",
           code == 1 and report["scrubbed_events"] == 0 and event_path.read_bytes() == saved)


def _branch_checks(pr, tmp, scripts):
    """真实本地 Git 加真实 CLI。登记时取样，事后切换分支不改变旧记录。"""
    root = tmp / "feature checkout"
    root.mkdir()
    other = tmp / "other"
    other.mkdir()
    script = str(scripts / "project_registry.py")
    nm = str(scripts / "nm_register.py")
    base = tmp / "branch-records"

    def git(*args, cwd=root):
        result = _git(["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args], cwd)
        if result.returncode:
            raise AssertionError((args[0], result.returncode))
        return result.stdout.strip()

    def read(*args, project=root, env=None):
        result = _sub([script, "branch-status", "--project", str(project), "--json", *args], tmp, env)
        if result.returncode:
            raise AssertionError((result.returncode, result.stderr[-150:]))
        return json.loads(result.stdout)

    with mock.patch.dict(os.environ, {pr.REGISTRY_DIR_ENV: str(base)}):
        git("init", "-q", "-b", "main")
        ck("非仓库与未提交首个版本的分支分开呈现",
           read(project=other)["current"]["checkout"] == "not_git"
           and read()["current"]["checkout"] == "unborn" and not base.exists())
        (root / ".gitignore").write_text("agent_word/\n", encoding="utf-8")
        (root / "example.txt").write_text("first\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "initial")
        initial = git("rev-parse", "HEAD")
        git("switch", "-qc", "feature/商品导出")
        git("branch", "--set-upstream-to=main")
        git("init", "-q", "-b", "wrong", cwd=other)
        env = {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
               "GIT_INDEX_FILE": str(other / ".git/index")}
        clean = read(env=env)["current"]
        ck("目标项目优先于继承的工作树，读操作不建库",
           clean.get("branch") == "feature/商品导出" and initial.startswith(clean["head"])
           and clean.get("worktree") == "clean" and clean.get("ahead") == clean.get("behind") == 0
           and not base.exists(), clean)
        claim = _sub([nm, "claim", "--task", "新增导出", "--task-id", "EXP-7",
                      "--root", str(root), "--files", "example.txt", "--json"], other)
        ck("跨目录认领成功", claim.returncode == 0)
        lease = json.loads(claim.stdout)["lease_id"]
        (root / "example.txt").write_text("second\n", encoding="utf-8")
        git("commit", "-qam", "implement")
        current = git("rev-parse", "HEAD")
        (root / "example.txt").write_text("third\n", encoding="utf-8")
        git("add", "example.txt")
        (root / "example.txt").write_text("fourth\n", encoding="utf-8")
        marker = "private-filename-908"
        (root / marker).write_text("private value", encoding="utf-8")
        done = _sub([nm, "done", "--task-id", "EXP-7", "--lease", lease,
                     "--root", str(root), "--changes", "完成导出"], other)
        ck("跨目录完成成功", done.returncode == 0)
        before = _registry_snapshot(base)
        index = root / ".git/index"
        signature = (index.read_bytes(), index.stat().st_mtime_ns)
        report = read("--task-id", "EXP-7")
        events = report["history"]
        ck("同一任务保留开始和完成时的提交",
           [e["stage"] for e in events] == ["claim", "done"]
           and events[0]["worktree"] == "clean" and initial.startswith(events[0]["head"])
           and current.startswith(events[1]["head"]) and events[1]["ahead"] == 1
           and events[1]["behind"] == 0 and events[1]["worktree"] == "dirty"
           and all(events[1][k] for k in ("staged", "unstaged", "untracked")), events)
        ck("只记录标志，索引和登记库只读，其他任务无匹配记录",
           not read("--task-id", "EXP-8")["history"] and read("--limit", "1")["history"] == events[-1:]
           and report["remote_checked"] is False and marker not in json.dumps(report)
           and all(marker.encode() not in data and lease.encode() not in data for data in before.values())
           and before == _registry_snapshot(base) and signature == (index.read_bytes(), index.stat().st_mtime_ns))
        git("switch", "--detach", "-q")
        report = read()
        ck("分离 HEAD 不冒充原分支，历史保留原分支",
           report["current"]["checkout"] == "detached" and not report["current"].get("branch")
           and report["history"][-1]["branch"] == "feature/商品导出")
        git("switch", "-qc", "dev/qa@example.invalid")
        ck("敏感分支仅记录脱敏状态",
           pr.hook_done(root, "EXP-9", "复核") and not read()["current"].get("branch")
           and not any(b"qa@example.invalid" in data for data in _registry_snapshot(base).values()))
        prof = _sub([script, "show", "--project", str(root)], tmp)  # 共享回执不能当作项目推送记录
        ck("接手摘要区分登记分支与私库同步",
           prof.returncode == 0 and "feature/商品导出" in prof.stdout and "已暂存" in prof.stdout)
        ck("私库信息标明只代表登记同步", "私有库同步回执" in prof.stdout)
        project_git = pr._project_git

        def timeout_status(path, *args):
            if args[0] == "status":
                raise subprocess.TimeoutExpired("git", 2.5)
            return project_git(path, *args)

        # 只替换超时的命令。另外两次都执行真实 Git，能识别两次都返回分支名的旧错误。
        git("switch", "-qc", "feature/slow")
        with mock.patch.object(pr, "_project_git", side_effect=timeout_status):
            partial = pr._git_probe(root)
        ck("扫描超时仍核实真实提交，工作区状态未知",
           partial["branch"] == "feature/slow" and partial["worktree"] == "unknown"
           and partial.get("head") == current[:12] and "ahead" not in partial)
        ck("旧版重复写入的纯十六进制分支名也不是提交号",
           "head" not in pr._branch_snapshot({"branch": "deadbeef", "head": "deadbeef"}))
        raw = (b"# branch.oid " + b"a" * 40 + b"\0# branch.head dev\0# branch.upstream upstream/dev\0"
               b"# branch.ab +2 -3\0u UU N... x\0? filename\n# branch.head fake\0")
        conflict = pr._parse_branch_status(raw)
        ck("冲突、分叉与含换行的文件名",
           conflict["worktree"] == "conflict" and conflict["ahead"] == 2 and conflict["behind"] == 3
           and conflict["branch"] == "dev" and "fake" not in str(conflict))
        git("remote", "add", "origin", "https://example.invalid/org/repo.git?view=private-marker#fragment")
        ck("登记与回执远端不携带查询参数或片段",
           pr.hook_done(root, "EXP-10", "复核")
           and not any(b"private-marker" in data for data in _registry_snapshot(base).values())
           and pr._scrub_url("https://example.invalid/o/r#anchor") == "https://example.invalid/o/r")
        malformed = pr._branch_snapshot({"head": "bad", "branch": "secret@example.invalid",
                                         "checkout": [], "worktree": {}, "ahead": True, "behind": -1})
        ck("旧事件不编造工作区或推送状态",
           "ahead" not in malformed and not malformed.get("branch") and malformed["worktree"] == "unknown"
           and pr._branch_snapshot({"branch": "dev", "head": "ab12345"})["worktree"] == "unknown")


def main():
    keep = "--keep" in sys.argv

    # 三套隔离都上：登记库（本次主角）+ 落库 + 操作日志。
    # 少任何一套，本用例都会往"要跨端同步"的地方写东西。
    reg_dir = isolate_registry("registrytest")
    isolate_database("registrytest")
    isolate_journal("registrytest")

    tmp = Path(tempfile.mkdtemp(prefix="registry-test-"))
    scripts = _isolated_installation(tmp)
    os.environ.update({"AUTO_SKILLS_SYNC_DISABLE": "1", "GIT_ALLOW_PROTOCOL": "file",
                       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(tmp / "gitconfig"),
                       "GIT_TERMINAL_PROMPT": "0"})
    sys.path.insert(0, str(scripts))
    import project_registry as pr

    control = scripts.parent / ".evolution" / "registry"
    if pr.EVOLUTION_DIR / "registry" != control:
        raise RuntimeError("临时安装中的默认登记库未生效")
    proj = tmp / "shop-app"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "README.md").write_text(
        "# 点餐系统\n\n门店点餐与后厨联动的小系统。\n\n## 模块划分\n\n## 部署方式\n",
        encoding="utf-8")
    (proj / "package.json").write_text(
        json.dumps({"name": "shop-app", "description": "点餐与后厨联动"},
                   ensure_ascii=False), encoding="utf-8")

    # 先由真实 CLI 将测试标记写进临时安装的默认库，确保隔离判据有非空对照。
    reference = tmp / "reference"
    reference.mkdir()
    initial = _sub([str(scripts / "project_registry.py"), "event", "--stage", "note",
                    "--project", str(reference), "--note", PROBE],
                   cwd=reference, env_extra={pr.REGISTRY_DIR_ENV: ""})
    control_before = _registry_snapshot(control)
    probe_count = sum(raw.count(PROBE.encode("utf-8")) for raw in control_before.values())
    ck("默认对照库通过真实 CLI 创建且确实包含测试标记",
       initial.returncode == 0 and probe_count > 0, initial.stderr[-200:])
    print("isolated registry : %s" % reg_dir)
    print("isolated project  : %s" % proj)
    print("probe             : %s" % PROBE)

    try:
        # ------------------------------------------------------------------ #
        section("[T1] 落点与开关")
        # 同一份事件流里的字段名和主机信息高度重复。只在本次读取期间
        # 复用相同入参的结果，长度上限不同的值仍须分别处理。
        sample_dir = tmp / "read-cost"
        sample_dir.mkdir()
        sample = {"stage": "note", "machine": {"host": "buildhost"},
                  "task": "X" * 500, "note": "X" * 500}
        evfile = sample_dir / "events-test.jsonl"
        evfile.write_text((json.dumps(sample) + "\n") * 40, encoding="utf-8")
        original_redact = pr._redact
        calls = []

        def counted(value, limit=0):
            if value == "buildhost":
                calls.append(limit)
            return original_redact(value, limit)

        try:
            pr._redact = counted
            old_stream = pr._events_of(sample_dir)
            previous_calls = len(calls)
            old_stream[0]["machine"]["host"] = "changed"
            current_stream = pr._events_of(sample_dir)
        finally:
            pr._redact = original_redact
        ck("重复字段每次读最多计算一次，独立读取重新检查",
           previous_calls == 1 and len(calls) == 2, calls[:5])
        ck("复用结果不共享可变对象，也区分不同的长度上限",
           len(current_stream) == 40 and old_stream[1]["machine"]["host"] == "buildhost"
           and current_stream[0]["machine"]["host"] == "buildhost"
           and len(current_stream[0]["task"]) == 400
           and len(current_stream[0]["note"]) == 500)

        ck("registry_dir 指向临时目录", str(pr.registry_dir()) == str(reg_dir),
           pr.registry_dir())
        ck("默认配置启用登记", pr.is_enabled() is True)
        ck("临时覆盖与默认对照库是不同目录", pr.registry_dir() != control)

        # ------------------------------------------------------------------ #
        section("[T2] hook_route：静默且真正落盘")
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = pr.hook_route("更新 README 安装说明", {"task_tier": "FAST_PATH",
                                                    "mode": "auto"}, actor="t2",
                               project_dir=str(proj))
        ck("hook_route 返回 True", ok is True)
        ck("hook_route 不往 stdout 写任何东西", buf.getvalue() == "",
           repr(buf.getvalue()[:120]))
        dirs = pr._all_project_dirs()
        ck("登记出 1 个项目", len(dirs) == 1, dirs)
        pdir = dirs[0]
        evs = pr._events_of(pdir)
        ck("有 route 事件", any(e.get("stage") == "route" for e in evs), evs)
        ck("route 事件记了档位", any((e.get("route") or {}).get("task_tier") == "FAST_PATH"
                                    for e in evs), evs)
        pj = pr._load_project_json(pdir)
        ck("project.json 带机器指纹", bool((pj.get("hosts") or [])), pj.get("hosts"))
        local = pr._local_binding(pdir.name)
        ck("本机映射记住项目路径和仓库根目录",
           str(proj) in local.get("paths", []) and str(proj) in local.get("tops", []))
        ck("可携带快照不含定位，仅保留原 PID",
           not pj.get("paths") and not pj.get("tops") and pj.get("identity") == "project:" + pdir.name)
        ck("登记事件不含本机路径、系统账户或地址",
           all(not e.get("path") and not e.get("top")
               and not {"user", "ip"}.intersection(e.get("machine", {})) for e in evs))
        ck("本机可按 PID 和路径检索该项目",
           pr.find_projects(pdir.name)[0]["path"] == str(proj)
           and pr.find_projects(str(proj))[0]["pid"] == pdir.name)

        # ------------------------------------------------------------------ #
        section("[T3] 认领三种结局都要记（成功/被占/冲突）")
        base = {"task_id": "T-SHOP-1"}
        ck("成功", pr.hook_claim(proj, dict(base, success=True, status="IN_PROGRESS"),
                                "做首页", "CODE", files="a.py,b.py", ttl_minutes=45))
        ck("被他人占用", pr.hook_claim(
            proj, dict(base, success=False, status="BLOCKED_BY_OTHER_AGENT", holder="NM-X"),
            "做首页", "CODE"))
        ck("文件冲突", pr.hook_claim(
            proj, dict(base, success=False, status="FILE_CONFLICT"),
            "做首页", "CODE"))
        evs = pr._events_of(pdir)
        claims = [e for e in evs if e.get("stage") == "claim"]
        forms = [(e.get("nm") or {}).get("status") for e in claims]
        ck("三条 claim 事件", len(claims) == 3, forms)
        ck("status 三种都留了", set(forms) == {"IN_PROGRESS", "BLOCKED_BY_OTHER_AGENT",
                                              "FILE_CONFLICT"}, forms)
        ck("被占用那条记下了持有者",
           any((e.get("nm") or {}).get("holder") == "NM-X" for e in claims), claims)
        ck("成功那条记了文件与租约",
           any((e.get("nm") or {}).get("files") == ["a.py", "b.py"]
               and (e.get("nm") or {}).get("ttl_minutes") == 45 for e in claims), claims)

        # ------------------------------------------------------------------ #
        section("[T4] done / release")
        ck("done 落盘", pr.hook_done(proj, "T-SHOP-1", "首页完成", files="a.py",
                                     skills="ns", tools="t"))
        ck("release 落盘", pr.hook_release(proj, "T-SHOP-2", PROBE))
        evs = pr._events_of(pdir)
        ck("有 done 事件", any(e.get("stage") == "done" for e in evs))
        ck("有 release 事件", any(e.get("stage") == "release" for e in evs))

        # ------------------------------------------------------------------ #
        section("[T5] 真实 CLI：nm_register claim/done 自动登记")
        # 用 --root 把 agent_word 也钉在临时目录，避免碰本仓库台账
        r = _sub([str(scripts / "nm_register.py"), "claim", "--root", str(proj),
                  "--task", "CLI 自动登记验证", "--task-id", "T-CLI-1",
                  "--client", "CODE", "--files", "c.py"], cwd=proj)
        ck("claim CLI 退出码 0", r.returncode == 0, r.stdout[-400:] + r.stderr[-400:])
        ck("agent_word 落在临时项目里", (proj / "agent_word").exists(),
           str(proj / "agent_word"))
        evs = pr._events_of(pdir)
        cli_claims = [e for e in evs if e.get("stage") == "claim"
                      and (e.get("nm") or {}).get("task_id") == "T-CLI-1"]
        ck("CLI claim 被自动登记", len(cli_claims) == 1, len(cli_claims))
        ck("CLI claim 判为成功",
           cli_claims and cli_claims[0].get("result") == "success",
           cli_claims[0].get("result") if cli_claims else None)

        # done 必须带 claim 输出里的 lease_id：client 只是标签，不能证明持有权。
        # （这条断言在 main 上原本是红的——租约上线后测试仍按旧 CLI 调用，属守卫失真。）
        _m = re.search(r"lease=([0-9A-Za-z._\-]+)", (r.stdout or "") + (r.stderr or ""))
        lease = _m.group(1) if _m else ""
        ck("claim 输出 lease_id", bool(lease), (r.stdout or "")[-200:])
        r2 = _sub([str(scripts / "nm_register.py"), "done", "--root", str(proj),
                   "--task-id", "T-CLI-1", "--changes", "改首页", "--files", "c.py",
                   "--lease", lease],
                  cwd=proj)
        ck("done CLI 退出码 0", r2.returncode == 0, r2.stdout[-400:] + r2.stderr[-400:])
        evs = pr._events_of(pdir)
        ck("CLI done 被自动登记",
           any(e.get("stage") == "done"
               and (e.get("nm") or {}).get("task_id") == "T-CLI-1" for e in evs))

        # 第二次 claim 同一任务必须被拒 → 登记库里要留下「被占」这一条
        r3 = _sub([str(scripts / "nm_register.py"), "claim", "--root", str(proj),
                   "--task", "抢同一个任务", "--task-id", "T-CLI-2", "--client", "CUR"],
                  cwd=proj)
        ck("第一次抢 T-CLI-2 成功", r3.returncode == 0, r3.stderr[-300:])
        r4 = _sub([str(scripts / "nm_register.py"), "claim", "--root", str(proj),
                   "--task", "抢同一个任务", "--task-id", "T-CLI-2", "--client", "DS"],
                  cwd=proj)
        ck("第二次抢 T-CLI-2 被拒（退出码 1）", r4.returncode == 1, r4.stdout[-300:])
        evs = pr._events_of(pdir)
        blocked = [e for e in evs if e.get("stage") == "claim"
                   and (e.get("nm") or {}).get("task_id") == "T-CLI-2"
                   and e.get("result") == "blocked_by_other_agent"]
        ck("被拒绝的那次也进了登记库", len(blocked) == 1, len(blocked))

        # ------------------------------------------------------------------ #
        section("[T6] 真实 CLI：auto_router route 的 stdout 仍是纯 JSON")
        before_route = pr._events_of(pdir)
        r5 = _sub([str(scripts / "auto_router.py"), "route",
                   "更新 README 的安装说明"], cwd=proj)
        ck("route 退出码 0", r5.returncode == 0, r5.stderr[-500:])
        parsed = None
        try:
            parsed = json.loads(r5.stdout)
        except Exception as e:
            ck("stdout 可被 json.loads 解析", False, "%s | stdout 前 200 字符: %r" % (
                e, r5.stdout[:200]))
        if parsed is not None:
            ck("stdout 是单个 JSON 对象且含档位",
               isinstance(parsed, dict) and ("task_tier" in parsed or "pipeline" in parsed),
               list(parsed.keys())[:8])
        evs = pr._events_of(pdir)
        if importlib.util.find_spec("yaml") is None:
            ck("缺少 PyYAML 时返回明确的只读预览",
               isinstance(parsed, dict) and parsed.get("preview") is True
               and parsed.get("warning_code") == "MISSING_PYYAML", parsed)
            ck("配置依赖缺失时不写入新事件", evs == before_route)
            skip("正式 CLI 产生摘要登记", "缺少 PyYAML，仅可预览")
        else:
            route_evs = [e for e in evs if e.get("stage") == "route"]
            before_count = sum(1 for e in before_route if e.get("stage") == "route")
            ck("route 事件数量增加（CLI 也自动登记）",
               len(route_evs) >= 2 and len(route_evs) == before_count + 1, len(route_evs))
            # 必须检查本次正式派发生成的摘要，旧记录不能代替它通过断言。
            ck("CLI route 事件记的是摘要（含 qlen）",
               bool(route_evs) and "qlen=" in str(route_evs[-1].get("task", "")), route_evs[-1:])
            ck("CLI route 事件不记任务原话",
               not any("安装说明" in str(e.get("task", "")) for e in route_evs), route_evs[-1:])

        # ------------------------------------------------------------------ #
        section("[T7] 模糊名/别名：不同叫法都能搜到")
        ck("登记别名", pr.register_event("note", project_dir=str(proj), note=PROBE,
                                        aliases=["点餐", "order-food"]))
        for q in ("点餐", "order-food", "shop-app", str(proj)):
            rows = pr.find_projects(q)
            ck("检索命中: %s" % q, bool(rows) and rows[0]["pid"] == pdir.name, rows[:1])
        ck("检索不存在的词返回空", pr.find_projects("完全没有这个项目哈哈哈") == [])
        ck("find 结果带 profile 路径",
           str(pr.find_projects("点餐")[0]["profile"]).endswith("profile.md"))

        # ------------------------------------------------------------------ #
        section("[T8] 跨机合并：同一个 git 仓库在别处克隆应落到同一个 pid")
        a = pr.pid_of(pr.identity_of({"remote_normalized": "github.com/o/r"}))
        b = pr.pid_of(pr.identity_of({"remote_normalized": "github.com/o/r"}))
        ck("同远端 → 同 pid（名字不同也不分裂）", a[0] == b[0], (a, b))
        c1 = pr.pid_of(pr.identity_of({"top": "D:\\x\\p"}))
        c2 = pr.pid_of(pr.identity_of({"top": "D:\\y\\p"}))
        ck("无远端 → 按路径分开（不同项目不合并）", c1[0] != c2[0], (c1, c2))
        ck("https 与 ssh 归一到同一身份",
           pr.normalize_remote("https://github.com/O/R.git")
           == pr.normalize_remote("git@github.com:O/R.git"),
           (pr.normalize_remote("https://github.com/O/R.git"),
            pr.normalize_remote("git@github.com:O/R.git")))

        # ------------------------------------------------------------------ #
        section("[T9] 重建：视图可丢，事实不丢")
        before = pr._merge_facts(pdir)
        # 故意把派生物写坏（模拟 git 合并搞乱）
        (pdir / "project.json").write_text('{"broken": true}', encoding="utf-8")
        (pdir / "profile.md").unlink()
        st = pr.rebuild()
        after = pr._merge_facts(pdir)
        ck("rebuild 报 1 个项目", st.get("projects") == 1, st)
        ck("名字与别名集合不丢",
           (set(before["names"]) | set(before["aliases"]))
           <= (set(after["names"]) | set(after["aliases"])),
           (before["names"], before["aliases"], after["names"], after["aliases"]))
        ck("profile.md 重新生成", (pdir / "profile.md").exists())
        ck("rebuild 后仍能检索", bool(pr.find_projects("点餐")))
        ck("summary.md 生成",
           (Path(pr.registry_dir()) / "index" / "summary.md").exists())
        prof = (pdir / "profile.md").read_text(encoding="utf-8")
        ck("profile 写明接手要查 nm-skills 看板", "nm_register.py board" in prof)

        # ------------------------------------------------------------------ #
        section("[T10] 推送回执：只回填一次，且写进 profile")
        r1 = pr.flush_push(repo="https://github.com/example/skills-private.git",
                           branch="main", commit="deadbee")
        ck("首次回填 1 个项目", r1.get("pushed_projects") == 1, r1)
        r2 = pr.flush_push(repo="https://github.com/example/skills-private.git",
                           branch="main", commit="deadbee")
        ck("再次回填 0（水位生效）", r2.get("pushed_projects") == 0, r2)
        prof = (pdir / "profile.md").read_text(encoding="utf-8")
        ck("profile 显示推到了哪个库", "skills-private" in prof, prof[:600])
        ck("profile 显示 commit", "deadbee" in prof)
        ck("push 事件带仓库与提交",
           any((e.get("pushed") or {}).get("commit") == "deadbee"
               for e in pr._events_of(pdir)))

        # ------------------------------------------------------------------ #
        section("[T10a] 同秒事件在上次回执之后追加，应当再次回填一次")
        state_file = reg_dir / (".push-%s.json" % pr.host_key())
        prior = json.loads(state_file.read_text(encoding="utf-8"))["last_at"]
        with mock.patch.object(pr, "now_iso", return_value=prior):
            for i in range(2):
                ck("成功追加同秒事件", pr.register_event("note", project_dir=str(proj), note="same-second"))
                receipt = pr.flush_push(commit="cab010%d" % i, branch="main")
                ck("同秒新事件收到一次回执", receipt.get("pids") == [pdir.name], receipt)
                again = pr.flush_push(commit="cab010%d" % i, branch="main")
                ck("同秒重跑不重复产生回执", again.get("pushed_projects") == 0, again)
        previous_state = state_file.read_bytes()
        pr.flush_push(commit="c0ffee", until="2000-01-01T00:00:00+08:00")
        ck("旧截止时刻不会倒退已确认的推送水位", state_file.read_bytes() == previous_state)

        section("[T10b] 端到端身份合并：同一 git 远端的两个克隆、两个叫法 → 一个项目")
        # 纯函数断言（上面）只能证明 pid_of 不掺名字。真正要守的是「两次登记之后
        # 目录只有一个」——这一条才挡得住「有人日后又把 slug 拼回 pid」。
        before_n = len(pr._all_project_dirs())
        repo_a = tmp / "clone-one"
        repo_b = tmp / "clone-two"
        for d in (repo_a, repo_b):
            d.mkdir(parents=True, exist_ok=True)
            _git(["init", "-q"], d)
            _git(["remote", "add", "origin",
                  "https://github.com/yang-team/shop-app.git"], d)
        ok1 = pr.register_event("note", project_dir=str(repo_a),
                                name="点餐系统", note=PROBE)
        ok2 = pr.register_event("note", project_dir=str(repo_b),
                                name="order-food-agent-version", note=PROBE)
        ck("两个克隆都登记成功", bool(ok1 and ok2), (ok1, ok2))
        ck("同一远端只多出一个项目目录（名字不同不分裂）",
           len(pr._all_project_dirs()) == before_n + 1,
           [str(x) for x in pr._all_project_dirs()])
        merged_names = []
        for d in pr._all_project_dirs():
            merged_names.extend(pr._load_project_json(d).get("names") or [])
        ck("两个叫法进了同一个项目",
           {"点餐系统", "order-food-agent-version"} <= set(merged_names), merged_names)

        # ------------------------------------------------------------------ #
        section("[T11] 钩子必须永不抛出（登记失败不能带崩 claim）")
        orig = pr.register_event

        def _boom(*a, **k):
            raise RuntimeError("simulated registry failure")

        pr.register_event = _boom
        try:
            ck("hook_route 吞掉异常并返回 False",
               pr.hook_route("x", {"task_tier": "FAST_PATH"}) is False)
            ck("hook_claim 吞掉异常并返回 False",
               pr.hook_claim(proj, {"success": True, "task_id": "T-X"}, "t", "CODE") is False)
            ck("hook_done 吞掉异常并返回 False",
               pr.hook_done(proj, "T-X", "c") is False)
            ck("hook_release 吞掉异常并返回 False",
               pr.hook_release(proj, "T-X", "r") is False)
        finally:
            pr.register_event = orig

        # 真实 CLI 里：登记库整体不可写时，claim 仍必须成功
        #
        # 制造失败的方式必须是「父路径是普通文件」：Windows 上 chmod 对目录基本无效，
        # 而把 registry 指到一个「父级是文件」的路径，mkdir(parents=True) 必抛
        # NotADirectoryError —— 这是唯一跨平台、且不破坏已有隔离数据的确定性失败。
        blocker = tmp / "blocked-root"
        blocker.write_text("x", encoding="utf-8")
        old_reg = os.environ.get(pr.REGISTRY_DIR_ENV)
        os.environ[pr.REGISTRY_DIR_ENV] = str(blocker / "registry")
        try:
            r6 = _sub([str(scripts / "nm_register.py"), "claim", "--root", str(proj),
                       "--task", "登记库坏掉时的认领", "--task-id", "T-CLI-3",
                       "--client", "CODE"], cwd=proj)
            ck("登记库不可写时 claim 仍成功（exit=0）", r6.returncode == 0,
               r6.stdout[-300:] + r6.stderr[-300:])
            ck("构造的写失败确实失败（登记库没被建出来）",
               not (blocker / "registry").exists())
        finally:
            if old_reg is None:
                os.environ.pop(pr.REGISTRY_DIR_ENV, None)
            else:
                os.environ[pr.REGISTRY_DIR_ENV] = old_reg

        # ------------------------------------------------------------------ #
        section("[T12] 停用开关")
        os.environ["AUTO_SKILLS_REGISTRY_DISABLE"] = "1"
        try:
            n0 = len(pr._events_of(pdir))
            ck("停用后 register_event 返回 False",
               pr.register_event("note", project_dir=str(proj), note="should-not-write") is False)
            n1 = len(pr._events_of(pdir))
            ck("停用后事件数不变", n0 == n1, (n0, n1))
        finally:
            os.environ.pop("AUTO_SKILLS_REGISTRY_DISABLE", None)

        # ------------------------------------------------------------------ #
        section("[T13] 临时安装的默认登记库不受覆盖目录中任何操作的影响")
        control_after = _registry_snapshot(control)
        after_count = sum(raw.count(PROBE.encode("utf-8")) for raw in control_after.values())
        ck("默认登记库中标记数量非零且不变", after_count == probe_count > 0,
           (probe_count, after_count))
        ck("默认登记库每个文件的名称及全部字节保持原样",
           control_after == control_before and bool(control_before))
        foreign = [name for name, raw in control_after.items()
                   if "shop-app" in name or b"shop-app" in raw]
        ck("默认登记库没有测试项目痕迹", not foreign, foreign[:3])

        all_dirs = pr._all_project_dirs()
        ck("每个项目目录都落在隔离根目录下",
           bool(all_dirs) and all(str(d).startswith(str(reg_dir)) for d in all_dirs),
           [str(d) for d in all_dirs][:3])

        # ------------------------------------------------------------------ #
        section("[T14] doctor：失败留痕必须让它变红，清干净后必须恢复")
        ok, msgs = pr.doctor()
        for m in msgs:
            print("      doctor 负例 > " + m)
        ck("有失败留痕时 doctor 变红（否则静默失败永远没人知道）",
           ok is False and any("登记失败" in m for m in msgs), msgs)
        ck("体检不回显异常正文或登记库绝对路径",
           not any("simulated registry failure" in m or str(pr.registry_dir()) in m for m in msgs))
        err_log = Path(pr.registry_dir()) / (".errors-%s.log" % pr.host_key())
        if err_log.exists():
            err_log.write_text("", encoding="utf-8")
        ok2, msgs2 = pr.doctor()
        ck("清空失败留痕后 doctor 通过", ok2,
           [m for m in msgs2 if m.startswith("[FAIL]")])

        section("[T14b] 默认体检与查询只读，实际试写仅用独占随机文件")
        before_queries = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                          for p in reg_dir.rglob("*") if p.is_file()}
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(pr, "host_ip", side_effect=AssertionError("不应查询地址")), \
                mock.patch.object(pr.tempfile, "NamedTemporaryFile",
                                  side_effect=AssertionError("只读命令不试写")):
            codes = [pr.main(args) for args in (["doctor"], ["show", "--pid", pdir.name],
                                                 ["list", "--json"], ["find", pdir.name, "--json"],
                                                 ["migrate-paths", "--json"])]
        after_queries = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                         for p in reg_dir.rglob("*") if p.is_file()}
        ck("doctor/show/find/list/迁移预演均成功且所有文件内容与时间保持原样",
           codes == [0] * len(codes) and after_queries == before_queries, codes)

        health = tmp / "diagnostics"
        with mock.patch.dict(os.environ, {pr.REGISTRY_DIR_ENV: str(health)}):
            none_ok = pr.doctor()[0]
            explicit_missing = pr.doctor(probe_write=True)[0]
            ck("缺少目录时普通检查只提示，显式试写明确失败且不建立目录",
               none_ok and not explicit_missing and not health.exists())
            health.mkdir()
            sentinel = health / ".doctor-probe"
            sentinel.write_bytes(b"preserved old document\n")
            original = sentinel.read_bytes(), sentinel.stat().st_mtime_ns
            handles = []
            barrier = Barrier(3)
            real_temp = tempfile.NamedTemporaryFile

            def simultaneous(*args, **kwargs):
                stream = real_temp(*args, **kwargs)
                handles.append(Path(stream.name))
                try:
                    barrier.wait(timeout=30)
                except BaseException:
                    stream.close()
                    raise
                return stream

            with mock.patch.object(pr.tempfile, "NamedTemporaryFile", side_effect=simultaneous):
                with ThreadPoolExecutor(max_workers=3) as pool:
                    results = list(pool.map(lambda _: pr.doctor(probe_write=True)[0], range(3)))
            ck("三个同时试写的文件互不重名，结束后均清理且未改动旧文件",
               all(results) and len(set(handles)) == 3 and all(p.parent == health for p in handles)
               and list(health.iterdir()) == [sentinel]
               and original == (sentinel.read_bytes(), sentinel.stat().st_mtime_ns))
            with mock.patch.object(pr.os, "access", return_value=False):
                ck("只读模式发现无写权限时不虚报可写", not pr.doctor()[0])
            with mock.patch.object(pr.os, "scandir", side_effect=PermissionError("fixture-private")):
                denied, hints = pr.doctor()
                ck("目录枚举被拒时失败且不把异常原文当诊断输出",
                   not denied and "fixture-private" not in str(hints))
            with mock.patch.object(pr.tempfile, "NamedTemporaryFile",
                                   side_effect=PermissionError("fixture-private")):
                denied, hints = pr.doctor(probe_write=True)
                ck("写权限不足时独立报告，不改动任何旧文件",
                   not denied and "fixture-private" not in str(hints)
                   and original == (sentinel.read_bytes(), sentinel.stat().st_mtime_ns))

        old_folder = tmp / "legacy-doctor"
        preserved_doc = old_folder / ".doctor-probe" / "keep.txt"
        preserved_doc.parent.mkdir(parents=True)
        preserved_doc.write_bytes(b"keep old directory")
        with mock.patch.dict(os.environ, {pr.REGISTRY_DIR_ENV: str(old_folder)}), \
                contextlib.redirect_stdout(io.StringIO()):
            code = pr.main(["doctor", "--probe-write"])
        ck("旧探测名已经是目录时仍可独立试写，原目录与文档保持不动",
           code == 0 and preserved_doc.read_bytes() == b"keep old directory"
           and list(old_folder.iterdir()) == [preserved_doc.parent])
        # ------------------------------------------------------------------ #
        section("[T15] 凭据遮蔽：origin 里的 token / 任务原话里的 sk- 都不许落盘")
        leak_proj = tmp / "leak-proj"
        leak_proj.mkdir(parents=True, exist_ok=True)
        _git(["init", "-q"], leak_proj)
        _git(["remote", "add", "origin",
              "https://me:ghp_LEAKLEAKLEAK1234@github.com/o/leak.git"], leak_proj)
        pr.register_event("note", project_dir=str(leak_proj), note=PROBE,
                          # 假令牌在运行时拼出来：源码里写完整的 `sk-…` 会被
                          # pre-commit 的隐私检查拦下（它分不清测试夹具与真凭据）。
                          task="把 %s 换掉" % ("sk-" + "ABCDEFGH12345678"))
        hits = []
        for p in Path(pr.registry_dir()).rglob("*"):
            if not p.is_file() or p.suffix not in (".jsonl", ".json", ".md"):
                continue
            t = p.read_text(encoding="utf-8", errors="replace")
            for needle in ("ghp_LEAK", "sk-ABCDEF"):
                if needle in t:
                    hits.append((p.name, needle))
        ck("git 远端里的 token 未落盘", not [h for h in hits if h[1] == "ghp_LEAK"], hits[:3])
        ck("任务原话里的 sk- 已遮蔽", not [h for h in hits if h[1] == "sk-ABCDEF"], hits[:3])
        leak_pj = pr._load_project_json(
            pr.project_dir_of(*pr.pid_of(pr.identity_of(pr.detect_project(str(leak_proj))))))
        ck("远端仍被记下（只是剥了凭据）",
           "github.com/o/leak" in str((leak_pj.get("repo") or {}).get("remote", "")),
           leak_pj.get("repo"))

        # ------------------------------------------------------------------ #
        section("[T16] 路径越权：非法 pid 一律拒绝，绝不写到库外")
        ck("_find_pdir('../..') 返回 None", pr._find_pdir("../..") is None)
        ck("_find_pdir('') 返回 None", pr._find_pdir("") is None)
        r7 = _sub([str(scripts / "project_registry.py"), "show", "--pid", "../.."],
                  cwd=tmp)
        ck("show --pid ../.. 退出码 1（拒绝而不是写到库外）", r7.returncode == 1,
           r7.stdout[-200:])
        outside = Path(pr.registry_dir()).parent / "profile.md"
        ck("库外未被写出 profile.md", not outside.exists(), str(outside))

        # ------------------------------------------------------------------ #
        section("[T17] 别名索引不随事件数增长，且不把绝对路径当别名")
        stable = tmp / "stable-proj"
        stable.mkdir(parents=True, exist_ok=True)
        (stable / "README.md").write_text("# 稳定项目\n\n验证别名去重。\n", encoding="utf-8")
        for i in range(5):
            pr.register_event("note", project_dir=str(stable), note="n%d" % i,
                              aliases=["稳定别名"])
        idx_p = Path(pr.registry_dir()) / "index" / ("aliases-%s.jsonl" % pr.host_key())
        id_lines = [json.loads(x) for x in idx_p.read_text(encoding="utf-8").splitlines()
                    if x.strip()]
        same = [x for x in id_lines if x.get("alias") == "稳定别名"]
        ck("同一别名只写一次（5 次事件）", len(same) == 1, len(same))
        pathish = [x for x in id_lines
                   if str(x.get("alias", "")).startswith(("C:\\", "D:\\", "/"))]
        ck("没有把绝对路径写成别名", not pathish, pathish[:2])

        # ------------------------------------------------------------------ #
        section("[T18] 事件流尾部半行不会粘住下一条事件")
        half = tmp / "half-line-proj"
        half.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(half), note="first")
        h_info = pr.detect_project(str(half))
        hdir = pr.project_dir_of(*pr.pid_of(pr.identity_of(h_info)))
        h_ev = hdir / ("events-%s.jsonl" % pr.host_key())
        h_ev.write_text('{"v":1,"stage":"claim"', encoding="utf-8")   # 无换行的半行
        pr.register_event("note", project_dir=str(half), note="after-truncation")
        parsed = []
        for ln in pr._tail_lines(h_ev, 10):
            try:
                parsed.append(json.loads(ln))
            except Exception:
                pass
        ck("截断后写入的新事件仍可解析",
           any(e.get("note") == "after-truncation" for e in parsed), parsed[-1:])

        # ------------------------------------------------------------------ #
        section("[T19] 推送回执不产生鬼项目（项目目录被删后仍记在原 pid）")
        ghost = tmp / "ghost-proj"
        ghost.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(ghost), note="before-move")
        g_pid, g_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(ghost))))
        n_before = len(pr._all_project_dirs())
        shutil.rmtree(str(ghost))          # 模拟项目被搬家/删除
        pr.flush_push(repo="https://github.com/o/priv.git", commit="c0ffee", branch="main")
        ck("项目目录数不变（没有鬼项目）",
           len(pr._all_project_dirs()) == n_before,
           (n_before, len(pr._all_project_dirs())))
        g_pushed = [e for e in pr._events_of(pr.project_dir_of(g_pid, g_shard))
                    if e.get("stage") == "push"]
        ck("回执记在原 pid 上", bool(g_pushed), g_pushed)

        # ------------------------------------------------------------------ #
        section("[T20] rebuild 读全量事件；推送回执不越过暂存时刻")
        many = tmp / "many-proj"
        many.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(many), name="早期名字", note="first")
        m_pid, m_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(many))))
        for i in range(210):        # 越过 _events_of 的 200 条尾部窗口
            pr.register_event("note", project_dir=str(many), note="n%d" % i)
        pr.rebuild()
        pj_many = pr._load_project_json(pr.project_dir_of(m_pid, m_shard))
        ck("210 条事件后 rebuild 仍保留首条时间",
           bool(pj_many.get("first_at")), pj_many.get("first_at"))
        ck("210 条事件后 rebuild 仍保留早期名字",
           "早期名字" in (pj_many.get("names") or []), pj_many.get("names"))
        mdir = pr.project_dir_of(m_pid, m_shard)
        n_push_before = len([e for e in pr._events_of(mdir, full=True)
                             if e.get("stage") == "push"])
        pr.flush_push(repo="https://github.com/o/p.git", commit="aaaa",
                      until="2000-01-01T00:00:00+08:00")
        n_push_after = len([e for e in pr._events_of(mdir, full=True)
                            if e.get("stage") == "push"])
        ck("截止时刻早于全部事件时不回填回执（不虚报已推送）",
           n_push_after == n_push_before, (n_push_before, n_push_after))

        # ------------------------------------------------------------------ #
        section("[T21] 手工作用不被自动摘录覆盖（渲染层）")
        # 背景：project.json 的写入侧早就护住了 manual（prev_src != manual 时不覆盖），
        # 但渲染侧原来按「最后一条非空 purpose 胜出」取值——而 route/claim/done 每条
        # 事件都会带上 detect_project 从 README 摘出来的 auto purpose。结果是用户用
        # `event --purpose` 写的一句话被摘录残句盖掉，且摘录常停在「……面临混乱：」
        # 这种没写完的冒号上（真实库里实测 106 字符截断）。
        man = tmp / "purpose-manual"
        man.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(man), name="手工作用项目",
                          purpose="手工写的一句完整作用。")
        auto_line = "自动摘录的残句："
        (man / "README.md").write_text("# 手工作用项目\n\n%s\n" % auto_line, encoding="utf-8")
        pr.register_event("route", project_dir=str(man), actor="auto_router")
        man_pid, man_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(man))))
        pr.rebuild()
        man_prof = (pr.project_dir_of(man_pid, man_shard) / "profile.md").read_text(encoding="utf-8")
        ck("手工作用留在 profile 上", "手工写的一句完整作用。" in man_prof, man_prof[:400])
        ck("自动摘录没有盖掉手工作用", auto_line not in man_prof, man_prof[:400])

        # 反面：没有任何手工作用时，自动摘录仍要能显示（修法不能把自动来源一起冻死）
        only_auto = tmp / "purpose-auto-only"
        only_auto.mkdir(parents=True, exist_ok=True)
        (only_auto / "README.md").write_text("# 纯自动项目\n\n自动识别出来的作用：\n",
                                            encoding="utf-8")
        pr.register_event("route", project_dir=str(only_auto), actor="auto_router")
        pr.rebuild()
        a_pid, a_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(only_auto))))
        a_prof = (pr.project_dir_of(a_pid, a_shard) / "profile.md").read_text(encoding="utf-8")
        ck("没有手工作用时仍显示自动摘录（未被冻结）",
           "自动识别出来的作用：" in a_prof, a_prof[:400])

        # ------------------------------------------------------------------ #
        section("[T22] route 只记摘要，不记用户原话（与 skill_usage 同口径）")
        # 背景：registry/ 整棵树都会推上用户自己的私有库，而 hook_route 原来把整条
        # query 当 task 存下去 —— profile.md 里就这么原样躺着用户说的那句话；同一件
        # 事在 skill_usage.py 里只记 query_len。两处口径不一致，等于把泄漏挪了个地方。
        priv = tmp / "route-privacy"
        priv.mkdir(parents=True, exist_ok=True)
        secret_q = "帮我给私钥口令写一份说明并核对时间线"
        pr.hook_route(secret_q, {"task_tier": "FULL_SDLC",
                                 "token_saving_mode": "full"}, actor="auto_router",
                      project_dir=str(priv))
        priv_pid, priv_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(priv))))
        pdir_priv = pr.project_dir_of(priv_pid, priv_shard)
        priv_prof = (pdir_priv / "profile.md").read_text(encoding="utf-8")
        route_evs = [e for e in pr._events_of(pdir_priv, full=True)
                     if e.get("stage") == "route"]
        ck("route 事件不落用户原话",
           bool(route_evs) and all(secret_q not in json.dumps(e, ensure_ascii=False)
                                   for e in route_evs),
           [e.get("task") for e in route_evs])
        ck("摘要里保留了可审计的 qlen",
           any(("qlen=%d" % len(secret_q)) in str(e.get("task") or "") for e in route_evs),
           [e.get("task") for e in route_evs])
        ck("profile 时间线上也没有原话", secret_q not in priv_prof, priv_prof[:400])

        # ------------------------------------------------------------------ #
        section("[T23] summary 的截断必须看得见（不许留半截词）")
        # 背景：`purpose[:60]` 硬切会让索引里出现 `…名下仓库的元`，读者会当成事实缺口。
        long_purpose = "这是一句刻意写得很长的作用说明" * 8
        sm = pr.render_summary([{
            "pid": "deadbeef", "names": ["长作用项目"], "paths": ["/tmp/x"],
            "purpose": long_purpose, "stages": {"note": 1},
            "last_at": "2026-01-01T00:00:00+08:00"}])
        row = [l for l in sm.splitlines() if "长作用项目" in l]
        ck("截断后的作用单元格带省略号", bool(row) and "…" in row[0], row)
        cell = (row[0].split("|")[3].strip() if row else "")
        ck("截断后长度不超过 60+省略号", bool(row) and len(cell) <= 61, (len(cell), cell))
        ck("截断点不再是原串的第 60 个字（回退过边界或硬切带标记）",
           bool(row) and cell != long_purpose[:60], cell)

        # ------------------------------------------------------------------ #
        section("[T24] purpose_source 进事件流：快照写坏也能认出手工值")
        # 背景：来源原来只存 project.json。那份快照一旦被合并冲突/旧版本写坏，
        # 手工作用就再也认不出来，自动摘录立刻反超（这正是「作用行变残句」的路径）。
        src = tmp / "purpose-source"
        src.mkdir(parents=True, exist_ok=True)
        pr.register_event("note", project_dir=str(src), name="来源项目",
                          purpose="手工作用：从事件流恢复。")
        pr.register_event("note", project_dir=str(src), note="一条没有 purpose 的普通事件")
        s_pid, s_shard = pr.pid_of(pr.identity_of(pr.detect_project(str(src))))
        sdir = pr.project_dir_of(s_pid, s_shard)
        man_evs = [e for e in pr._events_of(sdir, full=True)
                   if str(e.get("purpose_source") or "") == "manual"]
        ck("手工事件带 purpose_source=manual", bool(man_evs),
           [e.get("purpose_source") for e in pr._events_of(sdir, full=True)])
        auto_evs = [e for e in pr._events_of(sdir, full=True)
                    if str(e.get("purpose_source") or "") == "auto"]
        ck("同一项目里自动事件标 auto（来源分得开）", bool(auto_evs),
           [e.get("purpose_source") for e in pr._events_of(sdir, full=True)])
        # 模拟快照被写坏：purpose 改成自动摘录文本，且 purpose_source 整个丢失
        pj_p = sdir / "project.json"
        broken = json.loads(pj_p.read_text(encoding="utf-8"))
        broken["purpose"] = "被写坏的自动摘录"
        broken.pop("purpose_source", None)
        pj_p.write_text(json.dumps(broken, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        f = pr._merge_facts(sdir)
        ck("快照丢失来源后仍从事件流认出手工作用",
           f["purpose"] == "手工作用：从事件流恢复。", f["purpose"])

        # ------------------------------------------------------------------ #
        section("[T25] 脱敏不能误伤任务号（TASK- 里的 SK- 不是凭据）")
        # 背景：`sk-[A-Za-z0-9_-]{8,}` 带 re.I 且没有前导边界，于是
        # `TASK-2026-12-01T09:14:02` 从 `SK-` 起被整段遮成 `TA***`，
        # 实测吃掉 66 条事件的任务号，可追溯性归零。
        ck("TASK- 任务号原样保留",
           pr._redact("TASK-2026-12-01T09:14:02") == "TASK-2026-12-01T09:14:02",
           pr._redact("TASK-2026-12-01T09:14:02"))
        # 假令牌同样在运行时拼出来（理由见 T15）。
        fake_sk = "sk-" + "abcdefgh12345678"
        # 契约（PR#9 第二轮后）：字段级 fail-closed——含凭据的字段整条隐去。
        ck("真实 sk- 凭据仍被遮蔽",
           pr._redact("key=" + fake_sk) == pr._WHOLE_HIDE,
           pr._redact("key=" + fake_sk))
        ck("行首的 sk- 凭据也被遮蔽",
           pr._redact(fake_sk) == pr._WHOLE_HIDE,
           pr._redact(fake_sk))

        # 项目根下的目录链接不能被登记成项目。在清理临时目录之前执行。
        section("[T26] 同一 PID 并发登记、独立项目与轮转")
        _parallel_registration(pr, tmp, scripts)
        _registration_guard_checks(pr, tmp)
        _stream_checks(pr, tmp, scripts)
        section("[T27] 显式重建恢复与失败回报")
        _rebuild_recovery(pr, tmp)
        section("[T28] Git 分支登记与只读对照")
        _branch_checks(pr, tmp, scripts)

        _jreg = tmp / "jreg"
        (_jreg / "projects" / "aa").mkdir(parents=True, exist_ok=True)
        _old_env = os.environ.get(pr.REGISTRY_DIR_ENV)
        os.environ[pr.REGISTRY_DIR_ENV] = str(_jreg)
        _jr = _jreg / "projects" / "aa" / "junc_root"
        try:
            if not make_directory_link(_jr, _jreg):
                skip("登记库目录链接不被认作项目目录", "本机无法创建目录链接，判据未执行")
            else:
                try:
                    _in = pr._inside_root(_jr)
                    _dirs = [str(x) for x in pr._all_project_dirs()]
                    ck("指向登记库根的目录链接不被认作项目目录",
                       _in is False and not [d for d in _dirs if "junc_root" in d],
                       "inside=%r dirs=%r" % (_in, _dirs))
                finally:
                    remove_directory_link(_jr)
        finally:
            if _old_env is None:
                os.environ.pop(pr.REGISTRY_DIR_ENV, None)
            else:
                os.environ[pr.REGISTRY_DIR_ENV] = _old_env
    finally:
        sys.path.remove(str(scripts))
        if not keep:
            shutil.rmtree(str(tmp), ignore_errors=True)
        else:
            print("\n[keep] 临时目录保留: %s" % tmp)

    if FAILS:
        _state = "FAIL %s" % FAILS
    elif SKIPS:
        _state = "NOT PASS（%d 项判据未执行）" % len(SKIPS)
    else:
        _state = "PASS"
    print("\nRESULT: %s（%d 项断言）" % (_state, CHECKS))
    if FAILS:
        return 1
    if SKIPS:
        if "--allow-skip" in sys.argv:
            print("  [WARN] --allow-skip：跳过项按放行处理")
            return 0
        print("  NOT PASS: %d 项判据未执行（确认本机确实无法满足可加 --allow-skip）"
              % len(SKIPS))
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
