#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_auto_sync_lock.py — 「撞锁不再丢数据」与「回执收尾补轮」的回归
================================================================================

使用隔离目录和本地 Git 裸库。并发同步有界等待，真实推送后只补一轮回执。
显式拉取只允许审核后的快进，不处理用户的暂存、stash 或人工变基。

本用例守的性质
--------------
  T1  非等待抢锁仍是「撞锁返回空」（保留原语义，不把快路径改成阻塞）
  T2  等锁模式能拿到锁，且确实是等到的（耗时 ≥ 持锁方释放时刻）
  T3  等锁超时返回空串，不抛异常（调用方是热路径，抛异常等于带崩调用）
  T4  token 不符不释放别人的锁（否则旧进程会删掉新进程的锁）
  T5  回执补轮：只有回执改动时提交并推上 origin，工作区干净
  T6  回执补轮：混入非回执改动时整轮放弃（绝不顺手带走本轮之外的数据）
  T7  非 git 目录下安全返回 False（不抛）
  T10–18  快进、同名冲突、并发写入、删除、分歧、读取失败和已有 Git 操作

跑法
----
    python scripts/_test_auto_sync_lock.py        # 全绿 exit=0
    python scripts/_test_auto_sync_lock.py --keep # 保留临时目录
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import sync_evolution as se  # noqa: E402
from _test_isolation import git_fixture_diagnostic  # noqa: E402

FAILS = []
CHECKS = 0


def ck(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           "" if cond else ("   <- %s" % (detail,))))
    if not cond:
        FAILS.append(name)


def _git(args, cwd):
    return subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def _handover_tests(tmp):
    print("\n[T3a] 旧锁回收、并发换手、短写和独立日志")
    lock = tmp / se.AUTO_SYNC_LOCK

    def marker(token, previous=False):
        age = se.AUTO_SYNC_TTL + 1 if previous else 0
        return json.dumps({"pid": str(os.getpid()), "token": token, "ts": time.time() - age}).encode()

    lock.write_bytes(marker("live", previous=True))
    ck("活跃持有者即使超过旧 TTL 也不被抢占",
       se._acquire_auto_sync_lock() is None and json.loads(lock.read_bytes())["token"] == "live")
    se.release_auto_sync_lock("live")
    with mock.patch.object(se, "_pid_alive", return_value=None):
        lock.write_bytes(marker("unknown"))
        ck("无法判定的进程在期限内保留所有权", se._acquire_auto_sync_lock() is None)
        lock.write_bytes(marker("unknown", previous=True))
        ck("进程状态未知但 PID 有效，超时也不能擅自换手", se._acquire_auto_sync_lock() is None)
        buf = io.StringIO()
        with mock.patch.object(se, "_auto_lock_snapshot", side_effect=AssertionError("只读状态不能读取令牌")), \
                contextlib.redirect_stdout(buf):
            status = se.print_status(json_output=True)
        ck("只读状态仅报告锁是否存在", status == 0 and json.loads(buf.getvalue())["auto_lock_present"]
           and "unknown" not in buf.getvalue())
        se.release_auto_sync_lock("unknown")
    for bad_pid in (0, -1, True, 0x100000000, "bad"):
        stale = json.loads(marker("legacy", previous=True))
        stale["pid"] = bad_pid
        lock.write_bytes(json.dumps(stale).encode())
        with mock.patch.object(se, "_pid_alive", side_effect=AssertionError("非法 PID")):
            token = se._acquire_auto_sync_lock()
        ck("无有效 PID 的过期兼容锁可重新获得", bool(token), repr(bad_pid))
        se.release_auto_sync_lock(token)
    lock.write_bytes(b"")
    ck("新建空文件留出旧版填写宽限期", se._acquire_auto_sync_lock() is None)
    earlier = time.time() - 10
    os.utime(lock, (earlier, earlier))
    token = se._acquire_auto_sync_lock()
    ck("半写锁超过宽限且无有效 PID 时可恢复", bool(token))
    se.release_auto_sync_lock(token)

    replacement = marker("current-holder")
    def replace_holder(*_args):
        new_file = tmp / "replacement"
        new_file.write_bytes(replacement)
        os.replace(new_file, lock)
        return False

    lock.write_bytes(marker("exited"))
    with mock.patch.object(se, "_pid_alive", side_effect=replace_holder):
        acquired = se._acquire_auto_sync_lock()
    ck("判断原进程已退出期间的新持有者不被覆盖",
       acquired is None and lock.read_bytes() == replacement)
    retiring = se._retire_auto_lock
    def exchange_before_release(path, snapshot):
        replace_holder()
        return retiring(path, snapshot)
    lock.write_bytes(marker("earlier"))
    with mock.patch.object(se, "_retire_auto_lock", side_effect=exchange_before_release):
        se.release_auto_sync_lock("earlier")
    ck("释放前的换手不会删除新锁", lock.exists() and lock.read_bytes() == replacement)
    se.release_auto_sync_lock("current-holder")
    real_write = os.write
    for label, outcome in (("写入失败", OSError("fixture")),
                           ("只写一部分", lambda fd, data: real_write(fd, data[:3]))):
        with mock.patch.object(se.os, "write", side_effect=outcome):
            acquired = se._acquire_auto_sync_lock()
        ck(label + "不会宣称已获得锁，也不残留半写锁", not acquired and not lock.exists())

    external = tmp / "unrelated.log"
    external.write_bytes(replacement)
    os.link(external, lock)
    se.release_auto_sync_lock("current-holder")
    ck("锁与其他文件共用内容时拒绝读写和回收", lock.exists() and not se._acquire_auto_sync_lock())
    lock.unlink()
    logfile = tmp / "sync_auto.log"
    os.link(external, logfile)
    with mock.patch.object(se, "_auto_disabled", return_value=False), \
            mock.patch.object(se, "_probe_private_remote", return_value=("fixture", "configured")), \
            mock.patch.object(se.subprocess, "Popen") as spawn:
        started = se.auto_sync_private_evolution()
    ck("独立日志不可用时不改写其他文件，也不启动后台作业",
       not started and not spawn.called and external.read_bytes() == replacement)
    logfile.unlink()

    # 三个独立解释器同时回收已过期的兼容锁，令牌获得者等待全部结果后才释放。
    children = tmp / "parallel"
    children.mkdir()
    (children / se.AUTO_SYNC_LOCK).write_text('{"ts":1}', encoding="utf-8")
    worker = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import sync_evolution as se
se.EVOLUTION_DIR = root = Path(sys.argv[2])
slot = sys.argv[3]
def barrier(prefix, value):
    (root / (prefix + slot)).write_text(value)
    deadline = time.monotonic() + 20
    while len(list(root.glob(prefix + "*"))) != 3:
        if time.monotonic() > deadline:
            raise TimeoutError(prefix)
        time.sleep(0.01)
barrier("ready-", "")
owner = se._acquire_auto_sync_lock()
barrier("held-", "yes" if owner else "no")
if owner:
    se.release_auto_sync_lock(owner)
"""
    def run(n):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", worker,
                               str(SCRIPT_DIR), str(children), str(n)],
                              cwd=children, capture_output=True, timeout=60)
    with ThreadPoolExecutor(max_workers=3) as pool:
        statuses = list(pool.map(run, range(3)))
    result = [p.read_text() for p in children.glob("held-*")]
    ck("三进程同时回收过期锁时只有一个持有者，释放后不留令牌",
       all(p.returncode == 0 for p in statuses) and sorted(result) == ["no", "no", "yes"]
       and not (children / se.AUTO_SYNC_LOCK).exists(),
       [p.returncode for p in statuses])


def main():
    keep = "--keep" in sys.argv
    tmp = Path(tempfile.mkdtemp(prefix="autosync-lock-"))
    orig_evo = se.EVOLUTION_DIR
    sandbox = mock.patch.dict(os.environ, {
        "AUTO_SKILLS_SYNC_DISABLE": "1", "AUTO_SKILLS_MEMORY_DIR": str(tmp / "evo/memory"),
        "AUTO_SKILLS_JOURNAL_DIR": str(tmp / "operation-log"),
        "GIT_CONFIG_GLOBAL": str(tmp / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0"})
    sandbox.start()
    try:
        # -- 锁语义 ---------------------------------------------------------- #
        print("\n[T1] 撞锁语义（等锁模式不改变快路径的行为）")
        se.EVOLUTION_DIR = tmp
        t1 = se._acquire_auto_sync_lock()
        ck("首次抢锁成功", bool(t1), t1)
        t2 = se._acquire_auto_sync_lock()
        ck("非等待抢锁：撞锁返回空（原语义保留）", not t2, t2)

        print("\n[T2] 等锁模式：撞锁不再等于丢数据")
        holder_done = []

        def _release_later():
            time.sleep(1.2)
            se.release_auto_sync_lock(t1)
            holder_done.append(time.time())

        th = threading.Thread(target=_release_later)
        th.start()
        started = time.time()
        t3 = se._acquire_auto_sync_lock_wait(max_wait=10.0, poll=0.3)
        elapsed = time.time() - started
        th.join()
        ck("等锁模式下最终拿到锁", bool(t3), t3)
        ck("确实是等到的（耗时 ≥ 持锁方释放时刻）", elapsed >= 1.0, round(elapsed, 2))
        se.release_auto_sync_lock(t3)
        ck("释放自己那把后锁文件消失", not (tmp / se.AUTO_SYNC_LOCK).exists(),
           list(tmp.iterdir()))

        print("\n[T3] 等锁超时与 token 隔离")
        t4 = se._acquire_auto_sync_lock()
        t_none = se._acquire_auto_sync_lock_wait(max_wait=0.8, poll=0.2)
        ck("等待超时返回空串（不抛）", t_none == "", t_none)
        se.release_auto_sync_lock("bogus-token")
        ck("token 不符不释放别人的锁", (tmp / se.AUTO_SYNC_LOCK).exists(), None)
        se.release_auto_sync_lock(t4)
        _handover_tests(tmp)
        ck("持锁方自己释放后消失", not (tmp / se.AUTO_SYNC_LOCK).exists(), None)

        print("\n[T7] 非 git 目录下补轮安全返回（不抛）")
        plain = tmp / "not-a-repo"
        plain.mkdir(parents=True, exist_ok=True)
        se.EVOLUTION_DIR = plain
        r = se._flush_receipts_commit("abc123")
        ck("非 git 目录返回 False 且不抛", r is False, r)

        print("\n[T19] 上传锁只能由真正干活的子进程持有（父进程不碰锁，环境 token 不得绕过）")
        # 生产形状：`auto_sync_private_evolution` 由一次 CLI 调用触发，派生子进程后立刻退出；
        # 真正干活的是 detached 的 --auto 子进程。早先由父进程抢锁、把 token 交给子进程，
        # 于是锁里记的是**已死的父 pid**——下一个调用者据此回收并再派一路 push（实测：
        # 持锁子进程仍在跑时 _acquire_auto_sync_lock 返回了 token）。改成「派生后把持有者
        # 改写成子进程 pid」只是把窗口变窄，且环境里的 token 仍能完全绕过锁（独立复查指出）。
        # 现在口径：父进程一个锁文件都不建，--auto 自己抢锁、且不读任何环境 token。
        import types
        se.EVOLUTION_DIR = tmp
        lock19 = se.EVOLUTION_DIR / se.AUTO_SYNC_LOCK
        iso_envs = (*se.policy.ISOLATION_ENVS, "AUTO_SKILLS_SYNC_DISABLE", "AUTO_SYNC_TOKEN")
        saved19 = {k: os.environ.pop(k) for k in iso_envs if k in os.environ}
        real_sub19 = se.subprocess
        real_remote19 = se._probe_private_remote
        spawned19 = {}

        class _FakeProc19(object):
            pid = 4242

        def _fake_popen19(argv, **kwargs):
            spawned19["argv"] = list(argv)
            spawned19["env"] = dict(kwargs.get("env") or {})
            return _FakeProc19()

        try:
            # --- 19a: 父进程侧只派生子进程，自己不建锁、不传 token ---------------
            se.subprocess = types.SimpleNamespace(Popen=_fake_popen19,
                                                 DEVNULL=subprocess.DEVNULL)
            se._probe_private_remote = lambda: ("https://example.invalid/private.git", "configured")
            ok19 = se.auto_sync_private_evolution()
            ck("父进程派生成功", ok19 is True, ok19)
            ck("派生的确实是 --auto 子进程",
               (spawned19.get("argv") or [None])[-1] == "--auto", spawned19.get("argv"))
            ck("派生环境里没有 AUTO_SYNC_TOKEN（不再把锁交给子进程）",
               "AUTO_SYNC_TOKEN" not in (spawned19.get("env") or {}),
               [k for k in (spawned19.get("env") or {}) if k.startswith("AUTO_SYNC")])
            ck("父进程自己一个锁文件都没建（锁只能来自子进程）",
               not lock19.exists(), [p.name for p in tmp.iterdir()])
        finally:
            se.subprocess = real_sub19
            se._probe_private_remote = real_remote19

        # --- 19b: --auto 必须自己抢锁；环境 token 不能变成无锁后门 --------------
        recorded19 = []
        held19 = []          # 每次「上传」发生时：(锁文件是否存在, 锁里 pid 是否本进程)
        orig_sync19 = se.sync_private_evolution
        orig_wait19 = se._acquire_auto_sync_lock_wait

        def _stub_sync19(*a, **k):
            # 上传必须发生在**持锁期间**：把 release 提到 sync 之前，锁等于没用。
            # 只在调用前后看锁态是抓不住这种改法的（独立复查在副本上实测仍 76/76 全绿）。
            holder = {}
            try:
                raw = lock19.read_text(encoding="utf-8").strip() if lock19.exists() else ""
                holder = json.loads(raw) if raw else {}
            except Exception:
                holder = {}
            held19.append((lock19.exists(), holder.get("pid") == os.getpid()))
            recorded19.append(1)
            return True

        se.sync_private_evolution = _stub_sync19
        holder19 = se._acquire_auto_sync_lock()
        ck("前置：另一路正在持锁", bool(holder19), holder19)

        # 19a 捕获的 argv/env 必须喂给 19b：否则「父进程加一个旁路环境变量」或
        # 「派生子进程时多带一个 --no-lock 参数，--auto 认它就跳锁」这类改法在测试里
        # 完全看不到（独立复查在副本上实测 F2/F3 全绿）。
        child_argv19 = list(spawned19.get("argv") or [])
        child_env19 = dict(spawned19.get("env") or {})
        auto_argv19 = (["sync_evolution.py"] + child_argv19[2:]
                       if len(child_argv19) > 2 else ["sync_evolution.py", "--auto"])

        def _run_auto19(token_env=None):
            recorded19.clear()
            held19.clear()
            backup_env19 = {k: os.environ.get(k) for k in list(os.environ)
                            if k.startswith("AUTO_")}
            for k in list(backup_env19):
                if k not in child_env19:
                    os.environ.pop(k, None)
            for k, v in child_env19.items():
                if k.startswith("AUTO_"):
                    os.environ[k] = v
            os.environ.pop("AUTO_SYNC_TOKEN", None)
            if token_env is not None:
                os.environ["AUTO_SYNC_TOKEN"] = token_env
            argv19 = sys.argv
            sys.argv = list(auto_argv19)
            try:
                se.main()
            except SystemExit:
                pass
            finally:
                sys.argv = argv19
                for k in [k for k in os.environ if k.startswith("AUTO_")]:
                    os.environ.pop(k, None)
                for k, v in backup_env19.items():
                    if v is not None:
                        os.environ[k] = v
            return len(recorded19)

        try:
            # 等锁上限压到 0.6s：测的是「撞锁就放弃」，不是真的等 90s
            se._acquire_auto_sync_lock_wait = (
                lambda *a, **k: orig_wait19(max_wait=0.6, poll=0.2))
            ck("环境无 token 时撞锁不得上传", _run_auto19() == 0, None)
            ck("环境伪造 AUTO_SYNC_TOKEN 时撞锁也不得上传（无锁后门已封）",
               _run_auto19("bogus-token") == 0, None)
            ck("撞锁那两轮里根本没有发生上传（桩未被调用）", held19 == [], held19)
            se.release_auto_sync_lock(holder19)
            holder19 = ""
            ck("锁空出来后 --auto 自己抢到锁并上传", _run_auto19() == 1, None)
            ck("上传那一刻确实持有锁、锁里记的正是本进程 pid",
               held19 == [(True, True)], held19)
            ck("跑完不残留锁（自己那把已释放）", not lock19.exists(),
               [p.name for p in tmp.iterdir()])
        finally:
            se.sync_private_evolution = orig_sync19
            se._acquire_auto_sync_lock_wait = orig_wait19
            se.release_auto_sync_lock(holder19)
            for k, v in saved19.items():
                os.environ[k] = v
            try:
                lock19.unlink()
            except Exception:
                pass

        print("\n[T20] SYNC_DISABLE 按真值判（写 0/false 视为「明确没禁用」）")
        # 非空即真会把 `AUTO_SKILLS_SYNC_DISABLE=0` 当成禁用——一个显式的 false 静默
        # 关掉上传，事后只能靠「为什么这轮没同步」去猜。
        # 本组验的是「未被隔离时」的开关真值：外层（门禁 / CI）只要设了任一路径型隔离
        # 变量，auto_sync_private_evolution 第 2 条硬约束就会直接 return False，四条
        # 断言测到的便永远是隔离闸而不是开关。先摘掉、跑完原样挂回。
        _iso20 = {k: os.environ.pop(k) for k in (*se.policy.ISOLATION_ENVS,
                                                    "AUTO_SKILLS_SYNC_DISABLE") if k in os.environ}
        se.EVOLUTION_DIR = tmp
        spawned20 = {}

        class _FakeProc20(object):
            pid = 4343

        def _fake_popen20(argv, **kwargs):
            spawned20["argv"] = list(argv)
            return _FakeProc20()

        real_sub20 = se.subprocess
        real_remote20 = se._probe_private_remote
        try:
            se.subprocess = types.SimpleNamespace(Popen=_fake_popen20,
                                                 DEVNULL=subprocess.DEVNULL)
            se._probe_private_remote = lambda: ("https://example.invalid/private.git", "configured")
            for val, expect in (("0", True), ("false", True), ("1", False), ("", True)):
                if val:
                    os.environ["AUTO_SKILLS_SYNC_DISABLE"] = val
                    label = val
                else:
                    os.environ.pop("AUTO_SKILLS_SYNC_DISABLE", None)
                    label = "<unset>"
                r = se.auto_sync_private_evolution()
                ck("SYNC_DISABLE=%s => 派生=%s" % (label, expect), r is expect, r)
        finally:
            se.subprocess = real_sub20
            se._probe_private_remote = real_remote20
            os.environ.pop("AUTO_SKILLS_SYNC_DISABLE", None)
            for _k20, _v20 in _iso20.items():
                os.environ[_k20] = _v20
            try:
                (tmp / se.AUTO_SYNC_LOCK).unlink()
            except Exception:
                pass

        # -- 回执补轮（真 git 仓库，真 origin）------------------------------ #
        print("\n[T5] 回执补轮：只认回执路径，且真的推上 origin")
        git_ok = _git(["--version"], tmp).returncode == 0
        if not git_ok:
            ck("git 可用（否则 T5/T6 无法验证）", False, "git 不在 PATH")
        else:
            evo = tmp / "evo"
            origin = tmp / "origin.git"
            evo.mkdir(parents=True, exist_ok=True)
            _git(["init", "--bare", "-b", "main", str(origin)], tmp)
            _git(["init", "-b", "main"], evo)
            _git(["config", "user.email", "test@example.com"], evo)
            _git(["config", "user.name", "autosync-test"], evo)
            _git(["remote", "add", "origin", str(origin)], evo)
            summary_dir = evo / "journal" / "v1"
            summary_dir.mkdir(parents=True, exist_ok=True)
            (evo / "registry" / "index").mkdir(parents=True, exist_ok=True)
            (evo / "stats").mkdir(exist_ok=True)
            seed_usage = '{"event":"route.dispatch","skills":["first"]}\n'
            new_usage = '{"event":"route.dispatch","skills":["second"]}\n'
            def current_head():
                return _git(["rev-parse", "HEAD"], evo).stdout.strip()

            def summary():
                return json.dumps({"event": "repo.push", "commit": current_head()[:12],
                                   "ts": "2026-12-01T12:30:45.000001", "ok": True,
                                   "pushed": True, "files": 1}) + "\n"

            (evo / "stats" / "skill-usage-test.jsonl").write_text(seed_usage, encoding="utf-8")
            _git(["add", "-A"], evo)
            _git(["commit", "-m", "seed"], evo)
            setup_push = _git(["push", "-u", "origin", "main"], evo)
            ck("本地测试远端接收首个提交", setup_push.returncode == 0, git_fixture_diagnostic(setup_push))
            se.EVOLUTION_DIR = evo

            before = current_head()
            receipt1 = summary()
            rel = "journal/v1/ops-test.jsonl"
            (evo / rel).write_text(receipt1, encoding="utf-8")
            wrong = "0000000" if not before.startswith("0000000") else "1111111"
            ck("提交标识不对应当前 HEAD 时不补回执",
               not se._flush_receipts_commit(wrong) and current_head() == before)

            # 混入非回执改动时整轮放弃，包括同在 registry/ 的其他数据。
            usage = evo / "stats" / "skill-usage-test.jsonl"
            usage.write_text(seed_usage + new_usage, encoding="utf-8")
            r_mixed = se._flush_receipts_commit(before[:12])
            ck("混入非回执改动时整轮放弃（不提交）", r_mixed is False and before == current_head())
            usage.write_text(seed_usage, encoding="utf-8")
            index = evo / "registry" / "index" / "projects-test.jsonl"
            index.write_text('{"pid":"ab12345678"}\n', encoding="utf-8")
            ck("同在 registry/ 的索引也不属于回执",
               not se._flush_receipts_commit(before[:12]) and current_head() == before)
            index.unlink()

            event = "registry/projects/ab/ab12345678/events-test.jsonl"
            (evo / event).parent.mkdir(parents=True)
            stamp = "2026-12-01T12:30:45+00:00"
            row = {"v": 1, "stage": "push", "at": stamp, "pid": "ab12345678",
                   "machine": {"host": "test"}, "actor": "sync_evolution", "result": "pushed",
                   "pushed": {"commit": before[:12], "repo": "example", "branch": "main", "at": stamp}}
            (evo / event).write_text(json.dumps(row) + "\n", encoding="utf-8")
            r_only = se._flush_receipts_commit(before[:12], allowed={rel, event}, expected_head=before)
            st = _git(["status", "--porcelain"], evo).stdout.strip()
            head_local = _git(["rev-parse", "HEAD"], evo).stdout.strip()
            head_origin = _git(["--git-dir", str(origin), "rev-parse", "main"], tmp).stdout.strip()
            ck("只有回执改动时补轮成功", r_only is True, r_only)
            ck("补轮后工作区干净", st == "", st)
            ck("补轮后 HEAD 与 origin 一致", head_local == head_origin and bool(head_local),
               (head_local[:7], head_origin[:7]))
            files = _git(["show", "--format=", "--name-only", "HEAD"], evo).stdout
            ck("补轮提交里只有两份回执文件", set(files.strip().splitlines()) == {rel, event}, files)

        print("\n[T6] 无脏数据时补轮是空操作")
        if git_ok:
            r_clean = se._flush_receipts_commit(head_local[:12])
            ck("工作区本就干净时返回 True 且不产生提交",
               r_clean is True and current_head() == head_local, r_clean)

        print("\n[T8] 已跟踪的回执文件被修改（' M path' 形态，首行前导空格被 strip）")
        # 这一条是被真事打出来的：原来的解析按固定偏移切 line[3:]，而 run_git_cmd
        # 对 stdout 整串 strip 会吃掉首行的前导空格，于是 `" M journal/x"` 变成
        # `"M journal/x"`、切出来是 `ournal/x`，前缀判据失效、补轮被误跳过。
        # 上面 T5 只造了**未跟踪**文件（"?? path"），恰好不吃这个空格 —— 判据不足。
        if git_ok:
            (summary_dir / "ops-tracked.jsonl").write_text(receipt1, encoding="utf-8")
            _git(["add", "-A"], evo)
            _git(["commit", "-m", "track receipt"], evo)
            _git(["push", "origin", "main"], evo)
            # 现在把它改成"已跟踪且被修改"：porcelain 首行会是 " M journal/..."
            (summary_dir / "ops-tracked.jsonl").write_text(receipt1 + summary(), encoding="utf-8")
            r_tracked = se._flush_receipts_commit(current_head()[:12])
            st2 = _git(["status", "--porcelain"], evo).stdout.strip()
            ck("已跟踪回执文件的修改也能被补轮带走", r_tracked is True, r_tracked)
            ck("补轮后仍干净", st2 == "", st2)

        print("\n[T9] 记忆同步关闭：已跟踪的 memory/ 改动既不进暂存、也不进 status")
        # 这一条是被独立复查抓出来的真漏洞：info/exclude 只挡**未跟踪**文件，
        # memory/ 一旦入库（用户开过同步就是已跟踪），关开关也拦不住 `git add -A`
        # 继续把改动提交上去。修法是同名的 pathspec（:(exclude)memory）同时作用于
        # add 与 status；这里逐个断言，并给出「开着就该暂存」的反向对照，
        # 否则判据会退化成「什么都不做也能过」。
        if git_ok:
            (evo / "memory").mkdir(exist_ok=True)
            (evo / "memory" / "MEMORY.md").write_text("seed\n", encoding="utf-8")
            _git(["add", "-A"], evo)
            _git(["commit", "-m", "track memory"], evo)
            _git(["push", "origin", "main"], evo)
            (evo / "memory" / "MEMORY.md").write_text("seed\nnew\n", encoding="utf-8")

            orig_enabled = se.memory_sync_enabled
            se.memory_sync_enabled = lambda: False
            try:
                se._stage_all(False)
                staged = _git(["diff", "--cached", "--name-only"], evo).stdout.strip()
                ck("关闭态：memory/ 的改动没被暂存", "memory/" not in staged, staged or "(空)")
                _c, out_off, _e = se._status_porcelain(False, short=True)
                ck("关闭态：status 里也看不到 memory/（否则 has_changes 恒真）",
                   "memory/" not in (out_off or ""), out_off or "(空)")
                # 反向对照：同一个仓库、同一处改动，开着就必须进暂存
                se._stage_all(True)
                staged_on = _git(["diff", "--cached", "--name-only"], evo).stdout.strip()
                ck("开启态：同一处改动进暂存（判据不恒绿）", "memory/MEMORY.md" in staged_on, staged_on)
                # 回执补轮不该被「关着开关时脏着的记忆」整轮挡住
                _git(["reset", "--quiet"], evo)
                (summary_dir / "ops-off.jsonl").write_text(summary(), encoding="utf-8")
                r_off = se._flush_receipts_commit(current_head()[:12])
                st_off = _git(["status", "--porcelain"], evo).stdout.strip()
                ck("关闭态：脏着的记忆不挡住回执补轮", r_off is True, r_off)
                ck("补轮只带走回执，记忆仍留在工作区", "memory/MEMORY.md" in st_off
                   and "journal/v1/ops-off.jsonl" not in st_off, st_off.replace("\n", " | "))
            finally:
                se.memory_sync_enabled = orig_enabled
                (evo / "memory" / "MEMORY.md").write_text("seed\n", encoding="utf-8")

        if git_ok:
            _check_pull_workflow(evo, origin, tmp)
    finally:
        se.EVOLUTION_DIR = orig_evo
        sandbox.stop()
        if not keep:
            shutil.rmtree(str(tmp), ignore_errors=True)
        else:
            print("\n[keep] 临时目录保留: %s" % tmp)

    print("\nRESULT: %s（%d 项断言）" % ("PASS" if not FAILS else "FAIL %s" % FAILS, CHECKS))
    return 0 if not FAILS else 1


def _check_pull_workflow(evo, origin, tmp):
    """验证真实的快进和失败路径。所有 Git 写入都限定在临时仓库。"""
    other = tmp / "other-clone"

    def git(*args, cwd=evo):
        p = _git(list(args), cwd)
        if p.returncode:
            raise RuntimeError("临时仓库准备失败（%s, rc=%s）" % (args[0], p.returncode))
        return p.stdout.strip()

    def publish(rel, text):
        path = other / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8")
        git("add", "--", rel, cwd=other)
        git("commit", "-m", "other device", cwd=other)
        git("push", "origin", "main", cwd=other)
        return git("rev-parse", "HEAD", cwd=other)

    def head():
        return git("rev-parse", "HEAD")

    def snapshot():
        return (head(), git("diff", "--cached", "--name-status"), git("stash", "list"),
                memory.read_bytes() if memory.exists() else None)

    git("clone", str(origin), str(other), cwd=tmp)
    git("config", "user.email", "other@example.invalid", cwd=other)
    git("config", "user.name", "other", cwd=other)
    memory = evo / "memory/MEMORY.md"
    source = memory.read_bytes()
    rel = "memory/MEMORY.md"

    print("\n[T10] 本机关闭记忆同步且存在未提交改动，仍能快进无关文件")
    receipt = json.dumps({"event": "repo.push", "commit": head()[:12],
                          "ts": "2026-12-01T12:30:47.000003", "ok": True,
                          "pushed": True, "files": 2}) + "\n"
    remote10 = publish("journal/v1/ops-other.jsonl", receipt)
    memory.write_text("seed\ndirty\n", encoding="utf-8")
    with mock.patch.object(se, "memory_sync_enabled", return_value=False):
        rc = se._pull_rebase()
    ck("旧拉取接口保留成功整数返回值", type(rc) is int and rc == 0, rc)
    ck("远端提交确实被拉下来", head() == remote10)
    ck("远端流水在工作区可读", (evo / "journal/v1/ops-other.jsonl").read_text() == receipt)
    ck("拉取后本机改动未改变", memory.read_text(encoding="utf-8") == "seed\ndirty\n")
    ck("正常拉取不产生 stash", not git("stash", "list"))

    print("\n[T11] 对端更新了未启用同步的记忆，本机暂停快进")
    remote11 = publish(rel, "remote-11\n")
    saved11 = snapshot()
    with mock.patch.object(se, "memory_sync_enabled", return_value=False):
        rc = se._pull_rebase()
    ck("关闭记忆同步时拒绝对端记忆写入", rc != 0 and "memory-off" in se._AUTO_SYNC_STATE, rc)
    ck("保留本机版本和暂存状态", snapshot() == saved11)
    ck("没有留下冲突阶段", not git("ls-files", "--unmerged"))
    ck("本机仍在原提交", head() == remote10 and head() != remote11)

    print("\n[T12] 已存在的用户 stash 及未跟踪文件均不受影响")
    memory.write_bytes(source)
    seeded = evo / "memory/seed-stash.md"
    seeded.write_text("seeded\n", encoding="utf-8")
    git("add", "--", "memory/seed-stash.md")
    git("stash", "push", "-q", "-m", "pre-existing-stash", "--", "memory/seed-stash.md")
    stash = git("rev-parse", "refs/stash")
    ck("前置 stash 已建立且文件从工作区移走", bool(stash) and not seeded.exists())
    untracked = evo / "memory/untracked-probe.md"
    untracked.write_text("probe\n", encoding="utf-8")
    with mock.patch.object(se, "memory_sync_enabled", return_value=True):
        rc = se._pull_rebase()
    ck("启用记忆后可正常拉取", rc == 0 and head() == remote11, rc)
    ck("拉到了对端记忆", memory.read_text(encoding="utf-8") == "remote-11\n")
    ck("没有弹出用户 stash", git("rev-parse", "refs/stash") == stash and not seeded.exists())
    ck("未跟踪文件原样保留", untracked.read_text(encoding="utf-8") == "probe\n")

    print("\n[T13] 获取远端时本地并发写入，同名改动必须留在原地")
    prior = memory.read_bytes()
    remote13 = publish(rel, "remote-13\n")
    injected = []
    run = se.policy._git

    def write_after_fetch(root, *args, **kwargs):
        result = run(root, *args, **kwargs)
        if args[0] == "fetch" and not injected:
            injected.append(True)
            memory.write_text("new during pull\n", encoding="utf-8")
        return result

    with mock.patch.object(se, "memory_sync_enabled", return_value=True), \
            mock.patch.object(se.policy, "_git", side_effect=write_after_fetch):
        rc = se._pull_rebase()
    ck("确实在拉取期间写进本地新版本", injected == [True])
    ck("同名冲突暂停合入", rc != 0 and "local-file-changed" in se._AUTO_SYNC_STATE, rc)
    ck("原分支未变", head() == remote11)
    ck("并发写入的记忆原样留在工作区",
       memory.read_text(encoding="utf-8") == "new during pull\n")
    ck("索引没有冲突标记", not git("ls-files", "--unmerged"))
    ck("没有创建新 stash 或移除原有 stash", git("rev-parse", "refs/stash") == stash)

    print("\n[T14] 多文件改动时，用户的暂存与工作区版本各自保留")
    user = evo / "memory/USER.md"
    user.write_text("staged\n", encoding="utf-8")
    git("add", "--", "memory/USER.md")
    user.write_text("working\n", encoding="utf-8")
    saved14 = snapshot()
    with mock.patch.object(se, "memory_sync_enabled", return_value=True):
        rc = se._pull_rebase()
        ck("冲突时不改动任何版本", rc != 0 and snapshot() == saved14)
        ck("本机暂存内容保留", git("show", ":memory/USER.md") == "staged")
        ck("本机未暂存内容保留", user.read_text(encoding="utf-8") == "working\n")
        memory.write_bytes(prior)
        rc = se._pull_rebase()
    ck("仅解决重叠文件即可快进", rc == 0 and head() == remote13, rc)
    ck("快进也保留无关暂存与未暂存内容",
       git("show", ":memory/USER.md") == "staged" and user.read_text(encoding="utf-8") == "working\n")

    print("\n[T15] 对端删除已有本地编辑的路径时，不丢用户内容")
    before_delete = memory.read_bytes()
    remote15 = publish(rel, None)
    memory.write_text("local edit 15\n", encoding="utf-8")
    saved15 = snapshot()
    with mock.patch.object(se, "memory_sync_enabled", return_value=True):
        rc = se._pull_rebase()
        ck("删除和修改冲突时保留所有本机状态", rc != 0 and snapshot() == saved15)
        ck("本机记忆原样留在原路径", memory.read_text(encoding="utf-8") == "local edit 15\n")
        ck("没有生成新的 stash", git("rev-parse", "refs/stash") == stash)
        ck("索引不留未合并条目", not git("ls-files", "--unmerged"))
        memory.write_bytes(before_delete)
        rc = se._pull_rebase()
    ck("无本地改动时可正常应用已授权的删除", rc == 0 and head() == remote15 and not memory.exists())

    print("\n[T16] 分支分歧时保留双方原始提交")
    git("commit", "-m", "user staged data", "--only", "--", "memory/USER.md")
    (evo / "README.md").write_text("local commit\n", encoding="utf-8")
    git("add", "--", "README.md")
    git("commit", "-m", "local edit")
    local16 = head()
    remote16 = publish("README.md", "different edit\n")
    rc = se._pull_rebase()
    ck("分歧返回非零", rc != 0 and "remote-diverged" in se._AUTO_SYNC_STATE, rc)
    ck("未启动变基", not se._rebase_in_progress())
    ck("本地与远端各自的 HEAD 均未改写",
       head() == local16 and git("rev-parse", "HEAD", cwd=other) == remote16)
    ck("本机没有冲突内容", not git("ls-files", "--unmerged")
       and (evo / "README.md").read_text(encoding="utf-8") == "local commit\n")
    ck("分歧处理没有改变用户 stash", git("rev-parse", "refs/stash") == stash)

    print("\n[T17] 获得的远端状态不完整时，不能按空树执行")
    saved17 = snapshot()
    original_ref = se.policy._reference

    def no_ref(root, ref):
        return "" if ref == "FETCH_HEAD" else original_ref(root, ref)

    with mock.patch.object(se.policy, "_reference", side_effect=no_ref):
        ck("远端引用不可读时拒绝拉取", se._pull_rebase() != 0)
        ck("报告无法确定远端提交", "no-remote-commit" in se._AUTO_SYNC_STATE)
    ck("缺失引用不清理本地路径或暂存", snapshot() == saved17)
    ck("真实远端引用仍能读取", original_ref(evo, "FETCH_HEAD") == remote16)
    for raw in (b":100644 000000 bad", b":100644 000000 bad\0", b"unknown\0README.md\0"):
        try:
            list(se.policy._raw_entries(raw))
        except se.policy.PolicyError:
            ck("不完整文件清单明确报错", True)
        else:
            ck("不完整文件清单明确报错", False)

    print("\n[T18] 仓库已有用户发起的变基时，拉取与同步均不干预")
    # 这里是模拟用户先前发起的操作。被测同步代码不得启动或中止变基。
    user_rebase = _git(["rebase", "origin/main"], evo)
    ck("前置变基确实遇到冲突", user_rebase.returncode != 0 and se._rebase_in_progress())
    try:
        saved18 = snapshot()
        stages = git("ls-files", "--unmerged")
        ck("前置状态有真实冲突记录", bool(stages))
        rc = se._pull_rebase()
        synced = se.sync_private_evolution(notify=False)
        ck("旧接口报告拉取失败", rc != 0)
        ck("同步拒绝创建新提交", synced is False)
        ck("没有修改 HEAD、暂存或 stash", snapshot() == saved18)
        ck("未动用户的变基与冲突状态",
           se._rebase_in_progress() and git("ls-files", "--unmerged") == stages)
    finally:
        if se._rebase_in_progress():
            git("rebase", "--abort")


if __name__ == "__main__":
    sys.exit(main())
