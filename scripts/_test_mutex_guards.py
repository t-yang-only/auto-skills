#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FileMutex（跨进程排他锁）的守卫测试。

为什么必须有这个文件
====================
FileMutex 是多 Agent 协同的**唯一互斥基石**——`claim` 的「读-判-写」、
编号分配器的严格递增，全靠它兜住。它一旦失效，两个 Agent 会同时认为自己
持有锁，进而并发改同一份文件、抢跑同一任务，也就是 nm-skills 存在的意义
所要杜绝的那件事。

2026-10-02 实测发现并修复了两个真实缺陷（均已实证复现）：

  1. **僵锁回收会抢走活人的锁**。原实现只看「锁文件 mtime 超 30 秒」就
     unlink，而锁文件写一次后 mtime 永不更新 —— 于是任何合法持有超过 30 秒
     的操作都会被抢。实测：A 持有 31 秒后 B 也能拿到锁，A 仍然认为自己持有。
  2. **释放会误删别人的锁**。原实现 `if exists: unlink()`，不验证锁是不是
     自己的。当锁被回收并易主后，原持有者退出时会把新持有者的锁删掉，问题
     级联。

修复方向：给锁加自描述身份（pid / token），让「持有者还在不在」「这锁还是
不是我的」从「猜」变成「可求证」。

这个测试的作用是**防止退回旧行为**——旧行为在功能测试下全绿（锁照样能获取
和释放），只是互斥性被悄悄破坏，没有任何信号。
"""
import contextlib
import io
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parent / "nm_register.py"

# 登记库隔离：本用例会真的走 nm_register 的 claim/release，而那条路径现在会自动
# 往 .evolution/registry/（随私有库上云）追加事件，不隔离就是往跨端索引灌假项目。
from _test_isolation import isolate_coordination, make_directory_link, remove_directory_link

isolate_coordination("mutex-guards")
PASS, FAIL = [], []


def check(name, ok, detail=""):
    """detail 只在失败时打印 —— 它是「为什么不行」的说明。

    曾经无条件打印，于是写死的文案在通过时会出现自相矛盾的输出
    （PASS 却显示「被抢走了」「被误删」）。误导性的测试输出会侵蚀信任：
    真需要看它的时候，人会先怀疑是不是又写错了。
    """
    (PASS if ok else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           ("  —— " + str(detail)[:150]) if (detail and not ok) else ""))


def _try_acquire(mutex):
    """尝试获取；成功返回 True，超时返回 False。"""
    try:
        mutex.__enter__()
        return True
    except TimeoutError:
        return False


def _crash_during(root, stage, lease=""):
    """在只使用临时工程的单独子进程中模拟突然退出，确保没有 finally 可挽救。"""
    program = r"""
import os
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import nm_register as nm
root = Path.cwd()
stage = sys.argv[2]
real_replace = os.replace
real_unlink = Path.unlink


def replace(src, dst, *args, **kwargs):
    real_replace(src, dst, *args, **kwargs)
    if Path(dst).name == "工作登记表.md" and stage in ("claim", "done", "release"):
        os._exit(81)


def unlink(path, *args, **kwargs):
    real_unlink(path, *args, **kwargs)
    if path.name == ".nm-pending.json" and stage == "before-board":
        os._exit(81)
    if path.name == "task_CRASH.json" and stage == "committed":
        os._exit(81)


os.replace = replace
Path.unlink = unlink
if stage in ("claim", "before-board"):
    nm.claim_task_atomic(root, "模拟认领中断", "CODE", task_id="CRASH", files="work.py")
elif stage == "release":
    nm.release_task_atomic(root, "CRASH", lease=sys.argv[3])
else:
    nm.complete_task_atomic(root, "CRASH", "完整结果", lease=sys.argv[3])
"""
    p = subprocess.run([sys.executable, "-c", program, str(SCRIPT.parent), stage, lease],
                       cwd=root, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    check(f"进程在 {stage} 指定落盘点退出", p.returncode == 81,
          "rc=%d %s" % (p.returncode, p.stderr[-120:]))
    return p.returncode == 81


def _check_reader_overlap(nm):
    """老工作区的第一次写入和正在进行的写入都不能让读取者误报空闲。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        _, locks = nm.get_agent_paths(root)
        coordinator = locks / "task_coordination.lock"
        lock = locks / "task_LIVE.json"
        payload = json.dumps({"task_id": "LIVE", "expires_at_ts": time.time() + 600,
                              "holder_id": "CODE-001", "files": ["alpha.py"]})
        original = nm.read_task_claims_strict
        calls = []

        def first_writer(folder):
            result = original(folder)
            calls.append(folder)
            if len(calls) == 1:
                with nm.FileMutex(coordinator):
                    nm.write_file(lock, payload)
            return result

        with mock.patch.object(nm, "read_task_claims_strict", first_writer):
            result = nm.check_file_conflicts_atomic(root, "alpha.py", strict=True)
        check("无守卫读取期间首位写者进入必须重试，不能误报空闲",
              len(calls) == 2 and result.get("confirmed") and result.get("has_conflict"))

        # 子进程只读，若退回到创建协调锁的方案将立即失败。先握手，确保写者与
        # 读者真的重叠，再提交新记录。计时只能用作防挂死上限，不能代替握手。
        program = r"""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import nm_register as nm

def forbidden(self):
    raise AssertionError("普通读取不应创建排他写锁")

original = nm.FileMutex._read_holder

def observed(self):
    value = original(self)
    if self.lock_path.name == "task_coordination.lock" and value:
        Path("saw-writer").touch()
    return value

nm.FileMutex._read_holder = observed
nm.FileMutex.__enter__ = forbidden
result = nm.check_file_conflicts_atomic(Path.cwd(), "beta.py", strict=True)
sys.exit(0 if result.get("confirmed") and result.get("has_conflict") else 1)
"""
        ready = root / "saw-writer"
        with nm.FileMutex(coordinator):
            reader = subprocess.Popen([sys.executable, "-B", "-c", program, str(SCRIPT.parent)],
                                      cwd=root, text=True, encoding="utf-8", errors="replace",
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 10
            while not ready.exists() and reader.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            check("实测子进程正在等待活跃写者", ready.exists() and reader.poll() is None)
            nm.write_file(lock, payload.replace("alpha.py", "beta.py"))
        try:
            out = reader.communicate(timeout=30)[0]
        except subprocess.TimeoutExpired:
            reader.kill()
            reader.communicate()
            raise
        check("写者完成后读者拿到新锁，且不创建自己的协调锁", reader.returncode == 0, out[-160:])

        # 锁与守卫无法确认为普通文件时不得继续，以免读者阻塞或访问不相关文件。
        guard = nm.FileMutex(coordinator)._guard_path()
        guard.unlink()
        guard.mkdir()
        result = nm.check_file_conflicts_atomic(root, "gamma.py", strict=True)
        check("异常守卫不能误判为未占用", result.get("confirmed") is False and guard.is_dir())


def _check_recovery(nm):
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent, locks_dir = nm.get_agent_paths(root)
        nm.init_workspace_files(agent)
        reg = agent / "工作登记表.md"
        journal = agent / "工作日志.md"
        lock = locks_dir / "task_CRASH.json"
        marker = locks_dir / ".nm-pending.json"
        # 旧版 Windows 编辑器常添加 BOM 和 CRLF。中断回退必须还原原始字节。
        for path in (reg, journal):
            text = nm.read_file(path) + "历史记录  \n\n"
            path.write_bytes(text.replace("\n", "\r\n").encode("utf-8-sig"))
        before = reg.read_bytes()
        if not _crash_during(root, "claim"):
            return
        check("认领进程中断时登记已写、任务锁未写", reg.read_bytes() != before and not lock.exists())
        probe = nm.check_file_conflicts_atomic(root, "work.py", strict=True)
        check("下一次检查恢复未完成认领，未留下虚假记录",
              probe.get("confirmed") and not probe.get("has_conflict") and reg.read_bytes() == before
              and not marker.exists() and not lock.exists())

        with contextlib.redirect_stdout(io.StringIO()):
            result = nm.claim_task_atomic(root, "模拟完成中断", "CODE", task_id="CRASH", files="work.py")
        check("原任务可重新认领且只占一行", result.get("success") and result.get("agent_id") == "NM-CODE-001"
              and reg.read_text(encoding="utf-8").count("| CRASH |") == 1)
        if not result.get("success"):
            return
        lease = result["lease_id"]
        start = {p: p.read_bytes() for p in (reg, journal, lock)}
        for phase in ("release", "done"):
            if not _crash_during(root, phase, lease):
                return
            check(f"{phase} 中断时标记存在且租约未解除",
                  marker.exists() and lock.exists() and reg.read_bytes() != start[reg])
            probe = nm.check_file_conflicts_atomic(root, "work.py", strict=True)
            check(f"{phase} 中断后恢复原台账且仍保护文件",
                  probe.get("confirmed") and probe.get("has_conflict") and not marker.exists()
                  and all(p.read_bytes() == b for p, b in start.items()))

        if not _crash_during(root, "committed", lease):
            return
        check("完成后突然退出时已删任务锁，但恢复标记尚在", not lock.exists() and marker.exists())
        probe = nm.check_file_conflicts_atomic(root, "work.py", strict=True)
        check("提交已落地，恢复时只清标记，不回滚成功结果",
              probe.get("confirmed") and not probe.get("has_conflict") and not marker.exists()
              and not lock.exists() and reg.read_text(encoding="utf-8").count("| 已完成 |") == 1
              and journal.read_text(encoding="utf-8").count("(任务: CRASH)") == 1)

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(root)
        nm.init_workspace_files(agent)
        board = agent / "任务认领表.md"
        if not _crash_during(root, "before-board"):
            return
        check("提交标记已清理，看板还未刷新时进程退出",
              not (locks / ".nm-pending.json").exists() and (locks / "task_CRASH.json").exists()
              and "| CRASH |" not in board.read_text(encoding="utf-8"))
        probe = nm.check_file_conflicts_atomic(root, "work.py", strict=True)
        check("回收遗留协调锁也修复最后一次提交后的看板",
              probe.get("confirmed") and probe.get("has_conflict")
              and "| CRASH |" in board.read_text(encoding="utf-8"))

    # 操作中断后若人工改过登记表，不能使用旧快照静默覆盖新内容。
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(root)
        nm.init_workspace_files(agent)
        if not _crash_during(root, "claim"):
            return
        reg = agent / "工作登记表.md"
        reg.write_bytes(b"external edit")
        marker = locks / ".nm-pending.json"
        probe = nm.check_file_conflicts_atomic(root, "work.py", strict=True)
        check("外部编辑保留，检查返回无法确认，恢复材料留存",
              not probe.get("confirmed") and reg.read_bytes() == b"external edit" and marker.exists())


def _check_workspace_boundaries(nm):
    """只在临时工程构造真实目录链接与硬链接。旁路模块不参与这些故障注入。"""
    def claim(project):
        with mock.patch.object(nm, "_sibling"):
            return nm.claim_task_atomic(project, "目录边界", "CODE", task_id="SAFE", quiet=True)

    for name in ("agent_word", "agent_word/.locks"):
        with tempfile.TemporaryDirectory() as tmp:
            project = pathlib.Path(tmp) / "project"
            external = pathlib.Path(tmp) / "documents"
            external.mkdir()
            note = external / "notes.txt"
            note.write_bytes(b"original")
            alias = project / name
            alias.parent.mkdir(parents=True)
            if not make_directory_link(alias, external, require_junction=False):
                check(f"无法建立{name}的真实目录链接", False)
                continue
            try:
                result = claim(project)
                state = nm.check_file_conflicts_atomic(project, "a.txt", strict=True)
                check(f"读写均不得跟随 {name} 的目录链接",
                      not result["success"] and not state["confirmed"] and alias.samefile(external)
                      and list(external.iterdir()) == [note] and note.read_bytes() == b"original")
            finally:
                remove_directory_link(alias)

    for name in ("工作登记表.md", ".locks/task_coordination.lock",
                 ".locks/task_coordination.lock.reclaim.guard", ".locks/.nm-pending.json",
                 ".locks/task_SAFE.json"):
        with tempfile.TemporaryDirectory() as tmp:
            project = pathlib.Path(tmp) / "project"
            agent, locks = nm.get_agent_paths(project)
            alias = agent / name
            owner = pathlib.Path(tmp) / "outside"
            if name == ".locks/.nm-pending.json":
                nm.init_workspace_files(agent)
                reg = agent / "工作登记表.md"
                payload = {"version": 1, "target": "task_SAFE.json", "previous": None,
                           "next": "f" * 64, "items": {reg.name: {"before": None, "previous": None,
                                                                  "next": nm._digest(reg.read_bytes())}}}
            else:
                payload = {"task_id": "SAFE", "pid": 999000, "expires_at_ts": 1, "files": ["a.txt"]}
            original = json.dumps(payload).encode("utf-8")
            owner.write_bytes(original)
            os.link(owner, alias)
            result = claim(project)
            ok = not result["success"] and alias.exists() and owner.samefile(alias) and owner.read_bytes() == original
            if alias.name == "task_SAFE.json":
                state = nm.check_file_conflicts_atomic(project, "a.txt", strict=True)
                ok = ok and not state["confirmed"] and nm.clean_stale_locks(project) == 0 and alias.exists()
            elif alias.name == ".nm-pending.json":
                ok = ok and reg.exists()
            else:
                ok = ok and not (locks / "task_SAFE.json").exists()
            check(f"硬链接 {name} 不得读作合法状态或解除关联", ok)

    with tempfile.TemporaryDirectory() as tmp:
        project = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(project)
        owner = locks / "task_coordination.lock"
        owner.write_text(json.dumps({"pid": 999000, "token": "expired"}), encoding="utf-8")
        old_name = owner.with_name(owner.name + ".new-999000-124")
        os.link(owner, old_name)
        state = nm.check_file_conflicts_atomic(project, "a.txt", strict=True)
        check("回收器刚建立锁的第二个名字后退出，下一进程仍能恢复", state["confirmed"] and not owner.exists())
        foreign = locks / "task_other.json"
        foreign.write_text(json.dumps({"task_id": "different", "expires_at_ts": 1}), encoding="utf-8")
        check("清理保留文件名与编号不符的旧记录", nm.clean_stale_locks(project) == 0 and foreign.exists())

    with tempfile.TemporaryDirectory() as tmp:
        project = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(project)
        nm.init_workspace_files(agent)
        reg = agent / "工作登记表.md"
        before = reg.read_bytes()
        with mock.patch.object(os, "fsync", side_effect=OSError("模拟刷盘失败")):
            result = claim(project)
        check("刷盘失败时不可发布未准备好的台账",
              not result["success"] and reg.read_bytes() == before
              and not (locks / ".nm-pending.json").exists() and not (locks / "task_SAFE.json").exists()
              and not list(agent.rglob("*.tmp")))

        real_apply = nm._apply_changes
        lock = locks / "task_SAFE.json"
        replacement = json.dumps({"holder_id": "OTHER", "task_id": "SAFE",
                                  "expires_at_ts": time.time() + 600, "files": []}).encode("utf-8")

        def late_writer(changes, **kwargs):
            lock.write_bytes(replacement)
            real_apply(changes, **kwargs)

        with mock.patch.object(nm, "_apply_changes", late_writer):
            result = claim(project)
        check("验证完毕后出现的新占用不能被旧认领覆盖",
              not result["success"] and reg.read_bytes() == before and lock.read_bytes() == replacement)


def _check_ambiguous_json(nm):
    """同一键出现两次，或数值溢出时，不得挑一个值来放行、删除或恢复。"""
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(nm, "_registration_scope", return_value=(False, False)):
        root = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(root)
        nm.init_workspace_files(agent)
        lock = locks / "task_OLD.json"
        active = json.dumps({"task_id": "OLD", "files": ["a.py"], "expires_at_ts": time.time() + 3600})[:-1]
        for label, fragment in (("文件清单", r'"fi\u006ces":[]'), ("截止时间", '"expires_at_ts":1'),
                                ("嵌套字段", '"extra":{"v":1,"v":2}'), ("NaN", '"v":NaN'),
                                ("负无穷", '"v":-Infinity'), ("指数溢出", '"v":1e999')):
            raw = (active + "," + fragment + "}").encode("utf-8")
            lock.write_bytes(raw)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                state = nm.check_file_conflicts_atomic(root, "a.py", strict=True)
                claim = nm.claim_task_atomic(root, "其他", "CODE", task_id="OTHER", files="a.py", quiet=True)
                refused = (not nm.renew_task_atomic(root, "OLD", 1)
                           and not nm.complete_task_atomic(root, "OLD", "不应完成")
                           and not nm.release_task_atomic(root, "OLD"))
                cleaned = nm.clean_stale_locks(root)
            check(f"锁 JSON 异常（{label}）无法确认，拒绝更新并保留原件",
                  not state["confirmed"] and claim["status"] == "FILE_CONFLICT_UNCONFIRMED"
                  and refused and cleaned == 0 and lock.exists() and lock.read_bytes() == raw)
        lock.unlink(missing_ok=True)
        reg = agent / "工作登记表.md"
        before = reg.read_bytes()
        after = before + b"recovery candidate\n"
        item = {"before": before.decode("utf8"), "previous": nm._digest(before), "next": nm._digest(after)}
        record = {"version": 1, "target": lock.name, "items": {reg.name: item},
                  "previous": None, "next": nm._digest(b"task")}
        marker = locks / ".nm-pending.json"
        for fragment in ('"previous":"different",', '"score":Infinity,'):
            reg.write_bytes(after)
            payload = json.dumps(record).replace('"before":', fragment + '"before":').encode("utf8")
            marker.write_bytes(payload)
            state = nm.check_file_conflicts_atomic(root, "a.py", strict=True)
            check("异常恢复记录拒绝回滚，保留登记表和原始标记 " + fragment,
                  not state["confirmed"] and reg.read_bytes() == after
                  and marker.exists() and marker.read_bytes() == payload)
            marker.unlink(missing_ok=True)


def _check_embedded_output(nm):
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(nm, "_registration_scope", return_value=(False, False)), \
            io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict") as stream:
        root = pathlib.Path(tmp)
        with contextlib.redirect_stdout(stream):
            first = nm.claim_task_atomic(root, "已提交", "CODE", task_id="TEXT")
            lease = first["lease_id"]
            renewed = nm.renew_task_atomic(root, "TEXT", 1, lease=lease)
            done = nm.complete_task_atomic(root, "TEXT", "完成", lease=lease)
        agent, locks = nm.get_agent_paths(root)
        check("嵌入 ASCII 宿主时成功消息不影响租约返回、续期和完成",
              renewed and done and not (locks / "task_TEXT.json").exists()
              and nm.read_file(agent / "工作日志.md").count("(任务: TEXT)") == 1
              and stream.encoding == "ascii" and stream.errors == "strict")


def _check_lease_mirror(nm):
    """数据库在锁外收到本轮快照，故障、旧任务和未确认的安装均不影响本地交接。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(root)
        nm.init_workspace_files(agent)
        target = locks / "task_DB.json"
        expiry = int(time.time()) + 600
        lease = "fixture-private-lease"
        data = dict(task_id="DB", task_name="旧任务", holder_id="NM-CODE-001", client="CODE",
                    claimed_at="2025-04-03 02:01:00", expires_at=nm._format_expiry(expiry),
                    expires_at_ts=expiry, files=["one.py"], status="IN_PROGRESS",
                    lease_id=lease, _lock_file=target.name, extra="local-only")
        target.write_text(json.dumps(data), encoding="utf-8")
        calls = []

        def mirror(info, *, project_root, action):
            calls.append((action, info, project_root, target.exists(),
                          (locks / "task_coordination.lock").exists(), (locks / ".nm-pending.json").exists()))
            raise OSError("模拟登记不可用")

        db, registry = mock.Mock(), mock.Mock()
        db.record_task_claim_db.side_effect = mirror
        modules = {"db_sync": db, "project_registry": registry}
        with mock.patch.object(nm, "_sibling", side_effect=modules.__getitem__), \
                mock.patch.object(nm, "_registration_scope", return_value=(True, False)) as scope, \
                mock.patch.object(nm, "_sync_registration") as sync, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            denied = not nm.renew_task_atomic(root, "DB", 1, lease="wrong")
            renewed = nm.renew_task_atomic(root, "DB", 1, lease=lease)
            saved = json.loads(target.read_bytes())
            released = nm.release_task_atomic(root, "DB", lease=lease)
            released_again = nm.release_task_atomic(root, "DB", lease=lease)
            removed = not target.exists()
            legacy = {k: v for k, v in data.items() if k not in ("claimed_at", "lease_id")}
            target.write_text(json.dumps(legacy), encoding="utf-8")
            old = nm.renew_task_atomic(root, "DB", 1) and nm.release_task_atomic(root, "DB")
            scope.return_value = (False, False)
            target.write_text(json.dumps(data), encoding="utf-8")
            local = (nm.renew_task_atomic(root, "DB", 1, lease=lease)
                     and nm.release_task_atomic(root, "DB", lease=lease))
        expected = {k: saved[k] for k in ("task_id", "task_name", "holder_id", "client",
                                          "claimed_at", "expires_at", "expires_at_ts", "files")}
        check("无匹配登记行时只在提交后、锁外登记八项字段，旧记录和未确认安装跳过",
              calls == [("renew", expected, str(root), True, False, False),
                        ("release", expected, str(root), False, False, False)])
        check("登记异常、重复释放与旧任务不破坏本地状态，也不触发同步",
              denied and renewed and saved["expires_at_ts"] == expiry + 60 and saved["lease_id"] == lease
              and released and released_again and removed and old and local and not target.exists() and not sync.called)


def _check_handoff_sequence(nm):
    """三次同秒认领可跨客户端，只有数据库需要顺序证据。"""
    db, registry = mock.Mock(), mock.Mock()
    modules = {"db_sync": db, "project_registry": registry}
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(nm, "_sibling", side_effect=modules.__getitem__), \
            mock.patch.object(nm, "_bump_skill_usage"), \
            mock.patch.object(nm, "_registration_scope", return_value=(True, False)), \
            mock.patch.object(nm, "now_str", return_value="2026-01-01 12:00:00") as clock, \
            contextlib.redirect_stdout(io.StringIO()):
        root = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(root)

        def claim(client, **kw):
            return nm.claim_task_atomic(root, "同秒|交接", client, task_id="CHAIN", quiet=True, **kw)

        nm.claim_task_atomic(root, "同秒其他任务", "CODE", task_id="OTHER", quiet=True)
        first = claim("CODE")
        nm.release_task_atomic(root, "CHAIN", lease=first["lease_id"])
        second = claim("WB")
        third = claim("CODE", force=True)
        continued = claim("CODE", lease=third["lease_id"])
        nm.renew_task_atomic(root, "CHAIN", 1, lease=third["lease_id"])
        clock.return_value = "2026-01-01 12:00:01"
        fourth = claim("DS", force=True)
        snapshots = [call.args[0] for call in db.record_task_claim_db.call_args_list
                     if call.args[0]["task_id"] == "CHAIN" and "action" not in call.kwargs]
        tokens = [entry["lease_id"] for entry in (first, second, third, fourth)]
        trail = [first["agent_id"], second["agent_id"]]
        payloads = [row.get("previous_holder_ids") for row in snapshots]
        changes = [(c.kwargs["action"], c.args[0].get("previous_holder_ids"))
                   for c in db.record_task_claim_db.call_args_list if "action" in c.kwargs]
        local = "\n".join(p.read_text(encoding="utf-8") for p in (*agent.glob("*.md"), *locks.glob("task_*.json")))
        receipts = repr(registry.mock_calls) + repr([first, second, third, continued, fourth])
    check("同一秒前任按本任务交接顺序记录，续领不加入自己，跨秒清空",
          payloads == [[], trail[:1], trail, trail, []] and continued["agent_id"] == third["agent_id"])
    check("释放和续期可在原认领补传前登记，沿用本轮之前的同秒交接次序",
          changes == [("release", []), ("renew", trail)])
    check("交接顺序只传数据库，租约标识不进入数据库或登记旁路",
          "previous_holder_ids" not in local + receipts
          and all(token not in repr(db.mock_calls) + repr(registry.mock_calls) for token in tokens))


def _check_optional_renewal_read(nm):
    """续期已经提交，旁路补查不能等待后来的写者、覆盖其记录或触发恢复。"""
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(nm, "_registration_scope", return_value=(False, False)) as scope, \
            contextlib.redirect_stdout(io.StringIO()):
        root = pathlib.Path(tmp)
        start = nm.claim_task_atomic(root, "续期", "CODE", task_id="LATE", quiet=True)
        agent, locks = nm.get_agent_paths(root)
        task = locks / "task_LATE.json"
        db = mock.Mock()
        modules = {"db_sync": db, "runtime_io": nm._sibling("runtime_io")}
        with mock.patch.object(nm, "_sibling", side_effect=modules.__getitem__), \
                contextlib.ExitStack() as stack:
            def next_writer():
                stack.enter_context(nm.FileMutex(locks / "task_coordination.lock"))
                return True, False

            def renew():
                return nm.renew_task_atomic(root, "LATE", 1, lease=start["lease_id"])

            # 只有锁外的 _registration_scope 才会让后续写者进入。
            db.is_stream_enabled.return_value = False
            scope.return_value = (True, False)
            with mock.patch.object(nm, "_read_workspace") as read:
                off = renew() and not read.called and not db.record_task_claim_db.called
            db.is_stream_enabled.return_value = True
            reg = agent / "工作登记表.md"
            original = reg.read_bytes()
            reg.write_bytes(b"\xff")
            bad = renew() and reg.read_bytes() == b"\xff"
            reg.write_bytes(original)
            scope.side_effect = next_writer
            with mock.patch.object(nm.time, "sleep", side_effect=AssertionError("不应等待旁路")) as slept:
                busy = renew() and not slept.called
        saved = json.loads(task.read_bytes())
    check("禁用任务登记时续期不读台账，不尝试写库", off)
    check("旁路登记表不可读或被占用时保留本地续期，不额外等待",
          bad and busy and saved["expires_at_ts"] == start["expires_at_ts"] + 180
          and db.record_task_claim_db.call_count == 2
          and all("previous_holder_ids" not in c.args[0] for c in db.record_task_claim_db.call_args_list))


def _check_external_edits(nm):
    """编辑器不持有协同锁。各操作单独建工作区，防止误释放导致后续用例一起失效。"""
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(nm, "_registration_scope", return_value=(False, False)):
        cases = (("认领", "工作登记表.md"), ("释放", "工作登记表.md"), ("完成", "工作登记表.md"),
                 ("完成", "工作日志.md"), ("完成", "技能建议.md"), ("新建空文件", "工作日志.md"))
        for i, (label, name) in enumerate(cases):
            root = pathlib.Path(tmp) / str(i)
            agent, locks = nm.get_agent_paths(root)
            first = nm.claim_task_atomic(root, "初始", "CODE", task_id="BASE", files="file.txt", quiet=True)
            target = locks / "task_BASE.json"
            if not first.get("lease_id") or not target.is_file():
                check(f"{label}前置任务认领失败", False, first.get("status"))
                continue
            lease = first["lease_id"]
            owned = target.read_bytes()
            path = agent / name
            if label == "新建空文件":
                path.unlink()
                edited = b""
            else:
                edited = path.read_bytes() + b"\neditor added this line\n"
            apply = nm._apply_changes

            def save(changes, **kwargs):
                path.write_bytes(edited)
                apply(changes, **kwargs)

            with mock.patch.object(nm, "_apply_changes", save), contextlib.redirect_stdout(io.StringIO()):
                if label == "认领":
                    ok = nm.claim_task_atomic(root, "另一个", "CODE", task_id="NEXT", quiet=True)["success"]
                elif label == "释放":
                    ok = nm.release_task_atomic(root, "BASE", lease=lease)
                else:
                    ok = nm.complete_task_atomic(root, "BASE", "未提交", lease=lease)
            protected = (not ok and path.is_file() and path.read_bytes() == edited
                         and target.is_file() and target.read_bytes() == owned
                         and not (locks / "task_NEXT.json").exists() and not (locks / ".nm-pending.json").exists())
            if label == "新建空文件":
                check("读取后新建的空文件与缺失状态不同", protected)
            else:
                check(f"{label}前编辑器已保存{name}时拒绝旧写入", protected)
            if label in ("完成", "新建空文件"):
                with contextlib.redirect_stdout(io.StringIO()):
                    retry = protected and nm.complete_task_atomic(root, "BASE", "重试成功", lease=lease)
                journal = agent / "工作日志.md"
                check(f"{label}时{name}变化，保留租约重试只提交一次",
                      retry and not target.exists() and nm.read_file(journal).count("重试成功") == 1
                      and "未提交" not in nm.read_file(journal)
                      and (not edited or "editor added" in nm.read_file(path)))


def _check_initial_and_single_edits(nm):
    """初始化、单文件刷新和续期不经过多文件事务，也要核对刚读到的版本。"""
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(nm, "_registration_scope", return_value=(False, False)):
        root = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(root)
        reg = agent / "工作登记表.md"
        task = locks / "task_INIT.json"
        open_path = pathlib.Path.open

        def create_first(path, mode="r", *args, **kwargs):
            if path == reg and mode == "x":
                path.touch(exist_ok=False)
            return open_path(path, mode, *args, **kwargs)

        with mock.patch.object(pathlib.Path, "open", create_first):
            conflict = nm.claim_task_atomic(root, "初始", "CODE", task_id="INIT", quiet=True)
        check("初始化检查后出现空登记表，停止写入并保留文件",
              conflict["status"] == "IO_ERROR" and reg.read_bytes() == b"" and not task.exists())
        first = nm.claim_task_atomic(root, "初始", "CODE", task_id="INIT", quiet=True)
        check("重试认领后补全空登记表的表头和任务行",
              first["success"] and nm.read_file(reg).count(nm.REGISTER_HEADER) == 1
              and nm.read_file(reg).count("| INIT |") == 1)
        board = agent / "任务认领表.md"
        board.write_bytes(b"stale")
        skills = agent / "技能建议.md"
        replace = nm._replace_bytes
        for label, path, action in (
                ("续期", task, lambda: nm.renew_task_atomic(root, "INIT", 1, lease=first["lease_id"])),
                ("刷新看板", board, lambda: nm.refresh_board_markdown(agent, locks)),
                ("更新建议", skills, lambda: nm.update_skills_recommendation(agent, "editor", "", ""))):
            edited = path.read_bytes() + (b"\n " if path == task else b"\nexternal edit\n")

            def save_before_replace(dst, payload, **kwargs):
                if dst == path:
                    path.write_bytes(edited)
                return replace(dst, payload, **kwargs)

            with mock.patch.object(nm, "_replace_bytes", save_before_replace), \
                    contextlib.redirect_stdout(io.StringIO()):
                try:
                    denied = action() is False
                except OSError:
                    denied = True
            check(f"{label}拒绝覆盖刚保存的{path.name}", denied and path.read_bytes() == edited
                  and not list(agent.rglob("*.tmp")))


def _check_edit_formats(nm):
    """保留从不同编辑器迁来的 BOM、换行、长备注和 Markdown 空格。"""
    bom = b"\xef\xbb\xbf"
    for style, ending in (("CRLF", b"\r\n"), ("CR", b"\r")):
        def encode(text):
            return bom + text.encode("utf-8").replace(b"\n", ending)

        def same_format(path):
            raw = path.read_bytes()
            rest = raw.replace(ending, b"")
            return raw.startswith(bom) and raw.count(bom) == 1 and b"\n" not in rest and b"\r" not in rest

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(nm, "_registration_scope", return_value=(False, False)):
            root = pathlib.Path(tmp)
            agent, locks = nm.get_agent_paths(root)
            nm.init_workspace_files(agent)
            reg, log, skills, board = [agent / n for n in ("工作登记表.md", "工作日志.md", "技能建议.md", "任务认领表.md")]
            prior = encode("旧备注\u2028" + "旧" * 45000 + "  \n\n\n" + nm.read_file(reg))
            reg.write_bytes(prior)
            journal = encode("旧日志  \n\n\n")
            log.write_bytes(journal)
            for path in (skills, board):
                path.write_bytes(encode(nm.read_file(path)))
            claim = nm.claim_task_atomic(root, "格式", "CODE", task_id="OLD", files="old.py", quiet=True)
            target = locks / "task_OLD.json"
            target.write_bytes(encode(nm.read_file(target)))
            conflict = nm.check_file_conflicts_atomic(root, "old.py", strict=True)
            check(f"BOM + {style} 旧任务仍阻止重复编辑", conflict["confirmed"] and conflict["has_conflict"])
            with contextlib.redirect_stdout(io.StringIO()):
                renewed = nm.renew_task_atomic(root, "OLD", 1, lease=claim["lease_id"])
            lock = json.loads(target.read_bytes())
            check(f"续期沿用 BOM + {style} 和原租约", renewed and same_format(target)
                  and lock["lease_id"] == claim["lease_id"] and lock["expires_at_ts"] == claim["expires_at_ts"] + 60)
            with contextlib.redirect_stdout(io.StringIO()):
                done = nm.complete_task_atomic(root, "OLD", "旧格式收尾", lease=claim["lease_id"])
            check(f"BOM + {style} 台账保留长备注、历史空白和 Markdown 换行",
                  done and all(same_format(p) for p in (reg, log, skills, board))
                  and reg.read_bytes().startswith(prior) and log.read_bytes().startswith(journal)
                  and nm.read_file(log).count("旧格式收尾") == 1)
            for tid in ("GC1", "GC2"):
                nm.claim_task_atomic(root, "过期", "CODE", task_id=tid, quiet=True)
                path = locks / f"task_{tid}.json"
                data = json.loads(path.read_bytes())
                data["expires_at_ts"] = 1
                path.write_bytes(encode(json.dumps(data, indent=2)))
            with contextlib.redirect_stdout(io.StringIO()):
                count = nm.clean_stale_locks(root)
            check(f"清理两把 BOM + {style} 过期锁时保留两行记录和早期内容", count == 2
                  and reg.read_bytes().startswith(prior) and same_format(reg)
                  and nm.read_file(reg).count("| 已过期 |") == 2 and not list(locks.glob("task_*.json")))


def main():
    spec = importlib.util.spec_from_file_location("nm", SCRIPT)
    nm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(nm)

    # ---- 0. 装置自检：pid 存活判定的基础事实 ----
    check("_pid_alive 对自身进程返回 True", nm._pid_alive(os.getpid()) is True)
    check("_pid_alive 对不存在的 pid 返回 False",
          nm._pid_alive(999000) is False, nm._pid_alive(999000))

    with tempfile.TemporaryDirectory() as tmp:
        lp = pathlib.Path(tmp) / "coord.lock"

        # ---- 1. 正常获取 / 释放 ----
        m = nm.FileMutex(lp, timeout=2.0)
        m.__enter__()
        held = lp.exists()
        m.__exit__(None, None, None)
        check("自取自释正常（互斥的基本功能没坏）",
              held and not lp.exists())
        check("释放后不再自报持有互斥锁", not m.acquired)
        m2 = nm.FileMutex(lp, timeout=2.0)
        m2.__enter__()
        try:
            data = json.loads(lp.read_text(encoding="utf-8"))
            check("锁文件含实际 pid / token / time",
                  data.get("pid") == os.getpid() and data.get("token") == m2.token
                  and isinstance(data.get("time"), (float, int)), list(data))
        finally:
            m2.__exit__(None, None, None)

        # ---- 2. 【核心】活着的持有者不能被抢锁 ----
        # 这是本轮修复的缺陷 1。旧实现下这条必然失败（B 会拿到锁）。
        a = nm.FileMutex(lp, timeout=1.0)
        a.__enter__()
        old = time.time() - 31.0
        os.utime(lp, (old, old))          # 模拟合法持有已 31 秒
        b = nm.FileMutex(lp, timeout=1.5)
        stolen = _try_acquire(b)
        check("活着的持有者不被抢锁（互斥未被破坏）",
              not stolen, "被抢走了" if stolen else "正确拒绝")
        if stolen:
            b.__exit__(None, None, None)
        a.__exit__(None, None, None)

        # ---- 3. 【核心】释放只删自己的锁 ----
        # 缺陷 2：旧实现无条件 unlink，会把别人的锁删掉。
        c = nm.FileMutex(lp, timeout=1.0)
        c.__enter__()
        lp.write_text(json.dumps({"pid": os.getpid() + 99999,
                                  "token": "someone-else"}), encoding="utf-8")
        c.__exit__(None, None, None)
        check("释放不删别人的锁（不会把新持有者的保护拆掉）",
              lp.exists(), "文件被删了" if not lp.exists() else "")
        lp.unlink()

        # ---- 4. 崩溃进程的锁可立即回收（比旧行为更快，是改进而非退化）----
        lp.write_text(json.dumps({"pid": 999000, "token": "dead",
                                  "time": time.time()}), encoding="utf-8")
        d = nm.FileMutex(lp, timeout=2.0)
        quick = _try_acquire(d)
        check("死进程的锁可立即回收（不必等 30 秒）", quick)
        if quick:
            d.__exit__(None, None, None)

        # ---- 5. 兼容旧格式：仍按年龄兜底回收（升级不卡死）----
        lp.write_text("pid:999000;time:1.0", encoding="utf-8")
        os.utime(lp, (old, old))
        e = nm.FileMutex(lp, timeout=2.0)
        legacy_ok = _try_acquire(e)
        check("老格式锁仍能兜底回收（向后兼容）", legacy_ok)
        if legacy_ok:
            e.__exit__(None, None, None)

        # ---- 6. 无法判定存活时走保守路径（不误抢）----
        lp.write_text("{不是合法 JSON", encoding="utf-8")
        f = nm.FileMutex(lp, timeout=1.0)
        # 内容损坏但很新：不能回收
        fresh_no = not _try_acquire(f)
        check("内容损坏且很新的锁不被回收（保守方向）", fresh_no)
        os.utime(lp, (old, old))
        g = nm.FileMutex(lp, timeout=1.5)
        old_yes = _try_acquire(g)
        check("内容损坏但很老的锁可兜底回收", old_yes)
        if old_yes:
            g.__exit__(None, None, None)

        # ---- 7. 持有者存活且锁极老 → 报错而非静默抢（宁可失败不要错）----
        h = nm.FileMutex(lp, timeout=1.0)
        h.__enter__()
        ancient = time.time() - (nm.FileMutex.HARD_LIMIT + 60)
        os.utime(lp, (ancient, ancient))
        i = nm.FileMutex(lp, timeout=1.0)
        msg = ""
        reclaimed = False
        try:
            i.__enter__()
            reclaimed = True
        except TimeoutError as ex:
            msg = str(ex)
        check("持有者存活 + 锁极老 → 拒绝抢锁", not reclaimed, "被抢走了")
        check("该场景给出可执行的错误说明（含 pid 与处置建议）",
              ("pid=" in msg and "删除" in msg) if msg else False, msg[:100])
        h.__exit__(None, None, None)

        # ---- 9. gc（僵尸锁回收）不得误删活跃任务 ----
        #
        # 原实现是 `data.get("expires_at_ts", 0)`：字段缺失时当 0，也就是
        # 「早已过期」→ 一个刚创建、只是缺该字段的锁被**立刻删掉**，还打印
        # 「已清理过期僵尸任务锁」（这句是假的）。后果是静默拆掉一个活跃
        # 任务的互斥保护，随后别的 Agent 就能认领同一任务。
        # 现在退回「按文件年龄 + 默认租约」判定：真老的仍回收，新建的不误删。
        _, locks_dir = nm.get_agent_paths(pathlib.Path(tmp))
        d1 = locks_dir / "task_T-GC-NEW.json"
        d1.write_text(json.dumps({"task_id": "T-GC-NEW",
                                  "holder_id": "NM-CODE-901"}), encoding="utf-8")
        nm.clean_stale_locks(pathlib.Path(tmp))
        check("gc 不删「缺 expires_at_ts 的新锁」（原实现会立刻删）",
              d1.exists(), "被误删 —— 活跃任务的互斥保护被静默拆除")
        if d1.exists():
            d1.unlink()

        d2 = locks_dir / "task_T-GC-OLD.json"
        d2.write_text(json.dumps({"task_id": "T-GC-OLD",
                                  "holder_id": "NM-CODE-902"}), encoding="utf-8")
        ancient2 = time.time() - (nm.DEFAULT_LEASE_MINUTES * 60 + 3600)
        os.utime(d2, (ancient2, ancient2))
        nm.clean_stale_locks(pathlib.Path(tmp))
        check("gc 仍能回收「缺字段但确实很老」的锁（不会永久阻塞）",
              not d2.exists(), "没回收 —— 会永久阻塞后续认领")

        d3 = locks_dir / "task_T-GC-JUNK.json"
        d3.write_text(json.dumps({"task_id": "T-GC-JUNK", "holder_id": "NM-CODE-903",
                                  "expires_at_ts": "not-a-number"}), encoding="utf-8")
        nm.clean_stale_locks(pathlib.Path(tmp))
        check("gc 不把「字段是垃圾值」的锁当已过期",
              d3.exists(), "被误删")
        if d3.exists():
            d3.unlink()

        d4 = locks_dir / "task_T-GC-LIVE.json"
        d4.write_text(json.dumps({"task_id": "T-GC-LIVE", "holder_id": "NM-CODE-904",
                                  "expires_at_ts": time.time() + 600}),
                      encoding="utf-8")
        d5 = locks_dir / "task_T-GC-EXP.json"
        d5.write_text(json.dumps({"task_id": "T-GC-EXP", "holder_id": "NM-CODE-905",
                                  "expires_at_ts": time.time() - 10}),
                      encoding="utf-8")
        nm.clean_stale_locks(pathlib.Path(tmp))
        check("gc 保留未过期锁、回收已过期锁（正常路径未被改坏）",
              d4.exists() and not d5.exists(),
              "未过期存在=%s 已过期存在=%s" % (d4.exists(), d5.exists()))

        # 同样旧的锁，只有旧版无有效期、也不带租约标识的记录才允许按年龄兜底。
        broken = locks_dir / "task_T-GC-INVALID.json"
        broken.write_text(json.dumps({"task_id": "T-GC-INVALID", "lease_id": "fixture",
                                      "expires_at_ts": "bad", "files": []}), encoding="utf-8")
        os.utime(broken, (ancient2, ancient2))
        nm.clean_stale_locks(pathlib.Path(tmp))
        check("现代锁损坏不能仅凭文件年龄清除", broken.exists())

        # 本机有效 PID 查询失败时不能误抢。不同主机或系统的 PID 不能在本机判死。
        for label, payload, probe, advice in (
                ("权限未知", {"pid": str(os.getpid())}, None, "访问权限"),
                ("其他主机", {"pid": 999000, "host": nm._lock_host() + "-other"}, False, "持有端"),
                ("其他系统", {"pid": 999000, "system": "another-platform"}, False, "持有端")):
            raw = json.dumps(payload).encode("utf-8")
            lp.write_bytes(raw)
            with mock.patch.object(nm, "_pid_alive", return_value=probe) as lookup:
                for phase, acquired in (("超过回收阈值", old), ("长时间持有", ancient)):
                    os.utime(lp, (acquired, acquired))
                    detail = ""
                    try:
                        with nm.FileMutex(lp, timeout=0.03):
                            pass
                    except TimeoutError as exc:
                        detail = str(exc)
                    check(f"{label}的有效进程号{phase}后不能自动回收，超时给出处置建议",
                          advice in detail and "pid=" in detail and lp.exists() and lp.read_bytes() == raw
                          and lookup.called == (probe is None), detail)
            lp.unlink(missing_ok=True)
        lp.write_bytes(b'{"pid":"bad"}')
        os.utime(lp, (old, old))
        with nm.FileMutex(lp, timeout=1) as recovered:
            check("格式损坏的进程号仍可按旧锁规则回收", recovered.reclaimed)

        # ---- 8. 变异检查：错误地认定进程已退出，第 2 条必须变红 ----
        _orig_alive = nm._pid_alive
        try:
            nm._pid_alive = lambda pid: False
            a2 = nm.FileMutex(lp, timeout=1.0)
            a2.__enter__()
            os.utime(lp, (old, old))
            b2 = nm.FileMutex(lp, timeout=1.5)
            would_steal = _try_acquire(b2)
            check("变异：废掉存活判定后确实会抢锁（证明第 2 条判据有效）",
                  would_steal,
                  "确实抢到了（判据有判别力）" if would_steal
                  else "未抢到 —— 判据可能不具判别力，需复查")
            if would_steal:
                b2.__exit__(None, None, None)
            a2.__exit__(None, None, None)
        finally:
            nm._pid_alive = _orig_alive


        # ---- 10. 回收时「放回去」绝不覆盖第三方新锁 ----
        # 为什么单独立一条：_reclaim_replace 在「移走的不是核对过的那把」时必须把
        # 第三方刚写进去的锁原样放回。旧实现用裸 os.link 并吞异常，覆盖与否取决于
        # 时序，功能测试全绿也看不出来；这里直接把契约钉住。
        #
        # 诚实声明：这 4 条是**契约/回归护栏**，不是「修复有判别力」的证明。把
        # _restore_exclusive 换回旧语义（裸 os.link + pass，退路 lexists+replace）
        # 跑同一批断言同样全 PASS —— 真实差异在 lexists→replace 的 TOCTOU 窗口，
        # 以及「link 因非 EEXIST 原因失败时旧实现把锁路径留空」这个洞，单线程
        # 用例在结构上区分不了；要证明修复得靠多进程并发压制。
        _payload = b"third-party-new-lock"
        _foreign = b"someone-elses-lock"

        _s1 = pathlib.Path(tmp) / "restore1.src"
        _d1 = pathlib.Path(tmp) / "restore1.dst"
        _s1.write_bytes(_payload)
        _ok = nm.FileMutex._restore_exclusive(_s1, _d1)
        check("恢复：目标不存在时写回成功",
              _ok and _d1.read_bytes() == _payload,
              "ok=%s content=%r" % (_ok, _d1.read_bytes() if _d1.exists() else b""))

        _s2 = pathlib.Path(tmp) / "restore2.src"
        _d2 = pathlib.Path(tmp) / "restore2.dst"
        _s2.write_bytes(_payload)
        _d2.write_bytes(_foreign)
        _ok = nm.FileMutex._restore_exclusive(_s2, _d2)
        check("恢复：目标已被抢入时拒绝覆盖",
              (not _ok) and _d2.read_bytes() == _foreign,
              "ok=%s content=%r" % (_ok, _d2.read_bytes()))

        # 硬链接不可用（权限/文件系统受限，或链接本身就是失败原因）时的退路
        # 同样不许覆盖别人的锁；但目标为空时必须真的写回去，否则锁路径会留空。
        def _no_link(*_a, **_k):
            raise OSError("hardlink unavailable")

        _orig_link = nm.os.link
        try:
            nm.os.link = _no_link
            _s3 = pathlib.Path(tmp) / "restore3.src"
            _d3 = pathlib.Path(tmp) / "restore3.dst"
            _s3.write_bytes(_payload)
            _d3.write_bytes(_foreign)
            _ok = nm.FileMutex._restore_exclusive(_s3, _d3)
            check("恢复：无硬链接时也不覆盖已存在的锁",
                  (not _ok) and _d3.read_bytes() == _foreign,
                  "ok=%s content=%r" % (_ok, _d3.read_bytes()))

            _s4 = pathlib.Path(tmp) / "restore4.src"
            _d4 = pathlib.Path(tmp) / "restore4.dst"
            _s4.write_bytes(_payload)
            _ok = nm.FileMutex._restore_exclusive(_s4, _d4)
            check("恢复：无硬链接时目标为空仍能写回（不把锁路径留空）",
                  _ok and _d4.read_bytes() == _payload,
                  "ok=%s exists=%s" % (_ok, _d4.exists()))
        finally:
            nm.os.link = _orig_link

        _stale = pathlib.Path(tmp) / "stale.lock"
        _stale.write_text(json.dumps({"pid": 999000, "token": "dead"}), encoding="utf-8")
        with mock.patch.object(nm.os, "link", _no_link):
            fallback = nm.FileMutex(_stale, timeout=0.3)
            took = _try_acquire(fallback)
            check("无硬链接文件系统也能回收已退出进程留下的锁",
                  took and json.loads(_stale.read_text(encoding="utf-8")).get("token") == fallback.token)
            if took:
                fallback.__exit__(None, None, None)

    # 多文件更新故障注入。锁必须留到落账之后，重试不应产生两份工作记录。
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent, locks = nm.get_agent_paths(root)
        reg = agent / "工作登记表.md"
        journal = agent / "工作日志.md"
        lock = locks / "task_T-UNDO.json"

        def snapshot():
            return {p.name: p.read_bytes() for p in (
                reg, journal, lock, agent / "技能建议.md", agent / "任务认领表.md") if p.is_file()}

        def without_output(fn, *args, **kwargs):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return fn(*args, **kwargs)

        first = without_output(nm.claim_task_atomic, root, "验证补偿", "CODE",
                               task_id="T-UNDO", files="alpha.py")
        lease = first.get("lease_id")
        check("故障测试初始认领成功", first.get("success") and lease and lock.exists())
        before = snapshot()
        unlink = pathlib.Path.unlink

        def busy_file(self, *args, **kwargs):
            if self == lock:
                raise PermissionError("busy")
            return unlink(self, *args, **kwargs)

        with mock.patch.object(pathlib.Path, "unlink", busy_file):
            result = without_output(nm.complete_task_atomic, root, "T-UNDO", "首轮", lease=lease)
            check("完成时解锁失败，返回失败并撤销账本变化", not result and snapshot() == before)
            result = without_output(nm.release_task_atomic, root, "T-UNDO", lease=lease)
            check("释放失败时任务与台账均保留", not result and snapshot() == before)

        replace = os.replace

        def busy_ledger(src, dst, *args, **kwargs):
            if pathlib.Path(dst) == journal:
                raise PermissionError("busy")
            return replace(src, dst, *args, **kwargs)

        with mock.patch.object(os, "replace", busy_ledger):
            result = without_output(nm.complete_task_atomic, root, "T-UNDO", "重试", lease=lease)
            check("工作日志临时不可写时保留任务，登记表还原", not result and snapshot() == before)

        def busy_claim(src, dst, *args, **kwargs):
            if pathlib.Path(dst).name == "task_T-PENDING.json":
                raise PermissionError("busy")
            return replace(src, dst, *args, **kwargs)

        with mock.patch.object(os, "replace", busy_claim):
            result = without_output(nm.claim_task_atomic, root, "认领回滚", "CODE", task_id="T-PENDING")
            check("任务锁不可写时不会留下进行中的虚假登记",
                  not result.get("success") and snapshot() == before and not (locks / "task_T-PENDING.json").exists())

        done = without_output(nm.complete_task_atomic, root, "T-UNDO", "成功", lease=lease)
        check("解锁重试成功且日志恰好一份", done and not lock.exists()
              and journal.read_text(encoding="utf-8").count("(任务: T-UNDO)") == 1
              and reg.read_text(encoding="utf-8").count("| T-UNDO |") == 1)
        original = reg.read_bytes()
        reg.write_bytes(b"\xff")
        bad = without_output(nm.claim_task_atomic, root, "坏编码", "CODE", task_id="T-BAD")
        check("台账不可解码时拒绝认领并保留原文",
              not bad.get("success") and reg.read_bytes() == b"\xff" and not (locks / "task_T-BAD.json").exists())
        reg.write_bytes(original)
        with mock.patch.object(nm.os, "scandir", side_effect=PermissionError("busy")):
            result = nm.check_file_conflicts_atomic(root, "alpha.py", strict=True)
            check("目录读取失败不把未知状态判为空闲",
                  not result.get("confirmed", True) and bool(result.get("problems")))
        check("写入失败没有遗留交换文件", not list(agent.rglob("*.tmp")))

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        with mock.patch.object(sys, "argv", ["nm_register.py", "claim", "--json",
                                             "--task-id", "TIMEOUT", "--task", "剖面", "--root", tmp]), \
                mock.patch.object(nm.FileMutex, "__enter__", side_effect=TimeoutError("waiting")), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            try:
                nm.main()
                code = None
            except SystemExit as exc:
                code = exc.code
        try:
            payload = json.loads(out.getvalue())
        except ValueError:
            payload = {}
        check("JSON 认领等待超时返回 4 和机器可读结果",
              code == 4 and payload.get("success") is False and payload.get("status") == "COORDINATION_TIMEOUT")
        check("严格文件检查不放行空清单",
              not nm.check_file_conflicts_atomic(root, " ,  ", strict=True).get("confirmed", True))

    _check_reader_overlap(nm)
    _check_recovery(nm)
    _check_workspace_boundaries(nm)
    _check_ambiguous_json(nm)
    _check_embedded_output(nm)
    _check_lease_mirror(nm)
    _check_handoff_sequence(nm)
    _check_optional_renewal_read(nm)
    _check_external_edits(nm)
    _check_initial_and_single_edits(nm)
    _check_edit_formats(nm)

    print()
    total = len(PASS) + len(FAIL)
    print("RESULT: %s (%d/%d)" % ("ALL_PASS" if not FAIL else "HAS_FAIL",
                                  len(PASS), total))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
