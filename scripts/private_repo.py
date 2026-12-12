# -*- coding: utf-8 -*-
"""私有库（skills-private）：项目说明 + 工作主线 + 首次使用提醒。

三件事，缺一不可：

1. **PROJECT.md** —— 这个项目是什么、能干什么。执行本 skill 的 agent 先读它，
   不必翻 SKILL.md 全文也能知道该调用哪些能力、边界在哪。
2. **TIMELINE.md** —— 某个时间点做了什么工作。日期取自三条来源的**并集**：
   `daily/<YYYY-MM-DD>.md`（人/agent 写的工作日志）+ `journal/ops-*.jsonl`（操作流水，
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
    from .runtime_io import note_optional_failure
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path:
        _sys.path.insert(0, _here)
    from runtime_io import note_optional_failure

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_memory as am  # noqa: E402

DEFAULT_REPO_NAME = "skills-private"
NOTICE_STATE = ".private-repo-notice"
# 两个入口放**私有库根目录**，不放 memory/：`sync.enabled` 默认关，关闭时
# sync_evolution 用 pathspec `:(exclude)memory` 把 memory/ 排出提交面——放里面的话，
# 要么被排除在私有库外（用户要的「能查到这个项目和时间线」直接落空），
# 要么靠 -f 强塞进去后再也不更新（时间线静默过期）。
PROJECT_REL = "PROJECT.md"
TIMELINE_REL = "TIMELINE.md"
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


_ISOLATION_ENVS = ("AUTO_SKILLS_DB_ISOLATE", "AUTO_SKILLS_STATS_DIR",
                   "AUTO_SKILLS_REGISTRY_DIR", "AUTO_SKILLS_MEMORY_DIR",
                   "AUTO_SKILLS_JOURNAL_DIR")
# 私有库里由本模块保证被忽略的运行期状态（新机器上 init 会写进 .gitignore）。
def _runtime_ignore() -> tuple:
    """私有库要忽略的运行期状态：**取 sync_evolution 的唯一清单**，再加本模块自己的两项。

    两份清单各自维护过一轮就漂移了（agy 第 67 轮指出）：少一行的后果是新机器上那个
    运行期文件被 `git add -A` 提交进私有库，多端来回冲突且暴露本机活动痕迹。
    """
    try:
        import sync_evolution as _se
        base = tuple(getattr(_se, "GITIGNORE_LINES", ()) or ())
    except Exception:
        base = ()
    if not base:
        base = ("db_spool/", "db_health.json", "db_cleanup.json", "db_sync_errors.log",
                "auto_skills.db", "hk-channel-state.json", "auto_sync.lock", "sync_auto.log",
                "registry/.push-*.json", "registry/.errors-*.log", "registry/.doctor-probe",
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

    放私有库里的两个后果都踩过：① 新建仓库时它会被 `git add -A` 提交进去，
    越过了「私有库只放这些文件」的白名单；② 同步到别的机器后，A 机的日期会压住
    B 机的提醒，新机器反而收不到「你还没建私有库」。
    """
    env = _notice_state_env()
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "auto-skills" if base else Path(tempfile.gettempdir()) / "auto-skills"
    return root / ("private-repo-notice-%s" % host())


# ── git / gh ────────────────────────────────────────────────────────────────
def _run(cmd: List[str], cwd: Path) -> Tuple[int, str, str]:
    env = dict(os.environ)
    # 非交互：没有终端时 git 会等凭据输入直到超时，表现为「命令挂住」。
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GCM_INTERACTIVE", "never")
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
        return 124, "", "命令超时: %s" % " ".join(cmd)
    except OSError as exc:
        return 126, "", "命令无法执行: %s: %s" % (" ".join(cmd), exc)


def get_remote() -> str:
    root = private_root()
    if not (root / ".git").exists():
        return ""
    rc, out, _ = _run(["git", "remote", "get-url", "origin"], root)
    return out.strip() if rc == 0 else ""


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
        "remote": remote,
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
    """清掉上一版放在 memory/ 里的旧副本（默认两份都清，调用方应按文件点名）。

    必须能按**单个文件**调用：以前一次删两份，`build_project()` 成功就把旧
    `memory/TIMELINE.md` 一起删了，紧接着 `build_timeline()` 因落点被拒失败——
    用户手里两份 TIMELINE 全没了（agy 第 69 轮实测 `unsafe-target legacy_tl_exists=False`）。
    """
    for rel in ([rel] if rel else LEGACY_RELS):
        p = memory_root() / rel
        try:
            if p.is_file() and not p.is_symlink() and getattr(p.stat(), "st_nlink", 1) <= 1:
                p.unlink()
        except OSError:
            pass


def _write(rel: str, text: str) -> Optional[Path]:
    global _LAST_ERROR
    p = _repo_target(rel)
    if p is None:
        _LAST_ERROR = _LAST_ERROR or "生成物落点被拒（%s 被链接改道或落在私有库根之外）" % rel
        return None
    try:
        p.write_text(text, encoding="utf-8")
    except OSError as exc:
        # 例如 PROJECT.md 是指向目录的 junction：write_text 抛 PermissionError，
        # 不接住就会把整个 init 变成未捕获异常（契约是「返回 None + 说清原因」）。
        _LAST_ERROR = "生成物写入失败（%s）: %s" % (rel, exc)
        print("[ERROR] 生成物写入失败: %s: %s" % (p, exc), file=sys.stderr)
        return None
    return p


def host() -> str:
    """本机标识，与 op_journal / skill_usage 的 `ops-<host>.jsonl` 同一口径。"""
    try:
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
    from skill_catalog import get_all_members
    for name, _label, cat, mode, pat, _stage in get_all_members():
        if mode == "baseline" or not pat:
            continue
        out.setdefault(str(cat), []).append(str(name))
    return out


def build_project() -> Optional[Path]:
    """写出 PROJECT.md（幂等：内容由仓库现状决定；落点被改道时返回 None）。"""
    global _LAST_ERROR
    _LAST_ERROR = ""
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
        "- `scripts/sync_evolution.py` —— 调用即推送私有库（受 `sync.enabled` 开关约束，默认关）。",
        "- `.evolution/memory/` —— 记忆层本体；`sync.enabled` 打开时随私有库同步，默认只在本地。",
        "",
        "## 想知道「某个时间做了什么」",
        "",
        "读同目录的 `TIMELINE.md`（按日期倒序：当天的工作条目 + 当日路由派发与操作流水条数）。",
        "",
        "---",
        "生成时间：%s · 机器：%s" % (datetime.now().strftime("%Y-%m-%d %H:%M"), host()),
        "",
    ]
    # 先写成功、再清旧副本：反过来时，一旦落点被围栏拒绝，旧副本已经删光，
    # 用户手里一份都不剩（agy 第 68 轮实测：TIMELINE 被硬链拦下后两份旧副本全没了）。
    p = _write(PROJECT_REL, "\n".join(lines))
    if p is not None:
        _drop_legacy(PROJECT_REL)      # 只清自己这份的旧副本
    return p


# ── TIMELINE.md：某天做了什么工作 ───────────────────────────────────────────
def _daily_entries(mem: Path, day: str, limit: int = 12) -> Tuple[List[str], int]:
    """当天的工作条目（按 `§` 切，取每条的**首行**），返回 (条目首行, **有内容的**条数)。

    以前是「取文件前 5 个非空行」：一天写了 8-9 条时会静默丢掉后 4 条，
    而时间线正是用来看「那天到底做了什么」的，丢条目等于把功能抹掉一半。
    现在：读文件也过落点围栏（日报被换成硬链时不把层外文本读进来）、
    剥 BOM、并且只把**真有正文**的条目计数——只有标题的空日报不该冒充 1 条。
    """
    p = am._landing("daily/%s.md" % day)
    if p is None or not p.exists():
        return [], 0
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], 0
    entries = am.split_entries(text) or ([text] if text.strip() else [])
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
    return heads[:limit], len(heads)


def _jsonl_days(paths: List[Path], key: str = "ts") -> set:
    days = set()
    for p in paths:
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    try:
                        row = json.loads(ln)
                    except Exception:
                        continue
                    if not isinstance(row, dict):
                        continue
                    d = str(row.get(key, ""))[:10]
                    if _DAY_RE.match(d):
                        days.add(d)
        except OSError:
            continue
    return days


def _jsonl_per_day(paths: List[Path], day: str, key: str = "ts") -> int:
    n = 0
    for p in paths:
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    try:
                        row = json.loads(ln)
                    except Exception:
                        continue
                    if not isinstance(row, dict):
                        continue
                    if str(row.get(key, "")).startswith(day):
                        n += 1
        except OSError:
            continue
    return n


def _ledger_top(mem: Path, day: str, k: int = 3) -> Tuple[int, List[str]]:
    """当天的路由派发次数与前 k 个成员（一行派发算一次，不去重）。"""
    counts: Dict[str, int] = {}
    total = 0
    for p in sorted((mem.parent / "stats").glob("skill-usage-*.jsonl")):
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    try:
                        row = json.loads(ln)
                    except Exception:
                        continue
                    if not isinstance(row, dict):
                        continue
                    if not str(row.get("ts", "")).startswith(day):
                        continue
                    total += 1
                    _sk = row.get("skills")
                    if not isinstance(_sk, list):
                        continue  # skills 写成数字/字符串的行：跳过计数，别让一行脏数据拖垮整份时间线
                    for s in _sk:
                        counts[str(s)] = counts.get(str(s), 0) + 1
        except OSError:
            continue
    top = [name for name, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:k]]
    return total, top


def build_timeline(max_days: int = 60) -> Optional[Path]:
    """写出 TIMELINE.md：按日期倒序，每天的工作条目 + 当日路由派发/操作流水。"""
    global _LAST_ERROR
    _LAST_ERROR = ""
    mem = memory_root()
    mem.mkdir(parents=True, exist_ok=True)
    ops = sorted((mem.parent / "journal").glob("ops-*.jsonl"))
    led = sorted((mem.parent / "stats").glob("skill-usage-*.jsonl"))
    daily_days = {p.stem for p in (mem / "daily").glob("*.md") if _DAY_RE.match(p.stem)}
    days = sorted(daily_days | _jsonl_days(ops) | _jsonl_days(led), reverse=True)[:max_days]
    lines = [
        "# TIMELINE · 哪一天做了什么工作",
        "",
        "> 自动生成：日期取 `daily/<日期>.md` + `journal/ops-*.jsonl` + `stats/skill-usage-*.jsonl` 的并集"
        "（只写日志没写日记的日子也算）。",
        "> 不要手改（下次生成会覆盖）；要补内容就写 `agent_memory.py append daily`。",
        "> 明细小节只展开最近 %d 天（表格仍是全部 %d 天）；更早的细节读 `daily/<日期>.md`。"
        % (_DETAIL_DAYS, max_days),
        "",
        "| 日期 | 工作条目 | 当日路由派发 |",
        "| --- | --- | --- |",
    ]
    cache: Dict[str, Tuple[List[str], int]] = {}
    for day in days:
        heads, n_ent = _daily_entries(mem, day)
        cache[day] = (heads, n_ent)
        n_led, _top = _ledger_top(mem, day)
        if heads:
            summ = heads[0][:80] + ("…" if len(heads[0]) > 80 else "")
            if n_ent > 1:
                summ += "（共 %d 条）" % n_ent
        elif n_led or _jsonl_per_day(ops, day):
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
        n_led, top = _ledger_top(mem, day)
        n_ops = _jsonl_per_day(ops, day)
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
    lines += ["---", "生成时间：%s · 机器：%s" % (datetime.now().strftime("%Y-%m-%d %H:%M"), host()), ""]
    p = _write(TIMELINE_REL, "\n".join(lines))
    if p is not None:
        _drop_legacy(TIMELINE_REL)     # 只清自己这份的旧副本
    return p


# ── init：用户同意才建 ──────────────────────────────────────────────────────
def _push_and_report(root: Path) -> Dict[str, object]:
    """推送并**如实**回报结果。

    私有库的推送可能因为没配远端、凭据过期、网络失败而失败；失败时 `created` 仍可为真
    （仓库与远端都已经建出来了），但必须让调用方看见 `pushed=False` 与原始错误，
    不能因为「仓库建好了」就假装一切都成（用户会以为数据已经安全上云）。
    """
    rc, out, err = _run(["git", "push", "-u", "origin", "HEAD:main"], root)
    msg = (err or out).strip()
    return {"pushed": rc == 0, "error": None if rc == 0 else (msg[:300] or "push failed")}


def _ensure_gitignore(root: Path) -> bool:
    """确保私有库自己忽略运行期状态；返回 False 表示**没能保证**（调用方必须中止提交）。

    返回布尔而不是静默 return：以前拒绝写入后 init 照样 `git add -A` 推送，
    结果该被忽略的运行期状态反而被提交进私有库（agy 第 68 轮实测）。
    """
    p = root / ".gitignore"
    # 守卫必须在「读内容 / 判断缺哪些行」**之前**：以前先判断「没有缺行」就 return True，
    # 于是一份内容齐全的硬链/软链 .gitignore 直接放行；软链还会被 git 按 120000 提交
    # （Git 不跟随链接的 .gitignore），运行期状态照样进库（agy 第 69 轮实测）。
    if _is_reparse(p) or (p.exists() and getattr(p.stat(), "st_nlink", 1) > 1):
        print("[ERROR] 私有库 .gitignore 是链接/硬链，拒绝写入也不再继续建库: %s" % p,
              file=sys.stderr)
        return False
    try:
        cur = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
    except OSError:
        return False
    have = {ln.strip() for ln in cur.splitlines()}
    missing = [ln for ln in _runtime_ignore() if ln.strip() not in have]
    if not missing:
        return True
    try:
        text = (cur.rstrip("\n") + "\n\n" if cur.strip() else "") + "\n".join(missing) + "\n"
        p.write_text(text, encoding="utf-8")
    except OSError as exc:
        print("[ERROR] 私有库 .gitignore 写入失败: %s" % exc, file=sys.stderr)
        return False
    return True


def _head_exists(root: Path) -> bool:
    rc, _out, _err = _run(["git", "rev-parse", "--verify", "HEAD"], root)
    return rc == 0


def _sync_enabled() -> bool:
    """记忆层是否随私有库同步（单一来源：`sync.enabled`，默认关）。"""
    try:
        return bool(am.sync_enabled())
    except Exception:
        return False


def _plan(root: Path, name: str) -> List[str]:
    """`init` 会做什么（dry-run 与失败提示共用同一份，避免说一套做一套）。"""
    steps = [
        "确保 %s/.gitignore 忽略运行期状态" % root,
        "git init -b main（若还不是 git 仓库）",
        "写 %s 与 %s（私有库根目录，不在 memory/ 里）" % (PROJECT_REL, TIMELINE_REL),
        "git add + git commit（首次提交必须在建远端之前，否则 gh --push 必失败）",
    ]
    if not _sync_enabled():
        steps.insert(3, "提交面排除 memory/（sync.enabled 关闭，与 sync_evolution 同一口径）")
    steps += [
        "gh repo create %s --private --source . --remote origin" % name,
        "git push -u origin HEAD:main",
    ]
    return steps


def _commit_scope_args() -> List[str]:
    """add / diff / commit 三处必须共用的提交范围。

    sync 关闭时排除 memory/。只把这个范围放在 `git add` 上是假守卫：
    `git commit` 提交的是**索引**，索引里早先被别的路径暂存的 memory/ 改动
    照样会被提交（codex 第 127 轮复核 + 临时仓库复现：
    `git add -A -- . :(exclude)memory` 之后 `git commit -m` 仍带进 memory/LEAK.txt）。
    """
    return [] if _sync_enabled() else ["--", ".", ":(exclude)memory"]


def stage_and_commit(root: Path, message: str) -> Dict[str, object]:
    """按同一范围暂存、判断有无改动、再提交。

    返回 {"ok": bool, "reason": str, "error": str, "committed": bool}。
    三步共用 `_commit_scope_args()` 是这条契约的全部意义：范围只在 add 上生效时，
    别的路径早已暂存的 memory/ 照样会被 commit 带走。
    """
    scope = _commit_scope_args()
    rc, out, err = _run(["git", "add", "-A"] + scope, root)
    if rc != 0:
        return {"ok": False, "reason": "git-add-failed",
                "error": (err or out).strip()[:300]}
    # 有没有暂存内容用 `git diff --cached --quiet` 判（rc 0=无改动，1=有改动），
    # 不靠 commit 的英文输出：`nothing to commit` / `nothing added to commit but untracked
    # files present` 是两种文案，按文案判会把幂等重跑误报成 git-commit-failed（实测踩过）。
    # 这个判断也必须收窄到同一范围：只看整个索引时，只有 memory/ 有暂存改动就会被判成
    # 「有改动」，接着 commit 在这个范围内无内容、返回非零，幂等重跑变成假失败。
    rc_d, out, err = _run(["git", "diff", "--cached", "--quiet"] + scope, root)
    if rc_d not in (0, 1):
        # 其它取值是 diff 本身出错（超时 124、命令不存在 127…）：不能当成「有改动」
        # 继续提交，否则掩盖原始错误（codex 第 127 轮同类问题表）。
        return {"ok": False, "reason": "git-diff-failed",
                "error": (err or out).strip()[:300]}
    if rc_d == 0:
        return {"ok": True, "reason": "", "error": "", "committed": False}
    rc, out, err = _run(["git", "commit", "-m", message] + scope, root)
    if rc != 0:
        return {"ok": False, "reason": "git-commit-failed",
                "error": (out + err).strip()[:300]}
    return {"ok": True, "reason": "", "error": "", "committed": True}


def init(consent: bool = False, repo: Optional[str] = None,
         dry_run: bool = False) -> Dict[str, object]:
    """建立私有库。

    consent=False（默认）**不做任何事**，只返回未建立与原因——调用方负责把提醒转达给用户。
    dry_run=True 只返回将执行的命令，不碰磁盘、不联网、不写任何状态文件。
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
        return {"created": False, "reason": "dry-run", "repo": name,
                "plan": _plan(root, name)}
    if not consent:
        return {"created": False, "reason": "no-consent", "repo": name}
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

    if not _ensure_gitignore(root):
        return {"created": False, "reason": "gitignore-unsafe", "repo": name,
                "error": "私有库 .gitignore 是链接或写入失败：继续提交会把运行期状态提交上去"}
    if not (root / ".git").exists():
        rc, out, err = _run(["git", "init", "-b", "main"], root)
        if rc != 0:  # 老 git 不认 -b
            rc, out, err = _run(["git", "init"], root)
        if rc != 0:
            return {"created": False, "reason": "git-init-failed", "repo": name,
                    "error": (err or out).strip()[:300]}

    proj = build_project()
    if proj is None:
        # 立即中止：成员表为空时写 TIMELINE 毫无意义，而且它会让「写了一半」的仓库
        # 被提交上去（agy 第 68 轮实测：members-empty 仍写出了 TIMELINE.md）。
        _why = _LAST_ERROR or "生成物未生成"
        _reason = "members-empty" if "成员表" in _why else "unsafe-target"
        return {"created": False, "reason": _reason, "repo": name, "error": _why}
    tl = build_timeline()
    if tl is None:
        _why = _LAST_ERROR or "生成物未生成"
        _reason = "members-empty" if "成员表" in _why else "unsafe-target"
        return {"created": False, "reason": _reason, "repo": name, "error": _why}

    _sc = stage_and_commit(root, "chore: init private repo (project + timeline)")
    if not _sc.get("ok"):
        return {"created": False, "reason": _sc.get("reason"), "repo": name,
                "error": _sc.get("error")}
    committed = bool(_sc.get("committed"))
    if not _head_exists(root):
        return {"created": False, "reason": "no-commit", "repo": name,
                "error": "仓库没有任何提交（git commit 未生效），不建远端"}

    remote = get_remote()
    if not remote:
        if not gh_available():
            return {"created": False, "reason": "no-gh", "repo": name, "committed": committed,
                    "error": "找不到 gh（GitHub CLI）。装好并 `gh auth login` 后重跑，"
                             "或用 `sync_evolution.py --set-remote <url>` 指向已有私有库"}
        rc, out, err = _run(["gh", "repo", "create", name, "--private",
                             "--source", ".", "--remote", "origin"], root)
        if rc != 0:
            return {"created": False, "reason": "gh-create-failed", "repo": name,
                    "committed": committed, "error": (err or out).strip()[:300]}
        remote = get_remote()
    push = _push_and_report(root)
    return {"created": True, "reason": "created", "repo": name, "remote": remote or "",
            "committed": committed, "pushed": push["pushed"], "error": push["error"]}


# ── CLI ─────────────────────────────────────────────────────────────────────
_USAGE = ("用法: private_repo.py [status|project|timeline|notice|"
          "init --yes [--dry-run] [--repo 名]]")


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
        p = build_timeline()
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
    sys.exit(_cli(sys.argv[1:]))
