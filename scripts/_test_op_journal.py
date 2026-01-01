#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_op_journal.py — 操作日志回归（私有库拉取 / 技能下载 / 技能卸载 / 上传 / 记忆）
=====================================================================
判据（每条都对应一个真实会坏的地方）：

1. **落点是隔离的**：设了 AUTO_SKILLS_JOURNAL_DIR 就只写那里，仓库里的
   `.evolution/journal/` 一条都不能多 —— 否则测试自己就在污染要跨端同步的日志。
2. **写进去能读回来**：字段（ts/host/pid/event/自定义字段）一个不少。
3. **坏行不拖垮整份日志**：半截 JSON 被跳过，其余行照读（多进程追加时真会发生）。
4. **写日志永远不抛异常**：不可序列化的值只让这一次返回 False，不炸调用方 ——
   同步/安装不能因为「记一笔日志」失败而失败。
5. **五类事件都在登记表里**：repo.pull / repo.push / skill.download / skill.remove / memory。
   防的是「以后改了事件名，某一类悄悄不再被任何地方写入」这种静默丢失。
   事件登记表是宽松的（未知事件照样写入，只归到「其他」），所以**新增动作必须同时
   加进这份契约**，否则登记表悄悄少一类也没人发现。

用法：python scripts/_test_op_journal.py
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

ENV = "AUTO_SKILLS_JOURNAL_DIR"
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("  [OK]   " if ok else "  [FAIL] ") + name + (("  — " + detail) if detail and not ok else ""))


def main() -> int:
    real_journal = SKILL_ROOT / ".evolution" / "journal"
    before = len(list(real_journal.glob("*.jsonl"))) if real_journal.exists() else 0

    tmp = Path(tempfile.mkdtemp(prefix="opjournal-test-"))
    os.environ[ENV] = str(tmp)
    try:
        import op_journal as oj

        # ---- 1. 落点隔离 ----
        expected = tmp / ("ops-%s.jsonl" % oj._hostname())
        check("隔离：journal_file() 指向 AUTO_SKILLS_JOURNAL_DIR",
              oj.journal_file() == expected, str(oj.journal_file()))

        # ---- 2. 写入与读回 ----
        ok = oj.record("repo.push", ok=True, commit="abc1234", files=3, message="chore: test")
        rows = oj.read_raw()
        check("record() 返回 True 且落了一行", ok and len(rows) == 1, "rows=%d" % len(rows))
        row = rows[0] if rows else {}
        check("四要素齐全（ts/host/pid/event）",
              all(row.get(k) for k in ("ts", "host", "pid", "event")),
              json.dumps(row, ensure_ascii=False)[:120])
        check("自定义字段原样保留",
              row.get("commit") == "abc1234" and row.get("files") == 3,
              "commit=%r files=%r" % (row.get("commit"), row.get("files")))

        # ---- 3. 记忆日志 ----
        ok = oj.remember("这条结论值得跨会话保留", tags=["约定", "踩坑"], source="selftest")
        rows = oj.read_raw()
        last = rows[-1] if rows else {}
        check("remember() 写出 memory 事件",
              ok and last.get("event") == "memory" and last.get("tags") == ["约定", "踩坑"],
              json.dumps(last, ensure_ascii=False)[:160])
        check("空文本不写空记忆", oj.remember("   ") is False)

        # ---- 4. 坏行不影响整份日志 ----
        with open(oj.journal_file(), "a", encoding="utf-8") as f:
            f.write("{ 这不是合法 JSON\n")
        good_before = len(rows)
        rows2 = oj.read_raw()
        check("半截 JSON 被跳过、其余行照读",
              len(rows2) == good_before, "坏行前 %d 条 → 读回 %d 条" % (good_before, len(rows2)))

        # ---- 5. 写日志永不抛异常 ----
        crashed = None
        ret = None
        try:
            ret = oj.record("memory", text=object())          # 不可序列化
        except Exception as e:                                 # noqa: BLE001
            crashed = "%s: %s" % (type(e).__name__, e)
        check("不可序列化值只返回 False、不抛异常",
              crashed is None and ret is False, crashed or "ret=%r" % (ret,))

        # ---- 6. 事件登记表契约 ----
        need = {"repo.pull", "repo.push", "skill.download", "skill.remove", "memory"}
        check("五类事件全部登记在 EVENT 表", need.issubset(set(oj.EVENTS)),
              "缺: %s" % sorted(need - set(oj.EVENTS)))

        # ---- 7. CLI 三个只读入口可用 ----
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_tail = oj.main(["--tail", "3"])
            rc_stats = oj.main(["--stats"])
            rc_grep = oj.main(["--grep", "repo.push"])
            rc_path = oj.main(["--path"])
        check("CLI --tail/--stats/--grep/--path 全部返回 0",
              (rc_tail, rc_stats, rc_grep, rc_path) == (0, 0, 0, 0),
              "%r" % ((rc_tail, rc_stats, rc_grep, rc_path),))
        check("CLI --grep 真能筛出命中",
              "repo.push" in buf.getvalue(), buf.getvalue()[:120])

        # ---- 8. 去掉覆盖后回到默认落点 ----
        os.environ.pop(ENV, None)
        check("无覆盖时回到 .evolution/journal/",
              oj.journal_dir() == SKILL_ROOT / ".evolution" / "journal", str(oj.journal_dir()))
    finally:
        os.environ.pop(ENV, None)
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- 9. 全程没碰真实日志目录 ----
    after = len(list(real_journal.glob("*.jsonl"))) if real_journal.exists() else 0
    check("真实 .evolution/journal 未被写入", after == before, "%d → %d" % (before, after))

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print("\n%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
