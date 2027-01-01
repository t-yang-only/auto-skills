#!/usr/bin/env python3
"""
skill_usage.py — 内部子技能调用计数（auto-skills 把任务派发给自家族成员的次数）

与 op_journal 的分工，别混用：
  op_journal   记「对外动作」——拉取 / 推送 / 下载 / 记忆。低频，每次同步一条。
  skill_usage  记「对内派发」——本次路由把任务交给了哪几个内部技能。每次路由都发生。

为什么不复用 journal：混进 ops-*.jsonl 会让真正稀少的对外动作淹没在几十倍于它的
路由记录里，反过来路由统计也会被同步事件打断。两个形状不同的流各占各的文件。

- 落点：.evolution/stats/skill-usage-<host>.jsonl
- 一机一文件（与 journal 同纪律）：多端各自只追加自己的文件，git 不会互相覆盖。
- 位于 .evolution 时，是否同步取决于 sync_stats 开关和私有库逐文件审核
  （.evolution/.gitignore 未排除 stats/，实测 git check-ignore 不命中）。
- 隔离：AUTO_SKILLS_STATS_DIR 覆盖目录——回归用例指到临时目录，
  别往真账本里灌 T-* 探针（这条纪律来自生产库被测试污染的历史）。
- 纪律：写函数**永不抛异常**。统计写不进去是「少一条记录」，
  不该让路由失败（调用方是 build_smart_plan，它有 JSON 契约要守）。
"""

from __future__ import annotations

import json
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import (
        EvolutionRootError, StrictJSONDecoder, append_jsonl, checked_isolation_state, checked_jsonl_opener,
        configure_cli_streams, event_header, hostname as _hostname,
        is_link_stat, note_optional_failure, validate_evolution_root,
    )
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    if str(SCRIPT_DIR) not in sys.path and not any(
            isinstance(entry, str) and Path(os.path.abspath(entry)) == SCRIPT_DIR for entry in sys.path):
        sys.path.insert(0, str(SCRIPT_DIR))
    from runtime_io import (
        EvolutionRootError, StrictJSONDecoder, append_jsonl, checked_isolation_state, checked_jsonl_opener,
        configure_cli_streams, event_header, hostname as _hostname,
        is_link_stat, note_optional_failure, validate_evolution_root,
    )

SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"

# 测试与多实例隔离：设了它就把账本写到该目录（与 AUTO_SKILLS_JOURNAL_DIR 同一思路：
# 只影响本进程及子进程，崩溃即失效，不改任何配置文件）。
STATS_DIR_ENV = "AUTO_SKILLS_STATS_DIR"

# 刻意不存用户原话：这个账本落在 .evolution/ 里，会随私有库推到 GitHub。
# 「各技能被派发了几次」不需要原文就能回答；而原话属于会话内容，
# 与 memory/ 层同一个口径（那一层默认还不随私有库走）。只留长度做量级参考。


def _default_stats_dir() -> Path:
    try:
        return validate_evolution_root(EVOLUTION_DIR) / "stats"
    except EvolutionRootError as exc:
        raise ValueError("统计私有目录不可用") from exc


def _stats_folder(path: Path) -> Path:
    """显式指定的目录允许解析到本机外部路径，但不得经其下的 stats 链接继续跳转。"""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return path
    if is_link_stat(st) or not stat.S_ISDIR(st.st_mode):
        raise ValueError("技能统计目录不是普通目录")
    return path


def stats_dir(*, require_valid: bool = False) -> Path:
    """账本目录。优先级：显式统计目录 > 登记库 > 操作日志 > 绝对数据库路径 > 默认目录。

    为什么要「跟随日志隔离」：`_test_project_registry.py` 与 `_test_registry.py` 会真跑
    `auto_router.py route`，而它们现成的隔离手段是 isolate_journal()。让账本落进同一个
    临时树，等于「已经隔离了操作日志的测试自动隔离了账本」——不必去改那些正在被别人
    维护的测试文件。反例代价与 isolate_registry 的 docstring 里那条一样：`.evolution/`
    是要推到 GitHub 私有库的，漏隔离等于每跑一次回归就往跨端共享的账本里灌假路由。
    """
    # 目录类变量（STATS/REGISTRY/JOURNAL）与兄弟模块口径一致：支持 `~/` 与相对路径，
    # 一律 expanduser + resolve 成绝对路径（project_registry / op_journal 就是这么做的）。
    # 若在这里「相对路径不照收、静默回落 .evolution/stats」，调用方明确要求的隔离会被
    # 改写成「污染真实账本」（同时 sync_evolution 因变量非空而抑制推送，极难排查）——
    # agy 第 47 轮第 5 项。DB_ISOLATE 仍**必须绝对**：db_sync 对 `"1"` 这类值直接报错，
    # 这里照收会在 cwd 造出 `1/stats`。
    def _dir_path(val):
        raw = (val or "").strip()
        if not raw:
            return None
        try:
            path = Path(raw).expanduser()
            if os.path.lexists(path) and not path.is_dir():
                raise ValueError("统计目录不可用")
            return path.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            # 显式隔离失效时必须停止；回退到默认账本会把测试写进真实统计。
            raise ValueError("技能统计隔离目录无法解析") from exc

    override = _dir_path(os.environ.get(STATS_DIR_ENV))
    if override:
        return _stats_folder(override)
    # 登记库隔离也必须跟随：_test_registry.py 只设 AUTO_SKILLS_REGISTRY_DIR 就跑 route，
    # 不跟随的话探针会写进真实账本，还会触发一次真实的私有库推送。
    reg_override = _dir_path(os.environ.get("AUTO_SKILLS_REGISTRY_DIR"))
    if reg_override:
        return _stats_folder(reg_override / "stats")
    journal_override = _dir_path(os.environ.get("AUTO_SKILLS_JOURNAL_DIR"))
    if journal_override:
        return _stats_folder(journal_override / "stats")
    # 第三道：跟随数据库隔离。`AUTO_SKILLS_DB_ISOLATE` 是本仓最通用的「我在测试里」信号
    # （_test_registry.py 只设它、不设日志目录，却会真跑 route）。
    raw = (os.environ.get("AUTO_SKILLS_DB_ISOLATE") or "").strip()
    if raw:
        try:
            state = checked_isolation_state(Path(raw))
        except (OSError, ValueError):
            # 保留旧 stats_dir() 的目录查询语义。真正读写一律要求有效落点，
            # 防止数据库隔离路径无效时触碰实际用户的统计。
            if require_valid:
                raise
        else:
            return _stats_folder(state.parent / "stats")
    return _stats_folder(_default_stats_dir())


def stats_file() -> Path:
    return stats_dir(require_valid=True) / f"skill-usage-{_hostname()}.jsonl"


def _sync_engine_installed() -> bool:
    """同步引擎是否装在本目录：不在＝可选能力没装（正常跳过），不是故障。"""
    return (Path(__file__).resolve().parent / "sync_evolution.py").exists()


def maybe_auto_sync(source: str = "invoke") -> bool:
    """在路由、名册及项目登记等本地写入结束后，至多调度一次私有库自动同步。

    调用方先完成所有登记，再调用这里。若从 record_invocation 提前调度，
    本轮后续记录可能还没落盘。同步层检查本机 private_sync.auto_push、
    AUTO_SKILLS_SYNC_DISABLE、隔离目录、部署来源和私有远端，逐文件审核变更。
    返回 True 仅表示已安排后台检查。正常跳过或调度失败都不阻断主调用。
    """
    try:
        if __package__:  # python -m scripts.<x> / from scripts import x：包内相对导入
            from . import sync_evolution
        else:
            import sync_evolution
        return bool(sync_evolution.auto_sync_private_evolution(reason=source or "invoke"))
    except ImportError as error:
        # 判据是「引擎文件在不在」，不是异常名：包模式 `from . import sync_evolution` 在文件
        # 缺失时抛 ImportError（name 指向包），而引擎内部缺依赖时也可能抛名字里带
        # sync_evolution 的 ModuleNotFoundError —— 只看名字两个方向都会判错。
        if not _sync_engine_installed():
            return False
        note_optional_failure("自动同步调度", error)
        return False
    except Exception as error:
        # 「未启用 / 被隔离 / 撞锁」走的是 return False 的正常跳过分支，不经过这里；
        # 能到这里就是真实故障，必须让调用方在 stderr 看见。
        note_optional_failure("自动同步调度", error)
        return False


def _skill_names(skills: Iterable[str]) -> List[str]:
    """读写共用同一口径。每个非空字符串在同一次派发内只记一次，保留首次出现顺序。"""
    if isinstance(skills, str):
        skills = (skills,)
    names: List[str] = []
    seen = set()
    for item in skills or ():
        if not isinstance(item, str):
            continue
        name = item.strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def record_invocation(
    skills: Iterable[str],
    tier: str = "",
    mode: str = "",
    focus: Optional[str] = None,
    source: str = "",
    query: str = "",
) -> bool:
    """
    记一次「内部技能被调用」。一行一条，行内含本次涉及的技能名。

    两个入口共用它，缺一个账本就只反映纸面：
      · 路由派发（build_smart_plan）：决定「本该派给谁」；
      · 台账命令（nm_register 的 claim/done）：这个母技能被 agent 真正使唤的地方。

    返回是否写成。**永不抛异常**：序列化也包在 try 内——
    「写账本不抛」是本模块对调用方的唯一承诺（非 UTF-8 的 agent 输入是真实存在的）。
    """
    try:
        names = _skill_names(skills)
        entry = event_header("route.dispatch")
        entry.update({
            "source": source or None,
            "tier": (tier or None),
            "mode": (mode or None),
            "focus": (focus or None),
            "skills": names,
            "n_skills": len(names),
            "query_len": len(str(query or "")),
        })
        return append_jsonl(stats_file(), entry)
    except Exception:
        return False


def record_route(
    query: str,
    tier: str,
    skills: Iterable[str],
    mode: str = "auto",
    focus: Optional[str] = None,
    source: str = "auto_router",
) -> bool:
    """路由派发的记账入口（build_smart_plan 用）。语义见 record_invocation。"""
    return record_invocation(
        skills, tier=tier, mode=mode, focus=focus, source=source, query=query)


def _read_stats_file(errors: Optional[List[str]] = None) -> Optional[Path]:
    try:
        return stats_file()
    except (OSError, RuntimeError, ValueError) as exc:
        if errors is None:
            note_optional_failure("解析技能统计目录", exc)
        else:
            errors.append(type(exc).__name__)
        return None


def _book_items(path: Optional[Path], since: Optional[datetime] = None,
                errors: Optional[List[str]] = None) -> Iterator[Optional[Dict[str, Any]]]:
    """单遍遍历，空行跳过，坏行返回 None。日期筛选只对能解析时间的记录生效。"""
    if path is None:
        return
    cutoff_utc = None
    try:
        decode = StrictJSONDecoder().decode
        # 保留换行兼容性并逐行识别损坏的 UTF-8，避免替换字节后计入伪技能。
        with open(path, "r", encoding="utf-8", errors="surrogateescape", opener=checked_jsonl_opener) as stream:
            first = True
            for raw in stream:
                if first:
                    # 兼容旧 BOM，残缺的 UTF-8 前缀仍作为坏行报告。
                    raw = raw.removeprefix("\ufeff")
                    first = False
                if not raw or raw.isspace():
                    continue
                try:
                    if not raw.isascii():
                        # surrogateescape 暂存的非法字节不能重新编码为 UTF-8，整行按坏行统计。
                        raw.encode("utf-8")
                    obj = decode(raw)
                except (ValueError, RecursionError):
                    obj = None
                if not isinstance(obj, dict):
                    yield None
                    continue
                if since is not None:
                    ts = _parse_ts(obj.get("ts"))
                    if ts is not None:
                        if ts.tzinfo is None and since.tzinfo is None:
                            if ts < since:
                                continue
                        else:
                            # 无偏移量的旧记录按当时的本机时区解释，混合记录统一比较 UTC。
                            try:
                                if cutoff_utc is None:
                                    cutoff_utc = since.astimezone(timezone.utc)
                                if ts.astimezone(timezone.utc) < cutoff_utc:
                                    continue
                            except (OSError, OverflowError, ValueError):
                                # 超出平台本地时间范围的旧记录，沿用未知时间不滤掉的规则。
                                pass
                yield obj
    except FileNotFoundError:
        # 新机器没有统计文件，等同于空账本。
        return
    except OSError as exc:
        if errors is None:
            note_optional_failure("读取技能统计", exc)
        else:
            errors.append(type(exc).__name__)


def read_rows(since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """保留既有列表接口。大文件的聚合直接使用迭代器，避免常驻整份账本。"""
    return [row for row in _book_items(_read_stats_file(), since) if row is not None]


def bad_lines() -> int:
    """独立查询坏行数，口径与报告一致。"""
    return sum(row is None for row in _book_items(_read_stats_file()))


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    stamp = value.strip()
    try:
        if len(stamp) >= 19 and stamp[10] in "Tt ":
            if stamp.endswith(("Z", "z")):
                stamp = stamp[:-1] + "+00:00"
            try:
                return datetime.fromisoformat(stamp)
            except ValueError:
                # Python 3.10 只接受固定小数位数和带冒号的偏移量。
                import re
                match = re.fullmatch(r"(?:[.,]([0-9]+))?(?:([+-][0-9]{2}):?([0-9]{2}))?", stamp[19:])
                if not match:
                    return None
                digits, hour, minute = match.groups()
                extra = "." + digits[:6].ljust(6, "0") if digits else ""
                offset = f"{hour}:{minute}" if hour else ""
                return datetime.fromisoformat(stamp[:19] + extra + offset)
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S")
    except (ValueError, OverflowError):
        return None


def _day_of(row: Dict[str, Any]) -> str:
    value = row.get("ts")
    if not isinstance(value, str) or len(value) < 10:
        return "?"
    if len(value) > 19:
        ts = _parse_ts(value)
        if ts is not None and ts.tzinfo is not None:
            try:
                return ts.astimezone().date().isoformat()
            except (OSError, ValueError, OverflowError):
                pass
    return value[:10]


def report(days: Optional[int] = None) -> Dict[str, Any]:
    """
    聚合报告。`total_skill_calls` 才是「调用内部技能的次数」——
    它按每条账本内的有效技能名去重计数，total_routes 是「发生了多少次派发」。
    两者刻意分开：一次完整流程会派发多个技能，只看路由数会低估实际工作量。
    """
    since = None
    if days and days > 0:
        try:
            since = datetime.now() - timedelta(days=int(days))
        except OverflowError:
            since = datetime.min

    errors: List[str] = []
    book = _read_stats_file(errors)
    total_routes = 0
    malformed = 0

    by_skill: Dict[str, int] = {}
    by_tier: Dict[str, int] = {}
    by_day: Dict[str, int] = {}
    by_mode: Dict[str, int] = {}
    total_calls = 0

    for row in _book_items(book, since, errors):
        if row is None:
            malformed += 1
            continue
        total_routes += 1
        raw_skills = row.get("skills")
        if isinstance(raw_skills, (list, str)):
            skills = _skill_names(raw_skills)
            total_calls += len(skills)
            for name in skills:
                by_skill[name] = by_skill.get(name, 0) + 1
        tier = str(row.get("tier") or "UNKNOWN")
        by_tier[tier] = by_tier.get(tier, 0) + 1
        mode = str(row.get("mode") or "auto")
        by_mode[mode] = by_mode.get(mode, 0) + 1
        day = _day_of(row)
        by_day[day] = by_day.get(day, 0) + 1

    def _ranked(d: Dict[str, int]) -> List[Dict[str, Any]]:
        items = sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))
        out = []
        for name, count in items:
            share = (count / total_calls * 100.0) if total_calls else 0.0
            out.append({"skill": name, "count": count, "share_pct": round(share, 1)})
        return out

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "host": _hostname(),
        "book": str(book) if book is not None else None,
        "window_days": int(days) if days else None,
        "bad_lines": malformed,
        **({"read_error": errors[0]} if errors else {}),
        "total_routes": total_routes,
        "total_skill_calls": total_calls,
        "unique_skills": len(by_skill),
        "avg_skills_per_route": round(total_calls / total_routes, 2) if total_routes else 0.0,
        "by_skill": _ranked(by_skill),
        "by_tier": _ranked_int(by_tier),
        "by_mode": _ranked_int(by_mode),
        "by_day": [{"day": k, "routes": v} for k, v in sorted(by_day.items())],
    }


def _ranked_int(d: Dict[str, int]) -> List[Dict[str, Any]]:
    return [{"key": k, "routes": v}
            for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))]


def main(argv: Optional[List[str]] = None) -> int:
    """`auto_router.py usage [--days N] [--json] [--top N]`"""
    import argparse

    args = list(argv if argv is not None else sys.argv[1:])
    ap = argparse.ArgumentParser(
        prog="auto_router.py usage",
        description="内部子技能调用统计（auto-skills 派发给自己成员的次数）")
    ap.add_argument("--days", type=int, default=0, help="只看最近 N 天（0 = 全部）")
    ap.add_argument("--top", type=int, default=20, help="技能榜最多显示几条（默认 20）")
    ap.add_argument("--json", action="store_true", help="输出 JSON，便于脚本消费")
    a = ap.parse_args(args)

    if a.days < 0:
        ap.error("--days 必须为非负数")
    rep = report(days=a.days)
    if "read_error" in rep:
        print(f"[ERROR] 读取技能调用统计失败（{rep['read_error']}），结果可能不完整。", file=sys.stderr)
        if a.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 1

    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    window = f"最近 {rep['window_days']} 天" if rep["window_days"] else "全部历史"
    print(f"\n📊 内部子技能调用统计 — 主机 {rep['host']}")
    print(f"   账本: {rep['book']}")
    if rep["bad_lines"]:
        print(f"   ⚠️ 账本有 {rep['bad_lines']} 行无法解析（并发/写回痕迹，统计已跳过）")
    print(f"   窗口: {window} | 路由 {rep['total_routes']} 次 | "
          f"内部技能调用 {rep['total_skill_calls']} 次 | "
          f"覆盖 {rep['unique_skills']} 个技能 | "
          f"平均每次派发 {rep['avg_skills_per_route']} 个")

    if not rep["total_routes"]:
        print("\n   （该窗口内还没有记录。账本从本功能上线后开始累积——"
              "历史路由没有留下成功记录，无法回溯。）\n")
        return 0

    print("\n按技能（被派发次数）")
    top = rep["by_skill"][: max(1, a.top)]
    width = max((len(x["skill"]) for x in top), default=8)
    for i, row in enumerate(top, 1):
        bar = "█" * max(1, round(row["share_pct"] / 4)) if row["share_pct"] else ""
        print(f"   {i:>3}. {row['skill']:<{width}}  {row['count']:>4} 次  "
              f"{row['share_pct']:>5.1f}%  {bar}")
    rest = len(rep["by_skill"]) - len(top)
    if rest > 0:
        print(f"   … 另有 {rest} 个技能（用 --top 放宽）")

    print("\n按档位")
    for row in rep["by_tier"]:
        print(f"   {row['key']:<12} {row['routes']:>4} 次路由")

    print("\n按日")
    for row in rep["by_day"][-14:]:
        print(f"   {row['day']}   {row['routes']:>4} 次路由")
    if len(rep["by_day"]) > 14:
        print(f"   … 共 {len(rep['by_day'])} 天")
    print()
    return 0


if __name__ == "__main__":
    configure_cli_streams(json_output="--json" in sys.argv[1:])
    sys.exit(main())
