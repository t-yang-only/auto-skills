#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
op_journal.py — auto-skills 操作日志（私有库拉取 / 技能下载 / 技能卸载 / 私有库上传 / 记忆）
================================================================================
为什么需要它：
    「拉取私有库 → 下载技能 → 上传回私有库 → 记下学到的东西」这条链路原本四散在
    sync_evolution.py、tool_onboarder.py、obsidian_bridge.py 里，各自 print 一行就完事，
    跑完之后**没有任何地方能回答「昨天到底同步了什么、哪个技能是从哪来的」**。
    本模块给这条链路一个统一的、追加写入的落点。

落在哪里（以及为什么不放别处）：
    `.evolution/journal/ops-<主机名>.jsonl` —— 每台机器**只写自己那个文件**。
    私有库要跨端同步，但同一个文件被多台机器追加会在 git 里制造冲突；按主机名分文件
    就把「多端历史」与「单端追加」两件事同时拿到（原先 .gitignore 整个 journal/ 的
    理由正是前者，按主机名分文件后这个理由不再成立）。

写入纪律：
    1. **日志失败绝不影响主流程** —— record() 内部吞异常并返回 False，调用方不必 try；
    2. **单行单次 write** —— 多进程并发追加时靠 O_APPEND 保证整行不撕裂；
    3. **不记凭据** —— 只记事件与结构性事实（commit sha、路径、条数），密钥值一律不写。

用法：
    python scripts/op_journal.py --tail 20            # 看最近 20 条
    python scripts/op_journal.py --stats              # 按事件名聚合
    python scripts/op_journal.py --grep 私有库        # 关键字检索
    python scripts/op_journal.py --note "某条事实" --tags 约定,踩坑   # 记一条记忆
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
EVOLUTION_DIR = SKILL_ROOT / ".evolution"

# 测试与多实例隔离：设了它就把日志写到该目录（与 db_sync 的 AUTO_SKILLS_DB_ISOLATE 同一思路：
# 只影响本进程及子进程，崩溃即失效，不改任何配置文件）。
JOURNAL_DIR_ENV = "AUTO_SKILLS_JOURNAL_DIR"

# 事件名登记表。登记的会被 --stats 归到「已知事件」，不认识的照样写入（宽松耦合：
# 新增一个动作不该被日志模块拦住），只是归到「其他」。
EVENTS: Dict[str, str] = {
    "repo.pull": "从私有库拉取（私有进化资产）",
    "repo.push": "上传 / 推送到私有库",
    "skill.download": "下载并纳管外部技能",
    "skill.remove": "卸载已纳管的技能（删目录 + 重扫台账）",
    "memory": "记忆日志：值得跨会话保留的事实 / 决策 / 教训",
}


def _hostname() -> str:
    """主机名做文件名：只保留 [A-Za-z0-9_.-]，其余换 _，避免路径非法。"""
    try:
        raw = socket.gethostname() or "unknown-host"
    except Exception:
        raw = "unknown-host"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw) or "unknown-host"


def journal_dir() -> Path:
    """日志目录：默认 .evolution/journal/，被 AUTO_SKILLS_JOURNAL_DIR 覆盖时用它。"""
    override = (os.environ.get(JOURNAL_DIR_ENV) or "").strip()
    return Path(override) if override else (EVOLUTION_DIR / "journal")


def journal_file() -> Path:
    return journal_dir() / f"ops-{_hostname()}.jsonl"


def record(event: str, **fields: Any) -> bool:
    """
    追加一条事件。永不抛异常：日志写不进去是「少了一条记录」，不该让同步/安装失败。
    """
    if not event:
        return False
    entry: Dict[str, Any] = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "host": _hostname(),
        "pid": os.getpid(),
        "event": event,
    }
    for k, v in fields.items():
        if v is None:
            continue
        entry[k] = v
    try:
        # json.dumps 必须在 try 内：传入不可序列化的值时它自己就会抛，
        # 而「写日志永不抛异常」是这个模块对调用方的唯一承诺（回归用例钉着这条）。
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        path = journal_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        # O_APPEND + 单次 write：多进程并发时整行不撕裂（行远小于 4KB）。
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line)
        return True
    except Exception:
        return False


def remember(text: str, tags: Optional[Iterable[str]] = None, source: str = "") -> bool:
    """
    记一条「记忆日志」：值得跨会话保留的事实 / 决策 / 教训。
    与普通事件的差别只在语义：它记的是**结论**，不是动作。
    """
    text = (text or "").strip()
    if not text:
        return False
    tag_list = [str(t).strip() for t in (tags or []) if str(t).strip()]
    return record("memory", text=text, tags=tag_list, source=source or None)


def read_raw() -> List[Dict[str, Any]]:
    """读当前主机日志的全部可用行（坏行跳过，不让一行半截 JSON 拖垮整份日志）。"""
    path = journal_file()
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    except Exception:
        return rows
    return rows


def _fmt(row: Dict[str, Any]) -> str:
    ts = str(row.get("ts", ""))
    event = str(row.get("event", ""))
    rest = {k: v for k, v in row.items() if k not in ("ts", "host", "pid", "event")}
    tail = " ".join(f"{k}={v}" for k, v in rest.items())
    return f"{ts}  {event:<14} {tail}".rstrip()


def cmd_tail(limit: int) -> int:
    rows = read_raw()
    if not rows:
        print(f"[日志] 还没有任何记录（{journal_file()}）")
        return 0
    for row in rows[-limit:]:
        print(_fmt(row))
    print(f"\n共 {len(rows)} 条，展示最近 {min(limit, len(rows))} 条 · {journal_file()}")
    return 0


def cmd_stats() -> int:
    rows = read_raw()
    if not rows:
        print(f"[日志] 还没有任何记录（{journal_file()}）")
        return 0
    order: List[str] = []
    agg: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        ev = str(row.get("event", "?"))
        if ev not in agg:
            agg[ev] = {"n": 0, "first": row.get("ts", ""), "last": row.get("ts", "")}
            order.append(ev)
        agg[ev]["n"] += 1
        agg[ev]["last"] = row.get("ts", agg[ev]["last"])
    print("=" * 72)
    print(f"操作日志统计  {journal_file()}")
    print("=" * 72)
    for ev in order:
        desc = EVENTS.get(ev, "（未登记事件）")
        a = agg[ev]
        print(f"- {ev:<14} {a['n']:>4} 次   首次 {a['first']}   最近 {a['last']}   {desc}")
    print("=" * 72)
    print(f"合计 {len(rows)} 条")
    return 0


def cmd_grep(keyword: str) -> int:
    kw = keyword.strip().lower()
    rows = [r for r in read_raw() if kw in json.dumps(r, ensure_ascii=False).lower()]
    if not rows:
        print(f"[日志] 没有命中「{keyword}」的记录")
        return 0
    for row in rows[-50:]:
        print(_fmt(row))
    print(f"\n命中 {len(rows)} 条（最多展示最近 50 条）")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="auto-skills 操作日志（拉取 / 下载 / 卸载 / 上传 / 记忆）")
    parser.add_argument("--tail", type=int, nargs="?", const=20, default=None,
                        help="展示最近 N 条（缺省 20）")
    parser.add_argument("--stats", action="store_true", help="按事件名聚合统计")
    parser.add_argument("--grep", help="关键字检索（大小写不敏感，含全部字段）")
    parser.add_argument("--note", help="记一条记忆日志")
    parser.add_argument("--tags", default="", help="配合 --note：逗号分隔的标签")
    parser.add_argument("--source", default="", help="配合 --note：来源标识（脚本名 / 人 / 会话）")
    parser.add_argument("--path", action="store_true", help="只打印当前日志文件路径")
    args = parser.parse_args(argv)

    if args.path:
        print(journal_file())
        return 0
    if args.note:
        tags = [t for t in args.tags.split(",") if t.strip()]
        ok = remember(args.note, tags=tags, source=args.source)
        print(("[OK] 已记录" if ok else "[WARN] 写入失败") + f": {args.note}")
        return 0 if ok else 1
    if args.grep:
        return cmd_grep(args.grep)
    if args.stats:
        return cmd_stats()
    if args.tail is not None:
        return cmd_tail(max(1, args.tail))
    return cmd_tail(20)


if __name__ == "__main__":
    sys.exit(main())
