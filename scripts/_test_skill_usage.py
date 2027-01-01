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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from unittest.mock import patch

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
_dirs = ExitStack()
_TMP = Path(_dirs.enter_context(tempfile.TemporaryDirectory(prefix="autoskills-stats-")))
os.environ["AUTO_SKILLS_STATS_DIR"] = str(_TMP)
# 验证下级回退路径前，父进程指定的更高优先级登记目录也要在本进程撤下。
os.environ.pop("AUTO_SKILLS_REGISTRY_DIR", None)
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
_jdir = Path(_dirs.enter_context(tempfile.TemporaryDirectory(prefix="autoskills-stats-j-")))
os.environ["AUTO_SKILLS_JOURNAL_DIR"] = str(_jdir)
check("落进 <journal>/stats", su.stats_dir() == (_jdir / "stats").resolve(), str(su.stats_dir()))
os.environ.pop("AUTO_SKILLS_JOURNAL_DIR", None)

print("\n[10] 跟随数据库隔离（_test_registry 只设它）")
_iso = Path(_dirs.enter_context(tempfile.TemporaryDirectory(prefix="autoskills-stats-db-"))) / "iso.db"
os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(_iso)
check("落进 <iso.db 父目录>/stats", su.stats_dir() == _iso.parent / "stats", str(su.stats_dir()))
os.environ["AUTO_SKILLS_DB_ISOLATE"] = "1"
check("非法相对值不造垃圾目录（回落默认）",
      su.stats_dir() == SCRIPT_DIR.parent / ".evolution" / "stats", str(su.stats_dir()))
os.environ.pop("AUTO_SKILLS_DB_ISOLATE", None)

print("\n[11] 单遍统计和读取异常")

with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, AUTO_SKILLS_STATS_DIR=folder):
    check("字符串表示一次完整技能名", su.record_route("q", "T", "retro"))
    book = su.stats_file()
    with book.open("a", encoding="utf-8") as f:
        f.write('{"ts":"2000-01-01T01:00:00","skills":["old"]}\n')
        f.write('[]\n{ 半截数据\n\n')
    check("读取兼容列表接口、坏行独立计数", len(su.read_rows()) == 2 and su.bad_lines() == 2)
    with patch("builtins.open", wraps=open) as opener, redirect_stdout(io.StringIO()) as out:
        rc = su.main(["--days", "7", "--json"])
    counts = json.loads(out.getvalue())
    reads = [c for c in opener.call_args_list if c.args and str(c.args[0]) == str(book)]
    check("CLI 聚合与坏行计数只扫描一次", rc == 0 and len(reads) == 1, f"reads={len(reads)}")
    check("过滤日期后统计条数和技能名仍一致", counts["total_routes"] == 1
          and counts["total_skill_calls"] == 1 and counts["by_skill"][0]["skill"] == "retro")
    check("日期窗口不过滤坏行计数", counts["bad_lines"] == 2)
    book.unlink()
    book.mkdir()
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
        rc = su.main(["--json"])
    result = json.loads(out.getvalue())
    check("读取失败以非零退出并保留机器可读结果", rc != 0 and bool(result.get("read_error")))
    check("读取失败有人读诊断", "读取" in err.getvalue())

print("\n[12] 历史账本字段规范化")
with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, AUTO_SKILLS_STATS_DIR=folder):
    legacy = [
        {"skills": [" retro ", "retro", "", " ", None, 17, {"legacy": "private"}, "batch"], "n_skills": 8},
        {"skills": "retro"},
        {"skills": {"legacy": "private"}},
    ]
    book = su.stats_file()
    raw = "".join(json.dumps(row) + "\n" for row in legacy)
    book.write_text(raw, encoding="utf-8")
    rep = su.report()
    by = {item["skill"]: item["count"] for item in rep["by_skill"]}
    check("空值与无效成员不计数，每次派发内去重", by == {"retro": 2, "batch": 1}, str(by))
    check("技能总数等于榜单之和，历史字符串按一个名字计数",
          rep["total_skill_calls"] == sum(by.values()) == 3)
    check("不改变有效派发数和原账本", rep["total_routes"] == 3 and rep["bad_lines"] == 0
          and book.read_text(encoding="utf-8") == raw and su.read_rows() == legacy)

print("\n[13] 失效的显式隔离目录禁止回写默认位置")
with tempfile.TemporaryDirectory() as folder, patch.object(su, "EVOLUTION_DIR", Path(folder)):
    for key in ("AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_REGISTRY_DIR", "AUTO_SKILLS_JOURNAL_DIR"):
        with patch.dict(os.environ, {key: "invalid_dir"}), \
                patch.object(Path, "expanduser", side_effect=RuntimeError("hidden-fixture-path")), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            ok = su.record_invocation(["sample"])
            rows = su.read_rows()
            rc = su.main(["--json"])
        result = json.loads(out.getvalue())
        check(key + " 解析异常不回退、不写账本", not ok and rows == [] and not any(Path(folder).iterdir()))
        check(key + " 只返回无路径的读取错误", rc == 1 and result.get("read_error")
              and "hidden-fixture-path" not in (out.getvalue() + err.getvalue()))

print("\n[14] 数据库隔离误填不能退回实际统计")
with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ), \
        patch.object(su, "EVOLUTION_DIR", Path(folder) / "fixture/.evolution"):
    for key in ("AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_REGISTRY_DIR", "AUTO_SKILLS_JOURNAL_DIR"):
        os.environ.pop(key, None)
    for bad in ("1", "false", "relative.db", "~/relative.db", folder):
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = bad
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            ok = su.record_invocation(["sample"])
            rc = su.main(["--json"])
        obj = json.loads(out.getvalue())
        check("非法隔离文件拒绝实际读写", not ok and rc == 1 and obj.get("read_error")
              and obj.get("book") is None and not list(Path(folder).iterdir()))
    os.environ["AUTO_SKILLS_STATS_DIR"] = str(Path(folder) / "explicit")
    check("统计目录显式指定时使用该目录", su.record_invocation(["fixture"])
          and su.report()["total_skill_calls"] == 1 and not su.EVOLUTION_DIR.exists())

print("\n[15] 末行无换行的旧账本读取不变，下一次追加入账独立成行")
with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, AUTO_SKILLS_STATS_DIR=folder):
    book = su.stats_file()
    for raw, count, bad in ((b'{"skills":["legacy"]}', 1, 0), (b'{"skills":', 0, 1)):
        book.write_bytes(raw)
        before = book.stat().st_mtime_ns
        rep = su.report()
        check("读取不改旧文件", rep["total_routes"] == count and rep["bad_lines"] == bad
              and book.stat().st_mtime_ns == before and book.read_bytes() == raw)
        ok = su.record_invocation(["next"])
        rep = su.report()
        check("保留旧末行且新记录可读", ok and book.read_bytes().startswith(raw + b"\n")
              and rep["total_routes"] == count + 1 and rep["bad_lines"] == bad)

print("\n[16] 本地旧时间和 UTC / 显式时区混排")
with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, AUTO_SKILLS_STATS_DIR=folder):
    utc = datetime(2026, 2, 2, 23, 50, 11, 125000, tzinfo=timezone.utc)
    east, west = timezone(timedelta(hours=8)), timezone(timedelta(hours=-5))
    local = utc.astimezone().replace(tzinfo=None)
    history = [
        {"key": "old-local", "ts": (local - timedelta(seconds=1)).isoformat()},
        {"key": "old-east", "ts": (utc - timedelta(seconds=1)).astimezone(east).isoformat()},
        {"key": "exact-utc", "ts": "2026-02-02T23:50:11.125Z"},
        {"key": "exact-local", "ts": local.isoformat()},
        {"key": "exact-east", "ts": "2026-02-03T07:50:11.1250+0800"},
        {"key": "next-west", "ts": (utc + timedelta(minutes=1)).astimezone(west).isoformat()},
        {"key": "missing"}, {"key": "malformed", "ts": "unknown"},
    ]
    raw = "".join(json.dumps(row) + "\n" for row in history)
    book = su.stats_file()
    book.write_text(raw, encoding="utf-8")
    for cutoff in (utc, utc.astimezone(east), local):
        check("时区不同但时间相同的筛选边界一致", su.read_rows(since=cutoff) == history[2:])
    local_day = local.date().isoformat()
    check("UTC 与有偏移量的记录按本地日期汇总",
          all(su._day_of(history[n]) == local_day for n in (2, 3, 4)))
    check("带时区筛选不改原有时间戳或账本字节", su.read_rows() == history
          and book.read_text(encoding="utf-8") == raw)
    check("旧式日期和异常值可继续读取", su._parse_ts("2026-02-02T05:07:09") == datetime(2026, 2, 2, 5, 7, 9)
          and su._parse_ts("2026-02-02T23:59:99Z") is None and su._parse_ts(None) is None)

print("\n[17] 含歧义键、非法数值或编码错误的统计行独立跳过")
with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, AUTO_SKILLS_STATS_DIR=folder):
    book = su.stats_file()
    first = {"skills": ["中文", "中文"], "duration": 1.25}
    last = {"skills": "旧版\ufffd保留"}
    invalid = [
        b'{"skills":["hidden"],"sk\\u0069lls":["wrong"]}',
        b'{"skills":["wrong"],"meta":{"name":"a","name":"b"}}',
        b'{"skills":["wrong"],"duration":NaN}', b'{"skills":["wrong"],"duration":1e999}',
        b'{"skills":["wrong\xff"]}', b'{"skills":["bad\xc3"]}',
    ]
    raw = (json.dumps(first, ensure_ascii=False).encode("utf-8-sig") + b"\r"
           + b"\r\n".join(invalid) + b"\n\n" + json.dumps(last, ensure_ascii=False).encode("utf-8"))
    book.write_bytes(raw)
    before = book.stat().st_mtime_ns
    with redirect_stdout(io.StringIO()) as out:
        rc = su.main(["--json"])
    rep = json.loads(out.getvalue())
    check("统计与读取跳过相同的坏行，保留首尾合法记录", rc == 0 and su.read_rows() == [first, last]
          and rep["total_routes"] == rep["total_skill_calls"] == 2
          and rep["bad_lines"] == su.bad_lines() == len(invalid))
    check("保留有效替换字符，不合成伪技能名", {item["skill"] for item in rep["by_skill"]} == {"中文", "旧版\ufffd保留"})
    check("统计不重写或截断原始字节", book.read_bytes() == raw and before == book.stat().st_mtime_ns)
    for truncated in (b"\xef", b"\xef\xbb"):
        book.write_bytes(truncated)
        check("未写完的 UTF-8 前缀仍计为坏行", su.bad_lines() == 1 and su.read_rows() == [])
    book.unlink()
    check("非有限数值不落盘", not su.record_invocation(["demo"], focus=float("nan")) and not book.exists())

_dirs.close()
print("\n[18] 真实账本零残留")
real_after = _real_snapshot()
check("真实 .evolution/stats 未被写入", real_after == real_before,
      f"{real_before} -> {real_after}")

print("\n" + "=" * 60)
if _fail:
    print(f"  {_total - _fail}/{_total} 通过 —— 有 {_fail} 项失败")
    sys.exit(1)
print(f"  {_total}/{_total} 通过")
sys.exit(0)
