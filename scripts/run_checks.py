#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从受信任的 auto-skills 源码运行离线回归。只读源目录，每套测试独享临时副本。

仅供检查本项目的代码。测试脚本会在本机执行，这些隔离措施不替代操作系统沙箱。
配置使用 config.example.yaml 生成，永远不测用户正在使用的配置和部署。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 用户选择的安装根可经 Windows junction 或 POSIX 软链接进入。
# 只把这一层规范化；scripts、tools、配置范本和显式日志目录仍逐层 lstat。
ROOT = Path(os.path.abspath(__file__)).parent.parent.resolve(strict=True)
QUICK = ("db_disabled", "failover", "knowledge_entries", "runtime_helpers",
         "skill_usage", "storage_integrity", "untrusted_text", "vector_store", "run_checks")
GIT_SUITES = {"auto_sync_lock", "deploy_guards", "doc_tree_guards", "private_repo",
              "private_sync_policy", "project_registry", "registry"}
PUBLIC_FILES = {".gitattributes", ".gitignore", "aoci.code.txt", "aoci.meta.txt",
                "aoci.txt", "LICENSE", "README.md", "SKILL.md", "requirements.txt"}
PUBLIC_DIRS = {"scripts", "tools", "config", "assets", "references", "template"}
SKIP_DIRS = {".git", ".dist", ".evolution", "__pycache__", ".pytest_cache",
             ".venv", "node_modules", "agent_word", "secrets"}
TOOL_SUFFIXES = {".py", ".md", ".sh", ".bash", ".ps1", ".mjs", ".cjs", ".js",
                 ".svg", ".png", ".html", ".ipynb", ".demo"}
# 大量工具附件仅在核对文档树、工具脚本、分发内容时需要。
FULL_TOOLS = {"registry", "doc_tree_guards", "onboarder_gate", "private_repo"}
DISCOVERY_SELFTEST = "discovery_fallback_selftest"
ISOLATION_SELFTEST = "isolation_selftest"
SELFTEST_SOURCES = {DISCOVERY_SELFTEST: "discovery_fallback", ISOLATION_SELFTEST: "isolation"}
SUITE_FILE = re.compile(r"_test_([A-Za-z0-9_]+)\.py\Z")
TIMEOUT_SECONDS = 900

# 只在临时解释器生效。额外拦截 DNS、建连、发包，Git 自身另有限制为文件协议。
_NETWORK_GUARD = """import sys
def _offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname',
                 'socket.gethostbyaddr', 'socket.getnameinfo', 'socket.sendto',
                 'socket.sendmsg', 'http.client.connect'):
        raise PermissionError('offline test')
sys.addaudithook(_offline)
offline_checks_ready = True
"""
_ENTRY = """import os, runpy, sitecustomize, sys
if not getattr(sitecustomize, "offline_checks_ready", False):
    raise RuntimeError("offline guard unavailable")
sys.argv.pop(0)
sys.path[0] = os.path.dirname(os.path.abspath(sys.argv[0]))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class CheckError(Exception):
    """错误只传递固定诊断码，避免把子进程输出或本机路径回显到共享终端。"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CheckError("invalid_arguments")


def _plain(path: Path, *, directory: bool = False) -> os.stat_result:
    st = path.lstat()
    if (stat.S_ISLNK(st.st_mode)
            or getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise CheckError("unsafe_link")
    if directory:
        if not stat.S_ISDIR(st.st_mode):
            raise CheckError("not_a_directory")
    elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise CheckError("unsafe_file")
    return st


def _check_directory(path: Path, create: bool = False) -> None:
    for part in (*reversed(path.parents), path):
        if create and not os.path.lexists(part):
            part.mkdir(mode=0o700, exist_ok=True)
        _plain(part, directory=True)


def _read_source(path: Path) -> bytes:
    before = _plain(path)
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise CheckError("source_changed")
        return stream.read()


def _isolation_entry(source: bytes) -> bool:
    """旧辅助库不一定带独立入口。只识别有调用的 __main__ 分支，不执行被检查代码。"""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        raise CheckError("invalid_isolation_module") from None
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
                and isinstance(test.left, ast.Name) and test.left.id == "__name__"
                and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value == "__main__"
                and any(isinstance(child, ast.Call) for stmt in node.body for child in ast.walk(stmt))):
            return True
    return False


def discover(root: Path) -> list[str]:
    """只列出可直接运行的测试，辅助模块不算独立套件。"""
    scripts = root / "scripts"
    _check_directory(scripts)
    names = []
    for entry in scripts.iterdir():
        match = SUITE_FILE.fullmatch(entry.name)
        if match is None:
            continue
        name = match[1]
        if name in SELFTEST_SOURCES:
            raise CheckError("duplicate_suite")
        if name == "isolation":
            if _isolation_entry(_read_source(entry)):
                names.append(ISOLATION_SELFTEST)
        else:
            _plain(entry)
            names.append(name)
    if "discovery_fallback" in names:
        names.append(DISCOVERY_SELFTEST)
    return sorted(names)


def _include(rel: Path) -> bool:
    if len(rel.parts) == 1:
        return rel.name in PUBLIC_FILES
    kind = rel.parts[0]
    if kind == "config":
        return len(rel.parts) == 2 and rel.name in {"config.example.yaml", "db.password.example"}
    if kind == "scripts":
        return len(rel.parts) == 2 and rel.suffix == ".py"
    if kind == "tools":
        if rel.name.startswith(".") and rel.name != ".gitignore":
            return False
        return (rel == Path("tools/registry.json") or rel.suffix.lower() in TOOL_SUFFIXES
                or rel.name in ("LICENSE", "LICENSE.txt", "NOTICE.txt", ".gitignore")
                or (rel.name == "openai.yaml" and rel.parent.name == "agents")
                or (not rel.suffix and "scripts" in rel.parts))
    return kind in {"assets", "references", "template"} and rel.suffix.lower() in {".md", ".svg", ".png", ".webp"}


def snapshot(root: Path) -> dict[Path, bytes]:
    """一次性采集公开文件。忽略运行期私有目录，绝不借助有未提交改动的 Git 索引。"""
    files = {}
    _check_directory(root)

    def walk(directory):
        for path in directory.iterdir():
            name = path.name
            if directory == root and name not in PUBLIC_FILES | PUBLIC_DIRS:
                continue
            if name.lower() in SKIP_DIRS or (directory == root / "config"
                                            and name not in {"config.example.yaml", "db.password.example"}):
                continue
            rel = path.relative_to(root)
            st = path.lstat()
            if stat.S_ISDIR(st.st_mode):
                _plain(path, directory=True)
                if directory != root / "scripts" and not name.startswith("."):
                    walk(path)
            elif _include(rel):
                files[rel] = _read_source(path)
            elif stat.S_ISLNK(st.st_mode):
                raise CheckError("unsafe_link")

    walk(root)
    example = Path("config/config.example.yaml")
    if example not in files:
        raise CheckError("missing_config_example")
    files[Path("config/config.yaml")] = files[example]
    return files


def _supports_offline(source: bytes) -> bool:
    """旧版本的 failover 会直接访问外部数据库，不能仅凭源码注释里出现 --offline 放行。"""
    tree = ast.parse(source)
    return (any(isinstance(n, ast.FunctionDef) and n.name == "run_offline" for n in tree.body)
            and any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "add_argument" and any(
                        isinstance(a, ast.Constant) and a.value == "--offline" for a in n.args)
                    for n in ast.walk(tree)))


def _environment(folder: Path) -> dict[str, str]:
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE",
               "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "OS", "LANG",
               "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    home, tmp, guard = folder / "home", folder / "tmp", folder / "guard"
    for directory in (home, tmp, guard):
        directory.mkdir()
    (guard / "sitecustomize.py").write_text(_NETWORK_GUARD, encoding="utf-8")
    # 支持显式加入的依赖目录，不继承指向其他源码副本、当前工作目录等的搜索路径。
    extras = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
              if Path(p).is_absolute() and Path(p).name.lower() in {"site-packages", "dist-packages"}]
    env.update(
        HOME=str(home), USERPROFILE=str(home), HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):],
        USER="offline", USERNAME="offline", COMPUTERNAME="offline",
        APPDATA=str(home / "AppData/Roaming"), LOCALAPPDATA=str(home / "AppData/Local"),
        XDG_CONFIG_HOME=str(home / ".config"), TMP=str(tmp), TEMP=str(tmp), TMPDIR=str(tmp),
        PYTHONPATH=os.pathsep.join([str(guard), *extras]), PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1",
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
        GIT_CEILING_DIRECTORIES=str(folder), GIT_ALLOW_PROTOCOL="file", GIT_OPTIONAL_LOCKS="0",
        GIT_AUTHOR_NAME="Test User", GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_NAME="Test User", GIT_COMMITTER_EMAIL="test@example.invalid",
        AUTO_SKILLS_SYNC_DISABLE="1", AUTO_SKILLS_DB_ISOLATE=str(tmp / "offline.sqlite"),
        AUTO_SKILLS_REGISTRY_DIR=str(tmp / "registry"), AUTO_SKILLS_STATS_DIR=str(tmp / "stats"),
        AUTO_SKILLS_JOURNAL_DIR=str(tmp / "journal"),
        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="",
    )
    return env


def _fixtures(folder: Path, files: dict[Path, bytes], name: str) -> tuple[Path, dict[str, str]]:
    env = _environment(folder)
    root = folder / "repo"
    root.mkdir()
    made = {root}
    for rel, data in files.items():
        # 同级套件也会提供测试夹具，所有 scripts/*.py 必须完整保留。
        if rel.parts[0] == "tools" and name not in FULL_TOOLS:
            if not (rel.name in {"SKILL.md", "registry.json"} or rel.suffix == ".py"):
                continue
        dest = root / rel
        if dest.parent not in made:
            dest.parent.mkdir(parents=True, exist_ok=True)
            made.add(dest.parent)
        dest.write_bytes(data)

    evo = root / ".evolution"
    for d in ("custom_skills", "secrets", "profile", "registry"):
        (evo / d).mkdir(parents=True)
    (evo / "README.md").write_text("Offline test fixture\n", encoding="utf-8")
    (evo / "db_health.json").write_text("{}\n", encoding="utf-8")
    (evo / "config.yaml").write_text("is_configured: true\ndatabase:\n  enabled: false\n", encoding="utf-8")

    if name == "private_repo":
        for doc in ("PROJECT.md", "TIMELINE.md"):
            (evo / doc).write_text("Test fixture for " + doc, encoding="utf-8")
    if name == "registry":
        # 文档树测试用本地 Git 索引核对跟踪文件，部署测试自行建立独立私有仓。
        for cmd in (["init", "-q", "-b", "main"], ["add", "--", "config", "template"]):
            subprocess.run(["git", *cmd], cwd=root, env=env, check=True, timeout=30,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return root, env


def _status(rc: int, output: bytes) -> tuple[int, str]:
    if rc not in (0, 3):
        return 1, "suite_failed"
    # unittest 在存在 skip 时可能仍返回 0。同一套中有失败时优先报告失败。
    if rc == 3 or re.search(rb"(?m)^\s*(?:OK \(.*skipped=[1-9]|\[SKIP\]|SKIP:)", output):
        if re.search(rb"(?m)^\s*(?:\[FAIL\](?:\s|$)|FAIL: |ERROR: test_|FAILED \()", output):
            return 1, "suite_failed"
        return 3, "suite_skipped" if rc == 3 else "partial"
    return 0, "passed"


_HINTS = {
    "git_runtime_denied": "Git 的子进程被系统拒绝。请在同一解释器环境检查本地 Git 克隆和推送权限。",
    "symlink_unavailable": "当前环境无法创建符号链接。请在支持文件链接的环境中复查未执行的分支。",
    "snapshot_busy": "请将终端和编辑器的工作目录切回源码目录，关闭占用快照的程序，核对写入权限。",
}


def _hints(data: bytes) -> list[str]:
    """Only report observed conditions. Never copy fixture paths or arbitrary output into summaries."""
    found = []
    if (b"[git_runtime_denied]" in data
            or (b"NtCreateDirectoryObject(" in data and b"0xc0000022" in data.lower())):
        found.append("git_runtime_denied")
    if b"WinError 1314" in data or any(
        (b"[SKIP]" in line and (b"symlink" in line.lower() or "符号链接".encode() in line))
        or "符号链接".encode() in line.partition(b"... skipped ")[2]
        for line in data.splitlines()
    ):
        found.append("symlink_unavailable")
    if any(b"PermissionError" in line and "切回源码目录".encode() in line and b"[OK]" not in line
           for line in data.splitlines()):
        found.append("snapshot_busy")
    return found


def _save_log(folder: Path, name: str, data: bytes) -> str:
    _check_directory(folder, create=True)
    fd, path = tempfile.mkstemp(prefix=name + "-", suffix=".log", dir=folder)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
    return Path(path).name


def run_unittest_part(module, arguments: list[str]) -> int:
    """Called only from an isolated, explicitly partitionable unittest suite."""
    import hashlib
    import unittest

    def members(suite):
        for entry in suite:
            if isinstance(entry, unittest.TestSuite):
                yield from members(entry)
            else:
                yield entry

    index, count = map(int, arguments)
    if count not in (2, 3) or not 0 <= index < count:
        return 1
    tests = list(members(unittest.defaultTestLoader.loadTestsFromModule(module)))
    names = [case.id() for case in tests]
    if not names or len(set(names)) != len(names):
        return 1
    # Stride over the same ordered collection in each child. Verify the
    # collection across children as well as the actual number run locally.
    digest = hashlib.sha256(json.dumps(names).encode("utf-8")).hexdigest()
    chosen = tests[index::count]
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(chosen))
    if not result.wasSuccessful() or result.testsRun != len(chosen):
        return 1
    print(f"CHECKS_PART {index}/{count} {len(names)} {result.testsRun} {digest}", flush=True)
    return 0


def _part_proof(data: bytes, part: tuple[int, int]):
    index, count = part
    pattern = rb"(?m)^CHECKS_PART (\d)/(\d) (\d{1,8}) (\d{1,8}) ([a-f0-9]{64})\r?$"
    rows = re.findall(pattern, data)
    if len(rows) == 1:
        i, n, total, ran, digest = rows[0]
        size = int(total)
        if ((int(i), int(n)) == part and size
                and int(ran) == len(range(index, size, count))):
            return size, digest
    return None


def run_one(name: str, files: dict[Path, bytes], log_dir: Path | None,
            part: tuple[int, int] | None = None) -> dict:
    start = time.perf_counter()
    module = SELFTEST_SOURCES.get(name, name)
    script = Path("scripts") / f"_test_{module}.py"
    data = b""
    rc = None
    try:
        if name == "failover" and not _supports_offline(files[script]):
            code, reason = 3, "offline_mode_unavailable"
        elif name == DISCOVERY_SELFTEST and not any(
                isinstance(n, ast.FunctionDef) and n.name == "run_selftest"
                for n in ast.parse(files[script]).body):
            code, reason = 3, "selftest_unavailable"
        elif name == ISOLATION_SELFTEST and not _isolation_entry(files[script]):
            code, reason = 3, "selftest_unavailable"
        elif name in GIT_SUITES and not shutil.which("git"):
            code, reason = 3, "git_unavailable"
        else:
            with tempfile.TemporaryDirectory(prefix="as-") as folder:
                root, env = _fixtures(Path(folder), files, name)
                cmd = [sys.executable, "-B", "-X", "utf8", "-c", _ENTRY, str(script)]
                if part is not None:
                    cmd += ["--offline-part", str(part[0]), str(part[1])]
                elif name == "failover":
                    cmd.append("--offline")
                elif name == DISCOVERY_SELFTEST:
                    cmd.append("--selftest")
                done = subprocess.run(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      timeout=TIMEOUT_SECONDS)
                rc, data = done.returncode, done.stdout
                code, reason = _status(rc, data)
    except subprocess.TimeoutExpired as exc:
        code, reason, data = 1, "timeout", exc.stdout or b""
    except Exception as exc:
        code, reason = 1, "fixture_error:" + type(exc).__name__
    result = {"suite": name, "exit_code": code, "child_code": rc,
              "reason": reason, "seconds": round(time.perf_counter() - start, 3)}
    if part is not None:
        result["_start"] = start
        result["_end"] = time.perf_counter()
        result["_proof"] = _part_proof(data, part)
        if code != 1 and not result["_proof"]:
            result["exit_code"] = code = 1
            result["reason"] = reason = "part_incomplete"
    if code and (hints := _hints(data)):
        result["hints"] = hints
    if code and log_dir is not None:
        try:
            result["log"] = _save_log(log_dir, name, data or (reason + "\n").encode("utf-8"))
        except (OSError, CheckError):
            result["exit_code"], result["reason"] = 1, "log_unavailable"
    return result


def _combine(rows: list[dict]) -> dict:
    if len(rows) == 1:
        return rows[0]
    # A failure takes priority over a skip, even if it was submitted later.
    first = min(rows, key=lambda row: (1, 3, 0).index(row["exit_code"]))
    result = {k: v for k, v in first.items() if not k.startswith("_")}
    result["parts"] = len(rows)
    result["seconds"] = round(max(r["_end"] for r in rows) - min(r["_start"] for r in rows), 3)
    receipts = {r["_proof"] for r in rows}
    if len(receipts) == 1 and None not in receipts:
        result["cases"] = next(iter(receipts))[0]
    elif result["exit_code"] != 1:
        result.update(exit_code=1, reason="part_incomplete")
    if hints := sorted({hint for row in rows for hint in row.get("hints", [])}):
        result["hints"] = hints
    if logs := [r["log"] for r in rows if "log" in r]:
        result["logs"] = logs
    return result


def _select(args, available: list[str]) -> list[str]:
    if args.suite:
        if any(name not in available for name in args.suite):
            raise CheckError("unknown_suite")
        return list(dict.fromkeys(args.suite))
    if args.quick:
        return [name for name in QUICK if name in available]
    return available


def _submission_order(names: list[str], args) -> list[str]:
    """完整并行回归提前启动较慢的 Git、路由和文档套件，结果仍按原顺序呈现。"""
    if args.jobs == 1 or args.quick or args.suite:
        return names
    first = ("private_sync_policy", "auto_sync_lock", "router_routes", "doc_tree_guards",
             "project_registry", "cli_smoke", "runtime_helpers")
    return sorted(names, key=lambda name: first.index(name) if name in first else len(first))


def _summary(results: list[dict], jobs: int, seconds: float) -> dict:
    counts = [sum(r["exit_code"] == code for r in results) for code in (0, 1, 3)]
    passed, failed, skipped = counts
    code = 1 if failed else (3 if skipped or not results else 0)
    return {"exit_code": code, "jobs": jobs, "total": len(results), "passed": passed,
            "failed": failed, "skipped": skipped, "seconds": round(seconds, 3),
            "results": results}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    ap = Parser(description="只在隔离副本中运行受信任的 auto-skills 离线测试。"
                           "退出码 0 全部通过，1 失败，3 有跳过或未执行。", allow_abbrev=False)
    ap.add_argument("--list", action="store_true", help="只列出可运行的套件名称")
    select = ap.add_mutually_exclusive_group()
    select.add_argument("--suite", action="append", metavar="NAME", help="指定套件名，可重复使用")
    select.add_argument("--quick", action="store_true", help="快速检查关键功能，套件名可用 --quick --list 查看")
    ap.add_argument("--jobs", type=int, choices=(1, 2, 3), default=1, help="同时运行的测试进程数，默认 1。私有库套件支持分组运行")
    ap.add_argument("--json", action="store_true", help="输出机器可读摘要")
    ap.add_argument("--log-dir", type=Path, help="仅为失败或跳过的套件保留本地日志，默认自动清理")
    try:
        args = ap.parse_args(argv)
        names = _select(args, discover(ROOT))
        if args.list:
            if args.json:
                print(json.dumps({"suites": names}, ensure_ascii=False))
            else:
                print("\n".join(names))
            return 0
        start = time.perf_counter()
        files = snapshot(ROOT) if names else {}
        log_dir = Path(os.path.abspath(args.log_dir)) if args.log_dir else None
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            pending = {}
            for name in _submission_order(names, args):
                if (args.jobs > 1 and name == "private_sync_policy" and shutil.which("git")
                        and b"from run_checks import run_unittest_part" in files.get(
                            Path("scripts/_test_private_sync_policy.py"), b"")):
                    pending[name] = [pool.submit(run_one, name, files, log_dir, (i, args.jobs))
                                     for i in range(args.jobs)]
                else:
                    pending[name] = [pool.submit(run_one, name, files, log_dir)]
            results = [_combine([job.result() for job in pending[name]]) for name in names]
        report = _summary(results, args.jobs, time.perf_counter() - start)
    except (CheckError, OSError) as exc:
        reason = str(exc) if isinstance(exc, CheckError) else type(exc).__name__
        if "--json" in argv:
            print(json.dumps({"exit_code": 1, "reason": reason}))
        else:
            print(f"[ERROR] {reason}。请用 --help 查看用法，--list 查看套件名。", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        for item in results:
            label = {0: "PASS", 1: "FAIL", 3: "SKIP"}[item["exit_code"]]
            extra = "" if not item["exit_code"] else " " + item["reason"]
            if "cases" in item:
                extra += f" {item['parts']} 组，共 {item['cases']} 项"
            if "logs" in item:
                extra += " " + " ".join(item["logs"])
            elif "log" in item:
                extra += " " + item["log"]
            print(f"[{label}] {item['suite']} {item['seconds']:.2f}s{extra}")
        for hint in sorted({h for row in results for h in row.get("hints", [])}):
            print(f"[{hint}] {_HINTS[hint]}")
        print(f"共 {report['total']} 套，通过 {report['passed']}，失败 {report['failed']}，"
              f"跳过 {report['skipped']}，耗时 {report['seconds']:.2f} 秒")
    return report["exit_code"]


if __name__ == "__main__":
    # 验收入口要能独立运行，不能要求被检查的 runtime_io 已可导入。
    _text = os.environ.get("PYTHONIOENCODING", "").partition(":")[0].strip() or "utf-8"
    for _stream, _codec in ((sys.stdout, "utf-8" if "--json" in sys.argv[1:] else _text),
                            (sys.stderr, _text)):
        try:
            _stream.reconfigure(encoding=_codec, errors="backslashreplace")
        except Exception:
            pass
    sys.exit(main())
