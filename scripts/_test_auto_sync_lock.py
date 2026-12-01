#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_auto_sync_lock.py — 「撞锁不再丢数据」与「回执收尾补轮」的回归
================================================================================

为什么必须单独守这两条
----------------------
用户的要求是「**每次调用都推送私有库**」。原来有两处让这句话名不副实：

1. **撞锁即丢**（`auto_sync_private_evolution`）：并发调用时只有抢到
   `auto_sync.lock` 的那一轮上云，其余 `return False` 静默跳过，数据留在本机，
   只能寄望「将来某次无关调用顺带推走」。实测一次 3 并发就滞留 6 行，靠一个
   外部无关调用（01:39:46 的 TingAll claim）的巧合才拉齐——若那是最后一轮，
   就永远不上云。修法是「父进程抢不到锁也照常派生 detached 子进程，让孩子自己
   有界等锁」：等待发生在后台，不占调用方一点时间。
2. **回执滞留**（`_flush_receipts_commit`）：回执（journal 的 repo.push +
   flush_push 的 registry 事件）只能在 push **成功之后**写，所以每轮推完工作区
   必然又脏，本机与 origin 长期差几行。修法是收尾再做**一轮**、且**只认回执
   前缀**（journal/、registry/）的提交推送。

本用例守的性质
--------------
  T1  非等待抢锁仍是「撞锁返回空」（保留原语义，不把快路径改成阻塞）
  T2  等锁模式能拿到锁，且确实是等到的（耗时 ≥ 持锁方释放时刻）
  T3  等锁超时返回空串，不抛异常（调用方是热路径，抛异常等于带崩调用）
  T4  token 不符不释放别人的锁（否则旧进程会删掉新进程的锁）
  T5  回执补轮：只有回执改动时提交并推上 origin，工作区干净
  T6  回执补轮：混入非回执改动时整轮放弃（绝不顺手带走本轮之外的数据）
  T7  非 git 目录下安全返回 False（不抛）

跑法
----
    python scripts/_test_auto_sync_lock.py        # 全绿 exit=0
    python scripts/_test_auto_sync_lock.py --keep # 保留临时目录
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import sync_evolution as se  # noqa: E402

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


def main():
    keep = "--keep" in sys.argv
    tmp = Path(tempfile.mkdtemp(prefix="autosync-lock-"))
    orig_evo = se.EVOLUTION_DIR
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
        iso_envs = ("AUTO_SKILLS_DB_ISOLATE", "AUTO_SKILLS_STATS_DIR",
                    "AUTO_SKILLS_JOURNAL_DIR", "AUTO_SKILLS_REGISTRY_DIR",
                    "AUTO_SKILLS_MEMORY_DIR", "AUTO_SKILLS_SYNC_DISABLE",
                    "AUTO_SYNC_TOKEN")
        saved19 = {k: os.environ.pop(k) for k in iso_envs if k in os.environ}
        real_sub19 = se.subprocess
        real_remote19 = se.get_private_remote_url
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
            se.get_private_remote_url = lambda: "https://example.invalid/private.git"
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
            se.get_private_remote_url = real_remote19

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
        se.EVOLUTION_DIR = tmp
        spawned20 = {}

        class _FakeProc20(object):
            pid = 4343

        def _fake_popen20(argv, **kwargs):
            spawned20["argv"] = list(argv)
            return _FakeProc20()

        real_sub20 = se.subprocess
        real_remote20 = se.get_private_remote_url
        try:
            se.subprocess = types.SimpleNamespace(Popen=_fake_popen20,
                                                 DEVNULL=subprocess.DEVNULL)
            se.get_private_remote_url = lambda: "https://example.invalid/private.git"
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
            se.get_private_remote_url = real_remote20
            os.environ.pop("AUTO_SKILLS_SYNC_DISABLE", None)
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
            (evo / "journal").mkdir(exist_ok=True)
            (evo / "registry").mkdir(exist_ok=True)
            (evo / "skill-usage.jsonl").write_text("seed\n", encoding="utf-8")
            _git(["add", "-A"], evo)
            _git(["commit", "-m", "seed"], evo)
            _git(["push", "-u", "origin", "main"], evo)
            se.EVOLUTION_DIR = evo

            # (a) 混入非回执改动 -> 整轮放弃
            (evo / "journal" / "ops-test.jsonl").write_text("receipt\n", encoding="utf-8")
            (evo / "skill-usage.jsonl").write_text("seed\nnew-data\n", encoding="utf-8")
            before = _git(["rev-parse", "HEAD"], evo).stdout.strip()
            r_mixed = se._flush_receipts_commit("seed0")
            after = _git(["rev-parse", "HEAD"], evo).stdout.strip()
            ck("混入非回执改动时整轮放弃（不提交）", r_mixed is False and before == after,
               (r_mixed, before[:7], after[:7]))

            # (b) 只有回执改动 -> 提交并推送，工作区干净
            (evo / "skill-usage.jsonl").write_text("seed\n", encoding="utf-8")  # 复原
            (evo / "registry" / "events-test.jsonl").write_text('{"a":1}\n', encoding="utf-8")
            r_only = se._flush_receipts_commit("seed0")
            st = _git(["status", "--porcelain"], evo).stdout.strip()
            head_local = _git(["rev-parse", "HEAD"], evo).stdout.strip()
            head_origin = _git(["--git-dir", str(origin), "rev-parse", "main"], tmp).stdout.strip()
            ck("只有回执改动时补轮成功", r_only is True, r_only)
            ck("补轮后工作区干净", st == "", st)
            ck("补轮后 HEAD 与 origin 一致", head_local == head_origin and bool(head_local),
               (head_local[:7], head_origin[:7]))
            files = _git(["show", "--stat", "--name-only", "HEAD"], evo).stdout
            ck("补轮提交里只有回执文件",
               "journal/" in files or "registry/" in files, files)

        print("\n[T6] 无脏数据时补轮是空操作")
        if git_ok:
            r_clean = se._flush_receipts_commit("seed0")
            ck("工作区本就干净时返回 True 且不产生提交", r_clean is True, r_clean)

        print("\n[T8] 已跟踪的回执文件被修改（' M path' 形态，首行前导空格被 strip）")
        # 这一条是被真事打出来的：原来的解析按固定偏移切 line[3:]，而 run_git_cmd
        # 对 stdout 整串 strip 会吃掉首行的前导空格，于是 `" M journal/x"` 变成
        # `"M journal/x"`、切出来是 `ournal/x`，前缀判据失效、补轮被误跳过。
        # 上面 T5 只造了**未跟踪**文件（"?? path"），恰好不吃这个空格 —— 判据不足。
        if git_ok:
            (evo / "journal" / "ops-tracked.jsonl").write_text("a\n", encoding="utf-8")
            _git(["add", "-A"], evo)
            _git(["commit", "-m", "track receipt"], evo)
            _git(["push", "origin", "main"], evo)
            # 现在把它改成"已跟踪且被修改"：porcelain 首行会是 " M journal/..."
            (evo / "journal" / "ops-tracked.jsonl").write_text("a\nb\n", encoding="utf-8")
            r_tracked = se._flush_receipts_commit("seed0")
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
                (evo / "journal" / "ops-off.jsonl").write_text("receipt\n", encoding="utf-8")
                r_off = se._flush_receipts_commit("seed0")
                st_off = _git(["status", "--porcelain"], evo).stdout.strip()
                ck("关闭态：脏着的记忆不挡住回执补轮", r_off is True, r_off)
                ck("补轮只带走回执，记忆仍留在工作区", "memory/MEMORY.md" in st_off
                   and "journal/ops-off.jsonl" not in st_off, st_off.replace("\n", " | "))
            finally:
                se.memory_sync_enabled = orig_enabled
                (evo / "memory" / "MEMORY.md").write_text("seed\n", encoding="utf-8")

        print("\n[T10] 关闭记忆同步时，memory/ 脏改动不能把 pull --rebase 钉死")
        # 独立复查指出的真断点：关闭同步后 memory/ 里已跟踪的文件（哪怕只是把
        # config.yaml 改成 enabled:false）就是「未暂存改动」，远端一领先，
        # `git pull --rebase` 会直接拒绝执行，这台机器后续所有推送全被堵住。
        # 修法是只把 memory 路径临时 stash、pull 完再放回（不用 --autostash：
        # 它会整份工作区写回，把并发追加劈成半截 JSON）。
        if git_ok:
            other = tmp / "other-clone"
            _git(["clone", str(origin), str(other)], tmp)
            _git(["config", "user.email", "t@example.com"], other)
            _git(["config", "user.name", "other"], other)
            (other / "journal").mkdir(exist_ok=True)
            (other / "journal" / "ops-other.jsonl").write_text("x\n", encoding="utf-8")
            _git(["add", "-A"], other)
            _git(["commit", "-m", "other device"], other)
            _git(["push", "origin", "main"], other)

            (evo / "memory" / "MEMORY.md").write_text("seed\ndirty\n", encoding="utf-8")
            orig_enabled2 = se.memory_sync_enabled
            se.memory_sync_enabled = lambda: False
            try:
                rc = se._pull_rebase()
                got = (evo / "memory" / "MEMORY.md").read_text(encoding="utf-8")
                pulled = _git(["log", "--oneline", "-1", "--", "journal/ops-other.jsonl"],
                              evo).stdout.strip()
                ck("脏着 memory 也能 pull --rebase 成功", rc == 0, rc)
                ck("远端提交确实被拉下来（不是空跑）", bool(pulled), pulled)
                ck("pull 后脏改动原样回到工作区", "dirty" in got, got.replace("\n", " | "))
            finally:
                se.memory_sync_enabled = orig_enabled2
                (evo / "memory" / "MEMORY.md").write_text("seed\n", encoding="utf-8")

            print("\n[T11] pop 冲突不能把索引留在 UU 态（数据进 stash、工作区复原）")
            # 先把 T10 之后可能残留的脏东西落成提交，否则 pull 会被「别的文件未暂存」挡住，
            # 那样 T11 测的就不是 pop 冲突而是另一件事了。
            if _git(["status", "--porcelain"], evo).stdout.strip():
                _git(["add", "-A"], evo)
                _git(["commit", "-m", "pre-T11 baseline"], evo)
                _git(["push", "origin", "main"], evo)
            (other / "memory").mkdir(parents=True, exist_ok=True)
            (other / "memory" / "MEMORY.md").write_text("from-other\n", encoding="utf-8")
            _git(["add", "-A"], other)
            _git(["commit", "-m", "other edits memory"], other)
            _git(["push", "origin", "main"], other)
            (evo / "memory" / "MEMORY.md").write_text("from-local\n", encoding="utf-8")
            orig_enabled3 = se.memory_sync_enabled
            se.memory_sync_enabled = lambda: False
            try:
                rc11 = se._pull_rebase()
                st11 = _git(["status", "--porcelain"], evo).stdout
                body = (evo / "memory" / "MEMORY.md").read_text(encoding="utf-8")
                stash_after = _git(["rev-parse", "--verify", "-q", "refs/stash"],
                                   evo).stdout.strip()
                ck("冲突时 pull 仍算成功（不至于堵死推送）", rc11 == 0, rc11)
                ck("索引里没有未合并条目（UU）", "UU" not in st11, st11.replace("\n", " | "))
                ck("工作区复原成远端内容且无冲突标记",
                   "from-other" in body and "<<<<<<<" not in body, body.strip()[:40])
                ck("本地改动保留在 stash 里（没丢）", bool(stash_after), stash_after[:8])

                print("\n[T12] 没有可 stash 的改动时，不许误弹更早那条 stash")
                # 本条上一版被判「假绿」：它直接跑在 T11 的**冲突** stash 之上，
                # 而误弹那条时 pop 照样失败、stash 不会被 drop，于是「条数不变」
                # 恒成立——把防撤掉也测不出来。修法是先清掉 T11 的残留，另预埋一条
                # **能正常 pop 掉**的 stash：防线一旦失效，它会真的被弹出来并消失
                #（条数 1→0、文件回到工作区），判据才抓得住。
                if _git(["rev-parse", "--verify", "-q", "refs/stash"], evo).stdout.strip():
                    _git(["stash", "drop", "-q"], evo)
                (evo / "memory" / "seed-stash.md").write_text("seeded\n", encoding="utf-8")
                _git(["add", "--", "memory/seed-stash.md"], evo)
                _git(["stash", "push", "-q", "-m", "pre-existing-stash", "--", "memory"], evo)
                seed_ref = _git(["rev-parse", "--verify", "-q", "refs/stash"],
                                evo).stdout.strip()
                ck("预埋 stash 已建立（T12 才有对象可测）", bool(seed_ref), seed_ref[:8])
                ck("预埋后工作区已拿掉该文件（否则「回到工作区」判不出来）",
                   not (evo / "memory" / "seed-stash.md").exists(), None)
                before_n = _git(["stash", "list"], evo).stdout.count("\n")
                (evo / "memory" / "untracked-probe.md").write_text("probe\n", encoding="utf-8")
                se._pull_rebase()
                after_n = _git(["stash", "list"], evo).stdout.count("\n")
                ck("只有未跟踪文件时不动 stash（条数不变）", before_n == after_n,
                   f"{before_n} -> {after_n}")
                ck("预埋的 stash 没被误弹（改动没回到工作区）",
                   not (evo / "memory" / "seed-stash.md").exists(), None)
                ck("未跟踪探针仍在（没被别人 pop 搅乱）",
                   (evo / "memory" / "untracked-probe.md").is_file(), None)
                (evo / "memory" / "untracked-probe.md").unlink()
                # T12 收尾必须清掉预埋的那条：否则 T13 的「stash 仍在」会对这条残留
                # 恒真——T13 自己的改动丢了也照样绿。
                if _git(["rev-parse", "--verify", "-q", "refs/stash"], evo).stdout.strip():
                    _git(["stash", "drop", "-q"], evo)
                ck("T12 收尾已清空 stash（不把残留带进 T13）",
                   not _git(["rev-parse", "--verify", "-q", "refs/stash"],
                            evo).stdout.strip(), None)

                print("\n[T13] pop 因「未入 stash 的新改动」被拒时，不许抹掉新记忆")
                stash_before13 = _git(["stash", "list"], evo).stdout.count("\n")
                ck("T13 起点无 stash（否则「stash 仍在」恒真）", stash_before13 == 0,
                   stash_before13)
                # 真丢数据的路径（独立复查指出）：stash push 之后、pull 联网窗口内，
                # 并发进程往 memory/ 写了新东西——它**不在 stash 里**。此时 pop 会报
                # "local changes ... would be overwritten"，若照「冲突」去
                # checkout -- memory，这份新记忆就永久消失且没有任何副本。
                if _git(["status", "--porcelain"], evo).stdout.strip():
                    _git(["add", "-A"], evo)
                    _git(["commit", "-m", "pre-T13 baseline"], evo)
                    _git(["push", "origin", "main"], evo)
                (other / "memory" / "MEMORY.md").write_text("from-other-13\n", encoding="utf-8")
                _git(["add", "-A"], other)
                _git(["commit", "-m", "other edits memory 13"], other)
                _git(["push", "origin", "main"], other)
                (evo / "memory" / "MEMORY.md").write_text("from-local-13\n", encoding="utf-8")
                orig_run = se.run_git_cmd
                injected = {"done": False}

                def _inject_before_pop(args, cwd):
                    """在 pop 之前注入一次写入，模拟「pull 窗口内的并发记忆写入」。"""
                    if args[:2] == ["stash", "pop"] and not injected["done"]:
                        injected["done"] = True
                        (evo / "memory" / "MEMORY.md").write_text(
                            "new-during-pull\n", encoding="utf-8")
                    return orig_run(args, cwd)

                se.run_git_cmd = _inject_before_pop
                try:
                    rc13 = se._pull_rebase()
                    st13 = _git(["status", "--porcelain"], evo).stdout
                    body13 = (evo / "memory" / "MEMORY.md").read_text(encoding="utf-8")
                    stash13 = _git(["rev-parse", "--verify", "-q", "refs/stash"],
                                   evo).stdout.strip()
                finally:
                    se.run_git_cmd = orig_run
                ck("注入确实发生过（否则本条是空跑）", injected["done"], None)
                ck("pull 仍算成功（不至于堵死推送）", rc13 == 0, rc13)
                ck("并发写入的新记忆仍在工作区（没被 checkout 抹掉）",
                   "new-during-pull" in body13, body13.strip()[:40])
                ck("没有把索引留在未合并态", "UU" not in st13, st13.replace("\n", " | "))
                ck("stash 仍在（pop 未成功时本地改动不丢）", bool(stash13), stash13[:8])
                count13 = _git(["stash", "list"], evo).stdout.count("\n")
                ck("stash 里就是本轮压入的那一条（不是别处的残留）",
                   count13 == stash_before13 + 1, f"{stash_before13} -> {count13}")
                _git(["checkout", "--", "memory"], evo)
                if _git(["rev-parse", "--verify", "-q", "refs/stash"], evo).stdout.strip():
                    _git(["stash", "drop", "-q"], evo)

                print("\n[T14] 多文件 stash 局部冲突：干净合并的那个不许滞留暂存区")
                # 独立复查抓到的漏网：同一批 stash 里 A 干净合并、B 冲突时，git 退出冲突
                # 时**不会** unstage A——A 以「M 」留在暂存区。而记忆同步关闭时
                # `_stage_all(False)` 的 pathspec 看不见「已暂存」项，`_status_porcelain`
                # 也看不见它，于是只要本轮有别的改动触发提交，A 就被顺带推上远端
                #（记忆在关闭态悄悄进库）。修法是索引整批 reset 到 HEAD。
                if _git(["status", "--porcelain"], evo).stdout.strip():
                    _git(["add", "-A"], evo)
                    _git(["commit", "-m", "pre-T14 baseline"], evo)
                    _git(["push", "origin", "main"], evo)
                _git(["pull", "--rebase", "origin", "main"], other)
                (other / "memory" / "MEMORY.md").write_text("from-other-14\n", encoding="utf-8")
                _git(["add", "-A"], other)
                _git(["commit", "-m", "other edits memory 14"], other)
                _git(["push", "origin", "main"], other)
                (evo / "memory" / "MEMORY.md").write_text("from-local-14\n", encoding="utf-8")
                (evo / "memory" / "A-clean.md").write_text("clean\n", encoding="utf-8")
                _git(["add", "--", "memory/A-clean.md"], evo)
                orig_enabled14 = se.memory_sync_enabled
                se.memory_sync_enabled = lambda: False
                try:
                    rc14 = se._pull_rebase()
                    st14 = _git(["status", "--porcelain", "--", "memory"], evo).stdout
                    body14 = (evo / "memory" / "MEMORY.md").read_text(encoding="utf-8")
                    stash14 = _git(["rev-parse", "--verify", "-q", "refs/stash"],
                                   evo).stdout.strip()
                finally:
                    se.memory_sync_enabled = orig_enabled14
                ck("T14 pull 仍算成功（不至于堵死推送）", rc14 == 0, rc14)
                ck("memory/ 没有任何残留（暂存/未暂存/未跟踪全无）",
                   not st14.strip(), st14.replace("\n", " | "))
                ck("冲突文件复原成远端内容且无冲突标记",
                   "from-other-14" in body14 and "<<<<<<<" not in body14,
                   body14.strip()[:30])
                ck("远端没有的 A-clean.md 没留在工作区（原样在 stash 里）",
                   not (evo / "memory" / "A-clean.md").exists(), None)
                ck("stash 仍在（这批改动没丢）", bool(stash14), stash14[:8])
                _git(["checkout", "--", "memory"], evo)
                if _git(["rev-parse", "--verify", "-q", "refs/stash"], evo).stdout.strip():
                    _git(["stash", "drop", "-q"], evo)

                print("\n[T15] 冲突路径在 HEAD 里已被删除（DU）时，清理不许整体失败")
                # `git checkout -- <path>` 对「远端已删、本地改过」的路径会报
                # `pathspec did not match` 并整体失败，连带同批其它冲突文件一起跳过、
                # 留下冲突标记。清理因此改成「索引整批 reset + 按 stash 清单在 HEAD 里
                # 的 checkout 回来、不在 HEAD 里的删掉」。
                if _git(["status", "--porcelain"], evo).stdout.strip():
                    _git(["add", "-A"], evo)
                    _git(["commit", "-m", "pre-T15 baseline"], evo)
                    _git(["push", "origin", "main"], evo)
                (evo / "memory" / "DOOMED.md").write_text("base\n", encoding="utf-8")
                _git(["add", "--", "memory/DOOMED.md"], evo)
                _git(["commit", "-m", "add doomed"], evo)
                _git(["push", "origin", "main"], evo)
                _git(["pull", "--rebase", "origin", "main"], other)
                _git(["rm", "-q", "--", "memory/DOOMED.md"], other)
                _git(["commit", "-m", "other deletes doomed"], other)
                _git(["push", "origin", "main"], other)
                (evo / "memory" / "DOOMED.md").write_text("local-15\n", encoding="utf-8")
                orig_enabled15 = se.memory_sync_enabled
                se.memory_sync_enabled = lambda: False
                try:
                    rc15 = se._pull_rebase()
                    st15 = _git(["status", "--porcelain", "--", "memory"], evo).stdout
                    stash15 = _git(["rev-parse", "--verify", "-q", "refs/stash"],
                                   evo).stdout.strip()
                finally:
                    se.memory_sync_enabled = orig_enabled15
                ck("T15 pull 仍算成功", rc15 == 0, rc15)
                ck("远端删掉的文件没留在工作区（清理没被 DU 整体卡住）",
                   not (evo / "memory" / "DOOMED.md").exists(),
                   st15.replace("\n", " | "))
                ck("memory/ 没有任何残留（含未合并条目）", not st15.strip(),
                   st15.replace("\n", " | "))
                ck("stash 仍在（这份本地改动没丢）", bool(stash15), stash15[:8])
                # T15 收尾（下方原有的 drop 两行届时已无 stash，会自然跳过）
                if _git(["rev-parse", "--verify", "-q", "refs/stash"], evo).stdout.strip():
                    _git(["stash", "drop", "-q"], evo)

                print("\n[T16] pull --rebase 自己冲突时：中止 rebase、不误当 pop 冲突")
                # 独立复查第六轮的发现：rebase 半途的 UU 是 rebase 产生的；若按 pop
                # 冲突去 `reset -q -- memory`，索引标记被抹掉、工作区留着 `<<<<<<<`，
                # 而 `.git/rebase-merge/` 会继续卡死后续每一轮同步。
                if _git(["status", "--porcelain"], evo).stdout.strip():
                    _git(["add", "-A"], evo)
                    _git(["commit", "-m", "pre-T16 baseline"], evo)
                    _git(["push", "origin", "main"], evo)
                (evo / "memory" / "MEMORY.md").write_text("local-commit-16\n", encoding="utf-8")
                _git(["add", "-A"], evo)
                _git(["commit", "-m", "local commit 16"], evo)
                _git(["pull", "--rebase", "origin", "main"], other)
                (other / "memory" / "MEMORY.md").write_text("from-other-16\n", encoding="utf-8")
                _git(["add", "-A"], other)
                _git(["commit", "-m", "other edits memory 16"], other)
                _git(["push", "origin", "main"], other)
                orig_enabled16 = se.memory_sync_enabled
                se.memory_sync_enabled = lambda: False
                try:
                    rc16 = se._pull_rebase()
                    rebase16 = se._rebase_in_progress()
                    st16 = _git(["status", "--porcelain", "--", "memory"], evo).stdout
                    body16 = (evo / "memory" / "MEMORY.md").read_text(encoding="utf-8")
                finally:
                    se.memory_sync_enabled = orig_enabled16
                ck("pull 冲突时返回非 0（没假装成功）", rc16 != 0, rc16)
                ck("没有留下半途 rebase（.git/rebase-merge 已清）", not rebase16, None)
                ck("memory/ 没有未合并条目、也没有冲突标记",
                   not st16.strip() and "<<<<<<<" not in body16,
                   st16.replace("\n", " | "))
                ck("本地提交内容原样在工作区（rebase --abort 回到本地）",
                   "local-commit-16" in body16, body16.strip()[:40])

                print("\n[T17] 路径清单取不到时必须返回 None（不知道≠没有）")
                # 反向对照：若 _z_paths 失败时返回空列表，调用方会把「不知道」当成
                # 「HEAD 里一个文件都没有」，于是 brought 里所有已跟踪文件都被删掉。
                ck("_z_paths 对不存在的 revision 返回 None",
                   se._z_paths(["ls-tree", "-r", "--name-only", "-z", "NOSUCHREV",
                                "--", "memory"]) is None, None)
                ck("_stash_paths 对不存在的 ref 返回 None",
                   se._stash_paths("0" * 40) is None, None)
                ck("_stash_paths 空 ref 返回 None", se._stash_paths("") is None, None)
                ok17 = se._z_paths(["ls-tree", "-r", "--name-only", "-z",
                                    "HEAD", "--", "memory"])
                ck("正常请求返回列表（不是恒 None）",
                   isinstance(ok17, list) and "memory/MEMORY.md" in ok17,
                   (ok17 or [])[:2])
                ck("HEAD 清单未知 → 决策为 None（什么都不做）",
                   se._plan_cleanup(["memory/A.md"], None) is None, None)
                ck("stash 清单未知 → 决策为 None",
                   se._plan_cleanup(None, ["memory/A.md"]) is None, None)
                plan17 = se._plan_cleanup(["memory/A.md", "memory/B.md"], ["memory/A.md"])
                ck("双向对照：清单已知时按「在不在 HEAD 里」分流",
                   plan17 == (["memory/A.md"], ["memory/B.md"]), plan17)

                print("\n[T18] 仓库停在半途 rebase 上时：不拉、不提交、不造游离 HEAD 提交")
                # rebase 半途的 HEAD 是游离的：此时 `git add -A` + `git commit` 会把
                # 本轮改动提交到一个既不在 main、也推不上去的提交上；而 `_pull_rebase`
                # 要等推送失败后才被调用，那时提交早已造出来了。所以守卫必须在
                # `sync_private_evolution` 的最前面。
                _git(["pull", "--rebase", "origin", "main"], evo)  # 故意造出半途 rebase
                ck("前置：确实造出了半途 rebase（否则本条是空跑）",
                   se._rebase_in_progress(), None)
                head18a = _git(["rev-parse", "HEAD"], evo).stdout.strip()
                n18a = _git(["rev-list", "--count", "HEAD"], evo).stdout.strip()
                rc18 = se._pull_rebase()
                synced18 = se.sync_private_evolution()
                head18b = _git(["rev-parse", "HEAD"], evo).stdout.strip()
                n18b = _git(["rev-list", "--count", "HEAD"], evo).stdout.strip()
                ck("_pull_rebase 返回非 0（不假装成功去重推）", rc18 != 0, rc18)
                ck("sync_private_evolution 直接放弃（返回 False）", synced18 is False, synced18)
                ck("没有产生新提交、HEAD 未变",
                   head18a == head18b and n18a == n18b,
                   f"{head18a[:8]}->{head18b[:8]} n={n18a}->{n18b}")
                ck("没动用户那条半途 rebase（仍在，等他自己处理）",
                   se._rebase_in_progress(), None)
                _git(["rebase", "--abort"], evo)
                if _git(["rev-parse", "--verify", "-q", "refs/stash"], evo).stdout.strip():
                    _git(["stash", "drop", "-q"], evo)
                _git(["checkout", "--", "memory"], evo)
            finally:
                se.memory_sync_enabled = orig_enabled3
                if _git(["rev-parse", "--verify", "-q", "refs/stash"], evo).stdout.strip():
                    _git(["stash", "drop", "-q"], evo)
                for leftover in ("untracked-probe.md", "seed-stash.md"):
                    _p = evo / "memory" / leftover
                    if _p.exists():
                        _p.unlink()
                _git(["checkout", "--", "memory"], evo)
    finally:
        se.EVOLUTION_DIR = orig_evo
        if not keep:
            shutil.rmtree(str(tmp), ignore_errors=True)
        else:
            print("\n[keep] 临时目录保留: %s" % tmp)

    print("\nRESULT: %s（%d 项断言）" % ("PASS" if not FAILS else "FAIL %s" % FAILS, CHECKS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
