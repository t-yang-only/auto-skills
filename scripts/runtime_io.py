"""运行期文件互斥锁、追加式台账与通用诊断。"""
from __future__ import annotations

import errno
import json
import math
import os
import re
import stat
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator, Union

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def configure_cli_streams(*, json_output: bool = False) -> None:
    """只在独立 CLI 入口调用。文本遵从用户编码，JSON 标准输出始终使用 UTF-8。"""
    text_encoding = os.environ.get("PYTHONIOENCODING", "").partition(":")[0].strip() or "utf-8"
    output = "utf-8" if json_output else text_encoding
    for stream, encoding in ((sys.stdout, output), (sys.stderr, text_encoding)):
        try:
            stream.reconfigure(encoding=encoding, errors="backslashreplace")
        except Exception:
            # 嵌入式宿主的流可能只支持 write。一个流不可配置时继续尝试另一个。
            pass


def print_text(message: str, *, file=None) -> None:
    """库函数输出普通文本时保留宿主流设置，无法编码的字符改为转义文本。"""
    stream = sys.stdout if file is None else file
    try:
        print(message, file=stream)
    except UnicodeEncodeError as exc:
        encoding = getattr(stream, "encoding", None) or exc.encoding or "ascii"
        safe = str(message).encode(encoding, errors="backslashreplace").decode(encoding)
        print(safe, file=stream)


class EvolutionRootError(Exception):
    """私有目录校验只返回稳定类别，不含真实路径。"""


def process_alive(pid: int | str) -> bool | None:
    """查询锁持有者。只在确认已退出时返回 False，无法判定时返回 None。

    保留早期锁中十进制字符串 PID 的兼容性。Windows 只能查询进程句柄，
    POSIX 的零信号返回权限拒绝仍表明目标进程存在。
    """
    if isinstance(pid, str) and len(pid) <= 10 and pid.isascii() and pid.isdigit():
        pid = int(pid)
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        return None

    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.CloseHandle.restype = wintypes.BOOL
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


def is_link_stat(st: os.stat_result) -> bool:
    """供 lstat 结果使用，保留 Windows 云占位文件的普通文件语义。"""
    tag = getattr(st, "st_reparse_tag", None)
    if tag:
        return tag in (0xA000000C, 0xA0000003)
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def is_link_path(path: Path) -> bool:
    """普通路径和缺失路径返回 False，悬空链接仍算链接，其他错误上抛。"""
    try:
        return is_link_stat(path.lstat())
    except FileNotFoundError:
        return False


def validate_evolution_root(path: Path) -> Path:
    """返回直接可用的本机私有目录。只有向导核实的固定快照布局可以共享真源。

    普通目录允许尚未初始化。验证不创建目录、不读配置、不执行 Git，故可在查询、
    加锁、配置读取或首次初始化之前调用。异常只返回稳定类别，不含真实路径。
    """
    try:
        root = Path(path).absolute()
        layout = root.parent
        if os.path.normcase(layout.parent.name) == ".dist":
            if (os.path.normcase(layout.name) != "snapshot"
                    or os.path.normcase(root.name) != ".evolution"):
                raise EvolutionRootError("invalid-snapshot")
            # 与部署脚本共用布局核验。源标记必须是普通文件，源私有目录必须真实存在，
            # 快照及 .dist 本身不得是链接，私有入口必须准确指向相应源私有目录。
            try:
                if __package__:
                    from .wizard_setup import _installer_root
                else:
                    from wizard_setup import _installer_root
                source = _installer_root(layout)
            except (Exception, SystemExit):
                raise EvolutionRootError("invalid-snapshot") from None
            if source != layout.parent.parent or is_link_path(source):
                raise EvolutionRootError("invalid-snapshot")
            return source / ".evolution"
        if is_link_path(layout) or is_link_path(layout.parent):
            raise EvolutionRootError("evolution-parent-link")
        try:
            st = root.lstat()
        except FileNotFoundError:
            return root
        if is_link_stat(st):
            raise EvolutionRootError("evolution-link")
        if not stat.S_ISDIR(st.st_mode):
            raise EvolutionRootError("evolution-not-directory")
        return root
    except (OSError, RuntimeError, ValueError):
        raise EvolutionRootError("evolution-unavailable") from None


class StrictJSONDecoder(json.JSONDecoder):
    """单个读取流复用的严格解码器。每个文件或批次独立创建。"""

    def __init__(self):
        # parse_constant 处理 NaN 和 Infinity，parse_float 还要拦截 1e999 等溢出。
        super().__init__(object_pairs_hook=self._unique_keys,
                         parse_constant=self._finite_number, parse_float=self._finite_number)

    @staticmethod
    def _unique_keys(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("JSON 含重复键")
        return obj

    @staticmethod
    def _finite_number(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("JSON 含非有限数值")
        return number


def strict_json_load(raw: str | bytes) -> Any:
    """解析单个 JSON 文档，拒绝任何层级的重复键和非有限数值。"""
    return json.loads(raw, cls=StrictJSONDecoder)


def strict_tool_registry(raw: str | bytes) -> dict:
    """只校验台账整体结构。旧表可缺省 tools，单项元数据由使用方按需核验。"""
    try:
        data = strict_json_load(raw.removeprefix("\ufeff") if isinstance(raw, str) else raw)
    except RecursionError:
        raise ValueError("工具台账层级过深") from None
    if not isinstance(data, dict) or not isinstance(data.get("tools", {}), dict):
        raise ValueError("工具台账和 tools 必须是 JSON 对象")
    return data


class DuplicateYamlKeyError(ValueError):
    """同一映射中出现重复的显式键。诊断只报告位置，不回显键值。"""


def strict_yaml_load(text: str, yaml: Any) -> Any:
    """用调用方提供的 PyYAML SafeLoader 读单文档，在展开合并键之前检查重复键。

    对原始节点只遍历一次。锚点引用同一节点，合并继承来的键允许在新映射中显式改写；
    同一映射写两个 << 则应合成一个序列。空文档与安全构造语义沿用 PyYAML。
    """
    loader = yaml.SafeLoader(text)
    try:
        root = loader.get_single_node()
        if root is None:
            return None
        merge_key = object()
        visited = set()
        pending = [root]
        while pending:
            node = pending.pop()
            if node in visited:
                continue
            visited.add(node)
            if isinstance(node, yaml.nodes.SequenceNode):
                pending.extend(node.value)
            elif isinstance(node, yaml.nodes.MappingNode):
                keys = set()
                for field, value in node.value:
                    if not isinstance(field, yaml.nodes.ScalarNode):
                        raise ValueError("YAML 映射键必须是标量")
                    if field.tag == "tag:yaml.org,2002:merge":
                        key = merge_key
                    elif field.tag == "tag:yaml.org,2002:value":
                        key = field.value
                    else:
                        key = loader.construct_object(field)
                    if key in keys:
                        mark = field.start_mark
                        raise DuplicateYamlKeyError(
                            f"YAML 重复键（第 {mark.line + 1} 行，第 {mark.column + 1} 列）")
                    keys.add(key)
                    pending.append(value)
        return loader.construct_document(root)
    finally:
        loader.dispose()


def hostname() -> str:
    """主机名做文件名：只保留 [A-Za-z0-9_.-]，其余换 _，避免路径非法。"""
    try:
        import socket
        raw = socket.gethostname() or "unknown-host"
    except Exception:
        raw = "unknown-host"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw) or "unknown-host"


def event_header(event: str) -> dict[str, Any]:
    """操作日志与技能派发共享的四个有序字段。"""
    return {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "host": hostname(),
        "pid": os.getpid(),
        "event": event,
    }


_LOCK_STATE = threading.local()


def _guard_stat(guard: Path) -> os.stat_result:
    st = guard.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
            or getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise OSError("文件锁必须使用独立的普通文件")
    return st


def _open_guard(guard: Path) -> int:
    """首次创建必须排他，已存在时不加 O_CREAT，不能沿悬空链接建出新文件。"""
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        _guard_stat(guard)
    except FileNotFoundError:
        try:
            return os.open(guard, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            _guard_stat(guard)  # 并发首次使用，确认其他写者刚建立的守卫文件
    return os.open(guard, flags)


@contextmanager
def file_lock(path: Union[Path, str], timeout: float = 10.0, *,
              existing_only: bool = False) -> Iterator[bool | None]:
    """在追加或整体替换同一数据文件时共用独占锁。

    参数是数据路径。锁在同目录的固定空文件上，数据文件可安全 os.replace。
    只释放句柄，不删除锁文件，避免等待者与后到者分属不同 inode。
    默认写锁沿用原返回值 None。existing_only=True 只读等待已有守卫，
    取得时返回 True，初次检查不存在时返回 False，此时没有锁且不会创建任何文件。
    同线程允许重入，禁止只读升级成写锁。POSIX 读锁共享，Windows 读者可能串行。
    """
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("file_lock timeout must be finite and non-negative")
    target = Path(path)
    guard = target.with_name("." + target.name + ".autoskills.guard")
    if not existing_only and not guard.parent.is_dir():
        # Windows 在目录刚出现时可能对同一路径给出带或不带扩展前缀的拼写。
        # 先建目录，再确定本线程用于重入的名称。只读查询仍不创建目录。
        guard.parent.mkdir(parents=True, exist_ok=True)
    canonical = os.path.join(os.path.realpath(guard.parent), guard.name)
    key = (os.getpid(), os.path.normcase(canonical))
    if not hasattr(_LOCK_STATE, "owned"):
        _LOCK_STATE.owned = {}
    owned = _LOCK_STATE.owned
    if owned and key not in owned:
        # Extended Windows paths and case-preserving filesystems can spell the
        # same existing guard differently. Only reuse a proven file identity
        # held in this process. Recheck the directory entry below as usual.
        try:
            alias = _guard_stat(guard)
        except FileNotFoundError:
            pass
        else:
            if alias.st_ino:
                for other, (held, _) in owned.items():
                    if other[0] == key[0] and os.path.samestat(held, alias):
                        key = other
                        break
    if key in owned:
        previous, read_only = owned[key]
        if read_only and not existing_only:
            raise OSError("只读锁不能升级为写锁")
        if not os.path.samestat(previous, _guard_stat(guard)):
            raise OSError("持锁期间文件锁被替换")
        yield True if existing_only else None
        return

    before = None
    if existing_only:
        try:
            before = _guard_stat(guard)
        except FileNotFoundError:
            pass
        if before is None:
            yield False
            return
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(guard, flags)
        except FileNotFoundError as exc:
            raise OSError("打开期间文件锁已消失") from exc
    else:
        fd = _open_guard(guard)

    # Windows 只锁第一个字节，空文件也允许锁定 EOF 之外的区间。
    # POSIX 的 flock 和 Windows 的 locking 都随句柄关闭或进程退出释放。
    try:
        if before is not None and not os.path.samestat(before, os.fstat(fd)):
            raise OSError("打开期间文件锁被替换")
        deadline = time.monotonic() + timeout
        delay = 0.001
        while True:
            try:
                if os.name == "nt":
                    msvcrt.locking(fd, msvcrt.LK_NBRLCK if existing_only else msvcrt.LK_NBLCK, 1)
                else:
                    mode = fcntl.LOCK_SH if existing_only else fcntl.LOCK_EX
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"等待文件锁超时（{timeout:g} 秒）：{target.name}") from exc
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, 0.05)
        # 在真正获得锁之后核对句柄与目录入口，避免等待期间守卫被外部替换。
        held = os.fstat(fd)
        if not os.path.samestat(held, _guard_stat(guard)):
            raise OSError("等待期间文件锁被替换")
        owned[key] = (held, existing_only)
        try:
            yield True if existing_only else None
        finally:
            del owned[key]
    finally:
        os.close(fd)


@lru_cache(maxsize=1)
def _exclusive_rename():
    """Resolve a native no-replace rename only when first publishing a new file."""
    if sys.platform not in ("linux", "darwin"):
        return None
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "linux":
            move = libc.renameat2
            move.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        else:
            move = libc.renamex_np
            move.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        move.restype = ctypes.c_int
    except (AttributeError, ImportError, OSError):
        return None
    return move


def publish_new_file(source: Union[Path, str], target: Union[Path, str]) -> None:
    """Publish a completed temporary file without replacing a concurrent edit.

    Both paths must be on the same filesystem. The caller owns the temporary
    name and cleans it up on failure. Never fall back to an overwriting rename.
    """
    if os.name == "nt":
        os.rename(source, target)
        return
    move = _exclusive_rename()
    if move is not None:
        import ctypes
        src, dst = os.fsencode(source), os.fsencode(target)
        if b"\0" in src or b"\0" in dst:
            raise ValueError("路径含无效字符")
        # Avoid a two-link interval. A stopped writer would otherwise leave
        # an entry that subsequent independent-file checks must reject.
        if sys.platform == "linux":
            rc = move(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
        else:
            rc = move(src, dst, 4)  # Darwin RENAME_EXCL
        if rc == 0:
            return
        code = ctypes.get_errno()
        if code not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise OSError(code, os.strerror(code))
    # Older kernels and filesystems may support only an exclusive link.
    os.link(source, target)
    os.unlink(source)


def _independent_file_stat(path: Path) -> os.stat_result:
    st = path.lstat()
    if is_link_stat(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise OSError("必须使用独立的普通文件")
    return st


def _plain_directory(path: Path) -> os.stat_result | None:
    """目录可尚未初始化。先检查原始入口，禁止解析链接后把目标当成本机目录。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if is_link_stat(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError("需要普通目录")
    return info


def checked_isolation_state(iso: Path) -> Path:
    """只读验证 SQLite 隔离库和相邻状态目录。不能用错误的隔离设置回退到默认库。"""
    iso = Path(iso)
    if not iso.is_absolute() or not iso.name or ".." in iso.parts:
        raise ValueError("隔离库需要明确的绝对文件路径")
    state = iso.parent / "state"
    if iso == state:
        raise ValueError("隔离库与状态目录重名")
    _plain_directory(iso.parent)
    try:
        _independent_file_stat(iso)
    except FileNotFoundError:
        pass
    _plain_directory(state)
    return state


def checked_jsonl_opener(name: str, flags: int) -> int:
    """供 open(opener=...) 读取或追加。只核验末段文件，调用方负责目录边界。"""
    if flags & os.O_TRUNC:
        raise OSError("不能截断已有账本")
    path = Path(name)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        before = _independent_file_stat(path)
    except FileNotFoundError:
        if not flags & os.O_CREAT:
            raise
        before = None
        flags |= os.O_EXCL  # 只允许首次创建，避免在悬空链接指向的位置建文件。
    else:
        if flags & os.O_EXCL:
            raise FileExistsError("账本已存在")
        flags &= ~os.O_CREAT
    fd = None
    try:
        fd = os.open(path, flags, 0o600)
        held = os.fstat(fd)
        if ((before is not None and not os.path.samestat(before, held))
                or not os.path.samestat(_independent_file_stat(path), held)):
            raise OSError("打开期间账本被替换")
        return fd
    except BaseException as exc:
        if fd is not None:
            os.close(fd)
        if isinstance(exc, FileNotFoundError):
            # 首次检查时文件确实存在，不能向读取方谎报为全新的空账本。
            raise OSError("打开期间账本已变化") from exc
        raise


def append_jsonl(path: Path, entry: dict[str, Any]) -> bool:
    """先序列化和编码，再在独占锁内打开并追加。Windows 的单次 write 仍可能覆盖别的行。"""
    try:
        line = (json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        path = Path(path)
        try:
            _independent_file_stat(path)
        except FileNotFoundError:
            pass
        with file_lock(path):
            with open(path, "a+b", opener=checked_jsonl_opener) as stream:
                # 旧文件可能缺最后一个换行。只追加分隔符，原始尾行及其字节完整保留。
                if stream.seek(0, os.SEEK_END):
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        line = b"\n" + line
                return stream.write(line) == len(line)
    except Exception:
        return False


def masked_display(value: str, *, empty: str, edge: int, separator: str) -> str:
    """仅供短字段展示。长度不超过八时全遮盖；长值两端最多各露四位。"""
    if not value:
        return empty
    if len(value) <= 8 or not 1 <= edge <= 4:
        return "***"
    return f"{value[:edge]}{separator}{value[-edge:]}"


_RUNTIME_ROOT = Path(__file__).resolve().parent.parent


def _db_log_directory(directory: Callable[[], Path] | None) -> Path:
    if directory is not None:
        folder = Path(directory())
    else:
        # 路由、名册和目录模块也可能独立报告错误。不能要求 DB 驱动已成功导入。
        raw = (os.environ.get("AUTO_SKILLS_DB_ISOLATE") or "").strip()
        if raw:
            return checked_isolation_state(Path(raw))
        folder = _RUNTIME_ROOT / ".evolution"
    if not folder.is_absolute() or ".." in folder.parts:
        raise ValueError("日志目录需要明确的绝对路径")
    if os.path.normcase(folder.name) == ".evolution":
        return validate_evolution_root(folder)
    return folder


def log_db_error(where: str, exc: BaseException, directory: Callable[[], Path] | None = None) -> None:
    """保留调用方的日志位置和格式。日志本身不可写时只向 stderr 报告异常类型。"""
    try:
        line = (f"{datetime.now().isoformat(timespec='seconds')} [{where}] "
                f"{type(exc).__name__}: {exc}\n")
        log_dir = _db_log_directory(directory)
        _plain_directory(log_dir.parent)
        before = _plain_directory(log_dir)
        if before is None:
            log_dir.mkdir(parents=True, exist_ok=True)
            before = _plain_directory(log_dir)
        path = log_dir / "db_sync_errors.log"
        try:
            _independent_file_stat(path)
        except FileNotFoundError:
            pass
        # 日志属于辅助诊断，不让等待日志锁长时间拖住原调用。
        with file_lock(path, timeout=0.25):
            current = _plain_directory(log_dir)
            if current is None or before is None or not os.path.samestat(before, current):
                raise OSError("日志目录发生变化")
            with open(path, "a", encoding="utf-8", opener=checked_jsonl_opener) as stream:
                stream.write(line)
    except Exception as error:
        try:
            print(f"[WARN] 无法写入落库错误日志（{type(error).__name__}）。", file=sys.stderr)
        except Exception:
            # 无可用的诊断通道时，不能让日志异常覆盖原始错误。
            return


def note_optional_failure(step: str, exc: BaseException | None = None) -> None:
    """可选能力的**真实失败**：只在 stderr 留一行，绝不抛、绝不动 stdout。

    与「正常跳过」（功能没启用 / 被隔离 / 撞锁）严格区分：跳过不调用这里。
    调用点必须是「已经确认这是异常」的位置，这样既不会把跳过当故障，
    也不会让异常在内层被 return False 吞掉之后彻底消失。
    """
    try:
        detail = f": {type(exc).__name__}" if exc is not None else ""
        sys.stderr.write(f"[可选能力失败] {step}{detail}\n")
        sys.stderr.flush()
    except Exception:
        return
