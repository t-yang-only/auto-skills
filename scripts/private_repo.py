# -*- coding: utf-8 -*-
"""私有库（skills-private）：项目说明 + 工作主线 + 首次使用提醒。

三件事，缺一不可：

1. **PROJECT.md** —— 这个项目是什么、能干什么。执行本 skill 的 agent 先读它，
   不必翻 SKILL.md 全文也能知道该调用哪些能力、边界在哪。
2. **TIMELINE.md** —— 某个时间点做了什么工作。日期取自三条来源的**并集**：
   `daily/<YYYY-MM-DD>.md`（人/agent 写的工作日志）+ `journal/v1/ops-*.jsonl`（操作流水，
   全主机）+ `stats/skill-usage-*.jsonl`（技能调用账本，全主机）。只按 daily 枚举会漏掉
   「当天只跑了活、没写日志」的日子，而那种日子恰恰是最需要能被回看的。
   **不要手改**（下次生成会覆盖）。
3. **首次使用提醒** —— 私有库是可选能力：没有它时提醒一次（同机同一天只提醒一次），
   用户明确同意才建（`init --yes`），不同意就完全不启用，其余功能照常。

安全边界（每条都有对应判据）：

* `init` 只有在显式 `--yes` 且 `--dry-run` 关闭时才真正动磁盘/联网；`--dry-run` **一个字节都不写**。
* 建立顺序是「先写文件 → 首次提交 → 再建远端 → 再推送」：`gh repo create --push` 在
  0 提交的空仓上必失败（实测 `--push enabled but no commits found`），先建远端等于把
  「同意后自动建立」这条路整条堵死。
* 每个 git 动作都看返回码：`add`/`commit`/`push` 任何一步失败都要如实报出来，
  不许出现「文件没提交上去，却回 created+pushed」。
* 生成物走 `agent_memory._landing()`：它拦软链、拦硬链（NTFS 上无管理员也能建）、
  拦跨轨与层外落点，所以 `PROJECT.md`/`TIMELINE.md` 不可能被预置链接改道到层外。
* 提醒的限频状态**不放在私有库里**（否则会被同步到别的机器，且新机器建库时会被当越界文件提交）：
  落在本机的 `%LOCALAPPDATA%/auto-skills/private-repo-notice-<host>`。
"""
from __future__ import annotations

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import (StrictJSONDecoder, checked_jsonl_opener, configure_cli_streams,
                              note_optional_failure, publish_new_file)
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path and not any(
            _os.path.normcase(_os.path.abspath(p)) == _os.path.normcase(_here)
            for p in _sys.path if isinstance(p, str)):
        _sys.path.insert(0, _here)
    from runtime_io import (StrictJSONDecoder, checked_jsonl_opener, configure_cli_streams,
                              note_optional_failure, publish_new_file)

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

if __package__:
    from . import agent_memory as am
    from . import private_sync_policy as policy
    from .op_journal import is_summary_record
else:
    import agent_memory as am
    import private_sync_policy as policy
    from op_journal import is_summary_record

DEFAULT_REPO_NAME = "skills-private"
NOTICE_STATE = ".private-repo-notice"
# 入口文档位于私有库根目录。生成可同步时间线时按本机开关省略未启用的数据源。
PROJECT_REL = "PROJECT.md"
TIMELINE_REL = "TIMELINE.md"
_REBUILD_HINT = ("已有入口和用户选择保留。请先备份手动编辑，再按需运行 python scripts/private_repo.py project "
                 "或 python scripts/private_repo.py timeline --for-sync。重建仅写本机文件，"
                 "请另运行 python scripts/sync_evolution.py --plan 核对入库结果。")
# 旧版把两份文档放在 memory/ 里；路径相对**记忆层根**（以前写成 memory/PROJECT.md，
# 结果拼成 memory/memory/PROJECT.md，一个都没删掉——实测踩过）。
LEGACY_RELS = ("PROJECT.md", "TIMELINE.md")
GIT_TIMEOUT = 90
# 明细小节只展开最近这些天。再往前只保留表格行（日期 + 首条 + 条数 + 派发次数）：
# 条目补全后一天能有几十条、60 天就是上百 KB，全部展开会让「读一下时间线」变成
# 读一份几百 KB 的文档；表格仍能回答「那天做过什么」，要细节就去 daily/<日期>.md。
_DETAIL_DAYS = 10
# 最近一次生成失败的原因（init 据此给出准确的 reason，而不是一律 unsafe-target）
_LAST_ERROR = ""
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ROUTE_LABEL = re.compile(r"\w[\w.-]{0,127}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 与 sync_evolution 同一口径：任一隔离变量生效就说明是测试/临时环境，不许产生真实副作用。
# `AUTO_SKILLS_NOTICE_STATE` 不在其中——它是「显式指定状态文件」的测试入口，
# 指定了就按指定路径跑（否则「提醒」这条路径在任何隔离环境里都测不到）。
def _notice_state_env() -> str:
    """显式指定的提醒状态文件路径。

    必须 strip：写成 `"   "` 时 `os.environ.get(...)` 是真值，会跳过隔离判断，
    然后 notice_state_path() 又把它 strip 成空、回落写入真实用户目录——测试就会
    在用户的 %LOCALAPPDATA% 里留下提醒状态。
    """
    return (os.environ.get("AUTO_SKILLS_NOTICE_STATE") or "").strip()


_ISOLATION_ENVS = policy.ISOLATION_ENVS
# 私有库里由本模块保证被忽略的运行期状态（新机器上 init 会写进 .gitignore）。
def _runtime_ignore() -> tuple:
    """沿用同步引擎的统一清单，附加本机提醒状态与评审日志。"""
    try:
        if __package__:
            from . import sync_evolution as _se
        else:
            import sync_evolution as _se
        base = tuple(getattr(_se, "GITIGNORE_LINES", ()) or ())
    except Exception:
        base = ()
    if not base:
        base = ("/secrets/", "/config.yaml", "/memory/config.yaml", "/memory/projects/index.json",
                "/obsidian_sync/config.json", "/journal/local/", "/journal/ops-*.jsonl",
                "*.autoskills.guard", "/knowledge/*", "!/knowledge/approved/",
                "/knowledge/approved/*", "!/knowledge/approved/*.json",
                "db_spool/", "db_health.json", "db_cleanup.json", "db_sync_errors.log",
                "auto_skills.db", "hk-channel-state.json", "auto_sync.lock", "sync_auto.log",
                "registry/.push-*.json", "registry/.errors-*.log", "registry/.doctor-probe",
                "registry/.local/",
                "knowledge_bases.json", "archive/", "__pycache__/", "*.py[cod]", "*.tmp")
    return tuple(base) + (".private-repo-notice*", "agy_review.log")


# ── 路径 ────────────────────────────────────────────────────────────────────
def memory_root() -> Path:
    """记忆层根目录（吃 AUTO_SKILLS_MEMORY_DIR，测试靠它隔离）。"""
    return am.memory_dir()


def private_root() -> Path:
    """私有库根目录 = 记忆层的上一层（`.evolution/`）。"""
    return memory_root().parent


# 真正会「改道」的重解析点：junction(0xA0000003=MOUNT_POINT) 与 symlink(0xA000000C=SYMLINK)。
# OneDrive / 云同步占位也置 FILE_ATTRIBUTE_REPARSE_POINT(0x400)（tag 0x9000xxxx），
# 但它们就是普通文件、路径不会被改道——只判 0x400 会把同步盘里的 .evolution 误拒。
_REPARSE_LINK_TAGS = (0xA000000C, 0xA0000003)


def _is_reparse_point(p: Path) -> bool:
    """junction / 符号链接为真；云占位（0x9000xxxx）为假。

    判定不了时 fail-closed（返回 True）：与同仓 config_manager / agent_memory /
    tool_onboarder / project_registry 的 `_is_link_like` 同口径。旧实现对
    PermissionError 一类 OSError 一律放行，权限异常时可能穿链写层外（agy 第 83 轮）。
    """
    try:
        if p.is_symlink():
            return True
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    flag = getattr(__import__("stat"), "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if not (attrs & flag):
        return False
    tag = getattr(st, "st_reparse_tag", 0) or 0
    if tag:
        return tag in _REPARSE_LINK_TAGS
    return True   # 平台不提供 tag 时退回「按属性位判」（保守）


def unsafe_root_reason() -> Optional[str]:
    """私有库根是否落在危险位置；返回原因（None 表示可用）。

    三条都实测过会出事：记忆层是 junction（`private_root()` 跟着逃逸到层外）、
    记忆层用相对路径（按 cwd 解析，库里会多出一个 `.evolution`）、
    记忆层在盘符根（`private_root()` 退化成 `D:\\`，`git init` 会接管整盘）。
    """
    env = (os.environ.get("AUTO_SKILLS_MEMORY_DIR") or "").strip()
    if env:
        env = os.path.expanduser(env)   # `~/x` 是绝对路径，但必须先展开再判
    if env and not Path(env).is_absolute():
        return "AUTO_SKILLS_MEMORY_DIR 必须是绝对路径（相对路径会按当前目录解析）: %s" % env
    if env:
        # 必须在 memory_dir() 之前查：`am.memory_dir()` 会先 `.resolve()`，
        # junction 在那一步就被解析成真实目标，之后再判 reparse point 恒为假
        # （agy 第 67 轮实测：这条守卫形同虚设）。
        lex = Path(env)
        if _is_reparse_point(lex) or _is_reparse_point(lex.parent):
            return "记忆层或其父目录是链接/junction（init 会改到链接目标处）: %s" % lex
        # 祖先里若有**悬空**的链接/junction：lex 本身 lexists=False，resolve()
        # 却把它解析到链接目标，于是 mkdir 在层外建出全新目录树。实测
        # `AUTO_SKILLS_MEMORY_DIR=<tmp>/anc_dj/vault/memory`（anc_dj 是悬空 junction）
        # 时本函数返回 None，并真的在 <tmp>/ext_missing/vault 下建出
        # .git / PROJECT.md / TIMELINE.md 且继续去 gh repo create（agy 第 72 轮）。
        try:
            for _anc in [lex] + list(lex.parents):
                if _anc == Path(_anc.anchor):
                    break
                if not _is_reparse_point(_anc):
                    continue
                if not _anc.exists() or not _anc.is_dir():
                    # 目标不在（悬空）或指向普通文件 —— 两种都会让 mkdir 落到
                    # 错误位置 / 以 WinError 183 收场（agy 第 73 轮 F4）。
                    return ("记忆层路径上有悬空的链接/junction（会在链接目标处建库）: %s"
                            % _anc)
        except OSError as exc:
            return "记忆层路径无法判定（可能是自环链接）: %s" % exc
    try:
        mem = memory_root()
    except OSError as exc:
        return "记忆层无法解析（自环/悬空链接）: %s" % exc
    if _is_reparse_point(mem):
        return "记忆层是链接/junction（会逃逸到层外）: %s" % mem
    root = mem.parent
    if _is_reparse_point(root):
        return "私有库根是链接/junction（.git 会建到链接目标处）: %s" % root
    # `.git` 自己也可能被做成链接（悬空时 exists() 为假 → 直接 git init 写进目标；
    # 有效时 exists() 为真 → 把文档提交推送到外部仓库）。`.git` 是**文件**（worktree
    # 的 gitdir 指针）属合法形态，这里只拦重解析点。
    _g = root / ".git"
    if os.path.lexists(str(_g)):
        if _is_reparse_point(_g):
            return "私有库的 .git 是链接/junction（提交会写进链接目标）: %s" % _g
        if not _g.exists():
            return "私有库的 .git 是悬空链接（git init 会写进链接目标）: %s" % _g
    try:
        if root == Path(root.anchor) or root.parent == root:
            return "私有库根是磁盘根目录（会接管整盘）: %s" % root
    except (OSError, ValueError):
        return "私有库根路径无法判定: %s" % root
    return None


def notice_state_path() -> Path:
    """提醒限频状态文件：本机本用户目录，**绝不在私有库里**。

    各台机器单独记录提醒日期，避免互相覆盖。
    """
    env = _notice_state_env()
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "auto-skills" if base else Path(tempfile.gettempdir()) / "auto-skills"
    return root / ("private-repo-notice-%s" % host())


# ── git / gh ────────────────────────────────────────────────────────────────
def _run(cmd: List[str], cwd: Path) -> Tuple[int, str, str]:
    env = policy.git_environment()
    try:
        r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT,
                           env=env)
        return r.returncode, (r.stdout or ""), (r.stderr or "")
    except FileNotFoundError:
        # 目录不存在时 subprocess 也抛 FileNotFoundError —— 别把「目录没了」说成「命令没装」。
        if not Path(cwd).exists():
            return 127, "", "工作目录不存在: %s" % cwd
        return 127, "", "命令不存在: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时: %s" % cmd[0]
    except OSError as exc:
        return 126, "", "命令无法执行: %s (%s)" % (cmd[0], type(exc).__name__)


def get_remote() -> str:
    root = private_root()
    if not (root / ".git").exists():
        return ""
    rc, out, _ = _run(["git", "config", "--local", "--get", "remote.origin.url"], root)
    return out.strip() if rc == 0 else ""


def _remote_display(url: str) -> str:
    if not url:
        return ""
    if __package__:
        from .sync_evolution import remote_display
    else:
        from sync_evolution import remote_display
    return remote_display(url)


def gh_available() -> bool:
    return shutil.which("gh") is not None


# ── 状态 ────────────────────────────────────────────────────────────────────
def status() -> Dict[str, object]:
    try:
        root, mem = private_root(), memory_root()
    except OSError as exc:
        # 悬空/自环 junction 会让 memory_dir() 抛 OSError。以前这里是裸调用，
        # status 直接崩——而这种环境恰恰最需要 status 说出「根不安全」
        # （agy 第 72 轮实测）。
        why = "记忆层无法解析（自环/悬空链接）: %s" % exc
        return {"memory_dir": "", "private_dir": "", "is_git": False,
                "remote": "", "configured": False, "memory_files": 0,
                "has_project": False, "has_timeline": False,
                "gh": gh_available(), "repo_name": DEFAULT_REPO_NAME,
                "notice_state": str(notice_state_path()), "unsafe_root": why}
    # 安全闸必须在解引用 .git / 遍历 memory 之前：`.git` 是指向外部仓库的
    # junction 时，先调 get_remote() 会把外部仓库的 remote 读出来并当成
    # 「已配置」（agy 第 73 轮 F5）。
    _unsafe = unsafe_root_reason()
    if _unsafe:
        return {"memory_dir": str(mem), "private_dir": str(root), "is_git": False,
                "remote": "", "configured": False, "memory_files": 0,
                "has_project": False, "has_timeline": False,
                "gh": gh_available(), "repo_name": DEFAULT_REPO_NAME,
                "notice_state": str(notice_state_path()), "unsafe_root": _unsafe}
    remote = get_remote()
    return {
        "memory_dir": str(mem),
        "private_dir": str(root),
        "is_git": (root / ".git").exists(),
        "remote": _remote_display(remote),
        "configured": bool(remote),
        "memory_files": len(list(mem.rglob("*.md"))) if mem.exists() else 0,
        "has_project": (root / PROJECT_REL).exists(),
        "has_timeline": (root / TIMELINE_REL).exists(),
        "gh": gh_available(),
        "repo_name": DEFAULT_REPO_NAME,
        "notice_state": str(notice_state_path()),
        "unsafe_root": unsafe_root_reason(),
    }


# ── 首次使用提醒（限频、只走 stderr、绝不抛）────────────────────────────────
def notice_if_unconfigured(today: Optional[str] = None) -> bool:
    """没有私有库时提醒一次（同机同一天只提醒一次）。

    返回 True 表示本次确实提醒了。任何异常都吞掉——提醒失败不能拖垮调用方。
    隔离环境（测试/临时目录）一律不提醒、不写状态文件。
    """
    try:
        if os.environ.get("AUTO_SKILLS_NOTICE_DISABLE") == "1":
            return False
        if not _notice_state_env() and any(
                os.environ.get(k) for k in _ISOLATION_ENVS):
            return False
        if unsafe_root_reason() or get_remote():
            return False
        stamp = today or date.today().isoformat()
        state = notice_state_path()
        if state.exists():
            try:
                if state.read_text(encoding="utf-8").strip() == stamp:
                    return False
            except OSError:
                pass
        sys.stderr.write(
            "[私有库未启用] auto-skills 的可选私有库（%s）没配置：它会记录「项目是什么」"
            "（PROJECT.md）和「哪一天做了什么工作」（TIMELINE.md），并把调用记录随私有库同步。\n"
            "  要建立：同意后运行  python scripts/private_repo.py init --yes\n"
            "  不建立：忽略本提示即可，除「跨端记忆/时间线」外的功能照常使用。\n"
            % DEFAULT_REPO_NAME)
        try:
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(stamp, encoding="utf-8")
        except OSError as error:
            # 限频戳没写成功 = 下次还会重复提醒：这是故障，不是正常跳过。
            note_optional_failure("私有库提醒状态写入", error)
        return True
    except Exception as error:
        note_optional_failure("私有库提醒", error)
        return False


# ── 生成物写入（走记忆层的落点围栏）────────────────────────────────────────
def _safe_target(rel: str) -> Optional[Path]:
    """相对记忆层的落点；越界/被链接改道一律 None（拦软链与硬链）。"""
    memory_root().mkdir(parents=True, exist_ok=True)
    return am._landing(rel)


def _is_reparse(p: Path) -> bool:
    """落点围栏用的重解析点判定：与 `_is_reparse_point` 同一口径（别维护两份）。"""
    return _is_reparse_point(p)


def _repo_target(rel: str) -> Optional[Path]:
    """私有库根目录内的落点；被链接/硬链改道或解析到根外一律 None。"""
    root = private_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        root_res = root.resolve()
    except (OSError, RuntimeError) as exc:
        print("[ERROR] 私有库根无法解析，拒绝写入: %s" % exc, file=sys.stderr)
        return None
    p = root / rel
    if _is_reparse(p):
        print("[ERROR] 落点是重解析点（junction/链接），可能指向根外，已拒绝: %s" % p,
              file=sys.stderr)
        return None
    try:
        actual = p.resolve() if p.exists() else (root_res / rel)
    except (OSError, RuntimeError):
        actual = None
    if actual is None or os.path.normcase(str(actual.parent)) != os.path.normcase(str(root_res)):
        print("[ERROR] 落点不在私有库根目录内，已拒绝: %s" % p, file=sys.stderr)
        return None
    try:
        st = p.stat()
    except FileNotFoundError:
        st = None
    except OSError as exc:
        print("[ERROR] 落点无法探测，拒绝写入: %s: %s" % (p, exc), file=sys.stderr)
        return None
    if p.is_symlink() or (st is not None and getattr(st, "st_nlink", 1) > 1):
        print("[ERROR] 落点是链接/硬链接（可能指向根外），已拒绝: %s" % p, file=sys.stderr)
        return None
    return p


def _drop_legacy(rel: Optional[str] = None) -> None:
    """新入口写入后，把未跟踪的旧副本原样留存在本地。已跟踪或已暂存文件不移动。"""
    for name in ([rel] if rel else LEGACY_RELS):
        if name not in LEGACY_RELS:
            continue
        path = memory_root() / name
        try:
            if not path.is_file() or _is_reparse(path) or path.stat().st_nlink != 1:
                continue
            root = path.parent.parent
            if policy._check_root(root):
                relpath = path.relative_to(root).as_posix()
                if policy._git(root, "ls-files", "-z", "--", relpath)[1]:
                    continue
                if policy._reference(root, "HEAD") and policy._git(
                        root, "ls-tree", "-z", "HEAD", "--", relpath)[1]:
                    continue
            # 同目录换名，保留原字节与时间戳，不覆盖任何先前版本。
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".legacy-" + name + "-",
                                             suffix=".bak", delete=False) as tmp:
                saved = Path(tmp.name)
            try:
                os.replace(path, saved)
            except OSError:
                saved.unlink(missing_ok=True)
                raise
        except (OSError, policy.PolicyError) as exc:
            note_optional_failure("保留旧入口副本", exc)


def _publish_temp(temp: Path, target: Path, *, replace: bool) -> None:
    """首次生成不覆盖同时出现的用户文件。"""
    if replace:
        os.replace(temp, target)
    else:
        publish_new_file(temp, target)


def _entry_snapshot(rel: str, *, only_missing=False):
    """在读取生成素材之前保存目标原件。无法确认原件时拒绝生成。"""
    global _LAST_ERROR
    path = _repo_target(rel)
    if path is None:
        _LAST_ERROR = "生成物落点被拒（%s）" % rel
        return None
    issue, data = policy._disk_bytes(path.parent, rel)
    if issue == "missing":
        return path, None
    if issue:
        _LAST_ERROR = "生成物原件无法安全读取（%s）" % issue
        return None
    if only_missing:
        _LAST_ERROR = "target-changed"
        return None
    return path, data


def _write(rel: str, text: str, snapshot, generated) -> Optional[Path]:
    global _LAST_ERROR
    p, original = snapshot
    raw = text.encode("utf-8")
    temp = None
    try:
        if original != raw:
            with tempfile.NamedTemporaryFile(dir=p.parent, prefix=".doc-", suffix=".tmp",
                                             mode="wb", delete=False) as tmp:
                temp = Path(tmp.name)
                tmp.write(raw)
        if _entry_snapshot(rel) != snapshot:
            raise FileExistsError
        if temp is not None:
            _publish_temp(temp, p, replace=original is not None)
            temp = None
        if generated is not None:
            generated[rel] = policy._fingerprint(raw)
        return p
    except FileExistsError:
        _LAST_ERROR = "target-changed"
        print("[ERROR] 入口文件在生成期间发生变化，已保留现有内容。请核对后重试。", file=sys.stderr)
    except OSError as exc:
        _LAST_ERROR = "生成物写入失败（%s）" % type(exc).__name__
        print("[ERROR] " + _LAST_ERROR, file=sys.stderr)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
    return None


def host() -> str:
    """本机标识，与 op_journal / skill_usage 的 `ops-<host>.jsonl` 同一口径。"""
    try:
        if __package__:
            from . import op_journal
        else:
            import op_journal
        return op_journal._hostname()
    except Exception:
        raw = os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "unknown"
        return re.sub(r"[^A-Za-z0-9._-]", "-", raw) or "unknown"


# ── PROJECT.md：项目是什么、能干什么 ────────────────────────────────────────
def _skill_name() -> str:
    """从 SKILL.md frontmatter 取技能名（读不到就回落到目录名）。"""
    p = am.SKILL_ROOT / "SKILL.md"
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^name:\s*(\S+)\s*$", text, re.M)
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    return am.SKILL_ROOT.name


def _skill_one_liner() -> str:
    """从 SKILL.md frontmatter 的 description 抽**中文**首句（没有中文才退回英文首句）。

    description 的写法是「英文标语. 中文说明」——只按 `。` 切会把整段英文留在前面，
    以前那版还要再按 `. ` 切一次，结果一句话只剩英文标语，读的人拿不到任何信息。
    """
    p = am.SKILL_ROOT / "SKILL.md"
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "auto-skills：AI 研发工作流调度与多 Agent 协同中枢"
    m = re.search(r'^description:\s*"?(.+?)"?\s*$', text, re.M)
    if not m:
        return "auto-skills：AI 研发工作流调度与多 Agent 协同中枢"
    desc = m.group(1).strip().strip('"')
    cjk = re.search(r"[\u4e00-\u9fff][^。；]*[。；]", desc)
    if cjk:
        return cjk.group(0).rstrip("。；")[:120]
    first = re.split(r"\.\s", desc)[0]
    return (first or desc)[:120]


def _members_by_category() -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    if __package__:
        from .skill_catalog import get_all_members
    else:
        from skill_catalog import get_all_members
    for name, _label, cat, mode, pat, _stage in get_all_members():
        if mode == "baseline" or not pat:
            continue
        out.setdefault(str(cat), []).append(str(name))
    return out


def build_project(*, _generated=None) -> Optional[Path]:
    """写出 PROJECT.md（幂等：内容由仓库现状决定；落点被改道时返回 None）。"""
    global _LAST_ERROR
    _LAST_ERROR = ""
    snapshot = _entry_snapshot(PROJECT_REL, only_missing=_generated is not None)
    if snapshot is None:
        return None
    try:
        cats = _members_by_category()
    except Exception as exc:  # 成员表读不到时说清楚，而不是写出「0 个可选成员」冒充正常
        print("[ERROR] 读不到成员表，PROJECT.md 未生成: %s" % exc, file=sys.stderr)
        _LAST_ERROR = "成员表读取失败: %s" % exc
        return None
    total = sum(len(v) for v in cats.values())
    if total <= 0:
        print("[ERROR] 成员表为空，PROJECT.md 未生成（不写出 0 个成员的假清单）", file=sys.stderr)
        _LAST_ERROR = "成员表为空（读不到任何可选成员）"
        return None
    lines = [
        "# PROJECT · 这个项目是什么",
        "",
        "> 自动生成，供执行本 skill 的 agent 一眼看懂；细节以 `SKILL.md` 为准。",
        "",
        "## 一句话",
        "",
        "%s —— %s" % (_skill_name(), _skill_one_liner()),
        "",
        "## 它解决什么问题",
        "",
        "- 把「多 Agent 并发跑同一工程」时最容易撞的三件事收口：任务抢跑、编号同号、文件覆盖。",
        "- 按任务特征分档派技能（极速直达 / 完整 SDLC），并留下可复查的调用账本。",
        "- 把跨 Agent 的长期记忆、项目事实、工作日志收在同一条可同步的时间线上。",
        "",
        "## 能力清单（%d 个可选成员，按类）" % total,
        "",
    ]
    for cat in sorted(cats):
        names = ", ".join(sorted(cats[cat]))
        lines.append("- **%s**（%d）：%s" % (cat, len(cats[cat]), names))
    lines += [
        "",
        "## 目录入口",
        "",
        "- `SKILL.md` —— 完整成员清单、档位规则、调用口径（权威）。",
        "- `scripts/auto_router.py` —— 路由：句子 → 成员流水线。",
        "- `scripts/agent_memory.py` —— 五轨记忆（memory/user/project/key/daily）。",
        "- `scripts/private_repo.py` —— 私有库：项目说明 + 时间线 + 首次提醒。",
        "- `scripts/sync_evolution.py --plan` —— 只读预览私库同步范围、排除原因和待推提交。",
        "- `.evolution/memory/` —— 记忆与归档默认保存在本机。启用 `sync.enabled` 后按规则同步，项目路径表始终留在本机。",
        "",
        "## 想知道「某个时间做了什么」",
        "",
        "读同目录的 `TIMELINE.md`（按日期倒序：当天的工作条目 + 当日路由派发与操作流水条数）。",
        "",
        "---",
        "内容源自本机安装的技能目录与成员表。",
        "",
    ]
    # 先写成功、再清旧副本：反过来时，一旦落点被围栏拒绝，旧副本已经删光，
    # 用户手里一份都不剩（agy 第 68 轮实测：TIMELINE 被硬链拦下后两份旧副本全没了）。
    p = _write(PROJECT_REL, "\n".join(lines), snapshot, _generated)
    if p is not None:
        _drop_legacy(PROJECT_REL)      # 只清自己这份的旧副本
    return p


# ── TIMELINE.md：某天做了什么工作 ───────────────────────────────────────────
def _daily_entries(mem: Path, day: str, limit: int = 12, *, sync_scope=None) -> Tuple[List[str], int, bool]:
    """返回首行、有效条数，以及摘要中是否含应保留在本机的内容。"""
    rel = "memory/daily/%s.md" % day
    if sync_scope is not None:
        withheld = ["当天有日记，正文保留在本机。"], 0, False
        if policy.path_reason(rel, sync_scope):
            return withheld
        reason, raw = policy._disk_bytes(mem.parent, rel)
        if reason:
            return withheld
    else:
        p = am._landing("daily/%s.md" % day)
        if p is None or not p.exists():
            return [], 0, False
        try:
            with open(p, "rb", opener=checked_jsonl_opener) as stream:
                raw = stream.read()
        except OSError:
            return [], 0, False
    # 先核对同一份完整源字节。跨机版只给出占位，本机版完整保留并标注不可同步。
    local_only = bool(policy.payload_reason(rel, raw, sync_scope))
    if local_only and sync_scope is not None:
        return withheld
    text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    # 旧日志按 § 分隔，新版 append_daily 则按每行的 - [HH:MM] 分隔。
    parts = am.split_entries(text) or ([text] if text.strip() else [])
    entries = (entry for part in parts
               for entry in re.split(r"(?m)(?=^-[ \t]+\[(?:[01]\d|2[0-3]):[0-5]\d\][ \t]+)", part))
    heads: List[str] = []
    for e in entries:
        first = ""
        for ln in e.splitlines():
            s = ln.strip().lstrip("\ufeff").strip()
            if not s or s in ("§", "---") or s.startswith("#"):
                continue
            # 标记可能连着出现，而且 hex 可能大写、`[git 分支]` 也是标记：
            # 只剥一次会把 `[git dev]` 当成正文首行（agy 第 68 轮实测）。
            while True:
                _before = s
                s = re.sub(r"^\[id:[0-9a-fA-F]+\]\s*", "", s)
                s = re.sub(r"^\[\d{4}-\d{2}-\d{2}\]\s*", "", s)
                s = re.sub(r"^\[git[^\]]*\]\s*", "", s)
                if s == _before:
                    break
            s = re.sub(r"^\[(\d{2}:\d{2})\]\s*", r"[\1] ", s)
            s = re.sub(r"^\s*[-*]\s*", "", s)
            if not s:
                continue  # 整行只有标记（`[id:..] [日期]`）没有正文：跳过它，别把它当条目首行
            first = s
            break
        if first:
            heads.append(first[:120])
    return heads[:limit], len(heads), local_only and bool(heads)


def _ledger_days(paths: List[Path], route: bool = False, *, for_sync=False):
    """一次顺序遍历汇总各日记录，避免生成 60 天视图时把同一份日志反复扫描。"""
    totals: Dict[str, int] = {}
    names: Dict[str, Dict[str, int]] = {}
    decode = StrictJSONDecoder().decode
    for p in paths:
        try:
            if _is_reparse_point(p) or p.stat().st_nlink > 1:
                continue
            with open(p, "rb", opener=checked_jsonl_opener) as fh:
                for line in fh:
                    try:
                        row = decode(line.decode("utf-8-sig"))
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(row, dict) or (not route and not is_summary_record(row)):
                        continue
                    day = str(row.get("ts", ""))[:10]
                    if not _DAY_RE.fullmatch(day):
                        continue
                    totals[day] = totals.get(day, 0) + 1
                    if route and isinstance(row.get("skills"), list):
                        bucket = names.setdefault(day, {})
                        for name in row["skills"]:
                            if not isinstance(name, str) or not name:
                                continue
                            # 历史账本可能把详情当作技能名。共享摘要只展示短标签，次数仍按路由计。
                            if for_sync and not _ROUTE_LABEL.fullmatch(name):
                                continue
                            bucket[name] = bucket.get(name, 0) + 1
        except OSError:
            continue
    return totals, names


def build_timeline(max_days: int = 60, *, sync_scope=None, for_sync=False, _generated=None) -> Optional[Path]:
    """写出 TIMELINE.md：按日期倒序，每天的工作条目 + 当日路由派发/操作流水。"""
    global _LAST_ERROR
    _LAST_ERROR = ""
    if for_sync:
        if unsafe_root_reason():
            raise policy.PolicyError("unsafe-root")
        sync_scope = _checked_scope(private_root())
    snapshot = _entry_snapshot(TIMELINE_REL, only_missing=_generated is not None)
    if snapshot is None:
        return None
    mem = memory_root()
    if not for_sync:
        mem.mkdir(parents=True, exist_ok=True)
    include_daily = sync_scope is None or sync_scope.memory
    include_journal = sync_scope is None or sync_scope.sync_journal
    include_stats = sync_scope is None or sync_scope.sync_stats
    ops_dir, stats_dir = mem.parent / "journal" / "v1", mem.parent / "stats"
    ops, led = [], []
    if include_journal and not (_is_reparse_point(ops_dir.parent) or _is_reparse_point(ops_dir)):
        ops = sorted(ops_dir.glob("ops-*.jsonl"))
    if include_stats and not _is_reparse_point(stats_dir):
        led = sorted(stats_dir.glob("skill-usage-*.jsonl"))
    daily_days = ({p.stem for p in (mem / "daily").glob("*.md") if _DAY_RE.fullmatch(p.stem)}
                  if include_daily and not _is_reparse_point(mem / "daily") else set())
    op_counts, _ = _ledger_days(ops)
    route_counts, name_counts = _ledger_days(led, route=True, for_sync=sync_scope is not None)
    days = sorted(daily_days | set(op_counts) | set(route_counts), reverse=True)[:max_days]
    lines = [
        "# TIMELINE · 哪一天做了什么工作",
        "",
        "> 自动生成：日期取 `daily/<日期>.md` + `journal/v1/ops-*.jsonl` + `stats/skill-usage-*.jsonl` 的并集"
        "（只写日志没写日记的日子也算）。",
        "> 不要手改（下次生成会覆盖）；要补内容就写 `agent_memory.py append daily`。",
        "> 明细小节只展开最近 %d 天（表格仍是全部 %d 天）；更早的细节读 `daily/<日期>.md`。"
        % (_DETAIL_DAYS, max_days),
        "",
        "| 日期 | 工作条目 | 当日路由派发 |",
        "| --- | --- | --- |",
    ]
    cache: Dict[str, Tuple[List[str], int]] = {}
    local_only = False
    for day in days:
        heads, n_ent, private_text = (_daily_entries(mem, day, sync_scope=sync_scope)
                                      if day in daily_days else ([], 0, False))
        local_only = local_only or private_text
        cache[day] = (heads, n_ent)
        n_led = route_counts.get(day, 0)
        if heads:
            summ = heads[0][:80] + ("…" if len(heads[0]) > 80 else "")
            if n_ent > 1:
                summ += "（共 %d 条）" % n_ent
        elif n_led or op_counts.get(day):
            summ = "（当天没有日志条目，只有流水/账本）"
        else:
            summ = "（当天没有记录）"
        lines.append("| %s | %s | %s |"
                     % (day, summ.replace("|", "／"), ("%d 次" % n_led) if n_led else "—"))
    lines.append("")
    for _idx, day in enumerate(days):
        if _idx >= _DETAIL_DAYS:
            break  # 更早的日期只留在上面的表格里（不是丢数据，规则写在表头）
        heads, n_ent = cache.get(day, ([], 0))
        n_led = route_counts.get(day, 0)
        names = name_counts.get(day, {})
        top = sorted(names, key=lambda name: (-names[name], name))[:3]
        if sync_scope is None and any(not _ROUTE_LABEL.fullmatch(name) for name in top):
            local_only = True
        n_ops = op_counts.get(day, 0)
        if not heads and not n_led and not n_ops:
            continue
        lines.append("## %s" % day)
        for it in heads:
            lines.append("- %s" % it)
        if n_ent > len(heads):
            lines.append("- …还有 %d 条（见 `daily/%s.md`）" % (n_ent - len(heads), day))
        extra = []
        if n_led:
            extra.append("路由派发 %d 次%s" % (n_led, ("（%s）" % ", ".join(top)) if top else ""))
        if n_ops:
            extra.append("操作流水 %d 条" % n_ops)
        if extra:
            lines.append("- 统计：%s" % "；".join(extra))
        lines.append("")
    omitted = [name for name, keep in (("daily", include_daily), ("journal", include_journal),
                                         ("stats", include_stats)) if not keep]
    if omitted:
        lines[2:3] = ["> 自动生成。已按本机同步设置省去 " + "、".join(omitted) + " 数据。",
                      *("<!-- private-sync: omit-" + source + " -->" for source in omitted)]
    if local_only:
        lines[2:2] = [policy.TIMELINE_LOCAL_MARK,
                      "> 时间线含本机专用内容。请先备份手动编辑，按需运行 "
                      "python scripts/private_repo.py timeline --for-sync 重建可预演的摘要。"]
    lines += ["---", ""]
    if (for_sync or _generated is not None) and _checked_scope(snapshot[0].parent) != sync_scope:
        raise policy.PolicyError("scope-changed")
    p = _write(TIMELINE_REL, "\n".join(lines), snapshot, _generated)
    if p is not None and not for_sync:
        _drop_legacy(TIMELINE_REL)     # 只清自己这份的旧副本
    return p


# ── init：用户同意才建 ──────────────────────────────────────────────────────
def _push_and_report(root: Path, *, expected_origin=None, expected_scope=None) -> Dict[str, object]:
    """与日常同步共用历史与目标检查，不把 Git 原始错误或地址回显给调用方。"""
    try:
        def current_scope():
            return _checked_scope(root) if expected_scope is not None else policy.load_scope(root, memory=_sync_enabled())
        scope = current_scope() if expected_scope is None else expected_scope
        return policy.push(root, scope, current_scope=current_scope, expected_origin=expected_origin)
    except policy.PolicyError as exc:
        return {"pushed": False, "error": str(exc)}


def _ensure_gitignore(root: Path) -> bool:
    """补齐本机状态的忽略规则。保留原始字节和换行风格，不重写用户已有的选择。"""
    p = root / ".gitignore"
    # 守卫必须在「读内容 / 判断缺哪些行」**之前**：以前先判断「没有缺行」就 return True，
    # 于是一份内容齐全的硬链/软链 .gitignore 直接放行；软链还会被 git 按 120000 提交
    # （Git 不跟随链接的 .gitignore），运行期状态照样进库（agy 第 69 轮实测）。
    if _is_reparse(p) or (p.exists() and getattr(p.stat(), "st_nlink", 1) > 1):
        print("[ERROR] 私有库 .gitignore 是链接/硬链，拒绝写入也不再继续建库: %s" % p,
              file=sys.stderr)
        return False
    temp = None
    try:
        existed = p.exists()
        before = p.read_bytes() if existed else b""
        cur = before.decode("utf-8-sig")
        have = {ln.strip() for ln in cur.splitlines()}
        missing = [ln for ln in _runtime_ignore() if ln.strip() not in have]
        if not missing:
            return True
        newline = b"\r\n" if b"\r\n" in before else b"\n"
        sep = b"" if not before or before.endswith(b"\n") else newline
        tail = newline.join(ln.encode("utf-8") for ln in missing) + newline
        with tempfile.NamedTemporaryFile(dir=root, prefix=".ignore-", suffix=".tmp",
                                         mode="wb", delete=False) as handle:
            temp = Path(handle.name)
            handle.write(before + sep + tail)
        if _is_reparse(p) or (p.exists() and p.stat().st_nlink > 1):
            return False
        if p.exists() != existed or (existed and p.read_bytes() != before):
            return False
        _publish_temp(temp, p, replace=existed)
        return True
    except (OSError, UnicodeError) as exc:
        print("[ERROR] 私有库 .gitignore 写入失败（%s）" % type(exc).__name__, file=sys.stderr)
        return False
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def _head_exists(root: Path) -> bool:
    rc, _out, _err = _run(["git", "rev-parse", "--verify", "HEAD"], root)
    return rc == 0


def _sync_enabled() -> bool:
    """记忆层是否随私有库同步（单一来源：`sync.enabled`，默认关）。"""
    try:
        return bool(am.sync_enabled())
    except Exception:
        return False


def _checked_scope(root: Path):
    """显式建库和为共享准备时间线时，任何配置异常都必须先解决。"""
    if private_root() != root:
        raise policy.PolicyError("target-changed")
    memory, issue = am.sync_config_status(root / "memory")
    if issue:
        raise policy.PolicyError(issue)
    return policy.load_scope(root, memory=memory)


def _plan(root: Path, name: str) -> List[str]:
    """`init` 会做什么（dry-run 与失败提示共用同一份，避免说一套做一套）。"""
    steps = [
        "确保私有库 .gitignore 忽略运行期状态",
        "git init -b main（若还不是 git 仓库）",
        "仅补写 %s 与 %s 中缺失的入口，已存在或已暂存的入口原样保留" % (PROJECT_REL, TIMELINE_REL),
        "用独立索引提交审核通过的文件，保留已跟踪排除项与已有暂存内容",
    ]
    if not _checked_scope(root).memory:
        steps.insert(3, "提交面排除 memory/（sync.enabled 关闭，与 sync_evolution 同一口径）")
    steps += [
        "仅在尚未绑定远端时执行 gh repo create %s --private --source . --remote origin" % name,
        "逐提交检查未发布变更，向唯一的 origin/main 快进推送",
    ]
    steps.append(_REBUILD_HINT)
    return steps


def stage_and_commit(root: Path, message: str, *, preserve=(), expected_scope=None,
                     generated=None) -> Dict[str, object]:
    """保留用户已有的暂存与手工维护文档，只提交通过审核的变更。"""
    try:
        scope = (_checked_scope(root) if expected_scope is not None
                 else policy.load_scope(root, memory=_sync_enabled()))
        if expected_scope is not None and scope != expected_scope:
            raise policy.PolicyError("scope-changed")
        plan = policy.inspect(root, scope, tracked=False)
        for rel in preserve:
            plan.selected.pop(rel, None)
        for rel, fingerprint in (generated or {}).items():
            reason, current = policy._disk_bytes(root, rel)
            if (reason or policy._fingerprint(current) != fingerprint
                    or (rel in plan.selected and plan.selected[rel] != fingerprint)):
                raise policy.PolicyError("target-changed")
        return policy.commit(root, plan, message)
    except policy.PolicyError as exc:
        return {"ok": False, "committed": False, "reason": str(exc), "error": str(exc)}


def init(consent: bool = False, repo: Optional[str] = None,
         dry_run: bool = False) -> Dict[str, object]:
    """建立私有库。

    consent=False（默认）**不做任何事**，只返回未建立与原因——调用方负责把提醒转达给用户。
    dry_run=True 只读核对配置并返回计划，不联网、不写任何状态文件。
    失败如实返回 error，绝不伪造成功；`pushed` 单独回报。
    """
    name = repo or DEFAULT_REPO_NAME
    try:
        root = private_root()
    except OSError as exc:
        return {"created": False, "reason": "unsafe-root", "repo": name,
                "error": "记忆层无法解析（自环/悬空链接）: %s" % exc}
    if dry_run:
        # dry-run 的意义就是「先看它要做什么」，所以**不需要**先同意；
        # 以前先判 consent，`init --dry-run`（文档里就是这么写的）只会得到 no-consent。
        # 安全闸必须先过：否则 dry-run 会打印一份「在链接目标处建库」的计划并
        # 以 rc=0 收场（agy 第 73 轮 F5）。
        _bad_dry = unsafe_root_reason()
        if _bad_dry:
            return {"created": False, "reason": "unsafe-root", "repo": name,
                    "error": _bad_dry}
        try:
            plan = _plan(root, name)
        except (policy.PolicyError, OSError) as exc:
            why = str(exc) if isinstance(exc, policy.PolicyError) else "local-io"
            return {"created": False, "reason": why, "repo": name, "error": why}
        return {"created": False, "reason": "dry-run", "repo": name, "plan": plan}
    if not consent:
        return {"created": False, "reason": "no-consent", "repo": name}
    issue = policy.outbound_issue()
    if issue:
        return {"created": False, "reason": issue, "repo": name,
                "error": "当前安装仅限本机，无法在此建立私有远端。请从源码运行部署检查。"}
    if not shutil.which("git"):
        return {"created": False, "reason": "no-git", "repo": name,
                "error": "找不到 git，无法建立私有库"}
    bad = unsafe_root_reason()
    if bad:
        return {"created": False, "reason": "unsafe-root", "repo": name, "error": bad}
    # 先确认成员表可读且非空，**再动磁盘**（连 mkdir 都不做）：成员表只读仓库文件，
    # 不依赖 root 存在；以前先建目录、写 .gitignore、git init，最后才发现成员表为空，
    # 留下空目录 + .git（agy 第 70/71 两轮都指出过）。
    try:
        _cats0 = _members_by_category()
    except Exception as exc:
        return {"created": False, "reason": "members-empty", "repo": name,
                "error": "成员表读取失败: %s" % exc}
    if sum(len(v) for v in _cats0.values()) <= 0:
        return {"created": False, "reason": "members-empty", "repo": name,
                "error": "成员表为空（读不到任何可选成员）"}

    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"created": False, "reason": "mkdir-failed", "repo": name,
                "error": "私有库目录无法创建: %s" % exc}
    if not os.access(str(root), os.W_OK):
        return {"created": False, "reason": "not-writable", "repo": name,
                "error": "私有库目录不可写: %s" % root}

    try:
        with policy.repository_lock(root):
            return _initialize_locked(root, name)
    except (policy.PolicyError, OSError) as exc:
        why = str(exc) if isinstance(exc, policy.PolicyError) else "local-io"
        return {"created": False, "reason": why, "repo": name, "error": why}


def _init_origin(root: Path) -> Optional[bytes]:
    """缺少本地绑定与无法读取配置必须区分，只有前者有资格建库。"""
    rc, _ = policy._git(root, "config", "--local", "--get", "remote.origin.url", allow=(0, 1))
    return policy._origin(root) if rc == 0 else None


def _confirm_init_state(root: Path, scope, expected_origin: Optional[bytes]) -> None:
    if private_root() != root or _init_origin(root) != expected_origin:
        raise policy.PolicyError("target-changed")
    if _checked_scope(root) != scope:
        raise policy.PolicyError("scope-changed")


def _initialize_locked(root: Path, name: str) -> Dict[str, object]:
    policy.require_outbound()
    scope = _checked_scope(root)
    preserve = set()
    expected_origin = None
    if policy._check_root(root):
        if policy._ongoing_operation(root):
            raise policy.PolicyError("git-operation-in-progress")
        status = policy.Plan(scope)
        pending = policy._status_paths(root, status)
        if status.branch != "main":
            raise policy.PolicyError("wrong-branch")
        if status.conflicts:
            raise policy.PolicyError("index-conflict")
        # 同时保护未跟踪的同名文档、暂存、明确删除以及仍在编辑的工作区版本。
        preserve.update(pending.keys() & {PROJECT_REL, TIMELINE_REL})
        if ".gitignore" in pending and pending[".gitignore"][0] != "??":
            preserve.add(".gitignore")
        expected_origin = _init_origin(root)

    # 即使保留了“自动生成”标题，也可能已被用户编辑并提交。仅显式命令可以重建。
    for rel in (PROJECT_REL, TIMELINE_REL):
        if not os.path.lexists(root / rel):
            continue
        reason, _, _ = policy._source_file(root, rel)
        if reason not in (None, "oversize"):
            raise policy.PolicyError("unsafe-target")
        preserve.add(rel)

    if ".gitignore" not in preserve and not _ensure_gitignore(root):
        return {"created": False, "reason": "gitignore-unsafe", "repo": name,
                "error": "私有库 .gitignore 无法按原格式安全更新，保留原件"}
    if not (root / ".git").exists():
        rc, out, err = _run(["git", "init", "-b", "main"], root)
        if rc != 0:  # 老 git 不认 -b
            rc, out, err = _run(["git", "init"], root)
        if rc != 0:
            return {"created": False, "reason": "git-init-failed", "repo": name,
                    "error": "Git 初始化失败 (rc=%d)" % rc}

    _confirm_init_state(root, scope, expected_origin)
    generated = {}
    for rel in (PROJECT_REL, TIMELINE_REL):
        if rel in preserve:
            continue
        target = (build_project(_generated=generated) if rel == PROJECT_REL
                  else build_timeline(sync_scope=scope, _generated=generated))
        if target is None:
            why = _LAST_ERROR or "生成物未生成"
            reason = "members-empty" if "成员表" in why else "unsafe-target"
            return {"created": False, "reason": "target-changed" if why == "target-changed" else reason,
                    "repo": name, "error": why}

    _confirm_init_state(root, scope, expected_origin)
    outcome = stage_and_commit(root, "chore: init private repo (project + timeline)",
                               preserve=preserve, expected_scope=scope, generated=generated)
    committed = bool(outcome.get("committed"))
    info = {"repo": name, "committed": committed, "preserved_documents": len(preserve),
            "preserved_entries": len(preserve.intersection((PROJECT_REL, TIMELINE_REL)))}
    if info["preserved_entries"]:
        info["rebuild_hint"] = _REBUILD_HINT
    if not outcome.get("ok"):
        return dict(info, created=False, reason=outcome.get("reason"), error=outcome.get("error"))
    if not _head_exists(root):
        return dict(info, created=False, reason="no-commit", error="仓库没有任何提交（git commit 未生效），不建远端")

    created_remote = False
    try:
        _confirm_init_state(root, scope, expected_origin)
        if expected_origin is None:
            if policy.history(root, scope, policy._reference(root, "HEAD"), "")["history_blocked"]:
                return dict(info, created=False, reason="history-blocked",
                            error="当前策略无法发布所有历史，未创建远端。请先查看 --plan")
            if not gh_available():
                return dict(info, created=False, reason="no-gh",
                            error="找不到 gh（GitHub CLI）。安装并登录后重试，或显式绑定已有私有远端。")
            policy.require_outbound()
            _confirm_init_state(root, scope, None)
            rc, _, _ = _run(["gh", "repo", "create", name, "--private",
                             "--source", ".", "--remote", "origin"], root)
            if rc != 0:
                return dict(info, created=False, reason="gh-create-failed",
                            error="私有远端未能创建 (rc=%d)" % rc)
            created_remote = True
            expected_origin = _init_origin(root)
            if not expected_origin:
                raise policy.PolicyError("no-local-origin")
    except (policy.PolicyError, OSError) as exc:
        why = str(exc) if isinstance(exc, policy.PolicyError) else "local-io"
        return dict(info, created=created_remote, pushed=False, reason=why, error=why)

    push = _push_and_report(root, expected_origin=expected_origin, expected_scope=scope)
    return dict(info, created=True, reason="created",
                remote=_remote_display(expected_origin.decode("utf-8", "replace")),
                pushed=push["pushed"], error=push["error"])


_USAGE = ("用法: private_repo.py [status|project|timeline [--for-sync]|notice|"
          "init --yes [--dry-run] [--repo 名]]\n"
          "init 仅补齐缺失的入口。project 重建项目说明，timeline 重建本机完整时间线。\n"
          "timeline --for-sync 按当前同步开关重建本机摘要。重建会替换对应入口，请先备份手动编辑。\n"
          "重建不提交、不上传。请另运行 python scripts/sync_evolution.py --plan 核对入库结果。")


def _cli(argv: List[str]) -> int:
    cmd = argv[0] if argv else "status"
    # `--help` 必须 rc=0 且零副作用（`_test_cli_smoke.py:168` 的 CLI 契约）：
    # 旧实现落到末尾的未知命令分支返回 2，契约测试报 `private_repo.py(rc=2)`。
    # 子命令后面跟 `--help` 同样只打帮助：只认 argv[0] 时 `project --help`
    # 会真的去生成 PROJECT.md / 建库（agy 第 83 轮 Probe D）。
    if (cmd in ("-h", "--help", "help")
            or "-h" in argv[1:] or "--help" in argv[1:]):
        print(_USAGE)
        return 0
    if (("--for-sync" in argv and argv != ["timeline", "--for-sync"])
            or (cmd in ("project", "timeline") and len(argv) > 1 and argv[1:] != ["--for-sync"])):
        print(_USAGE, file=sys.stderr)
        return 2
    if cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "notice":
        shown = notice_if_unconfigured()
        print(json.dumps({"notified": shown, "state": str(notice_state_path())}, ensure_ascii=False))
        return 0
    if cmd == "project":
        p = build_project()
        print(str(p) if p else "[ERROR] PROJECT.md 未生成（见 stderr）")
        return 0 if p else 1
    if cmd == "timeline":
        for_sync = "--for-sync" in argv
        try:
            p = build_timeline(for_sync=for_sync)
        except (policy.PolicyError, OSError) as exc:
            code = str(exc) if isinstance(exc, policy.PolicyError) else "local-io"
            print("[ERROR] 时间线未重建（%s）。请核对本机配置和目录后重试。" % code, file=sys.stderr)
            return 1
        if for_sync and p:
            print("已按当前同步开关重建本机 TIMELINE.md。未提交或上传。"
                  "请另运行 python scripts/sync_evolution.py --plan 核对入库结果。")
        else:
            print(str(p) if p else "[ERROR] TIMELINE.md 未生成（见 stderr）")
        return 0 if p else 1
    if cmd == "init":
        yes = "--yes" in argv
        dry = "--dry-run" in argv
        repo = None
        if "--repo" in argv:
            i = argv.index("--repo")
            if i + 1 < len(argv):
                repo = argv[i + 1]
        res = init(consent=yes, repo=repo, dry_run=dry)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res.get("reason") in ("no-consent", "dry-run"):
            # 干跑/未同意时**不写任何状态文件**（dry-run 承诺不碰磁盘）；
            # 提醒本身由 auto_router.main() 在真正派发时负责。
            return 0
        if res.get("created") and res.get("pushed"):
            return 0
        return 1
    print(_USAGE)
    return 2


if __name__ == "__main__":
    json_output = ((sys.argv[1:] or ["status"])[0] in ("status", "notice", "init")) and not any(
        flag in sys.argv[1:] for flag in ("-h", "--help"))
    configure_cli_streams(json_output=json_output)
    sys.exit(_cli(sys.argv[1:]))
