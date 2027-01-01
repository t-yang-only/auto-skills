#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地任务协同。使用同一个工程目录的执行者共用 agent_word/ 里的任务锁和台账。

    python scripts/nm_register.py claim --task-id TASK-001 --task "整理 API" --files api.py --json
    python scripts/nm_register.py board
    python scripts/nm_register.py renew --task-id TASK-001 --extend 30 --lease "<lease_id>"
    python scripts/nm_register.py done --task-id TASK-001 --changes "已完成验证" --lease "<lease_id>"

需要放弃未完成任务时，将最后一步替换为以下命令。

    python scripts/nm_register.py release --task-id TASK-001 --reason "等待确认" --lease "<lease_id>"

每条命令都可用 --root 指向协作项目。旧锁没有 lease_id，可由原执行者按旧命令收尾。
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext, redirect_stdout
import hashlib
from importlib import import_module
import json
import math
import os
import random
import re
import sys
import stat
import tempfile
try:  # 内核伴生锁：Windows 用 msvcrt.locking，POSIX 用 fcntl.flock
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - 非 Windows
    _msvcrt = None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import log_db_error, note_optional_failure, print_text, strict_json_load
else:  # 按文件路径独立加载时才补 scripts/，不重复插入调用方已有的相对路径。
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path and not any(os.path.normcase(os.path.abspath(p)) == os.path.normcase(_here)
                                         for p in sys.path if isinstance(p, str)):
        sys.path.insert(0, _here)
    from runtime_io import log_db_error, note_optional_failure, print_text, strict_json_load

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
_REGISTER_START = f"# 工作登记表\n\n{REGISTER_HEADER}\n{REGISTER_SEP}\n"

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


def _sibling(name: str):
    """脚本、转发入口、python -m 和包内调用在旁路登记时使用同一套模块。"""
    return import_module("." + name, __package__) if __package__ else import_module(name)


def _db_note(where: str, exc: BaseException) -> None:
    """落库失败留痕，替代原来的 `except Exception: pass`。"""
    log_db_error(f"nm_register:{where}", exc)


def _registration_scope() -> Tuple[bool, bool]:
    """台账独立于安装状态。锁外确认能否附加本机登记、调度自动同步。"""
    try:
        local_only, issue = _sibling("config_manager").deployment_write_scope()
    except (Exception, SystemExit):
        # 只复制了协同脚本，或升级时配套模块尚未就绪。
        local_only, issue = True, "SOURCE_UNAVAILABLE"
    if issue:
        print("[i] 当前安装或本机存储尚未确认，仅处理项目台账，跳过数据库、统计、项目登记和同步。",
              file=sys.stderr)
        return False, False
    return True, not local_only


def _sync_registration(action: str):
    try:
        _sibling("skill_usage").maybe_auto_sync(f"nm_register:{action}")
    except Exception as exc:
        note_optional_failure("任务同步", exc)


def _bump_skill_usage(action: str) -> None:
    """把一次 nm-skills 调用记进内部技能账本。

    为什么台账命令也要记：agent 真正使唤这个母技能时走的是 claim/done
    （registry 里 13:39~14:52 那串 claim/done 就是活证据），而不是 build_smart_plan。
    只在路由处记，账本对真实流量会恒为 0——那正是上一版留下的盲区。

    技能名统一记 nm-skills：它就是成员表里的那个内部技能，claim/done 是它的调用点。
    永不外抛（台账是本业，统计是旁路）。
    """
    try:
        skill_usage = _sibling("skill_usage")
        skill_usage.record_invocation(
            ["nm-skills"], tier="COORDINATION", mode="nm",
            focus="nm-skills", source="nm_register:%s" % action)
    except Exception as exc:
        note_optional_failure("协同使用统计", exc)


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
    text = re.sub(r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", " ", text)
    return text.replace("|", "\\|").strip()


def _pid_alive(pid: int):
    """升级过程中旧 runtime_io 暂缺探针时，不能据此认定持有者已经退出。"""
    probe = getattr(_sibling("runtime_io"), "process_alive", None)
    return probe(pid) if probe is not None else None


def _lock_host() -> str:
    if os.name == "nt":
        return os.environ.get("COMPUTERNAME", "").strip()
    try:
        return os.uname().nodename
    except (AttributeError, OSError):
        return ""


def _holder_state(holder):
    """PID 只在持有机上有意义。兼容早期只写 PID 或使用十进制字符串的锁。"""
    pid = holder.get("pid")
    if isinstance(pid, str) and len(pid) <= 10 and pid.isascii() and pid.isdigit():
        pid = int(pid)
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        return None, None, "锁缺少可用的进程号"
    host = holder.get("host")
    if ((isinstance(host, str) and host and host.casefold() != _lock_host().casefold())
            or holder.get("system", os.name) != os.name):
        return pid, None, "锁来自其他主机或系统，请到持有端核对进程"
    alive = _pid_alive(pid)
    if alive is None:
        return pid, None, "无法确认进程状态，请核对持有进程和访问权限"
    return pid, alive, "进程仍然存活" if alive else "进程已退出"


def _unlink_quiet(path) -> None:
    """删除文件且绝不抛异常：回收路径上的清理失败不该改变主流程结论。"""
    try:
        os.unlink(str(path))
    except Exception:
        pass


class FileMutex:
    """跨进程/跨客户端安全的原子排他文件锁（基于独占创建机制）。

    锁文件内容是一段自描述的 JSON（pid / token / time / host / system），
    它让两件事从「猜」变成「可求证」：
      · 释放时能确认「这个锁还是我的」—— 原实现无条件 unlink，
        一旦锁被回收过，释放动作会删掉**别人**的锁，问题级联；
      · 回收时能确认「原持有者是否还活着」—— 见 _pid_alive。

    兼容旧格式（`pid:123;time:...`）：解析不了时按「无法判定」处理，
    走保守路径（保留原有的按年龄回收行为），不会因为升级而卡死。
    """

    # 仅缺少有效 PID 的残缺锁按时长兜底。不能因权限不足或异机持有而抢锁。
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
        self.reclaimed = False
        self.token = f"{os.getpid()}-{time.time():.6f}-{random.randint(0, 1 << 30)}"
        self._observed_raw = None
        self._restore_error = None

    # ---- 锁文件读写 ----
    def _lock_payload(self) -> bytes:
        return json.dumps({
            "pid": os.getpid(), "token": self.token, "time": time.time(),
            "host": _lock_host(), "system": os.name,
        }).encode("utf-8")

    @staticmethod
    def _parse_holder_raw(raw: bytes) -> Optional[Dict[str, Any]]:
        """从同一份原始字节解析持有者：判定与后续比较共用这一个快照。"""
        try:
            text = raw.decode("utf-8-sig")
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
            try:
                return {"pid": int(m.group(1)), "time": float(m.group(2)),
                        "legacy": True}
            except (ValueError, OverflowError):
                return None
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

    def _acquire_guard(self, *, read_only=False):
        path = self._guard_path()
        _file_entry(path)
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if read_only:
            fd = os.open(str(path), os.O_RDONLY | nofollow)
        else:
            try:
                self._guard_path().parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(path), os.O_CREAT | os.O_RDWR | nofollow, 0o600)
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
            current = _file_entry(path)
            if current is None or not os.path.samestat(current, os.fstat(fd)):
                self._release_guard(fd)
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
        # 等待者分散重试，短临界区无需每次空等 100 ms，长等待仍有明确上限。
        self.reclaimed = False
        deadline = time.monotonic() + self.timeout
        delay = min(0.005, self.poll_interval)
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            guard = self._acquire_guard()
            if guard is not None:
                try:
                    try:
                        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    except FileExistsError:
                        if self._try_reclaim_locked():
                            self.reclaimed = True
                            return self
                    else:
                        try:
                            with os.fdopen(fd, "wb") as stream:
                                stream.write(self._lock_payload())
                        except BaseException:
                            _unlink_quiet(self.lock_path)
                            raise
                        self.acquired = True
                        return self
                finally:
                    self._release_guard(guard)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(self._timeout_detail())
            time.sleep(min(remaining, random.uniform(delay * 0.5, delay)))
            delay = min(delay * 2, self.poll_interval)

    def _timeout_detail(self, state=None) -> str:
        who, _, detail = state or _holder_state(self._read_holder() or {})
        age = self._lock_age()
        return (
            f"获取排他协调锁超时: {self.lock_path}\n"
            f"    当前持有者 pid={who or '?'}，锁已存在 "
            f"{'%.0f' % age if age is not None else '?'} 秒。{detail}。\n"
            "    若持有者仍在运行，请等待操作结束。确认所有持有者均已退出后，"
            "可备份并移出上述排他锁再重试。不要删除任务租约和中断恢复记录。"
        )

    def _try_reclaim_locked(self) -> bool:
        """判断并执行僵锁回收（调用方已持有内核守卫）。返回 True 表示已回收。

        三条判定，按可信度从高到低：
          · 持有者确定已死   → 立即回收（崩溃后能快速自愈）
          · 持有者存活或进程状态未知 → 等待或提示人工核对
          · 无有效进程号 → 沿用按年龄回收（兜底老格式与异常锁）
        """
        _file_entry(self.lock_path, owner=True)
        try:
            # 只读一次：holder、年龄与后续「是不是同一份」都以这一个快照为准。
            raw = self.lock_path.read_bytes()
        except Exception:
            return False
        holder = self._parse_holder_raw(raw)
        if not self._reclaimable(holder):
            return False
        return self._reclaim_replace(raw, holder.get("token") if holder else None)

    def _reclaimable(self, holder) -> bool:
        """读者与写者使用同一判据，真正恢复前仍须重新获取内核守卫。"""
        age = self._lock_age()

        state = _holder_state(holder or {})
        pid, alive, _ = state
        if pid is None:
            return age is not None and age > self.MIN_STEAL_AGE
        if alive is False:
            return True
        if age is not None and age > self.HARD_LIMIT:
            raise TimeoutError(self._timeout_detail(state))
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
            data = json.loads(observed_raw.decode("utf-8-sig"))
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
        if os.path.lexists(tmp_old):
            return False
        try:
            with open(str(tmp_new), "xb") as fh:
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
            # 刚移走的是另一持有者的新锁。仅在原路径为空时放回。
            if self._restore_exclusive(tmp_old, self.lock_path):
                _unlink_quiet(tmp_old)
            _unlink_quiet(tmp_new)
            return False
        # 两条路径都只在不存在时创建。硬链接不可用的磁盘同样可以回收旧锁。
        if not self._restore_exclusive(tmp_new, self.lock_path):
            if self._restore_exclusive(tmp_old, self.lock_path) or os.path.lexists(self.lock_path):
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
            try:
                guard = self._acquire_guard()
            except OSError:
                # 等待期间目录或守卫被换掉，不能通过替代入口释放原来的锁。
                print(f"[!] 排他锁守卫已变化，请核对 {self.lock_path}。", file=sys.stderr)
                return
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
            self.acquired = False
            self._release_guard(guard)

    def _exit_locked(self):
        try:
            _file_entry(self.lock_path, owner=True)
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


def _entry(path):
    """只有明确不存在才是空。权限不足、失效链接和无效占位不能被当成无任务。"""
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _directory_entry(path):
    info = _entry(path)
    if info is not None and (not stat.S_ISDIR(info.st_mode)
                             or getattr(info, "st_file_attributes", 0) & 0x400):
        raise NotADirectoryError(f"协同路径不是普通目录 {path}")
    return info


def _file_entry(path, *, owner=False):
    """协调状态必须是独立普通文件，拒绝通过软链接、硬链接或命名管道读写。"""
    info = _entry(path)
    if info is None:
        return None
    if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400:
        if info.st_nlink == 1:
            return info
        if owner and info.st_nlink == 2:
            # 回收时可能在 link(tmp_new, lock) 后、清理本工具同目录临时名之前退出。
            # 仅接受完全相同的物理文件及回收器固定格式的第二个名字。
            pair = re.compile(re.escape(path.name) + r"\.(?:new|old)-\d+-\d+")
            with os.scandir(path.parent) as entries:
                for entry in entries:
                    if (pair.fullmatch(entry.name)
                            and os.path.samestat(info, Path(entry.path).lstat())):
                        return info
    raise OSError(f"协同文件不是独立普通文件 {path}")


def _workspace_version(root, agent_dir, locks_dir):
    if not stat.S_ISDIR(root.stat().st_mode):
        raise NotADirectoryError(str(root))
    version = []
    for path in (agent_dir, locks_dir):
        info = _directory_entry(path)
        if info is None:
            return None
        version.append((info.st_dev, info.st_ino))
    return tuple(version)


def get_agent_paths(root: Path) -> Tuple[Path, Path]:
    """只在工程内的普通目录创建台账。先确认父目录，再创建下一层。"""
    agent_dir = root / AGENT_DIR_NAME
    locks_dir = agent_dir / LOCKS_DIR_NAME
    agent_dir.mkdir(parents=True, exist_ok=True)
    _directory_entry(agent_dir)
    locks_dir.mkdir(exist_ok=True)
    if _workspace_version(root, agent_dir, locks_dir) is None:
        raise OSError("创建期间协同目录发生变化")
    return agent_dir, locks_dir


def init_workspace_files(agent_dir: Path):
    """初始化 agent_word 目录下的规范文件"""
    _directory_entry(agent_dir)
    for name in ("README.md", "任务认领表.md", "API变更.md", "文件清单.md", *_LEDGER_FILES):
        _file_entry(agent_dir / name)

    def seed(name, content):
        path = agent_dir / name
        if _file_entry(path) is None:
            # 即便别的程序在检查后新建了同名文件，也不能跟随或覆盖它。
            with path.open("x", encoding="utf-8") as stream:
                stream.write(content)

    seed("README.md", """# Agent Word 台账与多 Agent 协同中枢

本目录由 NM-Skills 自动维护，内置排他任务认领 (Claim)、文件防冲突锁 (File Lock) 与无冲突单调序号分配器。

## 核心台账文件：
- `任务认领表.md`：任务级互斥认领总看板 (TODO -> CLAIMED -> IN_PROGRESS -> DONE)；
- `工作登记表.md`：所有 Agent 的历史工作流水账（严格递增编号）；
- `工作日志.md`：按时间顺序追加的详细工作汇报与复盘；
- `技能建议.md`：本项目已验证的优质 Skill / MCP / 工具沉淀；
- `API变更.md`：接口协议变更审计；
- `文件清单.md`：文件创建与修改追溯清单。
""")
    seed("工作登记表.md", _REGISTER_START)
    seed("任务认领表.md", f"# 任务认领与互斥看板\n\n{BOARD_HEADER}\n{BOARD_SEP}\n")
    for title in ("工作日志", "API变更", "文件清单"):
        seed(title + ".md", f"# {title}\n\n")
    seed("技能建议.md", "# 技能建议\n\n## 推荐 Skill\n\n## 推荐 MCP\n\n## 推荐工具\n\n")


def read_file(path: Path) -> str:
    """仅缺失可视为空白，读取失败不得覆盖已有台账。"""
    _file_entry(path)
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


_UNSPECIFIED = object()


def _expect_digest(path: Path, expected) -> None:
    if _digest(_bytes_or_none(path)) != expected:
        raise OSError(f"写入期间文件已被其他程序修改，保留原文 {path}")


def _replace_bytes(path: Path, payload: bytes, *, expected=_UNSPECIFIED) -> None:
    """在同一目录内先写后替换，读者只看见完整旧版或完整新版。"""
    _file_entry(path)
    fd, tmp = tempfile.mkstemp(prefix=".nm-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if expected is _UNSPECIFIED:
            _file_entry(path)
        else:
            _expect_digest(path, expected)
        os.replace(tmp, path)
    finally:
        _unlink_quiet(tmp)


def write_file(path: Path, content: str):
    _replace_bytes(path, content.encode("utf-8"))


_PENDING = ".nm-pending.json"
_LEDGER_FILES = {"工作登记表.md", "工作日志.md", "技能建议.md"}


def _bytes_or_none(path: Path) -> Optional[bytes]:
    _file_entry(path)
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _digest(payload: Optional[bytes]) -> Optional[str]:
    return hashlib.sha256(payload).hexdigest() if payload is not None else None


def _read_for_edit(path: Path, originals) -> str:
    """计算新文本和核对版本必须基于同一次读取。保留缺失与空文件的区别。"""
    raw = _bytes_or_none(path)
    originals[path] = raw
    return (raw or b"").decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def _encode_edit(text: str, original: Optional[bytes]) -> bytes:
    """沿用旧台账或任务锁的 UTF-8 BOM 和行尾。混合行尾按原行号保留。"""
    payload = text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    if not original:
        return payload
    if original.startswith(b"\xef\xbb\xbf"):
        payload = b"\xef\xbb\xbf" + payload
    if b"\r" not in original:
        return payload
    remaining = original.replace(b"\r\n", b"")
    if b"\n" not in remaining and b"\r" not in remaining:
        return payload.replace(b"\n", b"\r\n")
    if b"\n" not in original:
        return payload.replace(b"\n", b"\r")
    endings = (m.group() for m in re.finditer(rb"\r\n|\r|\n", original))
    return re.sub(rb"\n", lambda _: next(endings, b"\n"), payload)


def _recover_pending(locks_dir: Path) -> bool:
    """持锁恢复多文件变更，任务锁最后写入。进程已退出时也可判断操作是否提交。"""
    marker = locks_dir / _PENDING
    raw = _bytes_or_none(marker)
    if raw is None:
        return False
    try:
        data = strict_json_load(raw)
        target = data["target"]
        items = data["items"]
        if (data.get("version") != 1 or not isinstance(target, str)
                or not target.startswith("task_") or not target.endswith(".json")
                or not _task_id_ok(target[5:-5]) or not isinstance(items, dict)
                or not items or not set(items).issubset(_LEDGER_FILES)):
            raise ValueError
        # 只在看到完整的新版本或旧版本时动作。中断后若有人手工改过文件，保留现场。
        lock_digest = _digest(_bytes_or_none(locks_dir / target))
        if lock_digest not in (data["previous"], data["next"]):
            raise OSError(f"恢复期间任务锁已被改动，请核对 {marker}")
        restore = {}
        for name, item in items.items():
            path = locks_dir.parent / name
            previous = item["before"]
            before = previous.encode("utf-8") if previous is not None else None
            if _digest(before) != item["previous"]:
                raise ValueError
            current = _bytes_or_none(path)
            if current == before:
                continue
            if _digest(current) != item["next"]:
                raise OSError(f"发现外部编辑，保留 {path} 和 {marker}，请人工核对。")
            restore[path] = before
        committed = lock_digest == data["next"] and len(restore) == len(items)
        if not committed and lock_digest != data["previous"]:
            raise OSError(f"任务锁和台账状态不一致，请核对 {marker}")
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
        raise OSError(f"待恢复记录无法读取，请核对 {marker}") from exc
    if not committed:
        for path, content in restore.items():
            expected = items[path.name]["next"]
            if content is None:
                _expect_digest(path, expected)
                path.unlink()
            else:
                _replace_bytes(path, content, expected=expected)
    _expect_digest(marker, _digest(raw))
    marker.unlink()
    return True


@contextmanager
def _coordination(locks_dir: Path):
    agent_dir = locks_dir.parent
    version = _workspace_version(agent_dir.parent, agent_dir, locks_dir)
    if version is None:
        raise OSError("协同目录已不存在")
    with FileMutex(locks_dir / "task_coordination.lock") as mutex:
        if version != _workspace_version(agent_dir.parent, agent_dir, locks_dir):
            raise OSError("等待期间协同目录发生变化")
        # 进程可能在删除事务标记之后、刷新看板之前退出。此时锁和登记已提交。
        if _recover_pending(locks_dir) or mutex.reclaimed:
            _refresh_after_commit(agent_dir, locks_dir)
        yield


def _read_workspace(root, read, *, wait=True):
    """普通查询不创建工作区、协调锁或守卫。写入中断时保留原有恢复协议。

    写者在持有内核守卫时创建/移除协调锁。读者只读打开已有守卫，确认没有写者
    后在守卫内取快照。旧工作区没有守卫时，读取后再确认期间没有首个写者进入。
    wait=False 仅用于续期后补充可选的登记信息，无现成守卫、忙碌或待恢复时立即跳过。
    """
    agent_dir = root / AGENT_DIR_NAME
    locks_dir = agent_dir / LOCKS_DIR_NAME
    mutex = FileMutex(locks_dir / "task_coordination.lock")
    guard_path = mutex._guard_path()
    pending = locks_dir / _PENDING
    deadline = time.monotonic() + mutex.timeout
    delay = 0.002

    def state():
        owner = _file_entry(mutex.lock_path, owner=True)
        if owner is not None:
            return "recover" if mutex._reclaimable(mutex._read_holder()) else "wait"
        marker = _file_entry(pending)
        return "recover" if marker is not None else "ready"

    while time.monotonic() < deadline:
        version = _workspace_version(root, agent_dir, locks_dir)
        guard_info = _entry(guard_path)
        if guard_info is None:
            if not wait:
                return None
            status = state()
            if status == "ready":
                result = read(agent_dir, locks_dir if version is not None else None)
                if (version == _workspace_version(root, agent_dir, locks_dir)
                        and state() == "ready" and _entry(guard_path) is None):
                    return result
                continue
        else:
            if not stat.S_ISREG(guard_info.st_mode) or guard_info.st_nlink != 1:
                raise OSError("协调守卫不是独立普通文件")
            try:
                guard = mutex._acquire_guard(read_only=True)
            except FileNotFoundError:
                if not wait:
                    return None
                continue
            status = "wait"
            if guard is not None:
                try:
                    if (not os.path.samestat(os.fstat(guard), guard_path.lstat())
                            or version != _workspace_version(root, agent_dir, locks_dir)):
                        raise OSError("读取期间协同目录或守卫发生变化")
                    status = state()
                    if status == "ready":
                        return read(agent_dir, locks_dir)
                finally:
                    mutex._release_guard(guard)

        if not wait:
            return None
        if status == "recover":
            # 仅在有遗留协调锁或未完成的事务时进入原恢复协议。
            with _coordination(locks_dir):
                return read(agent_dir, locks_dir)
        # 等活跃写者先完成。等待期间不持守卫，否则会阻止写者释放协调锁。
        time.sleep(delay)
        delay = min(delay * 2, 0.05)
    raise TimeoutError(mutex._timeout_detail())


def _read_tasks(root):
    def snapshot(_agent_dir, locks_dir):
        return read_task_claims_strict(locks_dir) if locks_dir is not None else ({}, [])
    return _read_workspace(root, snapshot)


def _apply_changes(changes: Dict[Path, Optional[str]], *, expected_lock, originals) -> None:
    """单文件原子替换，多文件先保存撤销材料，最后发布任务锁。

    临时记录只存台账旧内容及校验值。租约正文只保留在任务锁内。协调锁覆盖整轮，
    中途退出由下一位持有者恢复；普通写入异常当场恢复，避免重试产生重复记录。
    """
    target = next(reversed(changes))
    locks_dir = target.parent
    marker = locks_dir / _PENDING
    items, edits = {}, {}
    # 编辑器不遵循协调锁。发现外部保存时，在创建事务记录前停止，原租约可重试。
    for path, previous in originals.items():
        if path.name not in _LEDGER_FILES or path.parent != locks_dir.parent:
            raise ValueError("台账读取目标未知")
        if _bytes_or_none(path) != previous:
            raise OSError(f"台账已被其他程序改动，原文和任务锁均已保留。请核对后重试 {path}")
    for path, text in changes.items():
        if path == target:
            continue
        if path not in originals or text is None:
            raise ValueError("台账写入目标未知")
        previous = originals[path]
        payload = _encode_edit(text, previous)
        if previous != payload:
            items[path.name] = {"before": previous.decode("utf-8") if previous is not None else None,
                                "previous": _digest(previous), "next": _digest(payload)}
            edits[path] = payload
    old_lock = _bytes_or_none(target)
    if _digest(old_lock) != expected_lock:
        raise OSError(f"核验后任务锁已变化，未更新台账 {target}")
    new_lock = _encode_edit(changes[target], old_lock) if changes[target] is not None else None
    if old_lock != new_lock:
        edits[target] = new_lock
    if not edits:
        return
    if _bytes_or_none(marker) is not None:
        raise OSError(f"尚有未恢复的变更，请核对 {marker}")
    if len(edits) > 1:
        record = {"version": 1, "target": target.name, "items": items,
                  "previous": _digest(old_lock), "next": _digest(new_lock)}
        encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _replace_bytes(marker, encoded, expected=None)
    try:
        for path, payload in edits.items():
            expected = _digest(old_lock) if path == target else items[path.name]["previous"]
            if path == target:
                # 编辑器等其他写者可能不遵循协调锁，提交任务前再核对已写的台账。
                for ledger, original in originals.items():
                    _expect_digest(ledger, _digest(edits.get(ledger, original)))
            if payload is None:
                _expect_digest(path, expected)
                path.unlink()
            else:
                _replace_bytes(path, payload, expected=expected)
    except BaseException:
        if len(edits) > 1:
            _recover_pending(locks_dir)
        raise
    if len(edits) > 1:
        try:
            _expect_digest(marker, _digest(encoded))
            marker.unlink()
        except OSError:
            print("[!] 任务变更已提交，待恢复标记将在下一次协同时核对。", file=sys.stderr)


def _refresh_after_commit(agent_dir: Path, locks_dir: Path, *, snapshot=None) -> None:
    """看板是从任务锁派生的视图，重建失败不改变已经写入的结果。"""
    try:
        refresh_board_markdown(agent_dir, locks_dir, snapshot=snapshot)
    except Exception as exc:
        print(f"[!] 任务变更已写入，看板刷新失败，稍后可运行 board --refresh ({type(exc).__name__})",
              file=sys.stderr)


def _next_agent_id(client: str, text: str, holders=()) -> str:
    # 只读首列，兼容历史后缀。三位是最小显示宽度，1000 后仍须按整数递增。
    label = re.escape(client)
    pattern = re.compile(r"^\|[ \t]*NM-" + label + r"-(\d{3,})(?:-[a-z0-9]+)?[ \t]*\|",
                         re.IGNORECASE | re.MULTILINE)
    largest = max((int(m.group(1)) for m in pattern.finditer(text)), default=0)
    for holder in holders:
        m = pattern.match("| %s |" % holder)
        if m:
            largest = max(largest, int(m.group(1)))
    return f"NM-{client}-{largest + 1:03d}"


def allocate_id_atomic(client: str, agent_dir: Path, locks_dir: Path) -> str:
    """兼容旧调用者；认领必须把取号和写入台账放在同一把任务协调锁内。"""
    with FileMutex(locks_dir / "id_allocator.lock"):
        return _next_agent_id(client, read_file(agent_dir / "工作登记表.md"))


def _format_row(cells) -> str:
    return "| " + " | ".join(escape_cell(c) for c in cells) + " |"


def _register_columns(line: str) -> List[str]:
    if not line.startswith("|") or not line.rstrip().endswith("|"):
        return []
    return [p.strip() for p in re.split(r"(?<!\\)\|", line)[1:-1]]


def _update_row(lines, holder: str, tid: str, updates: Dict[int, str]) -> Optional[List[str]]:
    """只改最后一条精确匹配的进行中记录，返回该行，供旧任务补查开始时间。"""
    if not holder:
        return None
    expected = [escape_cell(holder), escape_cell(tid)]
    for index in range(len(lines) - 1, -1, -1):
        parts = _register_columns(lines[index])
        if len(parts) != 13 or parts[:2] != expected or parts[12] != "进行中":
            continue
        for column, value in updates.items():
            parts[column] = escape_cell(value)
        lines[index] = "| " + " | ".join(parts) + " |"
        return parts
    return None


def _task_start_time(*values) -> Optional[str]:
    """旧脚本在写锁与登记时分别取时，优先沿用锁的原始秒数，无法核实时留空。"""
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            started = datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        return started.strftime("%Y-%m-%d %H:%M:%S")
    return None


def _previous_holder_ids(lines, tid: str, started: str, holder: str, current=None, *,
                         require_row=False) -> Optional[List[str]]:
    """只给数据库消歧同秒交接。迟到的认领不能覆盖本任务更新一轮的持有者。"""
    if not isinstance(started, str) or not started:
        return None if require_row else []
    previous = {}
    active = current.get("holder_id") if current else None
    active_start = _task_start_time(current.get("claimed_at")) if current else None
    task = escape_cell(tid)
    for line in lines:
        if started not in line:
            continue
        cells = _register_columns(line)
        if len(cells) != 13 or cells[1] != task or cells[10] != started:
            continue
        candidate = cells[0]
        if require_row and candidate == holder:
            # 续期已提交后可能又有接管，只能看本轮登记之前的持有者。
            return list(previous)
        if candidate and candidate != holder and not (candidate == active and active_start):
            previous[candidate] = None
    if require_row:
        return None
    # 旧脚本写锁和登记时可能跨秒，也可能只写完了任务锁。
    if isinstance(active, str) and active and active != holder and active_start == started:
        previous[active] = None
    return list(previous)


def _ledger_lines(text: str) -> List[str]:
    # _read_for_edit 已归一化行尾。splitlines() 还会改写历史备注中的 Unicode 分隔符。
    return text.removesuffix("\n").split("\n") if text else []


def _register_text(lines) -> str:
    return "\n".join(lines) + "\n"


def _task_id_ok(tid: str) -> bool:
    """任务编号会成为单个文件名；沿用中文、#、空格等现有可用编号。"""
    return bool(tid) and not re.search(r'[\x00-\x1f<>:"/\\|?*]', tid)


def _minutes(value) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if 1 <= value <= 7 * 24 * 60 and int(value) == value:
        return int(value)
    return None


def _format_expiry(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _files(value) -> List[str]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("files 字段异常")
    return list(dict.fromkeys(item.strip() for item in value if item.strip()))


def _owned_task(path: Path, tid: str, lease: str, action: str) -> Tuple[Dict[str, Any], bytes]:
    """旧版任务没有 lease_id。只有真正缺少此字段才走兼容逻辑。"""
    _file_entry(path)
    raw = path.read_bytes()
    try:
        data = strict_json_load(raw.decode("utf-8-sig"))
    except RecursionError as error:
        raise ValueError("任务锁嵌套层级异常") from error
    if not isinstance(data, dict) or data.get("task_id") != tid:
        raise ValueError("任务锁的内容或任务编号不匹配")
    if "lease_id" in data:
        current = data["lease_id"]
        if not isinstance(current, str) or not current.strip():
            raise ValueError("任务锁的租约标识无效")
        if not lease:
            raise ValueError(f"必须用 --lease 传入认领结果里的 lease_id 才能{action}")
        if lease != current:
            raise ValueError("租约已更换，请重新认领")
    elif lease:
        raise ValueError("旧任务没有租约标识，请确认当前持有者")
    if action != "释放":
        expiry = data.get("expires_at_ts")
        if not _valid_ts(expiry):
            raise ValueError("任务锁的 expires_at_ts 非法")
        if time.time() >= expiry:
            raise ValueError("租约已过期，请重新认领")
    return data, raw


def normalize_task_id(task_id: Optional[str], task_name: str) -> str:
    if task_id and task_id.strip():
        return task_id.strip().upper()
    # 自动从任务名哈希推导稳定的 task_id
    clean_name = re.sub(r"[^\w\-_]", "", task_name)[:12]
    h = hashlib_short(task_name)
    return f"TASK-{clean_name}-{h}".upper()


def hashlib_short(text: str) -> str:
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
            _file_entry(lock_file)
            data = strict_json_load(lock_file.read_text(encoding="utf-8-sig"))
            tid = data.get("task_id")
            if tid:
                data["expires_at"] = _display_expiry(data.get("expires_at_ts"))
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


def _display_expiry(ts) -> str:
    """按读取方的本地时区解释原始秒数。旧脚本续期后的文本可能提前近一分钟。"""
    if not _valid_ts(ts):
        return "无法确认"
    try:
        return _format_expiry(ts)
    except (OSError, OverflowError, ValueError):
        # 少数平台不能转换整个有效范围。时间戳仍然有效，不能据此误报过期。
        return f"时间戳 {ts}（无法转换本地时间）"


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
        # Path.glob 在较新的 Python 上会吞掉目录枚举错误。未知状态不能当成空目录。
        with os.scandir(locks_dir) as entries:
            lock_files = sorted(locks_dir / e.name for e in entries if Path(e.name).match("task_*.json"))
    except OSError as e:
        problems.append("锁目录枚举失败: %s" % e)
        return claims, problems

    for lock_file in lock_files:
        name = lock_file.name
        try:
            _file_entry(lock_file)
            raw = lock_file.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            # 编码损坏（含 Windows 上 UTF-16LE 重定向写出的 \xff\xfe）既不是「没有
            # 这个锁」，也不是「确定冲突」：它属于无法确认，必须进 problems 走 exit 4。
            problems.append("锁不可读/解码失败 %s: %s" % (name, e))
            continue
        try:
            data = strict_json_load(raw)
        except (ValueError, TypeError, RecursionError) as e:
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
        if "lease_id" in data and (not isinstance(data["lease_id"], str) or not data["lease_id"].strip()):
            problems.append("锁 lease_id 无效 %s" % name)
            continue
        data["files"] = _files(files)
        # 只修正内存中的展示值，不修改旧锁及其事务校验值。
        data["expires_at"] = _display_expiry(exp)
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


def _claim_locked(agent_dir: Path, locks_dir: Path, tid: str, task_name: str,
                  client: str, file_list: List[str], ttl: int, force: bool, lease: str):
    """持锁状态只做项目内的读、判、写。所有外部登记和同步在返回后执行。"""
    def deny(status, message, *, occupied=None, **details):
        if occupied is not None:
            details.update(expires_at=occupied["expires_at"], expires_at_ts=occupied["expires_at_ts"])
            message += f" 截止 {occupied['expires_at']}。"
        return {"success": False, "task_id": tid, "status": status, "message": message, **details}, None

    init_workspace_files(agent_dir)
    target = locks_dir / f"task_{tid}.json"
    expected_lock = _digest(_bytes_or_none(target))
    claims, problems = read_task_claims_strict(locks_dir)
    if problems:
        return deny("FILE_CONFLICT_UNCONFIRMED",
                    "⚠️ 【无法确认文件占用状态】锁目录里有 %d 个无法确认的锁，不能认领：%s" %
                    (len(problems), "; ".join(problems[:3])))

    now_ts = time.time()
    current = next((c for c in claims.values()
                    if os.path.normcase(c["_lock_file"]) == os.path.normcase(target.name)), None)
    if current and current["task_id"] != tid:
        return deny("FILE_CONFLICT_UNCONFIRMED", "任务锁的文件名与任务编号不一致，无法确认占用状态。")
    active = current is not None and now_ts < current["expires_at_ts"]
    same_client = current is not None and current.get("client") == client
    continuing = active and not force
    if continuing:
        if not same_client:
            minutes = math.ceil((current["expires_at_ts"] - now_ts) / 60)
            holder = current.get("holder_id") or "未知Agent"
            return deny("BLOCKED_BY_OTHER_AGENT",
                        f"❌ 【认领被拒绝】任务 [{tid}] 正由 【{holder}】 执行，"
                        f"租约剩余约 {minutes} 分钟。",
                        occupied=current, holder=holder, remaining_minutes=minutes)
        # client 是标签，同一工作区中多个 Codex 默认都叫 CODE。
        if current.get("lease_id") and lease != current["lease_id"]:
            return deny("LEASE_REQUIRED",
                        f"❌ 【认领被拒绝】任务 [{tid}] 已有活跃锁。续约请带 --lease <lease_id>。",
                        occupied=current)
        if lease and "lease_id" not in current:
            return deny("LEASE_REQUIRED", "旧锁没有租约标识，请先确认任务归属。", occupied=current)
    elif lease and not force:
        # 将续领与重新认领区分开：过期、已释放或已完成的调用者不能重放旧请求。
        return deny("LEASE_EXPIRED", f"❌ 【认领被拒绝】任务 [{tid}] 的租约已失效，请重新认领。")

    if not file_list and current and (same_client or force):
        file_list = current["files"]
    mine = _norm_paths(file_list, agent_dir.parent)
    for other in claims.values():
        if other is current or now_ts >= other["expires_at_ts"]:
            continue
        if other["task_id"] == tid:
            return deny("FILE_CONFLICT_UNCONFIRMED", f"任务 [{tid}] 存在其他有效记录，请核对看板。")
        if not mine:
            continue
        # 强制接管仅适用于同一任务，其他持有者的文件占用仍然有效。
        overlap = sorted(mine & _norm_paths(other["files"], agent_dir.parent))
        if overlap:
            return deny("FILE_CONFLICT",
                        f"⚠️ 【文件冲突拦截】任务 [{tid}] 涉及的文件 {overlap} "
                        f"正由任务 [{other['task_id']}] ({other.get('holder_id')}) 编辑中！请稍后再试。",
                        occupied=other, conflict_files=overlap)

    expiry = now_ts + 60 * ttl
    if continuing:
        expiry = max(expiry, current["expires_at_ts"])
    if not _valid_ts(expiry):
        return deny("INVALID_TTL", "租约截止时间超出范围。")
    reg = agent_dir / "工作登记表.md"
    originals = {}
    register = _read_for_edit(reg, originals) or _REGISTER_START
    lines = _ledger_lines(register)
    started = now_str()
    holder = None
    lease_id = None
    files_label = ",".join(file_list) or "无"
    matched = None
    if continuing:
        holder = current.get("holder_id")
        matched = _update_row(lines, holder, tid, {3: task_name, 6: files_label})
        # 补发租约仍属于同一轮任务。旧锁未记开始时间时，沿用本轮登记的时间。
        started = _task_start_time(current.get("claimed_at"), matched[10] if matched else None) or started
        lease_id = current.get("lease_id")
    elif current:
        # 过期重领和强制接管都开始新的工作轮次，旧行只结案，不改写历史。
        _update_row(lines, current.get("holder_id"), tid,
                    {11: started, 12: "已接管" if active else "已过期"})
    if not holder:
        holder = _next_agent_id(client, register, (c.get("holder_id") for c in claims.values()))
    predecessors = _previous_holder_ids(lines, tid, started, holder, current)
    lease_id = lease_id or os.urandom(16).hex()
    info = {
        "task_id": tid, "task_name": task_name, "holder_id": holder, "client": client,
        "claimed_at": started, "expires_at": _format_expiry(expiry), "expires_at_ts": expiry,
        "lease_id": lease_id, "status": "IN_PROGRESS", "files": file_list,
    }
    if not matched:
        lines.append(_format_row([holder, tid, client, task_name, "待实施", "无", files_label,
                                  "nm-skills", "无", "nm_register", started, "", "进行中"]))
    _apply_changes({reg: _register_text(lines), target: json.dumps(info, ensure_ascii=False, indent=2)},
                   expected_lock=expected_lock, originals=originals)
    # 严格读取与更新均在同一临界区，直接复用已核验的快照，避免为刷新看板再扫一轮。
    claims[f"{tid}#{target.name}"] = dict(info, _lock_file=target.name)
    _refresh_after_commit(agent_dir, locks_dir, snapshot=claims)
    action = "续领" if continuing else ("接管" if active else "认领")
    message = (f"🎉 【认领成功】任务 [{tid}] 由 【{holder}】 {action}，截止 {info['expires_at']}。"
               f" lease={lease_id}（续领、续期、完成或释放时用 --lease 传回）")
    # 同秒顺序只用于数据库登记，不写到任务锁、看板、项目登记或用户可见的认领结果。
    db_info = {k: v for k, v in info.items() if k != "lease_id"}
    db_info["previous_holder_ids"] = predecessors
    return {"success": True, "agent_id": holder, "task_id": tid, "lease_id": lease_id,
            "status": "IN_PROGRESS", "expires_at": info["expires_at"],
            "expires_at_ts": info["expires_at_ts"], "message": message}, db_info


def claim_task_atomic(
    root: Path,
    task_name: str,
    client: str,
    task_id: Optional[str] = None,
    files: str = "",
    ttl_minutes: int = DEFAULT_LEASE_MINUTES,
    force: bool = False,
    lease: str = "",
    *,
    quiet: bool = False,
) -> Dict[str, Any]:
    """原子认领任务。旧锁可由原客户端续领并获得租约，之后所有操作都要出示该租约。"""
    tid = normalize_task_id(task_id, task_name)
    ttl = _minutes(ttl_minutes)
    info = None
    if not _task_id_ok(tid) or not client.strip() or re.search(r"[\x00-\x1f|]", client):
        result = {"success": False, "task_id": tid, "status": "INVALID_ID",
                  "message": "任务编号或客户端标签无效，任务编号必须是可用的单个文件名。"}
    elif ttl is None:
        result = {"success": False, "task_id": tid, "status": "INVALID_TTL",
                  "message": "ttl_minutes 必须是 1..10080 的整数。"}
    else:
        try:
            agent_dir, locks_dir = get_agent_paths(root)
            with _coordination(locks_dir):
                result, info = _claim_locked(agent_dir, locks_dir, tid, task_name, client,
                                             _files(files), ttl, force, (lease or "").strip())
        except TimeoutError:
            raise
        except (OSError, ValueError, OverflowError) as exc:
            result = {"success": False, "task_id": tid, "status": "IO_ERROR",
                      "message": f"[!] 任务 [{tid}] 无法认领，请检查任务锁和台账。{exc}"}

    # 登记、数据库与同步都可能慢。包括拒绝/冲突在内的所有路径均在锁外执行。
    if info is not None and not quiet:
        print_text(result["message"])
    register, sync = _registration_scope()
    if not register:
        return result
    if info is not None:
        files = ",".join(info["files"])
        try:
            db_sync = _sibling("db_sync")
            db_sync.record_task_claim_db(info, project_root=str(root))
            db_sync.record_tool_trace_db(
                "nm-skills", "nm_register", action="claim", stage="coordination",
                input_params={"task_id": tid, "ttl_minutes": ttl},
                output_summary=f"{info['holder_id']} 独占锁定 {tid}（租约 {ttl} 分钟）",
                project_root=str(root), client=os.environ.get("NM_CLIENT_ID", client))
        except Exception as exc:
            _db_note("claim_trace", exc)
        _bump_skill_usage("claim")
    try:
        project_registry = _sibling("project_registry")
        # 租约标识只返回认领者，旁路登记不需要它或含它的可读提示。
        audit = {k: v for k, v in result.items() if k not in ("message", "lease_id")}
        project_registry.hook_claim(root, audit, task_name, client, files=files,
                                    ttl_minutes=ttl or 0, task_id=tid)
    except Exception as exc:
        note_optional_failure("任务认领登记", exc)
    if sync:
        _sync_registration("claim")
    return result


def _record_lease_change(root: Path, current: Dict[str, Any], action: str, *, lines=None) -> None:
    """仅在本地提交、退出协调锁且确认本机登记可用后调用。旧锁信息不全就跳过。"""
    fields = ("task_id", "task_name", "holder_id", "client", "claimed_at", "expires_at")
    if (not all(isinstance(current.get(key), str) and current[key].strip() for key in fields)
            or not _task_start_time(current["claimed_at"]) or not _valid_ts(current.get("expires_at_ts"))):
        return
    try:
        files = _files(current.get("files"))
    except ValueError:
        return
    # 白名单避免把 lease_id、锁文件名或第三方附加字段带入数据库和离线队列。
    info = {key: current[key] for key in fields}
    info.update(expires_at_ts=current["expires_at_ts"], files=files)

    def predecessors(rows):
        return _previous_holder_ids(rows, info["task_id"], info["claimed_at"],
                                    info["holder_id"], require_row=True)

    def read(agent_dir, _locks):
        path = agent_dir / "工作登记表.md"
        _file_entry(path)
        with path.open("r", encoding="utf-8-sig") as stream:
            return predecessors(stream)

    try:
        db = _sibling("db_sync")
        if not db.is_stream_enabled("task_claim"):
            return
        try:
            # 释放复用锁内读过的登记行。续期只在数据库实际启用时尝试一次流式读取。
            prior = predecessors(lines) if lines is not None else _read_workspace(root, read, wait=False)
        except (OSError, ValueError):
            prior = None
        if prior is not None:
            info["previous_holder_ids"] = prior
        db.record_task_claim_db(info, project_root=str(root), action=action)
    except (Exception, SystemExit) as exc:
        note_optional_failure("任务租约登记", exc)


def release_task_atomic(root: Path, task_id: str, reason: str = "主动放弃",
                        lease: str = "") -> bool:
    """释放本人持有的锁。若已无锁，幂等成功但登记为 no_active_lock。"""
    tid = task_id.strip().upper()
    if not _task_id_ok(tid):
        print_text("[!] 任务编号无效，拒绝释放。")
        return False
    try:
        agent_dir, locks_dir = get_agent_paths(root)
        with _coordination(locks_dir):
            target = locks_dir / f"task_{tid}.json"
            try:
                current, old_lock = _owned_task(target, tid, lease, "释放")
            except FileNotFoundError:
                current = None
            if current is not None:
                reg = agent_dir / "工作登记表.md"
                originals = {}
                lines = _ledger_lines(_read_for_edit(reg, originals))
                changed = _update_row(lines, current.get("holder_id"), tid,
                                      {11: now_str(), 12: "已释放(%s)" % reason[:40]})
                changes = {reg: _register_text(lines)} if changed else {}
                changes[target] = None
                _apply_changes(changes, expected_lock=_digest(old_lock), originals=originals)
                _refresh_after_commit(agent_dir, locks_dir)
    except TimeoutError:
        raise
    except (OSError, ValueError) as exc:
        print_text(f"[!] 任务 [{tid}] 释放失败：{exc}")
        return False

    hit = current is not None
    if hit:
        print_text(f"[OK] 任务 [{tid}] 的排他锁已释放 (原持有者: {current.get('holder_id')}, 原因: {reason})")
    else:
        print_text(f"[!] 任务 [{tid}] 当前并无活跃锁")
    register, sync = _registration_scope()
    if not register:
        return True
    if hit:
        _record_lease_change(root, current, "release", lines=lines)
    try:
        project_registry = _sibling("project_registry")
        project_registry.hook_release(root, tid, reason if hit else "无活跃锁",
                                      result="released" if hit else "no_active_lock")
    except Exception as exc:
        note_optional_failure("释放登记", exc)
    if sync:
        _sync_registration("release")
    return True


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
    tid = task_id.strip().upper()
    if not _task_id_ok(tid):
        print_text("[!] 任务编号无效，拒绝落账。")
        return False
    try:
        agent_dir, locks_dir = get_agent_paths(root)
        with _coordination(locks_dir):
            target = locks_dir / f"task_{tid}.json"
            try:
                current, old_lock = _owned_task(target, tid, lease, "完成")
            except FileNotFoundError:
                print_text(f"[!] 任务 [{tid}] 没有活跃锁，无法完成。")
                return False
            client = current.get("client") or "CODE"
            holder_id = current.get("holder_id") or f"NM-{client}-DONE"
            task_name = current.get("task_name") or tid
            if not files.strip():
                files = ",".join(_files(current.get("files", [])))
            done_t = now_str()
            reg_file = agent_dir / "工作登记表.md"
            originals = {}
            lines = _ledger_lines(_read_for_edit(reg_file, originals) or _REGISTER_START)
            columns = {4: changes, 5: api or "无", 6: files or "无", 7: skills or "nm-skills",
                       8: mcps or "无", 9: tools or "无", 11: done_t, 12: "已完成"}
            matched = _update_row(lines, holder_id, tid, columns)
            start_time = _task_start_time(current.get("claimed_at"),
                                          matched[10] if matched and current.get("holder_id") else None)
            if not matched:
                # 老项目可能只有任务锁，保留已知的原认领时间并补全记录。
                cells = [holder_id, tid, client, task_name, changes, api or "无", files or "无",
                         skills or "nm-skills", mcps or "无", tools or "无",
                         start_time or "", done_t, "已完成"]
                lines.append(_format_row(cells))

            log_file = agent_dir / "工作日志.md"
            log_text = _read_for_edit(log_file, originals) or "# 工作日志\n\n"
            gap = "" if log_text.endswith("\n\n") else ("\n" if log_text.endswith("\n") else "\n\n")
            block = (
                f"## [{done_t}] {holder_id} (任务: {tid})\n\n"
                f"- 客户端：{escape_cell(client)}\n"
                f"- 任务目标：{escape_cell(task_name)}\n"
                f"- 修改内容：{escape_cell(changes)}\n"
                f"- API 变更：{escape_cell(api or '无')}\n"
                f"- 获取/新增文件：{escape_cell(files or '无')}\n"
                f"- 使用 Skill：{escape_cell(skills or 'nm-skills')}\n"
                f"- 使用 MCP：{escape_cell(mcps or '无')}\n"
                f"- 调用工具：{escape_cell(tools or '无')}\n"
                f"- 结果状态：已完成 (排他任务锁已正常释放)\n"
            )
            rec_file = agent_dir / "技能建议.md"
            suggestions = _recommendations(_read_for_edit(rec_file, originals), skills, mcps, tools)
            _apply_changes({
                reg_file: _register_text(lines),
                log_file: log_text + gap + block,
                rec_file: suggestions,
                target: None,
            }, expected_lock=_digest(old_lock), originals=originals)
            _refresh_after_commit(agent_dir, locks_dir)
    except TimeoutError:
        raise
    except (OSError, ValueError) as exc:
        print_text(f"[!] 任务 [{tid}] 完成失败：{exc}")
        return False

    # 锁外登记完成事实，旁路失败不改变本地台账结果。
    print_text(f"[OK] 任务 [{tid}] 已圆满完成！工作台账已更新，排他锁已安全释放。")
    register, sync = _registration_scope()
    if not register:
        return True
    try:
        db_sync = _sibling("db_sync")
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
            "start_time": start_time,
            "done_time": done_t,
            "journal": block
        }
        db_sync.record_task_done_db(done_info, project_root=str(root))
        db_sync.record_tool_trace_db(
            "nm-skills", "nm_register", action="done", stage="coordination",
            input_params={"task_id": tid, "changes": _n_items(changes), "files": _n_items(files)},
            output_summary=f"任务 {tid} 完成；改动 {_n_items(changes)} 项、涉及 {_n_items(files)} 个文件",
            project_root=str(root), client=os.environ.get("NM_CLIENT_ID", client))
    except Exception as _e:
        _db_note("done_trace", _e)
    _bump_skill_usage("done")

    # 项目登记（stage=done）：完成事实必须落到登记库——下一个 Agent 只看 nm-skills
    # 台账的话，能知道「这事做完了」，但看不出「这个项目整体走到哪一步」。
    try:
        project_registry = _sibling("project_registry")
        project_registry.hook_done(root, tid, changes, files=files,
                                   skills=skills, tools=tools)
    except Exception as exc:
        note_optional_failure("完成登记", exc)

    if sync:
        _sync_registration("done")
    return True


def update_skills_recommendation(agent_dir: Path, skills: str, mcps: str, tools: str):
    path = agent_dir / "技能建议.md"
    originals = {}
    text = _read_for_edit(path, originals)
    content = _recommendations(text, skills, mcps, tools)
    if text != content:
        _replace_bytes(path, _encode_edit(content, originals[path]), expected=_digest(originals[path]))


def _recommendations(text: str, skills: str, mcps: str, tools: str) -> str:
    if not text.strip():
        text = "# 技能建议\n\n## 推荐 Skill\n\n## 推荐 MCP\n\n## 推荐工具\n\n"

    # 分割各项
    def parse_items(s):
        return [x.strip() for x in s.split(",") if x.strip() and x.strip() != "无"]

    new_skills = parse_items(skills)
    new_mcps = parse_items(mcps)
    new_tools = parse_items(tools)

    lines = _ledger_lines(text)
    old_size = len(lines)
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
    return "\n".join(lines) + "\n" if len(lines) != old_size else text


def renew_task_atomic(root: Path, task_id: str, extend_minutes: int = 30,
                      lease: str = "") -> bool:
    """按当前有效期精确延长，文本截止时间和时间戳使用同一个值。"""
    tid = task_id.strip().upper()
    extension = _minutes(extend_minutes)
    if not _task_id_ok(tid):
        print_text("[!] 任务编号无效，拒绝续期。")
        return False
    if extension is None:
        print_text("[!] extend_minutes 必须是 1..10080 的整数。")
        return False
    try:
        agent_dir, locks_dir = get_agent_paths(root)
        with _coordination(locks_dir):
            target = locks_dir / f"task_{tid}.json"
            try:
                current, old_lock = _owned_task(target, tid, lease, "续期")
            except FileNotFoundError:
                print_text(f"[!] 无法续期：未找到任务 [{tid}] 的活跃锁。")
                return False
            expiry = current["expires_at_ts"] + extension * 60
            if not _valid_ts(expiry):
                raise ValueError("续期后的到期时间超出范围")
            current["expires_at_ts"] = expiry
            current["expires_at"] = _format_expiry(expiry)
            payload = _encode_edit(json.dumps(current, ensure_ascii=False, indent=2), old_lock)
            _replace_bytes(target, payload, expected=_digest(old_lock))
            _refresh_after_commit(agent_dir, locks_dir)
    except TimeoutError:
        raise
    except (OSError, ValueError, OverflowError) as exc:
        print_text(f"[!] 任务 [{tid}] 续期失败：{exc}")
        return False
    print_text(f"[OK] 任务 [{tid}] 租约已成功续期 {extension} 分钟！新截止时间: {current['expires_at']}")
    register, _ = _registration_scope()
    if register:
        _record_lease_change(root, current, "renew")
    return True


def check_file_conflicts_atomic(root: Path, files: str, strict: bool = False) -> Dict[str, Any]:
    """
    检查指定文件列表是否与其他 Agent 正在进行中的任务或文件锁冲突。

    strict=False（默认）：宽容口径，供只读展示/兼容旧调用方使用。
    strict=True ：**放行判定专用**。任何无法确认的锁都会进 problems，并在返回值里
                  带 confirmed=False；调用方在 confirmed 为假时不得放行。

    为什么会打印「可安全编辑」却其实不安全：get_task_claims 把坏锁吞成「没有这个锁」，
    于是剩余锁里没冲突就被判成无冲突。损坏的锁里可能正持有你要改的文件。
    """
    file_list = _files(files)
    if not file_list:
        # 没有要检查的文件：这是「无需检查」，不是「确认安全」，但仍可如实返回。
        out_empty = {"has_conflict": False, "conflicts": []}
        if strict:
            out_empty["confirmed"] = False
            out_empty["problems"] = ["未提供需要核对的文件"]
        return out_empty

    if strict:
        try:
            claims, problems = _read_tasks(root)
        except (OSError, ValueError) as exc:
            claims, problems = {}, [f"协同状态无法读取：{exc}"]
    else:
        claims, problems = get_task_claims(root / AGENT_DIR_NAME / LOCKS_DIR_NAME), []

    now_ts = time.time()
    mine = _norm_paths(file_list, root)
    conflicts = []

    for _key, c in claims.items():
        _exp = c.get("expires_at_ts")
        if _valid_ts(_exp) and now_ts < float(_exp):
            try:
                target_files = _files(c.get("files", []))
            except ValueError:
                continue  # 宽容模式下仅展示残存的可读锁
            overlap = mine & _norm_paths(target_files, root)
            if overlap:
                conflicts.append({
                    "task_id": c.get("task_id") or _key,
                    "holder": c.get("holder_id"),
                    "task_name": c.get("task_name"),
                    "overlapping_files": sorted(overlap),
                    "expires_at": c["expires_at"], "expires_at_ts": _exp,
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
    agent_dir = root / AGENT_DIR_NAME

    active_locks = []
    # 宽容读取会吞掉 JSON 解析错误与字段异常：再用严格读取清点「无法确认」，
    # 否则 whoami 会把「有坏锁」说成「所有文件均可安全认领」。
    try:
        _strict_claims, _probs = _read_tasks(root)
    except (OSError, ValueError) as exc:
        _strict_claims, _probs = {}, [f"协同状态无法读取：{exc}"]
    now_ts = time.time()
    _unconfirmed = len(_probs)
    # 展示用严格读取的结果：宽容读取会按 task_id 覆盖同名的活跃锁，也会漏掉
    # 两次扫描之间新写入的锁；严格读取按锁文件区分，两者都能看见。
    for c in _strict_claims.values():
        _exp = c.get("expires_at_ts")
        if _valid_ts(_exp) and now_ts < float(_exp):
            active_locks.append(c)

    print("\n" + "=" * 70)
    print("NM-Skills 当前工程与活跃任务")
    print("=" * 70)
    print(f"- 当前工程目录 : {root}")
    print(f"- 协同台账目录 : {agent_dir}")
    print(f"- 活跃独占任务 : {len(active_locks)} 个正在进行")
    if active_locks:
        print("\n[当前进行中独占任务清单]:")
        for lk in active_locks:
            rem = math.ceil((lk["expires_at_ts"] - now_ts) / 60)
            print(f"  • 任务ID: [{lk.get('task_id')}] (持有者: {lk.get('holder_id')})")
            print(f"    描述: {lk.get('task_name')}")
            print(f"    文件: {lk.get('files', [])}")
            print(f"    租约剩余: 约 {rem} 分钟 (截止: {lk.get('expires_at')})")
        if _unconfirmed:
            print("- 锁状态       : ⚠️ 另有 %d 个锁无法确认（占用状态未知）" % _unconfirmed)
    elif _unconfirmed:
        print("- 锁状态       : ⚠️ 有 %d 个锁无法确认，请核对后再开始编辑。" % _unconfirmed)
    else:
        print("- 锁状态       : ⚪ 暂无正在独占执行的任务，编辑前请先认领。")
    if _probs:
        print("[无法确认的锁]:")
        for _p in _probs:
            print("    · %s" % _p)
    print("=" * 70 + "\n")


def cmd_log(root: Path, limit: int = 15):
    if limit <= 0:
        raise ValueError("--limit 必须是正整数")
    content = _read_workspace(root, lambda agent, _locks: read_file(agent / "工作登记表.md"))

    print("\n" + "=" * 70)
    print("📜 NM-Skills 最近工程工作登记与日志")
    print("=" * 70)
    if content:
        lines = [l for l in content.splitlines() if l.strip()]
        tail_lines = lines[-limit:] if len(lines) > limit else lines
        print("\n".join(tail_lines))
    else:
        print("暂无登记记录。")
    print("=" * 70 + "\n")


def _render_board(claims, _board_problems):
    """始终根据当前锁生成视图，过期任务与无法确认的锁分别显示。"""
    now_ts = time.time()

    rows = []
    for tid, c in sorted(claims.items(), key=lambda item: os.path.normcase(item[1]["_lock_file"])):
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
            _display_expiry(_exp),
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

    return content


def refresh_board_markdown(agent_dir: Path, locks_dir: Path, *, snapshot=None):
    """仅在内容变化时更新看板，保持旧版调用方传入缓存快照的约定。"""
    claims, problems = read_task_claims_strict(locks_dir) if snapshot is None else (snapshot, [])
    content = _render_board(claims, problems)
    board_file = agent_dir / "任务认领表.md"
    originals = {}
    if _read_for_edit(board_file, originals) != content:
        original = originals[board_file]
        _replace_bytes(board_file, _encode_edit(content, original), expected=_digest(original))
    return content


def clean_stale_locks(root: Path) -> int:
    """清理超时超期的僵尸锁"""
    agent_dir, locks_dir = get_agent_paths(root)
    cleaned = 0

    with _coordination(locks_dir):
        now_ts = time.time()
        reg = agent_dir / "工作登记表.md"
        with os.scandir(locks_dir) as entries:
            targets = sorted(locks_dir / e.name for e in entries if Path(e.name).match("task_*.json"))
        for f in targets:
            try:
                _file_entry(f)
                raw = f.read_bytes()
                expected_lock = _digest(raw)
                data = strict_json_load(raw.decode("utf-8-sig"))
                if not isinstance(data, dict):
                    print("[!] 清理僵尸锁跳过（内容不是对象）：%s" % f, file=sys.stderr)
                    continue
                tid = data.get("task_id")
                if (not isinstance(tid, str) or not _task_id_ok(tid)
                        or os.path.normcase(f.name) != os.path.normcase(f"task_{tid}.json")):
                    print(f"[!] 任务编号与文件名不符，保留原文件：{f}", file=sys.stderr)
                    continue
                _raw_exp = data.get("expires_at_ts")
                if _valid_ts(_raw_exp):
                    expires_at = float(_raw_exp)
                elif "expires_at_ts" not in data and "lease_id" not in data:
                    # 仅没有租约标识和时间戳的旧锁沿用按年龄兜底的约定。
                    expires_at = f.stat().st_mtime + DEFAULT_LEASE_MINUTES * 60
                else:
                    # 损坏的有效期不能按默认 45 分钟回收，原本可能是数小时的长任务。
                    print(f"[!] 无法判断租约期限，保留任务锁：{f}", file=sys.stderr)
                    continue

                if now_ts >= expires_at:
                    holder = data.get("holder_id")
                    originals = {}
                    candidate = _ledger_lines(_read_for_edit(reg, originals))
                    changed = _update_row(candidate, holder, tid,
                                          {11: _format_expiry(expires_at), 12: "已过期"})
                    changes = {reg: _register_text(candidate)} if changed else {}
                    changes[f] = None
                    _apply_changes(changes, expected_lock=expected_lock, originals=originals)
                    cleaned += 1
                    print_text(f"[*] 已清理过期僵尸任务锁: [{tid}] (持有者: {holder})")
            except Exception as e:
                # 不能静默（2026-10-01 修）：某个锁文件解析/删除失败就一声不吭，
                # 那个锁会留在原地继续阻塞后续 Agent 的认领，而 cleaned 计数
                # 让人以为"已经清理过了"。至少要让排障的人看到是哪个文件。
                print("[!] 清理僵尸锁失败（该锁仍会阻塞后续认领）：%s  (%s: %s)"
                      % (f, type(e).__name__, e), file=sys.stderr)
        if cleaned:
            _refresh_after_commit(agent_dir, locks_dir)
    return cleaned


# ==============================================================================
# CLI 入口
# ==============================================================================

def _dispatch():
    root_parser = argparse.ArgumentParser(add_help=False)
    root_parser.add_argument("--root", default=argparse.SUPPRESS, help="工程根目录，默认当前目录")

    parser = argparse.ArgumentParser(
        description="NM-Skills 多 Agent 任务认领、租约与台账",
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
    p_claim.add_argument("--force", action="store_true", help="确认原持有者已停止后接管，换发租约")
    p_claim.add_argument("--json", action="store_true", help="只输出一份 JSON，成功时包含 lease_id")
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
    p_board = subparsers.add_parser("board", parents=[root_parser], help="查看实时任务认领看板")
    p_board.add_argument("--refresh", action="store_true",
                         help="同时更新已有工作区的任务认领表，内容相同则不写入")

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
    # CLI 只在已有工程中初始化台账。显式空路径也不能回退到当前目录。
    # Python 调用者仍可通过 get_agent_paths() 准备尚未创建的项目。
    raw_root = getattr(args, "root", None)
    try:
        if raw_root is not None and not raw_root.strip():
            raise ValueError("empty root")
        root = Path(raw_root).resolve(strict=True) if raw_root is not None else Path.cwd()
        if not root.is_dir():
            raise NotADirectoryError
    except (OSError, RuntimeError, ValueError):
        message = "请确认 --root 指向已存在、可访问的项目目录。新项目请先创建根目录。"
        if args.action == "claim" and args.json:
            print(json.dumps({"success": False, "status": "IO_ERROR", "message": message,
                              "task_id": normalize_task_id(args.task_id, args.task)}, ensure_ascii=False))
        else:
            print(f"[!] {message}", file=sys.stderr)
        sys.exit(4)

    if args.action == "claim":
        # 可选模块即使打印提示，也不能把机器可读输出打断。
        try:
            with redirect_stdout(sys.stderr) if args.json else nullcontext():
                res = claim_task_atomic(
                    root=root, task_name=args.task, client=args.client, task_id=args.task_id,
                    files=args.files, ttl_minutes=args.ttl, force=args.force,
                    lease=args.lease, quiet=args.json,
                )
        except TimeoutError as exc:
            if not args.json:
                raise
            res = {"success": False, "status": "COORDINATION_TIMEOUT",
                   "task_id": normalize_task_id(args.task_id, args.task), "message": str(exc)}
        if args.json:
            payload = dict(res)
            if res.get("success"):
                payload.pop("message", None)
            print(json.dumps(payload, ensure_ascii=False))
        elif not res.get("success"):
            print(res.get("message"))
        if not res.get("success"):
            uncertain = ("IO_ERROR", "FILE_CONFLICT_UNCONFIRMED", "COORDINATION_TIMEOUT")
            sys.exit(4 if res.get("status") in uncertain else 1)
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
        agent_dir = root / AGENT_DIR_NAME
        locks_dir = agent_dir / LOCKS_DIR_NAME
        if args.refresh and _workspace_version(root, agent_dir, locks_dir) is not None:
            with _coordination(locks_dir):
                board = refresh_board_markdown(agent_dir, locks_dir)
        else:
            board = _render_board(*_read_tasks(root))
        print(board)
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
        if not _files(args.files):
            p_check.error("--files 请至少提供一个文件名")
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
        print("✅ 检查通过：所选文件当前无占用冲突，实际占用请使用 claim。")
        sys.exit(0)

    elif args.action == "whoami":
        cmd_whoami(root=root)
        sys.exit(0)

    elif args.action == "log":
        if args.limit <= 0:
            p_log.error("--limit 必须是正整数")
        cmd_log(root=root, limit=args.limit)
        sys.exit(0)

    else:
        # 兼容旧版参数: 如果直接传 --client --task 等
        parser.print_help()


def main():
    # 自动路由器以函数方式调用，也必须和直接运行脚本一样处理错误。
    try:
        _dispatch()
    except TimeoutError as _e:
        # 排他锁等待超时不该以裸 traceback 结束：使用者看到的是几十行堆栈，
        # 而真正该知道的三件事（是谁占着、占了多久、该怎么办）已经在异常的
        # 说明里了（见 FileMutex._timeout_detail）。这里只负责把它体面地
        # 呈现出来，并用一个可判别的退出码收尾。
        print("[!] 排他锁等待超时 —— 未能进入协同临界区。", file=sys.stderr)
        print(str(_e), file=sys.stderr)
        sys.exit(4)
    except (OSError, ValueError, OverflowError) as exc:
        print(f"[!] 无法完成协同操作，请核对工作目录和台账：{exc}", file=sys.stderr)
        sys.exit(4)
    except KeyboardInterrupt:
        print("\n[!] 已中断。", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    _sibling("runtime_io").configure_cli_streams(json_output="--json" in sys.argv[1:])
    main()
