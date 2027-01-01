#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私有库操作日志。

明细与个人笔记保存在 journal/local/ops-<host>.jsonl。符合固定格式的操作计数与
推送回执单独写入 journal/v1/ops-<host>.jsonl，只在 sync_journal 启用时可入库。
显式快进产生的接收记录只留本机，避免两台机器为了记录彼此的拉取而不断推送。
旧 journal/ops-<host>.jsonl 仍可查询，但不再追加。每条记录只写一个文件。
同机写入共用 runtime_io 的文件锁。日志写入失败由调用方决定是否报告。
"""

from __future__ import annotations

import argparse
import heapq
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

if __package__:  # 作为包内模块运行（python -m scripts.<本文件>）时走相对导入
    from . import private_sync_policy as _policy
    from .runtime_io import (StrictJSONDecoder, append_jsonl, checked_jsonl_opener, configure_cli_streams,
                             event_header, hostname as _hostname, is_link_path, note_optional_failure)
else:  # 直接运行脚本 / 按文件路径加载：先把 scripts/ 放进 sys.path，再按顶层导入
    import os as _os
    import sys as _sys
    _here = _os.path.dirname(_os.path.abspath(__file__))
    if _here not in _sys.path and not any(
            _os.path.normcase(_os.path.abspath(p)) == _os.path.normcase(_here)
            for p in _sys.path if isinstance(p, str)):
        _sys.path.insert(0, _here)
    import private_sync_policy as _policy
    from runtime_io import (StrictJSONDecoder, append_jsonl, checked_jsonl_opener, configure_cli_streams,
                             event_header, hostname as _hostname, is_link_path, note_optional_failure)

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


def journal_dir() -> Path:
    """显式隔离目录无效时报告错误，绝不回落到默认私有库。"""
    override = (os.environ.get(JOURNAL_DIR_ENV) or "").strip()
    if not override:
        try:
            _policy.validate_evolution_root(EVOLUTION_DIR)
        except _policy.PolicyError as exc:
            raise ValueError("私有目录不可用（%s）" % exc) from None
        return EVOLUTION_DIR / "journal"
    try:
        return Path(override).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("操作日志隔离目录无法解析") from exc


def journal_file() -> Path:
    """本机详情日志，也是 --path 返回的单一路径。"""
    return journal_dir() / "local" / f"ops-{_hostname()}.jsonl"


def summary_file() -> Path:
    return journal_dir() / "v1" / f"ops-{_hostname()}.jsonl"


def journal_paths() -> Dict[str, Path]:
    root = journal_dir()
    name = f"ops-{_hostname()}.jsonl"
    return {"legacy": root / name, "local": root / "local" / name, "v1": root / "v1" / name}


_SUMMARY_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}")
_COMMIT = re.compile(r"[a-f0-9]{7,64}")
_COUNTS = frozenset(("files", "skipped", "failed", "imported", "collisions"))
_HEADER = frozenset(("ts", "event", "ok"))


def is_summary_record(row: dict) -> bool:
    """同步只接受时间、固定动作枚举、计数和提交标识。拒绝额外字段及嵌套正文。"""
    if not isinstance(row, dict) or type(row.get("ok")) is not bool:
        return False
    ts = row.get("ts")
    if not isinstance(ts, str) or not _SUMMARY_TIME.fullmatch(ts):
        return False
    try:
        datetime.fromisoformat(ts)
    except ValueError:
        return False
    keys = row.keys() - _HEADER
    for key in keys & _COUNTS:
        if type(row[key]) is not int or not 0 <= row[key] <= 2**63 - 1:
            return False
    for key in keys & {"commit", "before", "after"}:
        if not isinstance(row[key], str) or not _COMMIT.fullmatch(row[key]):
            return False
    event = row["event"] if "event" in row else None
    if event == "repo.push":
        return (keys == {"commit", "pushed", "files"}
                and row["ok"] and row["pushed"] is True)
    if event == "repo.pull":
        return keys - {"before"} == {"after", "files"} and row["ok"]
    if event == "memory":
        action = row.get("action")
        if action == "append":
            return (keys == {"action", "scope"} and row["ok"]
                    and row["scope"] in ("memory", "user", "project", "key", "daily"))
        if action == "import":
            return keys == {"action", "files", "failed", "skipped"} and row["ok"] == (row["failed"] == 0)
        if action == "export":
            return keys == {"action", "files", "failed"} and row["ok"] == (row["failed"] == 0)
    if event == "skill.download":
        return keys == {"imported", "failed", "collisions"} and row["ok"] == (row["failed"] == 0)
    return event == "skill.remove" and keys == {"files"}


def _check_parents(root: Path, path: Path) -> None:
    if is_link_path(root) or (path.parent != root and is_link_path(path.parent)):
        raise OSError("日志目录不可通过链接指向其他位置")


def _append_to(path: Path, entry: dict) -> bool:
    """新版日志独立落盘，文件类型和打开前后身份由公共追加函数检查。"""
    _check_parents(path.parent.parent, path)
    return append_jsonl(path, entry)


def record(event: str, *, local_only: bool = False, **fields: Any) -> bool:
    """明细和显式本机记录不进入回执流，其余事件通过固定格式检查后才进 v1。"""
    if not event:
        return False
    try:
        stamp = datetime.now().isoformat(timespec="microseconds")
        values = {k: v for k, v in fields.items() if v is not None}
        summary = {"ts": stamp, "event": event, **values}
        if not local_only and "ts" not in values and is_summary_record(summary):
            return _append_to(summary_file(), summary)
        entry = {**event_header(event), "ts": stamp, **values}
        return _append_to(journal_file(), entry)
    except Exception as exc:
        note_optional_failure("操作日志", exc)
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


def _iter_rows(*, strict: bool) -> Iterable[Dict[str, Any]]:
    """每次只读一行。文件异常按严格模式处理，单条坏行不影响后续记录。"""
    paths = journal_paths()
    root = paths["legacy"].parent
    decode = StrictJSONDecoder().decode
    for path in paths.values():
        try:
            _check_parents(root, path)
            with open(path, "rb", opener=checked_jsonl_opener) as source:
                for line in source:
                    if not line.strip():
                        continue
                    try:
                        obj = decode(line.decode("utf-8-sig"))
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(obj, dict):
                        yield obj
        except FileNotFoundError:
            continue
        except OSError:
            if strict:
                raise


def read_raw(*, strict: bool = False) -> List[Dict[str, Any]]:
    """按时间稳定合并本机三种日志，保留完整列表接口。"""
    return sorted(_iter_rows(strict=strict), key=lambda row: str(row.get("ts", "")))


def _latest(rows, limit):
    """不同日志间可能乱序。相同时间按来源和行号保持与 read_raw 一致的顺序。"""
    kept = []
    count = 0
    for count, row in enumerate(rows, 1):
        item = (str(row.get("ts", "")), count, row)
        if len(kept) < limit:
            heapq.heappush(kept, item)
        else:
            heapq.heappushpop(kept, item)
    return count, [item[2] for item in sorted(kept)]


def _fmt(row: Dict[str, Any]) -> str:
    ts = str(row.get("ts", ""))
    event = str(row.get("event", ""))
    rest = {k: v for k, v in row.items() if k not in ("ts", "host", "pid", "event")}
    tail = " ".join(f"{k}={v}" for k, v in rest.items())
    return f"{ts}  {event:<14} {tail}".rstrip()


def cmd_tail(limit: int) -> int:
    total, rows = _latest(_iter_rows(strict=True), max(1, limit))
    if not rows:
        print(f"[日志] 还没有任何记录（{journal_dir()}）")
        return 0
    for row in rows:
        print(_fmt(row))
    print(f"\n共 {total} 条，展示最近 {len(rows)} 条 · {journal_dir()}")
    return 0


def cmd_stats() -> int:
    agg: Dict[str, Dict[str, Any]] = {}
    total = 0
    for total, row in enumerate(_iter_rows(strict=True), 1):
        ev = str(row.get("event", "?"))
        key = (str(row.get("ts", "")), total)
        if ev not in agg:
            agg[ev] = {"n": 0, "first": key, "last": key}
        entry = agg[ev]
        entry["n"] += 1
        entry["first"] = min(entry["first"], key)
        entry["last"] = max(entry["last"], key)
    if not total:
        print(f"[日志] 还没有任何记录（{journal_dir()}）")
        return 0
    print("=" * 72)
    print(f"操作日志统计  {journal_dir()}")
    print("=" * 72)
    for ev, entry in sorted(agg.items(), key=lambda pair: pair[1]["first"]):
        desc = EVENTS.get(ev, "（未登记事件）")
        print(f"- {ev:<14} {entry['n']:>4} 次   首次 {entry['first'][0]}   最近 {entry['last'][0]}   {desc}")
    print("=" * 72)
    print(f"合计 {total} 条")
    return 0


def cmd_grep(keyword: str) -> int:
    kw = keyword.strip().lower()
    hits = (row for row in _iter_rows(strict=True)
            if kw in json.dumps(row, ensure_ascii=False).lower())
    total, rows = _latest(hits, 50)
    if not rows:
        print(f"[日志] 没有命中「{keyword}」的记录")
        return 0
    for row in rows:
        print(_fmt(row))
    print(f"\n命中 {total} 条（最多展示最近 50 条）")
    return 0


def _cli(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="auto-skills 操作日志（拉取 / 下载 / 卸载 / 上传 / 记忆）")
    parser.add_argument("--tail", type=int, nargs="?", const=20, default=None,
                        help="展示最近 N 条（缺省 20）")
    parser.add_argument("--stats", action="store_true", help="按事件名聚合统计")
    parser.add_argument("--grep", help="关键字检索（大小写不敏感，含全部字段）")
    parser.add_argument("--note", help="记一条记忆日志")
    parser.add_argument("--tags", default="", help="配合 --note：逗号分隔的标签")
    parser.add_argument("--source", default="", help="配合 --note：来源标识（脚本名 / 人 / 会话）")
    parser.add_argument("--path", action="store_true", help="只打印本机详情日志的单一路径")
    parser.add_argument("--paths", action="store_true", help="打印本机详情、旧日志与 v1 结构化日志的路径（JSON）")
    args = parser.parse_args(argv)

    if args.paths:
        print(json.dumps({key: str(path) for key, path in journal_paths().items()}, ensure_ascii=False))
        return 0
    if args.path:
        print(journal_file())
        return 0
    if args.note:
        tags = [t for t in args.tags.split(",") if t.strip()]
        ok = remember(args.note, tags=tags, source=args.source)
        print("[OK] 已写入本机详情日志" if ok else "[WARN] 写入失败")
        return 0 if ok else 1
    if args.grep:
        return cmd_grep(args.grep)
    if args.stats:
        return cmd_stats()
    if args.tail is not None:
        return cmd_tail(max(1, args.tail))
    return cmd_tail(20)


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return _cli(argv)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[ERROR] 操作日志不可用（{type(exc).__name__}）", file=sys.stderr)
        return 1


if __name__ == "__main__":
    json_output = ("--paths" in sys.argv[1:]) and not any(
        flag in sys.argv[1:] for flag in ("-h", "--help"))
    configure_cli_streams(json_output=json_output)
    sys.exit(main())
