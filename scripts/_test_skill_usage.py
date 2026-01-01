#!/usr/bin/env python3
"""
_test_skill_usage.py — 内部子技能调用统计的回归

钉住四条不变式：
  1. **落点可隔离**：设了 AUTO_SKILLS_STATS_DIR 就只写那里；真实 .evolution/stats/ 零残留。
     这一条最要紧——账本在 .evolution/ 里，会被推到 GitHub 私有库，
     漏隔离等于每跑一次回归就往跨端账本里灌假路由（同 _test_isolation.isolate_registry 的教训）。
  2. **不存用户原话**：账本随私有库同步，原话属于会话内容。只留 query_len。
  3. **永不抛异常**：统计是旁路，写不进去不能让路由失败。
  4. **计数口径**：total_skill_calls（技能被派发次数）与 total_routes（派发发生次数）是两件事。

并覆盖「跟随日志隔离」这条兜底：只设 AUTO_SKILLS_JOURNAL_DIR 时账本跟到同一个临时树。
"""
import json
import os
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

_real_stats = SCRIPT_DIR.parent / ".evolution" / "stats"


def _real_snapshot():
    if not _real_stats.is_dir():
        return None
    return sorted((p.name, p.stat().st_size) for p in _real_stats.glob("*") if p.is_file())


real_before = _real_snapshot()

# 先隔离，再导入使用（stats_dir() 每次调用都读环境变量，顺序其实无所谓，
# 但先隔离能保证任何提前触发的写也落在临时目录里）。
_TMP = Path(tempfile.mkdtemp(prefix="autoskills-stats-"))
os.environ["AUTO_SKILLS_STATS_DIR"] = str(_TMP)
os.environ.pop("AUTO_SKILLS_JOURNAL_DIR", None)
os.environ.pop("AUTO_SKILLS_DB_ISOLATE", None)

import skill_usage as su  # noqa: E402

_fail = 0
_total = 0


def check(name, cond, detail=""):
    global _fail, _total
    _total += 1
    if cond:
        print(f"[OK]   {name}" + (f"  -- {detail}" if detail else ""))
    else:
        _fail += 1
        print(f"[FAIL] {name}  -- {detail}")


print("\n[1] 落点：隔离目录生效，真实账本零残留")
check("stats_dir() 指向 AUTO_SKILLS_STATS_DIR", su.stats_dir() == _TMP.resolve(), str(su.stats_dir()))
check("文件名带主机名（一机一文件）", su.stats_file().name.startswith("skill-usage-"),
      su.stats_file().name)

print("\n[2] 写入与字段")
ok = su.record_route("随便一句话 含敏感原话ABC", "FULL_SDLC",
                     ["ponytail", "nm-skills", "ponytail"], mode="full", focus="ponytail")
check("record_route() 返回 True", ok is True)
rows = su.read_rows()
check("落了一行", len(rows) == 1, f"{len(rows)} 行")
row = rows[0] if rows else {}
check("四要素齐全", all(k in row for k in ("ts", "host", "pid", "event")), str(sorted(row)))
check("event 为 route.dispatch", row.get("event") == "route.dispatch")
check("档位/模式/焦点原样保留",
      (row.get("tier"), row.get("mode"), row.get("focus")) == ("FULL_SDLC", "full", "ponytail"),
      str((row.get("tier"), row.get("mode"), row.get("focus"))))

print("\n[3] 不存用户原话（账本会推私有库）")
raw = su.stats_file().read_text(encoding="utf-8")
check("原始行里没有原话", "敏感原话ABC" not in raw, raw[:80])
check("记录里没有 query 字段", "query\"" not in raw)
check("只留 query_len", row.get("query_len") == len("随便一句话 含敏感原话ABC"),
      str(row.get("query_len")))

print("\n[4] 同名去重但保序")
check("重复技能只计一次且顺序不变", row.get("skills") == ["ponytail", "nm-skills"],
      str(row.get("skills")))
check("n_skills 与 skills 长度一致", row.get("n_skills") == len(row.get("skills") or []))

print("\n[5] 永不抛异常")
try:
    bad = su.record_route("q", "T", ["ok", {"not": "a string"}, None])
    check("不可字符串元素不抛", bad is True, repr(bad))
except Exception as exc:
    check("不可字符串元素不抛", False, f"{type(exc).__name__}: {exc}")
_last = su.read_rows()[-1] if su.read_rows() else {}
check("非字符串元素被丢弃，不当技能名",
      _last.get("skills") == ["ok"], str(_last.get("skills")))

_prev = os.environ.get("AUTO_SKILLS_STATS_DIR")
os.environ["AUTO_SKILLS_STATS_DIR"] = str(_TMP / "a-file-not-a-dir")
(_TMP / "a-file-not-a-dir").write_text("x", encoding="utf-8")
try:
    bad2 = su.record_route("q", "T", ["ok"])
    check("目录不可用时只返回 False、不抛", bad2 is False, repr(bad2))
except Exception as exc:
    check("目录不可用时只返回 False、不抛", False, f"{type(exc).__name__}: {exc}")
os.environ["AUTO_SKILLS_STATS_DIR"] = _prev

print("\n[6] 坏行跳过、其余照读")
with open(su.stats_file(), "a", encoding="utf-8") as f:
    f.write("{ 半截 json\n")
    f.write("\n")
rows2 = su.read_rows()
check("坏行被跳过", len(rows2) == 2, f"{len(rows2)} 行（应为 2）")

print("\n[7] 计数口径")
su.record_route("q", "FAST_PATH", [], mode="auto", focus="direct_reply")
rep = su.report()
check("total_routes 数派发次数", rep["total_routes"] == 3, str(rep["total_routes"]))
check("total_skill_calls 数技能被派发次数",
      rep["total_skill_calls"] == 3, str(rep["total_skill_calls"]))
check("FAST 空流水线不产生技能调用", any(
    d["key"] == "FAST_PATH" and d["routes"] == 1 for d in rep["by_tier"]), str(rep["by_tier"]))
by = {x["skill"]: x["count"] for x in rep["by_skill"]}
check("ponytail 计 1 次（去重后）", by.get("ponytail") == 1, str(by))
check("零调用时占比不除零", rep["avg_skills_per_route"] >= 0, str(rep["avg_skills_per_route"]))

print("\n[8] CLI 契约")
import io
from contextlib import redirect_stdout  # noqa: E402

buf = io.StringIO()
with redirect_stdout(buf):
    rc = su.main(["--json"])
check("usage --json 返回 0", rc == 0, str(rc))
try:
    parsed = json.loads(buf.getvalue())
    check("--json 输出可解析且含关键字段",
          parsed.get("total_routes") == 3 and "by_skill" in parsed, str(list(parsed))[:80])
except Exception as exc:
    check("--json 输出可解析", False, f"{type(exc).__name__}: {exc}")

buf2 = io.StringIO()
with redirect_stdout(buf2):
    rc2 = su.main(["--days", "7"])
check("usage --days 返回 0", rc2 == 0, str(rc2))
check("人读输出含技能榜标题", "按技能" in buf2.getvalue())

print("\n[9] 跟随操作日志隔离（不设 STATS_DIR 时）")
os.environ.pop("AUTO_SKILLS_STATS_DIR", None)
_jdir = Path(tempfile.mkdtemp(prefix="autoskills-stats-j-"))
os.environ["AUTO_SKILLS_JOURNAL_DIR"] = str(_jdir)
check("落进 <journal>/stats", su.stats_dir() == (_jdir / "stats").resolve(), str(su.stats_dir()))
os.environ.pop("AUTO_SKILLS_JOURNAL_DIR", None)

print("\n[10] 跟随数据库隔离（_test_registry 只设它）")
_iso = Path(tempfile.mkdtemp(prefix="autoskills-stats-db-")) / "iso.db"
os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(_iso)
check("落进 <iso.db 父目录>/stats", su.stats_dir() == _iso.parent / "stats", str(su.stats_dir()))
os.environ["AUTO_SKILLS_DB_ISOLATE"] = "1"
check("非法相对值不造垃圾目录（回落默认）",
      su.stats_dir() == SCRIPT_DIR.parent / ".evolution" / "stats", str(su.stats_dir()))
os.environ.pop("AUTO_SKILLS_DB_ISOLATE", None)

print("\n[11] 真实账本零残留")
real_after = _real_snapshot()
check("真实 .evolution/stats 未被写入", real_after == real_before,
      f"{real_before} -> {real_after}")

print("\n" + "=" * 60)
if _fail:
    print(f"  {_total - _fail}/{_total} 通过 —— 有 {_fail} 项失败")
    sys.exit(1)
print(f"  {_total}/{_total} 通过")
sys.exit(0)
