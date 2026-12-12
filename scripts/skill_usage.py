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
- 在 .evolution 私有库里，随 sync_private_evolution 一起推送到私有库
  （.evolution/.gitignore 未排除 stats/，实测 git check-ignore 不命中）。
- 隔离：AUTO_SKILLS_STATS_DIR 覆盖目录——回归用例指到临时目录，
  别往真账本里灌 T-* 探针（这条纪律来自生产库被测试污染的历史）。
- 纪律：写函数**永不抛异常**。统计写不进去是「少一条记录」，
  不该让路由失败（调用方是 build_smart_plan，它有 JSON 契约要守）。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from .runtime_io import append_jsonl, event_header, hostname as _hostname, note_optional_failure
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path:
        _sys.path.insert(0, _here)
    from runtime_io import append_jsonl, event_header, hostname as _hostname, note_optional_failure

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"

# 测试与多实例隔离：设了它就把账本写到该目录（与 AUTO_SKILLS_JOURNAL_DIR 同一思路：
# 只影响本进程及子进程，崩溃即失效，不改任何配置文件）。
STATS_DIR_ENV = "AUTO_SKILLS_STATS_DIR"

# 刻意不存用户原话：这个账本落在 .evolution/ 里，会随私有库推到 GitHub。
# 「各技能被派发了几次」不需要原文就能回答；而原话属于会话内容，
# 与 memory/ 层同一个口径（那一层默认还不随私有库走）。只留长度做量级参考。


def stats_dir() -> Path:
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
            return Path(raw).expanduser().resolve()
        except Exception:
            return None

    def _abs(val):
        raw = (val or "").strip()
        if not raw:
            return None
        try:
            p = Path(raw).expanduser()
            return p if p.is_absolute() else None
        except Exception:
            return None

    override = _dir_path(os.environ.get(STATS_DIR_ENV))
    if override:
        return override
    # 登记库隔离也必须跟随：_test_registry.py 只设 AUTO_SKILLS_REGISTRY_DIR 就跑 route，
    # 不跟随的话探针会写进真实账本，还会触发一次真实的私有库推送。
    reg_override = _dir_path(os.environ.get("AUTO_SKILLS_REGISTRY_DIR"))
    if reg_override:
        return reg_override / "stats"
    journal_override = _dir_path(os.environ.get("AUTO_SKILLS_JOURNAL_DIR"))
    if journal_override:
        return journal_override / "stats"
    # 第三道：跟随数据库隔离。`AUTO_SKILLS_DB_ISOLATE` 是本仓最通用的「我在测试里」信号
    # （_test_registry.py 只设它、不设日志目录，却会真跑 route）。
    db_isolate = _abs(os.environ.get("AUTO_SKILLS_DB_ISOLATE"))
    if db_isolate:
        return db_isolate.parent / "stats"
    return EVOLUTION_DIR / "stats"


def stats_file() -> Path:
    return stats_dir() / f"skill-usage-{_hostname()}.jsonl"


def _sync_engine_installed() -> bool:
    """同步引擎是否装在本目录：不在＝可选能力没装（正常跳过），不是故障。"""
    return (Path(__file__).resolve().parent / "sync_evolution.py").exists()


def maybe_auto_sync(source: str = "invoke") -> bool:
    """把私有库推上去（用户 2026-11-30：调用每轮都要上传私有库）。

    刻意**不**挂在 record_invocation 里：记账发生在 hook_* 写登记库之前，
    从记账点派生上传，子进程 git add -A 时本轮登记事件还没落盘，结果要么漏推、
    要么靠补轮多推一次（实测一次调用产生两个提交）。调用方应在所有 hook_* 之后调。

    失败一律吞掉：上传是副产品，不能把调用方拖下水。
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
        names: List[str] = []
        for s in (skills or []):
            # 只收字符串：把任意对象 str() 成技能名等于往账本里写垃圾键
            # （早期版本会记下 "{'not': 'a string'}" 这种条目，被回归抓到）。
            if not isinstance(s, str):
                continue
            name = s.strip()
            # 去重但保序：同一个技能在一次流水线里出现两次只记一次，
            # 否则「调用次数」会变成「流水线槽位次数」，跟用户的直觉不是一回事。
            if name and name not in names:
                names.append(name)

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


def read_rows(since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """读本机账本的全部可用行。坏行跳过——一行半截 JSON 不该拖垮整份统计。"""
    path = stats_file()
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                if since is not None:
                    ts = _parse_ts(obj.get("ts"))
                    if ts is not None and ts < since:
                        continue
                rows.append(obj)
    except Exception:
        return rows
    return rows


def bad_lines() -> int:
    """账本里有多少行读不出来（并发/写回事故留下的坏行）。

    读侧会跳过它们——一行半截 JSON 不该拖垮整份统计；但**不能让它们静默消失**：
    不做可见计数，账本少了几行而没人会发现（实测过一次：一行只剩尾段
    ` s"], "n_skills": 2…`，统计照常出数字，看起来一切正常）。
    """
    path = stats_file()
    if not path.exists():
        return 0
    bad = 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                s = raw.strip()
                if not s:
                    continue
                try:
                    if isinstance(json.loads(s), dict):
                        continue
                except Exception:
                    pass
                bad += 1
    except Exception:
        return bad
    return bad


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S")
    except Exception:
        return None


def _day_of(row: Dict[str, Any]) -> str:
    ts = str(row.get("ts") or "")
    return ts[:10] if len(ts) >= 10 else "?"


def report(days: Optional[int] = None) -> Dict[str, Any]:
    """
    聚合报告。`total_skill_calls` 才是「调用内部技能的次数」——
    它是所有路由的 n_skills 之和，而 total_routes 是「发生了多少次派发」。
    两者刻意分开：一次完整流程会派发多个技能，只看路由数会低估实际工作量。
    """
    since = None
    if days and days > 0:
        since = datetime.now() - timedelta(days=int(days))

    rows = read_rows(since=since)

    by_skill: Dict[str, int] = {}
    by_tier: Dict[str, int] = {}
    by_day: Dict[str, int] = {}
    by_mode: Dict[str, int] = {}
    total_calls = 0

    for row in rows:
        skills = row.get("skills") or []
        if not isinstance(skills, list):
            skills = []
        total_calls += len(skills)
        for name in skills:
            name = str(name or "").strip()
            if name:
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
        "book": str(stats_file()),
        "window_days": int(days) if days else None,
        "total_routes": len(rows),
        "total_skill_calls": total_calls,
        "unique_skills": len(by_skill),
        "avg_skills_per_route": round(total_calls / len(rows), 2) if rows else 0.0,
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

    rep = report(days=a.days)
    # 坏行数必须出现在输出里（含 --json）：读侧跳过它们是对的，但静默跳过等于
    # 让「账本少了记录」这件事永远不可见。
    rep["bad_lines"] = bad_lines()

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
    sys.exit(main())
