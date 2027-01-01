#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
experience_mining.py — auto-skills 数据库历史工具链调用与经验挖掘沉淀引擎 (v3.0)
================================================================================
核心功能：
1. 【历史轨迹聚类与经验挖掘 (Experience Mining)】：
   - 针对用户当前提出的任务描述或报错信息，自动检索 `tool_execution_traces` 历史数据库；
   - 查找曾经调用过的相似工具链、执行时长、避坑要点与 `lessons_learned` 经验沉淀；
   - 辅助后续 Agent 在遇到类似问题时直接站在过往经验肩膀上，杜绝重复试错。
2. 【高频工具与成功率统计】：
   - 统计过去 30 天内各类工具调用频次、平均耗时与失败率。

用法示例：
    # 针对具体问题检索过往工具链经验
    python scripts/experience_mining.py "多 Agent 任务冲突文件被锁"

    # 查看最近 30 天工具调用排行榜与成功率
    python scripts/experience_mining.py --top-tools
"""

import sys
import os
import argparse
from contextlib import closing
from pathlib import Path
from typing import Dict, List, Any

if __name__ == "__main__":
    sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent

if __package__:
    from . import config_manager, db_sync
    from .runtime_io import configure_cli_streams
else:
    if str(SCRIPT_DIR) not in sys.path and not any(
            isinstance(entry, str) and Path(os.path.abspath(entry)) == SCRIPT_DIR for entry in sys.path):
        sys.path.insert(0, str(SCRIPT_DIR))
    import config_manager
    import db_sync
    from runtime_io import configure_cli_streams


class _Unavailable(Exception):
    """停用或尚无本地数据，此时无需建库。"""


@config_manager.read_only_config()
def _read_rows(sql: str, params: tuple) -> list:
    """沿用状态检查的专用只读连接，绕过建库、补表、重放暂存和更新熔断状态。"""
    if not db_sync.is_db_enabled():
        raise _Unavailable("数据库已停用，未执行查询。")
    sqlite_file = db_sync._probe_sqlite_path()
    if sqlite_file is not None:
        if not sqlite_file.exists():
            raise _Unavailable("SQLite 库尚未创建，未执行查询。")
        # 只读 SQLite 连接使用原生游标，不走写入连接的占位符和方言适配器。
        sql = sql.replace("DATE_SUB(NOW(), INTERVAL %s DAY)", "datetime('now', '-' || ? || ' days')")
        sql = sql.replace("%s", "?")
    with closing(db_sync._get_db_connection_raw(read_only=True)) as conn, closing(conn.cursor()) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _diagnostic(exc: Exception) -> int:
    if isinstance(exc, _Unavailable):
        print(f"[SKIP] {exc}", file=sys.stderr)
        return 0
    print(f"[ERROR] 经验查询失败（{type(exc).__name__}），请用 db --doctor 检查连接与数据表。",
          file=sys.stderr)
    return 1


def search_experience_by_query(query: str, limit: int = 5, *, strict: bool = False) -> List[Dict[str, Any]]:
    """默认兼容既有调用方，CLI 严格区分查询失败和空结果。"""
    try:
        if limit < 1:
            raise ValueError("limit 必须为正整数")
        kw = f"%{query.strip()}%"
        sql = """
        SELECT `trace_id`, `task_id`, `user_query`, `stage`, `skill_name`, `tool_name`,
               `output_summary`, `status`, `lessons_learned`, `created_at`
        FROM `tool_execution_traces`
        WHERE `user_query` LIKE %s OR `lessons_learned` LIKE %s OR `output_summary` LIKE %s
        ORDER BY `id` DESC
        LIMIT %s;
        """
        rows = _read_rows(sql, (kw, kw, kw, limit))

        results = []
        for r in rows:
            results.append({
                "trace_id": r[0],
                "task_id": r[1],
                "user_query": r[2],
                "stage": r[3],
                "skill_name": r[4],
                "tool_name": r[5],
                "output_summary": r[6],
                "status": r[7],
                "lessons_learned": r[8],
                "created_at": str(r[9])
            })
        return results
    except Exception as exc:
        if strict:
            raise
        _diagnostic(exc)
        return []


def print_top_tools_stats(days: int = 30, *, strict: bool = False):
    try:
        sql = """
        SELECT `skill_name`, `tool_name`, COUNT(*) as total_calls,
               SUM(CASE WHEN `status`='SUCCESS' THEN 1 ELSE 0 END) as success_calls,
               AVG(`duration_ms`) as avg_ms
        FROM `tool_execution_traces`
        WHERE `created_at` >= DATE_SUB(NOW(), INTERVAL %s DAY)
        GROUP BY `skill_name`, `tool_name`
        ORDER BY total_calls DESC, skill_name, tool_name
        LIMIT 15;
        """
        rows = _read_rows(sql, (days,))

        print("\n" + "=" * 75)
        print(f"📈 过去 {days} 天工具链调用频次与成功率统计看板")
        print("=" * 75)
        print(f"{'所属技能':<20} | {'调用工具':<18} | {'总调用':<8} | {'成功率':<8} | {'平均耗时(ms)'}")
        print("-" * 75)
        if not rows:
            print("暂无调用记录。")
        for skill, tool, total, success, average in rows:
            rate = f"{success / total * 100:.1f}%" if total else "N/A"
            avg_t = f"{float(average):.1f}" if average is not None else "0"
            print(f"{skill or '-':<20} | {tool or '-':<18} | {total:<8} | {rate:<8} | {avg_t}")
        print("=" * 75 + "\n")
    except Exception as exc:
        if strict:
            raise
        _diagnostic(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="auto-skills 历史工具链经验检索与挖掘引擎")
    parser.add_argument("query", nargs="*", help="检索关键词（如问题现象、模块名或技术特征）")
    parser.add_argument("--top-tools", action="store_true", help="查看最近30天高频工具与成功率统计")
    parser.add_argument("--limit", type=int, default=5, help="最多返回条数 (默认 5)")

    args = parser.parse_args()

    if args.limit < 1:
        parser.error("--limit 必须为正整数")
    try:
        if args.top_tools:
            print_top_tools_stats(strict=True)
            return 0
        if not args.query:
            parser.print_help()
            return 0
        exp_list = search_experience_by_query(" ".join(args.query), limit=args.limit, strict=True)
    except Exception as exc:
        return _diagnostic(exc)

    if not exp_list:
        print("⚪ 未检索到相关的历史工具调用经验。")
    else:
        print(f"\n🎯 检索到 {len(exp_list)} 条高价值历史经验沉淀：")
        for i, item in enumerate(exp_list, 1):
            print(f"\n--- [经验 #{i}] Trace: {item['trace_id']} ({item['created_at']}) ---")
            print(f"  • 适用技能 : {item['skill_name']} -> {item['tool_name']} ({item['stage']})")
            print(f"  • 历史任务 : {item['user_query']}")
            print(f"  • 执行结果 : {item['status']} | 摘要: {item['output_summary']}")
            if item['lessons_learned']:
                print(f"  💡 【经验避坑】: {item['lessons_learned']}")
    return 0


if __name__ == "__main__":
    configure_cli_streams()
    sys.exit(main())
