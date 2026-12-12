#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nm_register.py — NM-Skills 多 Agent 原子任务认领、互斥排他锁与台账协调引擎 (v2.0)
================================================================================
核心问题解决：
1. 【杜绝多 Agent 同时进行同一任务 (Atomic Task Claim & Mutual Exclusion)】：
   - 引入原子任务认领机制 (`claim`)：任何 Agent 在动手前必须显式抢占任务锁；
   - 排他租约锁 (Lease with TTL，默认 45 分钟)：若任务已被认领且未过期，其他 Agent 强行认领会被绝对拦截并报告持有者详情；
   - 跨进程/跨会话原子文件锁 (Atomic Mutex)：利用底层排他锁，杜绝并发竞争 (Race Condition)；
2. 【彻底根除同号序号冲突 (Race-Free Monotonic ID Reservation)】：
   - 分配 Agent 编号时加锁保护，保证绝对严格递增，永不再出现 015x3、016x2 等同号冲突；
3. 【工作区文件改动冲突防撞 (File Collision Guard)】：
   - 登记即将修改的文件列表；若发现其他活跃 Agent 正在编辑相同文件，立即报警；
4. 【任务生命周期看板与自动过期回收 (Task Kanban & Stale GC)】：
   - 维护 `agent_word/任务认领表.md` (TODO / CLAIMED / IN_PROGRESS / DONE / BLOCKED)；
   - 超时僵尸任务自动回收 (`gc`)，防止死锁。

CLI 命令：
    # 1. 原子认领任务 (未被抢占则获胜并加锁，已被抢占则返回拦截详情)
    python scripts/nm_register.py claim --task-id "TASK-001" --task "重构API层" --client CODE

    # 2. 检查当前看板与谁在做什么
    python scripts/nm_register.py board

    # 3. 完成任务并释放锁，追加日志
    python scripts/nm_register.py done --task-id "TASK-001" --changes "完成重构" --files "api.py" --lease "<认领输出里的 lease_id>"

    # 4. 释放/放弃任务认领 (遇错回滚)
    python scripts/nm_register.py release --task-id "TASK-001" --reason "遇到阻断" --lease "<lease_id>"

    # 5. 清理过期超时僵尸锁
    python scripts/nm_register.py gc
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import string
import sys
try:  # 内核伴生锁：Windows 用 msvcrt.locking，POSIX 用 fcntl.flock
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - 非 Windows
    _msvcrt = None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import log_db_error, note_optional_failure
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path:
        _sys.path.insert(0, _here)
    from runtime_io import log_db_error, note_optional_failure

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

AGENT_DIR_NAME = "agent_word"
LOCKS_DIR_NAME = ".locks"

# 默认租约时长（分钟）。原先这个数字在函数默认值与 CLI 默认值里各写了一遍，
# 而 clean_stale_locks 的兜底判据也需要它 —— 三处不一致会让「多久算过期」
# 在不同路径上给出不同答案。收敛成一个常量。
DEFAULT_LEASE_MINUTES = 45

REGISTER_HEADER = (
    "| 编号 | 任务ID | Agent/客户端 | 任务目标 | 修改内容 | API 变更 | 获取/新增文件 | "
    "使用 Skill | 使用 MCP | 调用工具 | 开始时间 | 完成时间 | 状态 |"
)
REGISTER_SEP = (
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"
)

BOARD_HEADER = (
    "| 任务ID | 任务名称 | 当前持有者 | 认领时间 | 租约截止 (TTL) | 状态 | 涉及文件 |"
)
BOARD_SEP = (
    "| --- | --- | --- | --- | --- | --- | --- |"
)


def _n_items(v) -> int:
    """changes/files 传进来是逗号分隔的字符串，len() 数出来的是字符数不是条数
    —— 实测记成「改动 25 项 / 涉及 25 个文件」，而实际分别是 1 条和 2 个。"""
    if not v:
        return 0
    if isinstance(v, (list, tuple, set)):
        return len(v)
    return len([x for x in str(v).split(",") if x.strip()])


def _db_note(where: str, exc: BaseException) -> None:
    """落库失败留痕，替代原来的 `except Exception: pass`。"""
    log_db_error(f"nm_register:{where}", exc)


def _bump_skill_usage(action: str) -> None:
    """把一次 nm-skills 调用记进内部技能账本。

    为什么台账命令也要记：agent 真正使唤这个母技能时走的是 claim/done
    （registry 里 13:39~14:52 那串 claim/done 就是活证据），而不是 build_smart_plan。
    只在路由处记，账本对真实流量会恒为 0——那正是上一版留下的盲区。

    技能名统一记 nm-skills：它就是成员表里的那个内部技能，claim/done 是它的调用点。
    永不外抛（台账是本业，统计是旁路）。
    """
    try:
        import skill_usage
        skill_usage.record_invocation(
            ["nm-skills"], tier="COORDINATION", mode="nm",
            focus="nm-skills", source="nm_register:%s" % action)
    except Exception:
        pass


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def escape_cell(value) -> str:
    """任何字段都能安全进 markdown 表格：非字符串（list/dict/bool）先 str 化。

    看板曾因 `task_name` 是 list 直接 `AttributeError: 'list' object has no
    attribute 'replace'` 整次刷新中止（codex 第 9 轮 HIGH）。
    """
    try:
        text = "" if value is None else str(value)
    except Exception:
        text = ""
    # `\r` 必须一起换掉：markdown 表格按行解析，单元格里留一个回车就把整行拆断，
    # 后面的列会掉到下一行（codex 第 11 轮）。
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _pid_alive(pid: int):
    """进程是否还活着。返回 True / False / None（无法判定）。

    为什么要这个：原来的僵锁回收只看「锁文件 mtime 超过 30 秒」就抢锁，
    而锁文件在获取时写一次、之后 mtime 永不更新 —— 于是**任何合法持有超过
    30 秒的操作都会被别人抢锁**，两个 Agent 同时认为自己持有，正是本项目
    要杜绝的撞车（2026-10-02 已实证复现：A 持有 31 秒后 B 也能拿到锁）。

    有了持有者 pid，「这个锁的主人还在不在」就成了可直接求证的事实，
    不必再用时长去猜。

    Windows 上绝不能用 os.kill(pid, 0) —— 那会**真的终止目标进程**。
    必须走 OpenProcess + GetExitCodeProcess。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None

    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                err = ctypes.get_last_error()
                # 87 = ERROR_INVALID_PARAMETER：该 pid 不存在 → 确实死了。
                # 其它错误（如 5 拒绝访问）无法判定，返回 None 走保守路径。
                return False if err == 87 else None
            try:
                code = wintypes.DWORD()
                if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return None
            finally:
                k32.CloseHandle(h)
        except Exception:
            return None

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True          # 存在但没权限发信号 → 活着
    except Exception:
        return None


def _unlink_quiet(path) -> None:
    """删除文件且绝不抛异常：回收路径上的清理失败不该改变主流程结论。"""
    try:
        os.unlink(str(path))
    except Exception:
        pass


class FileMutex:
    """跨进程/跨客户端安全的原子排他文件锁（基于独占创建机制）。

    锁文件内容是一段自描述的 JSON（pid / token / time / host），
    它让两件事从「猜」变成「可求证」：
      · 释放时能确认「这个锁还是我的」—— 原实现无条件 unlink，
        一旦锁被回收过，释放动作会删掉**别人**的锁，问题级联；
      · 回收时能确认「原持有者是否还活着」—— 见 _pid_alive。

    兼容旧格式（`pid:123;time:...`）：解析不了时按「无法判定」处理，
    走保守路径（保留原有的按年龄回收行为），不会因为升级而卡死。
    """

    # 无主的锁（解析不了 / 无法判定持有者存活）至少闲置这么久才回收。
    # 保留这个门槛是为了维持原行为：老格式锁与异常锁仍能被兜底收掉。
    MIN_STEAL_AGE = 30.0
    # 持有者仍活着但锁已经这么老：不再静默抢锁（那会破坏互斥），
    # 而是报出可执行的错误让人处置。宁可失败，不要错。
    HARD_LIMIT = 600.0

    def __init__(self, lock_path: Path, timeout: float = 10.0, poll_interval: float = 0.1):
        self.lock_path = lock_path
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.acquired = False
        self.token = f"{os.getpid()}-{time.time():.6f}-{random.randint(0, 1 << 30)}"
        self._observed_raw = None
        self._restore_error = None

    # ---- 锁文件读写 ----
    def _lock_payload(self) -> bytes:
        return json.dumps({
            "pid": os.getpid(), "token": self.token, "time": time.time(),
            "host": os.environ.get("COMPUTERNAME", ""),
        }).encode("utf-8")

    @staticmethod
    def _parse_holder_raw(raw: bytes) -> Optional[Dict[str, Any]]:
        """从同一份原始字节解析持有者：判定与后续比较共用这一个快照。"""
        try:
            text = raw.decode("utf-8")
        except Exception:
            return None
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        m = re.match(r"pid:(\d+);time:([\d.]+)", text.strip())
        if m:
            return {"pid": int(m.group(1)), "time": float(m.group(2)),
                    "legacy": True}
        return None

    def _read_holder(self) -> Optional[Dict[str, Any]]:
        """读出锁的持有者信息；读不到/格式不认识返回 None。"""
        try:
            return self._parse_holder_raw(self.lock_path.read_bytes())
        except Exception:
            return None

    def _lock_age(self) -> Optional[float]:
        try:
            return time.time() - self.lock_path.stat().st_mtime
        except Exception:
            return None

    # ---- 回收守卫（内核伴生锁）----
    # 文件锁只保护「抢锁 / 回收」的瞬时窗口，不跨临界区：msvcrt.locking /
    # fcntl.flock 由内核持有，进程崩溃即释放，不会留下僵锁。
    def _guard_path(self) -> Path:
        return self.lock_path.with_name(self.lock_path.name + ".reclaim.guard")

    def _acquire_guard(self):
        try:
            self._guard_path().parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self._guard_path()), os.O_CREAT | os.O_RDWR, 0o600)
        except Exception:
            return None
        try:
            if _msvcrt is not None:
                _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
            elif _fcntl is not None:
                _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            else:  # 两个原语都没有：退回无守卫（与旧行为一致，不更差）
                os.close(fd)
                return None
            return fd
        except OSError:
            try:
                os.close(fd)
            except Exception:
                pass
            return None

    def _release_guard(self, fd) -> None:
        try:
            if _msvcrt is not None:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            elif _fcntl is not None:
                try:
                    _fcntl.flock(fd, _fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                os.close(fd)
            except Exception:
                pass

    def __enter__(self):
        # 单调时钟：墙钟回拨会让「超时」永远不到（codex 第 6 轮 MED）。
        start = time.monotonic()
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            guard = self._acquire_guard()
            if guard is None:
                if time.monotonic() - start > self.timeout:
                    raise TimeoutError(self._timeout_detail())
                time.sleep(self.poll_interval)
                continue
            try:
                try:
                    fd = os.open(str(self.lock_path),
                                 os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    try:
                        os.write(fd, self._lock_payload())
                    finally:
                        os.close(fd)
                    self.acquired = True
                    return self
                except FileExistsError:
                    # 回收是「原子替换成自己的锁」，成功即已持有，不再回到
                    # 主循环（旧实现 continue 会立刻再撞上自己刚写的锁）。
                    if self._try_reclaim_locked():
                        return self
            finally:
                self._release_guard(guard)
            if time.monotonic() - start > self.timeout:
                raise TimeoutError(self._timeout_detail())
            time.sleep(self.poll_interval)

    def _timeout_detail(self) -> str:
        holder = self._read_holder() or {}
        age = self._lock_age()
        who = holder.get("pid", "?")
        return (
            f"获取排他协调锁超时: {self.lock_path}\n"
            f"    当前持有者 pid={who}，锁已存在 "
            f"{'%.0f' % age if age is not None else '?'} 秒。\n"
            f"    💡 若确认该持有者已异常退出，可删除上面这个锁文件后重试；"
            f"若它仍在正常运行，请等待其完成（不要手工抢锁，那会造成两个 Agent 同时改同一份文件）。"
        )

    def _try_reclaim_locked(self) -> bool:
        """判断并执行僵锁回收（调用方已持有内核守卫）。返回 True 表示已回收。

        三条判定，按可信度从高到低：
          · 持有者确定已死   → 立即回收（崩溃后能快速自愈）
          · 持有者确定活着   → **绝不抢**；若锁已极老则报错让人处置
          · 无法判定         → 沿用按年龄回收（兜底老格式与异常锁）
        """
        try:
            # 只读一次：holder、年龄与后续「是不是同一份」都以这一个快照为准。
            raw = self.lock_path.read_bytes()
        except Exception:
            return False
        holder = self._parse_holder_raw(raw)
        age = self._lock_age()

        if holder and holder.get("pid") is not None:
            alive = _pid_alive(holder["pid"])
            if alive is False:
                return self._reclaim_replace(raw, holder.get("token"))

            if alive is True:
                if age is not None and age > self.HARD_LIMIT:
                    raise TimeoutError(
                        f"⚠️ 锁 {self.lock_path} 已被持有 {age:.0f} 秒，"
                        f"但持有者 pid={holder['pid']} 仍然存活。\n"
                        f"    拒绝自动抢锁：那会让两个 Agent 同时认为自己持有，"
                        f"造成同一份文件被并发修改。\n"
                        f"    💡 请先确认该进程是否卡死；确认后可删除该锁文件，"
                        f"或结束该进程（它退出后锁会被自动回收）。"
                    )
                return False     # 活着 → 不抢，继续 poll

        if age is not None and age > self.MIN_STEAL_AGE:
            return self._reclaim_replace(raw, holder.get("token") if holder else None)
        return False

    @staticmethod
    def _restore_exclusive(src_path, dst_path) -> bool:
        """把 src_path 的内容放回 dst_path，且**绝不覆盖**已存在的 dst。

        先用 `os.link`（原子、目标存在即失败）；不支持硬链接（权限/文件系统）时退到
        `O_CREAT|O_EXCL` 再写字节——同样是「存在即失败」，不会盖掉第三方刚写入的锁。
        """
        try:
            os.link(str(src_path), str(dst_path))
            return True
        except FileExistsError:
            return False
        except Exception:
            pass
        try:
            data = Path(src_path).read_bytes()
        except Exception:
            return False
        try:
            fd = os.open(str(dst_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False
        except Exception:
            return False
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            return True
        except Exception:
            try:
                os.unlink(str(dst_path))
            except Exception:
                pass
            return False

    def _reclaim_replace(self, observed_raw: bytes, expected_token) -> bool:
        """守卫已持有：把刚检查过的那把锁换成本进程的锁，**绝不覆盖新锁**。

        设计（codex 第 8 轮实测后重写）：`os.replace` 在「最后比对通过」到
        「执行替换」之间仍有一个窗口，第三方写入会被静默覆盖。改成两步：
          1. `os.replace(lock, old)` 把刚核对过的那把移走（原子，不留半截文件）；
          2. `os.link(tmp_new, lock)` 放上自己的锁——**路径已存在即失败**，
             第三方在这个窗口里抢入时我们必然失败并让位，不会覆盖它。
        移走后先核对 old 的字节是否仍是 observed_raw；不是就把对方的新锁放回去
        （`os.link`，同样不覆盖），宁可放弃回收也不销毁别人的锁。
        """
        got = None
        try:
            data = json.loads(observed_raw.decode("utf-8"))
            if isinstance(data, dict):
                got = data.get("token")
        except Exception:
            got = None
        if expected_token is not None and got != expected_token:
            return False
        try:
            if self.lock_path.read_bytes() != observed_raw:
                return False                  # 内容变了：不是我们判定过的那一把
        except Exception:
            return False
        tag = "%d-%d" % (os.getpid(), random.randint(0, 1 << 30))
        tmp_new = self.lock_path.with_name(self.lock_path.name + ".new-" + tag)
        tmp_old = self.lock_path.with_name(self.lock_path.name + ".old-" + tag)
        try:
            with open(str(tmp_new), "wb") as fh:
                fh.write(self._lock_payload())
        except Exception:
            return False
        try:
            os.replace(str(self.lock_path), str(tmp_old))
        except Exception:
            _unlink_quiet(tmp_new)
            return False
        # 移走的到底是不是我们核对过的那把？不是就放回去，不销毁别人的锁。
        try:
            same = Path(tmp_old).read_bytes() == observed_raw
        except Exception:
            same = False
        if not same:
            # tmp_old 里已是第三方的新锁：独占放回去（不覆盖任何东西）。
            self._restore_exclusive(tmp_old, self.lock_path)
            _unlink_quiet(tmp_new)
            return False
        try:
            os.link(str(tmp_new), str(self.lock_path))
        except FileExistsError:
            # 第三方在窗口里抢到了锁：让位，绝不覆盖（也不删他的锁）。
            _unlink_quiet(tmp_new)
            _unlink_quiet(tmp_old)
            return False
        except Exception:
            # 链接失败会把锁路径留成空的：先把刚移走的旧锁放回去（不覆盖；
            # 放不回也只留在 tmp_old 上，内容不丢），再放弃本次回收。
            # 链接本身可能就是失败原因：改用「独占创建」把旧锁放回去，
            # 目标已存在（第三方抢入）就放弃，绝不覆盖。
            if self._restore_exclusive(tmp_old, self.lock_path):
                _unlink_quiet(tmp_old)
            _unlink_quiet(tmp_new)
            return False
        _unlink_quiet(tmp_new)
        _unlink_quiet(tmp_old)
        self.acquired = True
        return True

    def __exit__(self, exc_type, exc_val, exc_tb):
        if not self.acquired:
            return
        # 守卫只覆盖瞬时窗口，正常等待者可能正好占着它。这里不能「一次拿不到就
        # 放弃」——那会把自己的锁留成必须等进程退出（或 600 秒）才能回收的僵锁
        # （codex 第 4 轮 HIGH 实测）。有界重试约 2 秒；仍拿不到才跳过。
        guard = None
        # 截止时间用单调时钟：系统时钟回拨时 time.time() 会让重试远超上限
        # （codex 第 5 轮 MED 实测回拨 30 秒 → 实际等了 2.31s 以上仍在等）。
        _deadline = time.monotonic() + 2.0
        while True:
            guard = self._acquire_guard()
            if guard is not None:
                break
            if time.monotonic() >= _deadline:
                break
            time.sleep(0.02)
        if guard is None:
            # 拿不到守卫时「读 token → unlink」之间存在窗口：另一个进程可能
            # 正好回收并接管，这一删就删掉了新持有者的锁（codex 第 3 轮 BLOCKER，
            # Windows 受控并发实测 B/C 同时 acquired=True）。
            # 宁可留一把会被兜底回收的残锁，也不冒双持的风险。
            print("[!] 排他锁释放跳过：2 秒内无法取得回收守卫（可能有其它进程正在回收）：%s"
                  % self.lock_path, file=sys.stderr)
            print("    本进程仍存活期间该锁不会被自动回收；请确认无进程持有后手工删除，"
                  "或等本进程退出。", file=sys.stderr)
            return
        try:
            self._exit_locked()
        finally:
            self._release_guard(guard)

    def _exit_locked(self):
        try:
            holder = self._read_holder()
            if holder is not None and holder.get("token") == self.token:
                self.lock_path.unlink()
            elif holder is None:
                # 读不到内容：可能已被回收。不删，宁可留一个会被兜底回收的
                # 残留，也不误删可能是别人的锁。
                print("[!] 排他锁释放跳过：锁文件内容已不可读（可能已被回收）：%s"
                      % self.lock_path, file=sys.stderr)
            else:
                # 锁已易主：删它会把别人的互斥保护拆掉。只报告，不动作。
                print("[!] 排他锁释放跳过：锁 %s 已不属于本进程"
                      "（当前 token 与持有者不符，pid=%s）。"
                      % (self.lock_path, holder.get("pid")),
                      file=sys.stderr)
                print("    本进程的任务可能已被僵锁回收，请核对后再继续。",
                      file=sys.stderr)
        except Exception as e:
            # 绝不允许静默（2026-10-01 修的 P1）：锁释失败会留下锁文件，
            # 之后每个 Agent 的 _acquire 都会 poll 到超时才抛
            # TimeoutError —— 表现为「整套多 Agent 协同卡住」，
            # 而这里一声不吭就等于把根因藏起来。必须打到 stderr，
            # 并给出可执行处置（锁路径 + 会被兜底回收）。
            print("[!] 排他锁释放失败：%s  (%s: %s)" % (self.lock_path,
                                                      type(e).__name__, e),
                  file=sys.stderr)
            print("    该锁残留会让其他 Agent 全部超时；"
                  "持有者进程退出后会被自动回收，也可手动删除上述文件。",
                  file=sys.stderr)


def get_agent_paths(root: Path) -> Tuple[Path, Path]:
    agent_dir = root / AGENT_DIR_NAME
    locks_dir = agent_dir / LOCKS_DIR_NAME
    agent_dir.mkdir(parents=True, exist_ok=True)
    try:
        locks_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        # 锁路径被普通文件/坏链接占着：这里**不能**抛。探测阶段一抛，check-file
        # 就变成 traceback（exit 1，恰好是「确定冲突」那个码）；留给严格读取器
        # 按「无法确认」处理，才能给出约定的 exit 4。
        pass
    return agent_dir, locks_dir


def init_workspace_files(agent_dir: Path):
    """初始化 agent_word 目录下的规范文件"""
    readme = agent_dir / "README.md"
    if not readme.exists():
        readme.write_text("""# Agent Word 台账与多 Agent 协同中枢

本目录由 NM-Skills 自动维护，内置排他任务认领 (Claim)、文件防冲突锁 (File Lock) 与无冲突单调序号分配器。

## 核心台账文件：
- `任务认领表.md`：任务级互斥认领总看板 (TODO -> CLAIMED -> IN_PROGRESS -> DONE)；
- `工作登记表.md`：所有 Agent 的历史工作流水账（严格递增编号）；
- `工作日志.md`：按时间顺序追加的详细工作汇报与复盘；
- `技能建议.md`：本项目已验证的优质 Skill / MCP / 工具沉淀；
- `API变更.md`：接口协议变更审计；
- `文件清单.md`：文件创建与修改追溯清单。
""", encoding="utf-8")

    reg_file = agent_dir / "工作登记表.md"
    if not reg_file.exists():
        reg_file.write_text(f"# 工作登记表\n\n{REGISTER_HEADER}\n{REGISTER_SEP}\n", encoding="utf-8")

    board_file = agent_dir / "任务认领表.md"
    if not board_file.exists():
        board_file.write_text(f"# 任务认领与互斥看板\n\n{BOARD_HEADER}\n{BOARD_SEP}\n", encoding="utf-8")

    for f in ["工作日志.md", "API变更.md", "文件清单.md"]:
        p = agent_dir / f
        if not p.exists():
            p.write_text(f"# {p.stem}\n\n", encoding="utf-8")

    rec_file = agent_dir / "技能建议.md"
    if not rec_file.exists():
        rec_file.write_text("# 技能建议\n\n## 推荐 Skill\n\n## 推荐 MCP\n\n## 推荐工具\n\n", encoding="utf-8")


def read_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def write_file(path: Path, content: str):
    path.write_text(content, encoding="utf-8")


# ==============================================================================
# 编号防撞单调分配器
# ==============================================================================

def allocate_id_atomic(client: str, agent_dir: Path, locks_dir: Path) -> str:
    """
    在全局互斥锁保护下读取并分配唯一的 Agent 编号，彻底杜绝同号冲突！
    """
    lock = FileMutex(locks_dir / "id_allocator.lock")
    with lock:
        reg_file = agent_dir / "工作登记表.md"
        text = read_file(reg_file)

        # 扫描该客户端所有已分配的三位序号
        pattern = re.compile(r"\|\s*NM-" + re.escape(client) + r"-(\d{3})(?:-([a-z0-9]+))?\s*\|", re.I)
        matched_seqs = []
        for m in pattern.finditer(text):
            try:
                matched_seqs.append(int(m.group(1)))
            except Exception:
                pass

        next_seq = max(matched_seqs) + 1 if matched_seqs else 1
        candidate = f"NM-{client}-{next_seq:03d}"

        # 极端防重检查：若依然有字面冲突，追加微秒短后缀
        if f"| {candidate} |" in text:
            suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=3))
            candidate = f"{candidate}-{suffix}"

        return candidate


# ==============================================================================
# 任务原子认领与排他锁 (Task Claim & Mutex)
# ==============================================================================

def normalize_task_id(task_id: Optional[str], task_name: str) -> str:
    if task_id and task_id.strip():
        return task_id.strip().upper()
    # 自动从任务名哈希推导稳定的 task_id
    clean_name = re.sub(r"[^\w\-_]", "", task_name)[:12]
    h = hashlib_short(task_name)
    return f"TASK-{clean_name}-{h}".upper()


def hashlib_short(text: str) -> str:
    import hashlib
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:6]


def get_task_claims(locks_dir: Path) -> Dict[str, Dict[str, Any]]:
    """读取所有活跃的任务锁（宽容口径）。

    ⚠️ 只给「只读展示」用（看板、whoami、日志）。它把每个锁的读取/解析异常都吞掉，
    因此无法区分「没有这个锁」和「这个锁坏了」。任何**据此放行**的判定都必须改用
    read_task_claims_strict()——否则一个坏锁就等于一次静默放行。
    """
    claims = {}
    for lock_file in locks_dir.glob("task_*.json"):
        try:
            data = json.loads(lock_file.read_text(encoding="utf-8"))
            tid = data.get("task_id")
            if tid:
                claims[tid] = data
        except Exception:
            pass
    return claims


def _valid_ts(exp) -> bool:
    """时间戳是否可安全比较：拒 bool、非数字、NaN、±Infinity 与超大整数。

    超大 int（如 1 后面 310 个 0）过 math.isfinite 时会被转成 float 而抛
    OverflowError——那是个未捕获异常，会把「无法确认」变成 traceback。
    """
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return False
    try:
        _f = float(exp)
    except (OverflowError, ValueError):
        return False
    if not math.isfinite(_f):
        return False
    # 有限但过大的值（1e100）能过 isfinite，却会在 datetime.fromtimestamp /
    # 平台时间函数上抛 OverflowError。限定在 1970..3000 年之间：
    # 早于 0 是历史坏值，晚于 3000 年没有任何租约语义。
    return 0 <= _f <= 32503680000.0


def read_task_claims_strict(locks_dir: Path):
    """严格读取任务锁：返回 (claims, problems)。

    与 get_task_claims 的差别只有一条，但很关键：**任何无法确认的锁都进 problems**，
    绝不当成「没有这个锁」。调用方拿到非空 problems 时必须按「无法确认」处理，
    不得再打印「可安全编辑」，也不得代为删除或清理这些锁（坏锁里可能就是别人的
    活跃占用，自动清理等于替人释放）。
    """
    claims: Dict[str, Dict[str, Any]] = {}
    problems: List[str] = []

    if not locks_dir.exists():
        problems.append("锁目录不存在: %s" % locks_dir)
        return claims, problems
    if not locks_dir.is_dir():
        # 同名普通文件：枚举会抛 NotADirectoryError/FileExistsError，属无法确认。
        problems.append("锁路径不是目录: %s" % locks_dir)
        return claims, problems
    try:
        lock_files = sorted(locks_dir.glob("task_*.json"))
    except OSError as e:
        problems.append("锁目录枚举失败: %s" % e)
        return claims, problems

    for lock_file in lock_files:
        name = lock_file.name
        try:
            raw = lock_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            # 编码损坏（含 Windows 上 UTF-16LE 重定向写出的 \xff\xfe）既不是「没有
            # 这个锁」，也不是「确定冲突」：它属于无法确认，必须进 problems 走 exit 4。
            problems.append("锁不可读/解码失败 %s: %s" % (name, e))
            continue
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as e:
            problems.append("锁 JSON 损坏 %s: %s" % (name, e))
            continue
        if not isinstance(data, dict):
            problems.append("锁内容不是对象 %s: %s" % (name, type(data).__name__))
            continue

        tid = data.get("task_id")
        if not isinstance(tid, str) or not tid.strip():
            problems.append("锁缺少合法 task_id %s: %r" % (name, tid))
            continue

        # 缺字段与「值为空」是两件事：缺 expires_at_ts 判断不了是否过期，缺 files
        # 判断不了占了哪些文件——两者都只能算「无法确认」。一旦按 0 / [] 兜底，
        # 「不知道」就会被说成「可安全编辑」。
        if "expires_at_ts" not in data:
            problems.append("锁缺少 expires_at_ts %s（无法判断是否仍然有效）" % name)
            continue
        exp = data["expires_at_ts"]
        if not _valid_ts(exp):
            # NaN / ±Infinity 都不是合法时间戳：json.loads 默认接受裸 NaN 与 -Infinity，
            # 前者比较恒假、后者比较恒真，两种都会让「无法确认」一路走到「可安全编辑」。
            problems.append("锁 expires_at_ts 类型非法 %s: %r" % (name, exp))
            continue

        if "files" not in data:
            problems.append("锁缺少 files %s（无法判断占用了哪些文件）" % name)
            continue
        files = data["files"]
        if files is None:
            problems.append("锁 files 为 null %s（无法判断占用了哪些文件）" % name)
            continue
        if isinstance(files, str):
            files = [x.strip() for x in files.split(",") if x.strip()]
        elif not isinstance(files, list) or not all(isinstance(x, str) for x in files):
            problems.append("锁 files 字段非法 %s: %s" % (name, type(files).__name__))
            continue
        data["files"] = files
        # 同一 task_id 可能留下多个锁文件（历史重复 / 不同持有者）：按「文件」各存一条，
        # 否则后读的会覆盖先读的，把已经确定的冲突悄悄抹掉。
        data["_lock_file"] = name
        claims["%s#%s" % (tid, name)] = data

    return claims, problems


def _norm_paths(items, root: Path):
    """把文件清单归一成可比较的集合。

    只做 set(字符串) 相交会把 `x.py`、`./X.py`、`X.py`、绝对路径当成四个不同文件，
    于是「同一份文件被两个 Agent 同时改」这种最该拦住的冲突反而漏过。这里统一
    按「相对 root 解析 + resolve + Windows 小写」归一，解析失败退回原文小写。
    """
    out = set()
    for _x in items or []:
        if not isinstance(_x, str):
            continue
        _s = _x.strip()
        if not _s:
            continue
        try:
            _p = Path(_s)
            if not _p.is_absolute():
                _p = root / _p
            out.add(os.path.normcase(str(_p.resolve())))
        except Exception:
            out.add(os.path.normcase(_s))
    return out


def claim_task_atomic(
    root: Path,
    task_name: str,
    client: str,
    task_id: Optional[str] = None,
    files: str = "",
    ttl_minutes: int = DEFAULT_LEASE_MINUTES,
    force: bool = False,
    lease: str = ""
) -> Dict[str, Any]:
    """
    原子认领任务。若该任务已被其他活跃 Agent 抢占且未超时，直接拒绝！

    租约：claim 会打印 `lease=<id>`。同一任务续约、完成、释放、续期都要把该值
    用 `--lease` 传回；不带或与锁内不符会被拒绝（client 只是标签，不能证明持有权）。
    """
    agent_dir, locks_dir = get_agent_paths(root)
    init_workspace_files(agent_dir)

    tid = normalize_task_id(task_id, task_name)
    coordination_lock = FileMutex(locks_dir / "task_coordination.lock")

    # 项目登记（stage=claim）：**三种结局都记**（成功 / 被他人占用 / 文件冲突）。
    # 只记成功会让接手方以为「没人碰过这个任务」，而实际上上一轮可能正是被别人占着
    # 才没做——那恰恰是最该被看见的信息。登记失败绝不影响认领结果。
    #
    # 项目事实在**进锁之前**解析好：detect_project 会起一次 git 子进程（Windows 上
    # 30~80ms）。留在锁内会让「被拒的那 N-1 个」在临界区里排队，正好撞上本文件
    # 下面「落库移出临界区」那段注释记过的 10 秒锁预算教训。
    try:
        import project_registry as _pr
        _reg_info = _pr.detect_project(str(root))
    except Exception:
        _pr = None
        _reg_info = None

    def _reg(res: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if _pr is not None:
                _pr.hook_claim(root, res, task_name, client, files=files,
                               ttl_minutes=ttl_minutes, task_id=tid, project=_reg_info)
        except Exception:
            pass
        # 上传挂在「登记之后」，而且**三种结局都挂**：被他人占用（BLOCKED_BY_OTHER_AGENT）
        # 与文件冲突（FILE_CONFLICT）同样写了一条 claim 事件，只在成功分支上传，这两类
        # 事件就会滞留到下一轮（实测：并发验收里 1 条 FILE_CONFLICT 认领事件一直留在本机，
        # 工作区因此非空）。放在这里而不是各个调用点，是为了让所有出口共用同一个收尾——
        # 每新增一个 return 分支都不会再漏。
        try:
            import skill_usage as _su
            _su.maybe_auto_sync("nm_register:claim")
        except Exception:
            pass
        return res

    with coordination_lock:
        task_lock_file = locks_dir / f"task_{tid}.json"
        now_ts = time.time()

        # 检查是否已存在认领
        if task_lock_file.exists():
            try:
                curr = json.loads(task_lock_file.read_text(encoding="utf-8"))
                _cur_exp_raw = curr.get("expires_at_ts")
                expires_at = _cur_exp_raw if _valid_ts(_cur_exp_raw) else 0
                holder = curr.get("holder_id", "未知Agent")
                holder_task = curr.get("task_name", "")

                # 如果未过期且非强制接管
                # 同一 client 重入不算冲突：它是在续约自己那把锁。只有「别人持有
                # 且未过期」才拒绝，否则重复认领同一任务会把自己永久挡在门外。
                if (now_ts < expires_at and not force
                        and str(curr.get("client") or "") != str(client)):
                    rem_min = int((expires_at - now_ts) / 60)
                    msg = (
                        f"❌ 【认领被拒绝】任务 [{tid}] 当前正被 【{holder}】 进行中！\n"
                        f"   任务描述: {holder_task}\n"
                        f"   认领时间: {curr.get('claimed_at')}\n"
                        f"   租约有效: 剩余约 {rem_min} 分钟 (截止 {curr.get('expires_at')})\n"
                        f"   💡 防撞策略: 严禁多个 Agent 同时进行同一任务！请选择其他任务，或待其完成后再协作。"
                    )
                    return _reg({
                        "success": False,
                        "task_id": tid,
                        "status": "BLOCKED_BY_OTHER_AGENT",
                        "holder": holder,
                        "remaining_minutes": rem_min,
                        "message": msg
                    })
                else:
                    if _valid_ts(curr.get("expires_at_ts")) and now_ts >= expires_at:
                        print(f"[*] 任务 [{tid}] 原持有者【{holder}】的租约已超时，执行自动回收并重新认领...")
            except Exception:
                pass

        # 检查涉及的文件是否有其他 Agent 正在修改
        file_list = [f.strip() for f in files.split(",") if f.strip()]
        # 续约（同一 client 重入）要继承上一轮的文件占用：只有在**确定最终清单之后**
        # 做冲突检查，才能挡住「不带 --files 重新认领」绕过他人占用的情形
        # （评审实测：旧租约过期、他人先占 ./X.py 后，原 client 不带 --files 仍能
        # 重新占住 x.py，两把锁同时生效）。
        _prev = None
        try:
            if task_lock_file.exists():
                _x = json.loads(task_lock_file.read_text(encoding="utf-8"))
                if str(_x.get("client") or "") == str(client):
                    _prev = _x
        except Exception:
            _prev = None
        if _prev is not None and not file_list and isinstance(_prev.get("files"), list):
            file_list = [x for x in _prev["files"] if isinstance(x, str)]
        # 同一 client 只是一句自报的标签（CLI 默认都是 CODE）：两个独立调用先后认领
        # 同一活任务时，不能凭「client 相同」就当成续约。活跃锁必须出示当前租约，
        # 否则拒绝；显式 --force 接管一律换新租约（codex 第 10 轮 BLOCKER）。
        _lease_in = (lease or "").strip()
        if _prev is not None and not force:
            _prev_ts = _prev.get("expires_at_ts")
            _prev_exp = float(_prev_ts) if _valid_ts(_prev_ts) else 0.0
            _prev_lk = str(_prev.get("lease_id") or "")
            if now_ts < _prev_exp and _prev_lk and _lease_in != _prev_lk:
                return _reg({
                    "success": False,
                    "task_id": tid,
                    "status": "LEASE_REQUIRED",
                    "message": ("❌ 【认领被拒绝】任务 [%s] 已有活跃锁。续约请带 --lease "
                                "（认领时打印的 lease_id）；确要接管请用 --force。" % tid),
                })
        # 无论本次是否声明了文件，都先严格读一遍锁目录：自己这个 task 的旧锁若是
        # 「无法确认」状态（NaN/坏 JSON/坏编码），直接覆盖等于替别人释放占用。
        all_claims, claim_problems = read_task_claims_strict(locks_dir)
        if claim_problems:
            return _reg({
                "success": False,
                "task_id": tid,
                "status": "FILE_CONFLICT_UNCONFIRMED",
                "message": ("⚠️ 【无法确认文件占用状态】锁目录里有 %d 个无法确认的锁，"
                            "不能认领：%s" % (len(claim_problems),
                                             "; ".join(claim_problems[:3]))),
            })
        # 目标锁本身也要判：循环里跳过它是为了「不和自己冲突」，但一把属于别人、
        # 尚未过期的活租约若被放过，下面就会直接覆盖掉别人的占用。
        _want_lock = ("task_%s.json" % tid).lower()
        _cur_target = None
        for _lk, _lc in all_claims.items():
            if str(_lc.get("_lock_file") or "").lower() == _want_lock:
                _cur_target = _lc
                break
        if (_cur_target and not force
                and now_ts < _cur_target.get("expires_at_ts", 0)
                and str(_cur_target.get("client") or "") != str(client)):
            return _reg({
                "success": False,
                "task_id": tid,
                "status": "BLOCKED_BY_OTHER_AGENT",
                "message": ("❌ 【认领被拒绝】任务 [%s] 当前正被 【%s】 持有（租约未过期）。"
                            % (tid, _cur_target.get("holder_id") or "未知Agent")),
            })
        if file_list:
            _target_lock = "task_%s.json" % tid
            for other_key, other_c in all_claims.items():
                # 只跳过「本次将要写的这一把」，同一 task_id 的其它锁仍要逐把判定：
                # 按 task_id 整批跳过会漏掉历史遗留的有效锁。
                if str(other_c.get("_lock_file") or "").lower() == _target_lock.lower():
                    continue
                if now_ts < other_c.get("expires_at_ts", 0):
                    other_files = other_c.get("files", [])
                    _mine = _norm_paths(file_list, root)
                    conflict_files = _mine & _norm_paths(other_files, root)
                    # --force 只接管本任务自己的锁，不得穿透其它 Agent 未过期的文件占用
                    if conflict_files:
                        msg = (
                            f"⚠️ 【文件冲突拦截】任务 [{tid}] 涉及的文件 {list(conflict_files)} "
                            f"正由任务 [{other_c.get('task_id') or other_key}] ({other_c.get('holder_id')}) 编辑中！请稍后再试。"
                        )
                        return _reg({
                            "success": False,
                            "task_id": tid,
                            "status": "FILE_CONFLICT",
                            "conflict_files": list(conflict_files),
                            "message": msg
                        })

        # 成功获得认领权：分配严格单调 Agent ID
        _ttl_min = -1
        if not isinstance(ttl_minutes, bool) and isinstance(ttl_minutes, (int, float)):
            try:
                _f = float(ttl_minutes)
                if math.isfinite(_f) and _f.is_integer():
                    _ttl_min = int(_f)
            except (OverflowError, ValueError):
                _ttl_min = -1
        if not (1 <= _ttl_min <= 7 * 24 * 60):
            return _reg({
                "success": False,
                "task_id": tid,
                "status": "INVALID_TTL",
                "message": "❌ ttl_minutes 必须是 1..10080 的整数，收到 %r" % (ttl_minutes,),
            })
        agent_id = allocate_id_atomic(client, agent_dir, locks_dir)
        expire_ts = now_ts + (_ttl_min * 60)

        # 同一 client 重入是「续约」，不是新建占用：沿用原持有者编号（否则台账里
        # 同一个人变成两个 Agent），保留没被重新声明的文件清单（否则一次不带
        # --files 的续约会静默放开原本占着的文件），到期时间只能前进不能后退
        # （否则用更短的 ttl 续约反而缩短了自己的租约）。
        if _prev is not None:
            agent_id = _prev.get("holder_id") or agent_id
            try:
                expire_ts = max(expire_ts, float(_prev.get("expires_at_ts") or 0))
            except (TypeError, ValueError):
                pass
            if not file_list and isinstance(_prev.get("files"), list):
                file_list = [x for x in _prev["files"] if isinstance(x, str)]

        if not _valid_ts(expire_ts):
            return _reg({
                "success": False,
                "task_id": tid,
                "status": "INVALID_TTL",
                "message": "❌ 计算出的到期时间超出可表示范围：%r" % (expire_ts,),
            })
        try:
            expire_time = datetime.fromtimestamp(expire_ts)
        except (OverflowError, OSError, ValueError) as _te:
            return _reg({
                "success": False,
                "task_id": tid,
                "status": "INVALID_TTL",
                "message": "❌ 到期时间无法转换：%r (%s)" % (expire_ts, _te),
            })

        # 租约标识：接管后旧持有者手里的 lease 就再也匹配不上，release/done 会拒绝它。
        # 只有「未过期的有效续约」才沿用旧租约；过期重领等于一次新认领，必须换新 ID——
        # 否则旧执行者仍能拿原租约释放新一轮（codex 第 9 轮）。
        _prev_lease = ((_prev or {}).get("lease_id") if isinstance(_prev, dict) else "") or ""
        _prev_exp_ts = (_prev or {}).get("expires_at_ts")
        _prev_active = bool(_prev) and _valid_ts(_prev_exp_ts) and float(_prev_exp_ts) > now_ts
        _lease_id = (_prev_lease
                     if (not force and _prev_lease and _prev_active
                         and _lease_in == _prev_lease)
                     else os.urandom(8).hex())
        claim_info = {
            "task_id": tid,
            "task_name": task_name,
            "holder_id": agent_id,
            "client": client,
            "claimed_at": now_str(),
            "expires_at": expire_time.strftime("%Y-%m-%d %H:%M:%S"),
            "expires_at_ts": expire_ts,
            "lease_id": _lease_id,
            "status": "IN_PROGRESS",
            "files": file_list
        }

        # 写入任务锁
        task_lock_file.write_text(json.dumps(claim_info, ensure_ascii=False, indent=2), encoding="utf-8")

        # 提示放在写盘成功之后：写失败时什么都没发生，先说「已接管」等于撒谎。
        # 且只认「未过期的他人活锁」——过期锁走上面的自动回收，不是接管。
        _now_after_write = time.time()
        if (force and _cur_target
                and _now_after_write < _cur_target.get("expires_at_ts", 0)
                and str(_cur_target.get("client") or "") != str(client)):
            try:
                print("[!] 正在强制接管任务 [%s]（原持有者为 %s）..."
                      % (tid, _cur_target.get("holder_id") or "未知Agent"))
            except Exception:
                pass

        # 登记到 工作登记表.md (状态为 进行中)
        reg_file = agent_dir / "工作登记表.md"
        reg_text = read_file(reg_file)
        start_t = now_str()
        cells = [
            agent_id, tid, client, task_name, "待实施", "无", files or "无",
            "nm-skills", "无", "nm_register", start_t, "", "进行中"
        ]
        new_row = "| " + " | ".join(escape_cell(c) for c in cells) + " |"
        write_file(reg_file, reg_text.rstrip() + "\n" + new_row + "\n")

        # 刷新 任务认领表.md
        refresh_board_markdown(agent_dir, locks_dir)

    # ─── 从这里往下已经在锁外 ───
    #
    # 落库刻意移出临界区。锁的职责是保护 agent_word/ 本地文件的读-改-写，
    # 那是毫秒级的本地操作；而下面是跨境 MySQL 写入，单条实测 1.3~3 秒。
    # 把它放在锁内，N 个进程就得串行等 N×2.6 秒 —— 实测 8 个进程并发
    # claim（各自不同任务）时有 2 个直接超时失败，因为后期进程要等 ~18 秒
    # 而锁等待上限只有 10 秒。DB 写入本身是单行 autocommit、没有任何
    # 需要靠这把锁维持的跨进程不变量，放在锁外是安全的。
    try:
        import db_sync
        db_sync.record_task_claim_db(claim_info, project_root=str(root))
        db_sync.record_tool_trace_db(
            "nm-skills", "nm_register", action="claim", stage="coordination",
            input_params={"task_id": tid, "ttl_minutes": ttl_minutes},
            output_summary=f"{agent_id} 独占锁定 {tid}（租约 {ttl_minutes} 分钟）",
            project_root=str(root), client=os.environ.get("NM_CLIENT_ID", "CODE"))
    except Exception as _e:
        _db_note("claim_trace", _e)
    _bump_skill_usage("claim")

    msg = (f"🎉 【认领成功】任务 [{tid}] 已成功由 【{agent_id}】 独占锁定，租约有效期 {ttl_minutes} 分钟。"
           f" lease={_lease_id}（完成/释放时用 --lease {_lease_id} 传入）")
    print(msg)
    # 必须先登记、后上传：本次 claim 的登记事件是在 _reg() 里面（hook_claim）
    # 才写盘的，而 maybe_auto_sync 派生的是「几秒后才 git add -A」的子进程 ——
    # 顺序写反时子进程先扫到账本行、扫不到登记事件，这条 claim 就滞留到下一轮。
    # 实测：某次 claim 的账本行先进了提交，而同一轮的
    # registry/projects/cd/*/events-*.jsonl 一直是 M，就是这里顺序错的直接后果。
    result = _reg({
        "success": True,
        "agent_id": agent_id,
        "task_id": tid,
        "lease_id": claim_info.get("lease_id"),
        "status": "IN_PROGRESS",
        "expires_at": claim_info["expires_at"],
        "message": msg
    })
    return result


def release_task_atomic(root: Path, task_id: str, reason: str = "主动放弃",
               lease: str = "") -> bool:
    """
    放弃或释放任务锁
    """
    agent_dir, locks_dir = get_agent_paths(root)
    tid = task_id.strip().upper()
    coordination_lock = FileMutex(locks_dir / "task_coordination.lock")

    # 项目登记（stage=release）：放弃/释放也是阶段事实——「这个任务被人碰过又放回去」
    # 与「从来没人碰过」在接手时是完全不同的判断。
    def _reg_release(hit: bool) -> bool:
        """hit=True 表示确实释放了锁；False 表示本来就没有活跃锁。

        两个结局都要记，但不能混为一谈：原先把「无锁可放」也当成「主动放弃」，
        等于给一个从未存在过的任务编了一条放弃记录（真实数据里 T-SMOKE 的
        release×3 就是这么来的）。

        返回值恒为 True：`release_task_atomic` 原本就约定「无活跃锁」也算成功
        （幂等释放），登记结果不该改变这个对外契约。
        """
        try:
            import project_registry
            project_registry.hook_release(root, tid, reason if hit else "无活跃锁",
                                          result="released" if hit else "no_active_lock")
        except Exception:
            pass
        # release 也写了一条登记事件，同样要触发上传：只在 claim/done 上传时，
        # 「释放」这条事实会一直留本机（实测并发验收里 9 条 release 事件全部滞留）。
        try:
            import skill_usage as _su
            _su.maybe_auto_sync("nm_register:release")
        except Exception:
            pass
        return True

    with coordination_lock:
        lock_file = locks_dir / f"task_{tid}.json"
        if lock_file.exists():
            try:
                curr = json.loads(lock_file.read_text(encoding="utf-8"))
                if not isinstance(curr, dict):
                    print("[!] 任务 [%s] 的锁不是 JSON 对象，拒绝释放" % tid)
                    return False
                holder = curr.get("holder_id", "")
                _lk = str(curr.get("lease_id") or "")
                if _lk:
                    if not lease:
                        print("[!] 任务 [%s] 的锁带租约标识，必须用 --lease 传入认领结果里的 lease_id 才能释放" % tid)
                        return False
                    if lease != _lk:
                        print("[!] 任务 [%s] 的租约已更换，拒绝释放；请重新认领" % tid)
                        return False
                lock_file.unlink()
                print(f"[OK] 任务 [{tid}] 的排他锁已释放 (原持有者: {holder}, 原因: {reason})")

                # 更新登记表状态为已释放/取消
                reg_file = agent_dir / "工作登记表.md"
                reg_text = read_file(reg_file)
                lines = reg_text.splitlines()
                for i, l in enumerate(lines):
                    if f"| {holder} |" in l or f"| {tid} |" in l:
                        if "进行中" in l:
                            lines[i] = l.replace("进行中", f"已释放({escape_cell(reason)[:10]})")
                write_file(reg_file, "\n".join(lines) + "\n")

                try:
                    refresh_board_markdown(agent_dir, locks_dir)
                except Exception as _be:
                    # 锁已经删掉了：看板刷新失败只影响展示，不能把释放改判成失败。
                    print("[!] 看板刷新失败（锁已释放）：%s" % _be, file=sys.stderr)
                return _reg_release(True)
            except Exception as e:
                print(f"[ERROR] 释放任务锁失败: {e}")
                return False
        else:
            print(f"[!] 任务 [{tid}] 当前并无活跃锁")
            return _reg_release(False)


def complete_task_atomic(
    root: Path,
    task_id: str,
    changes: str,
    api: str = "",
    files: str = "",
    skills: str = "nm-skills",
    mcps: str = "",
    tools: str = "",
    lease: str = ""
) -> bool:
    """
    完成任务：更新工作登记表为已完成、追加详细工作日志、更新推荐列表，并安全解除任务锁！
    """
    agent_dir, locks_dir = get_agent_paths(root)
    tid = task_id.strip().upper()
    coordination_lock = FileMutex(locks_dir / "task_coordination.lock")

    with coordination_lock:
        lock_file = locks_dir / f"task_{tid}.json"
        if not lock_file.exists():
            print("[!] 任务 [%s] 没有活跃锁：done 只用于结束自己认领的任务" % tid)
            return False
        try:
            _pre_done = json.loads(lock_file.read_text(encoding="utf-8"))
        except Exception as _e:
            print("[!] 任务 [%s] 的锁无法解析，拒绝落账：%s" % (tid, _e))
            return False
        _done_exp = _pre_done.get("expires_at_ts") if isinstance(_pre_done, dict) else None
        if not _valid_ts(_done_exp):
            print("[!] 任务 [%s] 的锁 expires_at_ts 非法，拒绝落账：%r" % (tid, _done_exp))
            return False
        if time.time() >= float(_done_exp):
            print("[!] 任务 [%s] 的租约已过期，拒绝落账；请重新认领" % tid)
            return False
        if lease and not lock_file.exists():
            # 带着租约来「完成」却没有锁：锁可能已被接管或被释放。此时落账等于
            # 把别人的任务标成自己完成（codex/agy 第 9 轮）。
            print("[!] 任务 [%s] 没有活跃锁，但传入了 lease；拒绝落账（锁可能已被接管）" % tid)
            return False
        holder_id = ""
        task_name = ""
        client = "CODE"
        if lock_file.exists():
            try:
                curr = json.loads(lock_file.read_text(encoding="utf-8"))
                holder_id = curr.get("holder_id", "")
                task_name = curr.get("task_name", "")
                client = curr.get("client", "CODE")
                _lk = str(curr.get("lease_id") or "")
                if _lk:
                    if not lease:
                        print("[!] 任务 [%s] 的锁带租约标识，必须用 --lease 传入认领结果里的 lease_id 才能完成" % tid)
                        return False
                    if lease != _lk:
                        print("[!] 任务 [%s] 的租约已更换，拒绝完成；请重新认领" % tid)
                        return False
                lock_file.unlink()  # 任务完成，解除互斥排他锁
            except Exception as _e:
                # 解锁失败不能默默吞掉：锁文件没删成功，这个任务在别人看来还是「进行中」。
                _db_note("unlock", _e)

        if not holder_id:
            holder_id = f"NM-{client}-DONE"

        done_t = now_str()

        # 1. 更新 工作登记表.md
        reg_file = agent_dir / "工作登记表.md"
        reg_text = read_file(reg_file)
        lines = reg_text.splitlines()
        found = False
        for i, l in enumerate(lines):
            if f"| {holder_id} |" in l or f"| {tid} |" in l:
                # 补全完成时间和状态
                parts = [p.strip() for p in l.split("|")[1:-1]]
                if len(parts) >= 12:
                    parts[4] = escape_cell(changes)  # 修改内容
                    parts[5] = escape_cell(api or "无")   # API变更
                    parts[6] = escape_cell(files or "无") # 文件
                    parts[7] = escape_cell(skills or "nm-skills")
                    parts[8] = escape_cell(mcps or "无")
                    parts[9] = escape_cell(tools or "无")
                    parts[11] = done_t               # 完成时间
                    parts[12] = "已完成"             # 状态
                    lines[i] = "| " + " | ".join(parts) + " |"
                    found = True
                    break

        if not found:
            # 独立补一行
            cells = [
                holder_id, tid, client, task_name or tid, changes, api or "无", files or "无",
                skills, mcps or "无", tools or "无", done_t, done_t, "已完成"
            ]
            lines.append("| " + " | ".join(escape_cell(c) for c in cells) + " |")

        write_file(reg_file, "\n".join(lines) + "\n")

        # 2. 追加 工作日志.md
        log_file = agent_dir / "工作日志.md"
        log_text = read_file(log_file)
        block = (
            f"\n## [{done_t}] {holder_id} (任务: {tid})\n\n"
            f"- 客户端：{escape_cell(client)}\n"
            f"- 任务目标：{escape_cell(task_name or tid)}\n"
            f"- 修改内容：{escape_cell(changes)}\n"
            f"- API 变更：{escape_cell(api or '无')}\n"
            f"- 获取/新增文件：{escape_cell(files or '无')}\n"
            f"- 使用 Skill：{escape_cell(skills or '无')}\n"
            f"- 使用 MCP：{escape_cell(mcps or '无')}\n"
            f"- 调用工具：{escape_cell(tools or '无')}\n"
            f"- 结果状态：已完成 (排他任务锁已正常释放)\n"
        )
        write_file(log_file, log_text.rstrip() + "\n" + block)

        # 3. 技能建议
        update_skills_recommendation(agent_dir, skills, mcps, tools)

        # 4. 刷新看板
        refresh_board_markdown(agent_dir, locks_dir)

    # ─── 从这里往下已经在锁外（理由同 claim_task_atomic 里的说明）───
    try:
        import db_sync
        done_info = {
            "task_id": tid,
            "holder_id": holder_id,
            "client": client,
            "task_name": task_name or tid,
            "changes": changes,
            "api": api,
            "files": files,
            "skills": skills,
            "mcps": mcps,
            "tools": tools,
            "done_time": done_t,
            "journal": block
        }
        db_sync.record_task_done_db(done_info, project_root=str(root))
        db_sync.record_tool_trace_db(
            "nm-skills", "nm_register", action="done", stage="coordination",
            input_params={"task_id": tid, "changes": _n_items(changes), "files": _n_items(files)},
            output_summary=f"任务 {tid} 完成；改动 {_n_items(changes)} 项、涉及 {_n_items(files)} 个文件",
            project_root=str(root), client=os.environ.get("NM_CLIENT_ID", "CODE"))
    except Exception as _e:
        _db_note("done_trace", _e)
    _bump_skill_usage("done")

    # 项目登记（stage=done）：完成事实必须落到登记库——下一个 Agent 只看 nm-skills
    # 台账的话，能知道「这事做完了」，但看不出「这个项目整体走到哪一步」。
    try:
        import project_registry
        project_registry.hook_done(root, tid, changes, files=files,
                                   skills=skills, tools=tools)
    except Exception:
        pass

    try:
        import skill_usage as _su2
        _su2.maybe_auto_sync("nm_register:done")
    except Exception:
        pass

    print(f"[OK] 任务 [{tid}] 已圆满完成！工作台账已更新，排他锁已安全释放。")
    return True


def update_skills_recommendation(agent_dir: Path, skills: str, mcps: str, tools: str):
    rec_file = agent_dir / "技能建议.md"
    text = read_file(rec_file)
    if not text.strip():
        text = "# 技能建议\n\n## 推荐 Skill\n\n## 推荐 MCP\n\n## 推荐工具\n\n"

    # 分割各项
    def parse_items(s):
        return [x.strip() for x in s.split(",") if x.strip() and x.strip() != "无"]

    new_skills = parse_items(skills)
    new_mcps = parse_items(mcps)
    new_tools = parse_items(tools)

    lines = text.splitlines()
    # 简单追加去重
    def append_under(header, items):
        nonlocal lines
        for item in items:
            tag = f"- {item}（最近使用："
            if not any(tag in l for l in lines):
                try:
                    idx = lines.index(header)
                    lines.insert(idx + 1, f"- {item}（最近使用：{now_str()}）")
                except ValueError:
                    lines.extend([header, f"- {item}（最近使用：{now_str()}）"])

    append_under("## 推荐 Skill", new_skills)
    append_under("## 推荐 MCP", new_mcps)
    append_under("## 推荐工具", new_tools)
    write_file(rec_file, "\n".join(lines) + "\n")


def renew_task_atomic(root: Path, task_id: str, extend_minutes: int = 30,
                      lease: str = "") -> bool:
    """
    为正在执行的任务续期（延长租约有效截止时间）
    """
    agent_dir, locks_dir = get_agent_paths(root)
    tid = task_id.strip().upper()
    coordination_lock = FileMutex(locks_dir / "task_coordination.lock")

    with coordination_lock:
        lock_file = locks_dir / f"task_{tid}.json"
        if not lock_file.exists():
            print(f"[ERROR] 无法续期：未找到任务 [{tid}] 的活跃锁！")
            return False

        try:
            curr = json.loads(lock_file.read_text(encoding="utf-8"))
            if not isinstance(curr, dict):
                print("[!] 任务 [%s] 的锁不是 JSON 对象，拒绝续期" % tid)
                return False
            _lk = str(curr.get("lease_id") or "")
            if _lk:
                if not lease:
                    print("[!] 任务 [%s] 的锁带租约标识，必须用 --lease 传入才能续期" % tid)
                    return False
                if lease != _lk:
                    print("[!] 任务 [%s] 的租约已更换，拒绝续期；请重新认领" % tid)
                    return False
            now_ts = time.time()
            _cur_exp = curr.get("expires_at_ts") if isinstance(curr, dict) else None
            if not _valid_ts(_cur_exp):
                print("[!] 任务 [%s] 的锁 expires_at_ts 非法，拒绝续期：%r" % (tid, _cur_exp))
                return False
            if now_ts >= float(_cur_exp):
                print("[!] 任务 [%s] 的租约已过期，不能续期；请重新认领" % tid)
                return False
            _ext = -1
            if not isinstance(extend_minutes, bool) and isinstance(extend_minutes, (int, float)):
                try:
                    _ef = float(extend_minutes)
                    if math.isfinite(_ef) and _ef.is_integer():
                        _ext = int(_ef)
                except (OverflowError, ValueError):
                    _ext = -1
            if not (1 <= _ext <= 7 * 24 * 60):
                print("[!] extend_minutes 必须是 1..10080 的整数，收到 %r" % (extend_minutes,))
                return False
            old_exp = _cur_exp
            base_ts = max(now_ts, old_exp)
            new_ts = base_ts + (_ext * 60)
            if not _valid_ts(new_ts):
                print("[!] 续期后的到期时间超出可表示范围，拒绝写盘：%r" % (new_ts,))
                return False
            try:
                new_exp_str = (datetime.now() + timedelta(minutes=int((new_ts - now_ts) / 60))).strftime("%Y-%m-%d %H:%M:%S")
            except (OverflowError, OSError, ValueError) as _te:
                print("[!] 续期时间无法转换，拒绝写盘：%s" % _te)
                return False

            curr["expires_at_ts"] = new_ts
            curr["expires_at"] = new_exp_str
            lock_file.write_text(json.dumps(curr, ensure_ascii=False, indent=2), encoding="utf-8")

            try:
                refresh_board_markdown(agent_dir, locks_dir)
            except Exception as _be:
                print("[!] 看板刷新失败（续期已写入）：%s" % _be, file=sys.stderr)
            print(f"[OK] 任务 [{tid}] 租约已成功续期 {extend_minutes} 分钟！新截止时间: {new_exp_str}")
            return True
        except Exception as e:
            print(f"[ERROR] 任务续期失败: {e}")
            return False


def check_file_conflicts_atomic(root: Path, files: str, strict: bool = False) -> Dict[str, Any]:
    """
    检查指定文件列表是否与其他 Agent 正在进行中的任务或文件锁冲突。

    strict=False（默认）：宽容口径，供只读展示/兼容旧调用方使用。
    strict=True ：**放行判定专用**。任何无法确认的锁都会进 problems，并在返回值里
                  带 confirmed=False；调用方在 confirmed 为假时不得放行。

    为什么会打印「可安全编辑」却其实不安全：get_task_claims 把坏锁吞成「没有这个锁」，
    于是剩余锁里没冲突就被判成无冲突。损坏的锁里可能正持有你要改的文件。
    """
    _, locks_dir = get_agent_paths(root)
    file_list = [f.strip() for f in files.split(",") if f.strip()]
    if not file_list:
        # 没有要检查的文件：这是「无需检查」，不是「确认安全」，但仍可如实返回。
        out_empty = {"has_conflict": False, "conflicts": []}
        if strict:
            out_empty["confirmed"] = True
            out_empty["problems"] = []
        return out_empty

    if strict:
        claims, problems = read_task_claims_strict(locks_dir)
    else:
        claims, problems = get_task_claims(locks_dir), []

    now_ts = time.time()
    conflicts = []

    for _key, c in claims.items():
        _exp = c.get("expires_at_ts")
        if _valid_ts(_exp) and now_ts < float(_exp):
            target_files = c.get("files", [])
            overlap = _norm_paths(file_list, root) & _norm_paths(target_files, root)
            if overlap:
                conflicts.append({
                    "task_id": c.get("task_id") or _key,
                    "holder": c.get("holder_id"),
                    "task_name": c.get("task_name"),
                    "overlapping_files": list(overlap),
                    "expires_at": c.get("expires_at")
                })

    result = {
        "has_conflict": len(conflicts) > 0,
        "conflicts": conflicts
    }
    if strict:
        result["confirmed"] = not problems
        result["problems"] = problems
    return result


def cmd_whoami(root: Path):
    agent_dir, locks_dir = get_agent_paths(root)
    claims = get_task_claims(locks_dir)
    now_ts = time.time()

    active_locks = []
    # 宽容读取会吞掉 JSON 解析错误与字段异常：再用严格读取清点「无法确认」，
    # 否则 whoami 会把「有坏锁」说成「所有文件均可安全认领」。
    try:
        _strict_claims, _probs = read_task_claims_strict(locks_dir)
    except Exception:
        _strict_claims, _probs = None, ["锁目录无法严格读取"]
    _unconfirmed = len(_probs)
    # 展示用严格读取的结果：宽容读取会按 task_id 覆盖同名的活跃锁，也会漏掉
    # 两次扫描之间新写入的锁；严格读取按锁文件区分，两者都能看见。
    for tid, c in (_strict_claims if _strict_claims is not None else claims).items():
        _exp = c.get("expires_at_ts")
        if _valid_ts(_exp) and now_ts < float(_exp):
            active_locks.append(c)

    print("\n" + "=" * 70)
    print("🐂 NM-Skills 多 Agent 协同身份与活跃锁感知 (v2.5 Flagship)")
    print("=" * 70)
    print(f"- 当前工程目录 : {root}")
    print(f"- 协同台账目录 : {agent_dir}")
    print(f"- 活跃独占任务 : {len(active_locks)} 个正在进行")
    if active_locks:
        print("\n[当前进行中独占任务清单]:")
        for lk in active_locks:
            rem = int((lk.get("expires_at_ts", now_ts) - now_ts) / 60)
            print(f"  • 任务ID: [{lk.get('task_id')}] (持有者: {lk.get('holder_id')})")
            print(f"    描述: {lk.get('task_name')}")
            print(f"    文件: {lk.get('files', [])}")
            print(f"    租约剩余: 约 {rem} 分钟 (截止: {lk.get('expires_at')})")
        if _unconfirmed:
            print("- 锁状态       : ⚠️ 另有 %d 个锁无法确认（占用状态未知）" % _unconfirmed)
    elif _unconfirmed:
        print("- 锁状态       : ⚠️ 有 %d 个锁无法确认，"
              "不能声称「所有文件均可安全认领」" % _unconfirmed)
    else:
        print("- 锁状态       : ⚪ 暂无正在独占执行的任务，所有文件均可安全认领！")
    if _probs:
        print("[无法确认的锁]:")
        for _p in _probs:
            print("    · %s" % _p)
    print("=" * 70 + "\n")


def cmd_log(root: Path, limit: int = 15):
    agent_dir, _ = get_agent_paths(root)
    log_file = agent_dir / "工作日志.md"
    reg_file = agent_dir / "工作登记表.md"

    print("\n" + "=" * 70)
    print("📜 NM-Skills 最近工程工作登记与日志")
    print("=" * 70)
    if reg_file.exists():
        content = reg_file.read_text(encoding="utf-8", errors="ignore")
        lines = [l for l in content.splitlines() if l.strip()]
        tail_lines = lines[-limit:] if len(lines) > limit else lines
        print("\n".join(tail_lines))
    else:
        print("暂无登记记录。")
    print("=" * 70 + "\n")


def refresh_board_markdown(agent_dir: Path, locks_dir: Path):
    """根据 live locks 刷新 任务认领表.md"""
    board_file = agent_dir / "任务认领表.md"
    # 用严格读取：`task_*.json` 内容不是对象时，`get_task_claims` 会把它整条丢掉，
    # 于是看板渲染出「当前无进行中任务」，而磁盘上明明有锁挡着认领
    # （codex 第 8 轮 HIGH 实测）。这里同时拿到问题清单，下面单独提示。
    claims, _board_problems = read_task_claims_strict(locks_dir)
    now_ts = time.time()

    rows = []
    for tid, c in claims.items():
        _exp = c.get("expires_at_ts")
        if _valid_ts(_exp):
            is_active = now_ts < float(_exp)
            status = "🟢 执行中" if is_active else "⌛ 租约已超时"
        else:
            # 邻锁字段坏了不能让整张看板 500：标记出来，其余行照常渲染。
            is_active = False
            status = "⚠️ 锁字段异常"
        _files = c.get("files")
        if _files is None:
            files_str = "全局/未限定"
        elif isinstance(_files, list) and all(isinstance(x, str) for x in _files):
            files_str = "、".join(_files) or "全局/未限定"
        else:
            files_str = "⚠️ 文件字段异常"
        # claims 的键是 `TASK#lockfile` 复合键（read_task_claims_strict 拼的），
        # 直接写进首列会让看板显示 `TASK-001#task_TASK-001.json`（agy 第 11 轮）。
        _display_id = c.get("task_id")
        if not _display_id:
            _display_id = str(tid).split("#", 1)[0] or tid
        cells = [
            _display_id,
            c.get("task_name", ""),
            c.get("holder_id", ""),
            c.get("claimed_at", ""),
            c.get("expires_at", ""),
            status,
            files_str
        ]
        rows.append("| " + " | ".join(escape_cell(x) for x in cells) + " |")

    content = f"# 任务认领与互斥看板\n\n> 实时反映各 Agent 正在独占执行的任务。同一任务在同一时刻只允许一个 Agent 认领。\n\n{BOARD_HEADER}\n{BOARD_SEP}\n"
    if rows:
        content += "\n".join(rows) + "\n"
        if _board_problems:
            content += ("| - | ⚠️ 另有 %d 个任务锁无法确认（占用状态未知） | - | - | - | ⚠️ 占用未知 | - |\n"
                        % len(_board_problems))
            content += "\n> ⚠️ 以下锁无法确认，请人工检查：\n"
            for _p in _board_problems:
                content += "> - %s\n" % escape_cell(_p)
    elif _board_problems:
        # 有锁但一条都读不成对象：绝不能报「所有任务锁已释放」。
        content += ("| - | ⚠️ 有 %d 个任务锁无法确认（占用状态未知） | - | - | - | ⚠️ 占用未知 | - |\n"
                    % len(_board_problems))
        content += "\n> ⚠️ 以下锁无法确认，请人工检查：\n"
        for _p in _board_problems:
            content += "> - %s\n" % escape_cell(_p)
    else:
        content += "| - | 当前无进行中任务 (所有任务锁已释放) | - | - | - | ⚪ 空闲 | - |\n"

    write_file(board_file, content)


def clean_stale_locks(root: Path) -> int:
    """清理超时超期的僵尸锁"""
    _, locks_dir = get_agent_paths(root)
    coordination_lock = FileMutex(locks_dir / "task_coordination.lock")
    cleaned = 0
    now_ts = time.time()

    with coordination_lock:
        for f in locks_dir.glob("task_*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    print("[!] 清理僵尸锁跳过（内容不是对象）：%s" % f, file=sys.stderr)
                    continue
                _raw_exp = data.get("expires_at_ts")
                if _valid_ts(_raw_exp):
                    expires_at = float(_raw_exp)
                else:
                    # 字段缺失或不可解析时，**绝不能**当成「早已过期」。
                    # 实测踩过：一个刚创建、只是缺该字段的锁被 gc 立刻删掉，
                    # 还打印「已清理过期僵尸任务锁」—— 而它根本不是僵尸。
                    # 这等于静默拆掉一个活跃任务的互斥保护，随后别的 Agent
                    # 就能认领同一任务，正是本项目要杜绝的撞车。
                    # 退回「按文件年龄 + 默认租约」判定：真的老的锁仍能回收，
                    # 刚建的一定不会误删。
                    try:
                        expires_at = f.stat().st_mtime + DEFAULT_LEASE_MINUTES * 60
                    except OSError:
                        # 连 mtime 都取不到：不动它，留给人工（宁可留着阻塞，
                        # 也不误删导致互斥失效）。
                        continue

                if now_ts >= expires_at:
                    tid = data.get("task_id")
                    holder = data.get("holder_id")
                    f.unlink()
                    cleaned += 1
                    print(f"[*] 已清理过期僵尸任务锁: [{tid}] (持有者: {holder})")
            except Exception as e:
                # 不能静默（2026-10-01 修）：某个锁文件解析/删除失败就一声不吭，
                # 那个锁会留在原地继续阻塞后续 Agent 的认领，而 cleaned 计数
                # 让人以为"已经清理过了"。至少要让排障的人看到是哪个文件。
                print("[!] 清理僵尸锁失败（该锁仍会阻塞后续认领）：%s  (%s: %s)"
                      % (f, type(e).__name__, e), file=sys.stderr)
    return cleaned


# ==============================================================================
# CLI 入口
# ==============================================================================

def main():
    root_parser = argparse.ArgumentParser(add_help=False)
    root_parser.add_argument("--root", default=None, help="工程根目录，默认当前目录")

    parser = argparse.ArgumentParser(
        description="NM-Skills 多 Agent 原子任务认领与互斥台账中枢 (v2.0)",
        parents=[root_parser]
    )

    subparsers = parser.add_subparsers(dest="action", help="选择动作")

    # 1. claim 任务认领
    p_claim = subparsers.add_parser("claim", parents=[root_parser], help="原子认领任务并加排他锁")
    p_claim.add_argument("--task", required=True, help="任务目标描述")
    p_claim.add_argument("--task-id", default=None, help="指定任务唯一标识 (如 TASK-001，缺省自动生成)")
    p_claim.add_argument("--client", default="CODE", help="客户端标识 (CODE/CUR/DB/DS)")
    p_claim.add_argument("--files", default="", help="预估修改的文件列表 (逗号分隔)")
    p_claim.add_argument("--ttl", type=int, default=DEFAULT_LEASE_MINUTES,
                         help=f"租约有效时长分钟 (默认 {DEFAULT_LEASE_MINUTES})")
    p_claim.add_argument("--force", action="store_true", help="强制抢占接管任务")
    p_claim.add_argument("--lease", default="", help="续约已持有任务时必填（上次认领打印的 lease_id）")

    # 2. done 任务完成
    p_done = subparsers.add_parser("done", parents=[root_parser], help="完成任务并释放排他锁")
    p_done.add_argument("--task-id", required=True, help="任务唯一标识")
    p_done.add_argument("--changes", required=True, help="具体修改内容")
    p_done.add_argument("--api", default="", help="API 变更")
    p_done.add_argument("--files", default="", help="修改/新增的文件")
    p_done.add_argument("--skills", default="nm-skills", help="使用的 Skill")
    p_done.add_argument("--mcps", default="", help="使用的 MCP")
    p_done.add_argument("--tools", default="", help="调用的工具")
    p_done.add_argument("--lease", default="", help="认领结果里的 lease_id（锁带租约时必填）")

    # 3. release 释放任务
    p_release = subparsers.add_parser("release", parents=[root_parser], help="放弃或提前释放任务锁")
    p_release.add_argument("--task-id", required=True, help="任务唯一标识")
    p_release.add_argument("--reason", default="手动放弃", help="释放原因")
    p_release.add_argument("--lease", default="", help="认领结果里的 lease_id（锁带租约时必填）")

    # 4. board 查看看板
    subparsers.add_parser("board", parents=[root_parser], help="查看实时任务认领看板")

    # 5. gc 清理僵尸锁
    subparsers.add_parser("gc", parents=[root_parser], help="清理超时过期僵尸任务锁")

    # 6. renew 租约续期
    p_renew = subparsers.add_parser("renew", parents=[root_parser], help="为进行中的任务延长租约有效时间")
    p_renew.add_argument("--task-id", required=True, help="任务唯一标识")
    p_renew.add_argument("--extend", type=int, default=30, help="延长时长分钟数 (默认 30)")
    p_renew.add_argument("--lease", default="", help="认领结果里的 lease_id（锁带租约时必填）")

    # 7. check-file 文件冲突前置检测
    p_check = subparsers.add_parser("check-file", parents=[root_parser], help="预先检测即将修改的文件是否已被他人锁定")
    p_check.add_argument("--files", required=True, help="待检测的文件列表 (逗号分隔)")

    # 8. whoami 查看当前活跃锁
    subparsers.add_parser("whoami", parents=[root_parser], help="查看当前工程目录的排他锁状态与活跃任务")

    # 9. log 查看工作登记日志
    p_log = subparsers.add_parser("log", parents=[root_parser], help="查看最近的工作登记与流水日志")
    p_log.add_argument("--limit", type=int, default=15, help="显示行数 (默认 15)")

    args = parser.parse_args()
    root = Path(args.root).resolve() if args.root else Path.cwd()

    if args.action == "claim":
        res = claim_task_atomic(
            root=root,
            task_name=args.task,
            client=args.client,
            task_id=args.task_id,
            files=args.files,
            ttl_minutes=args.ttl,
            force=args.force,
            lease=getattr(args, "lease", ""),
        )
        if not res.get("success"):
            print(res.get("message"))
            sys.exit(1)
        sys.exit(0)

    elif args.action == "done":
        ok = complete_task_atomic(
            root=root,
            task_id=args.task_id,
            changes=args.changes,
            api=args.api,
            files=args.files,
            skills=args.skills,
            mcps=args.mcps,
            tools=args.tools,
            lease=args.lease
        )
        sys.exit(0 if ok else 1)

    elif args.action == "release":
        ok = release_task_atomic(root=root, task_id=args.task_id, reason=args.reason,
                                 lease=getattr(args, "lease", ""))
        sys.exit(0 if ok else 1)

    elif args.action == "board":
        agent_dir, locks_dir = get_agent_paths(root)
        init_workspace_files(agent_dir)
        refresh_board_markdown(agent_dir, locks_dir)
        print(read_file(agent_dir / "任务认领表.md"))
        sys.exit(0)

    elif args.action == "gc":
        cnt = clean_stale_locks(root)
        print(f"[OK] 僵尸锁回收完毕，共清理 {cnt} 个过期锁。")
        sys.exit(0)

    elif args.action == "renew":
        ok = renew_task_atomic(root=root, task_id=args.task_id, extend_minutes=args.extend,
                               lease=getattr(args, "lease", ""))
        sys.exit(0 if ok else 1)

    elif args.action == "check-file":
        # 放行判定必须走严格口径：不能因为某个锁坏了就当成「没有这个锁」。
        # 退出码三态：0 = 确认无冲突；1 = 确定冲突；4 = 无法确认（复用既有的
        # 协同异常类别，与排他锁等待超时同一档——两者都意味着「没进成临界区」）。
        res = check_file_conflicts_atomic(root=root, files=args.files, strict=True)
        if res.get("has_conflict"):
            print(f"⚠️ 检测到 {len(res['conflicts'])} 处文件占用冲突：")
            for c in res["conflicts"]:
                print(f"  - 任务: [{c['task_id']}] (持有者: {c['holder']}, 任务名: {c['task_name']})")
                print(f"    冲突文件: {c['overlapping_files']} | 截止时间: {c['expires_at']}")
            sys.exit(1)
        if not res.get("confirmed", True):
            # 关键：这里绝不能打印「可安全编辑」。宁可让人去看一眼，也不放一个人进冲突区。
            print("⚠️ 无法确认文件占用状态 —— 不能判定为安全，请勿据此放行编辑。", file=sys.stderr)
            for p in res.get("problems", []):
                print(f"  - {p}", file=sys.stderr)
            print("  处理：检查锁目录下的损坏锁；确认无人在用后可显式 gc 回收过期锁。"
                  "（本命令不会自动删除或清理任何锁）", file=sys.stderr)
            sys.exit(4)
        print("✅ 检查通过：所选文件当前无任何 Agent 占用冲突，可安全编辑！")
        sys.exit(0)

    elif args.action == "whoami":
        cmd_whoami(root=root)
        sys.exit(0)

    elif args.action == "log":
        cmd_log(root=root, limit=args.limit)
        sys.exit(0)

    else:
        # 兼容旧版参数: 如果直接传 --client --task 等
        parser.print_help()


if __name__ == "__main__":
    try:
        main()
    except TimeoutError as _e:
        # 排他锁等待超时不该以裸 traceback 结束：使用者看到的是几十行堆栈，
        # 而真正该知道的三件事（是谁占着、占了多久、该怎么办）已经在异常的
        # 说明里了（见 FileMutex._timeout_detail）。这里只负责把它体面地
        # 呈现出来，并用一个可判别的退出码收尾。
        print("[!] 排他锁等待超时 —— 未能进入协同临界区。", file=sys.stderr)
        print(str(_e), file=sys.stderr)
        sys.exit(4)
    except KeyboardInterrupt:
        print("\n[!] 已中断。", file=sys.stderr)
        sys.exit(130)
