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
from unittest import mock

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
    def snapshot():
        return {p: (p.stat().st_size, p.stat().st_mtime_ns)
                for p in real_journal.rglob("*.jsonl") if p.is_file()}

    before = snapshot()

    tmp = Path(tempfile.mkdtemp(prefix="opjournal-test-"))
    os.environ[ENV] = str(tmp)
    try:
        import op_journal as oj
        from _test_isolation import make_directory_link, remove_directory_link

        # ---- 1. 落点隔离 ----
        expected = tmp / "local" / ("ops-%s.jsonl" % oj._hostname())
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

        # 新版用单写分流，旧日志只读，个人笔记不阻断下一条匿名回执。
        paths = oj.journal_paths()
        legacy = paths["legacy"]
        old = b'{"ts":"2001-01-01T00:00:00","event":"memory","text":"older detail"}\n'
        legacy.write_bytes(old)
        backup = legacy.stat().st_mtime_ns
        previous = expected.read_bytes()
        check("旧式附加字段留在本机且笔记不建立结构化日志",
              b"chore: test" in previous and not paths["v1"].exists())
        check("写入最小推送回执", oj.record("repo.push", ok=True, pushed=True, files=2, commit="abcdef1"))
        check("仅写 v1，旧日志和本机详情字节不变",
              paths["v1"].is_file() and legacy.read_bytes() == old
              and legacy.stat().st_mtime_ns == backup and expected.read_bytes() == previous)
        row = json.loads(paths["v1"].read_text(encoding="utf-8"))
        check("v1 仅收枚举、时间、计数和提交 ID",
              oj.is_summary_record(row) and set(row) == {"ts", "event", "ok", "pushed", "files", "commit"})
        note_out = io.StringIO()
        with contextlib.redirect_stdout(note_out):
            rn = oj.main(["--note", "仅保存在本机的细节", "--tags", "decision"])
        check("个人笔记仍可写入，终端不回显正文",
              rn == 0 and "仅保存在本机" not in note_out.getvalue())
        check("个人笔记不影响下一次结构化记录",
              oj.record("repo.pull", ok=True, after="abcdef2", files=1))
        combined = oj.read_raw()
        check("旧日志、本机详情、v1 每条只计一次并按时间合并",
              len(combined) == good_before + 4 and combined[0]["text"] == "older detail"
              and [r.get("event") for r in combined[-3:]] == ["repo.push", "memory", "repo.pull"]
              and combined[-2].get("text") == "仅保存在本机的细节")
        check("旧日志和个人笔记不随 v1 传播",
              len(paths["v1"].read_text(encoding="utf-8").splitlines()) == 2
              and legacy.read_bytes() == old)
        for option in ("--path", "--paths"):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = oj.main([option])
            lines = output.getvalue().splitlines()
            value = json.loads(lines[0]) if option == "--paths" else lines[0]
            wanted = {k: str(p) for k, p in paths.items()} if option == "--paths" else str(expected)
            check(option + " 单行输出路径，保持脚本可读", status == 0 and len(lines) == 1 and value == wanted)
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            oj.main(["--tail", "2"])
            oj.main(["--stats"])
            oj.main(["--grep", "older detail"])
        check("tail/stats/grep 跨三份日志查询，不重复统计",
              "仅保存在本机" in text.getvalue() and "older detail" in text.getvalue()
              and f"合计 {len(combined)} 条" in text.getvalue())

        # 用户显式隔离失败时不应再指向默认位置。
        with mock.patch.dict(os.environ, {ENV: str(tmp / "ambiguous-journal")}):
            sample = oj.journal_paths()["legacy"]
            sample.parent.mkdir(parents=True)
            raw = (b'\xef\xbb\xbf{"ts":"1","event":"one"}\r\n'
                   b'{"ts":"2","event":"first","event":"second"}\n'
                   b'{"ts":"3","event":"three","extra":{"rate":1e500}}\n'
                   b'{"ts":"4","event":"broken\xff"}\n'
                   b'{"ts":"5","event":"five"}')
            sample.write_bytes(raw)
            check("日志读取保留 UTF-8 BOM 和尾行，跳过有歧义、溢出及字节损坏的记录",
                  [r["event"] for r in oj.read_raw()] == ["one", "five"] and sample.read_bytes() == raw)
        invalid_dir = tmp / "invalid-amount"
        with mock.patch.dict(os.environ, {ENV: str(invalid_dir)}):
            rejected = [oj.record("local.demo", nested={"value": n})
                        for n in (float("nan"), float("inf"), float("-inf"))]
            check("拒绝非有限数值且不产生空目录和日志",
                  rejected == [False] * 3 and not invalid_dir.exists(), rejected)
            check("拒绝无效记录后仍能保留合法小数",
                  oj.record("local.demo", nested={"value": 2.5})
                  and [r["nested"] for r in oj.read_raw()] == [{"value": 2.5}])
        before_pull = paths["v1"].read_bytes()
        check("显式本机快进不生成待同步操作，可与历史回执联合查询",
              oj.record("repo.pull", local_only=True, ok=True, after="ab12345", files=1)
              and paths["v1"].read_bytes() == before_pull
              and oj.read_raw()[-1]["after"] == "ab12345")
        with mock.patch.dict(os.environ, {ENV: str(tmp / "linked-legacy")}):
            links = oj.journal_paths()
            links["local"].parent.mkdir(parents=True)
            links["legacy"].write_bytes(old)
            os.link(links["legacy"], links["local"])
            check("新版详情落点为旧日志的硬链接时保留原件并报告失败",
                  not oj.remember("keep original") and links["legacy"].read_bytes() == old)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                blocked = oj.main(["--stats"])
            check("读取硬链接不重复统计也不返回原文，CLI 明确失败",
                  blocked == 1 and oj.read_raw() == [] and "older detail" not in buf.getvalue())

        with mock.patch.dict(os.environ, {ENV: str(tmp / "linked-folder")}):
            linked = oj.journal_paths()
            linked["legacy"].parent.mkdir()
            linked["legacy"].write_bytes(old)
            foreign = tmp / "other-folder"
            foreign.mkdir()
            remote_file = foreign / linked["local"].name
            remote_file.write_bytes(b'{"text":"other-user-detail"}\n')
            earlier = remote_file.read_bytes(), remote_file.stat().st_mtime_ns
            link = linked["local"].parent
            if not make_directory_link(link, foreign):
                raise RuntimeError("缺少真实目录链接能力，日志目录检查未执行")
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    denied = oj.main(["--tail"])
                    appended = oj.remember("blocked")
                check("目录链接不读写其他日志。普通读取保留有效旧流，严格 CLI 报告错误",
                      denied == 1 and not appended and oj.read_raw() == [json.loads(old)]
                      and "other-user-detail" not in buf.getvalue()
                      and earlier == (remote_file.read_bytes(), remote_file.stat().st_mtime_ns))
            finally:
                remove_directory_link(link)

        with mock.patch.dict(os.environ, {ENV: str(tmp / "previous-without-lf")}):
            path = oj.journal_file()
            path.parent.mkdir(parents=True)
            for row, expected_rows in ((old.rstrip(b"\n"), 2), (b'{"partial":', 1)):
                path.write_bytes(row)
                appended = oj.remember("next entry")
                result = oj.read_raw()
                check("尾行缺 LF 时补分隔符，保留原字节与所有完整事件（%d 条）" % expected_rows,
                      appended and path.read_bytes().startswith(row + b"\n")
                      and len(result) == expected_rows and result[-1].get("text") == "next entry")

        with mock.patch.dict(os.environ, {ENV: str(tmp / "unordered")}):
            rows = []
            for origin, path in oj.journal_paths().items():
                path.parent.mkdir(parents=True, exist_ok=True)
                items = [{"ts": str((i * 31) % 23).zfill(2), "event": f"type{i % 3}",
                          "text": f"{origin}-{i}"} for i in range(80)]
                rows.extend(items)
                path.write_bytes(("\n".join(json.dumps(row) for row in items) + "\n").encode())
            rows.sort(key=lambda row: row["ts"])
            check("多流乱序、同秒合并时与完整稳定排序一致", oj.read_raw() == rows)
            with mock.patch.object(oj, "read_raw", side_effect=AssertionError("不能把整份日志装入内存")):
                for args, span in ((["--tail", "11"], 11), (["--grep", "TYPE"], 50)):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        result = oj.main(args)
                    check(args[0] + " 流式选择的最近记录与全排序完全相同",
                          result == 0 and buf.getvalue().splitlines()[:span] == [oj._fmt(r) for r in rows[-span:]]
                          and "240 条" in buf.getvalue())
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    result = oj.main(["--stats"])
                lines = [line.split() for line in buf.getvalue().splitlines() if line.startswith("- ")]
                events = list(dict.fromkeys(row["event"] for row in rows))
                check("流式统计保留首次发生顺序和起止时间",
                      result == 0 and [line[1] for line in lines] == events
                      and all(line[2:8] == [str(sum(r["event"] == line[1] for r in rows)),
                                             "次", "首次", "00", "最近", "22"] for line in lines))

        with mock.patch.object(Path, "expanduser", side_effect=RuntimeError("fixture")):
            check("隔离目录错误使写入返回 False，CLI 读失败",
                  oj.record("fixture") is False and oj.main(["--tail"]) == 1)
        with mock.patch.dict(os.environ, {"HOME": str(tmp), "USERPROFILE": str(tmp),
                                          ENV: "~/log-override"}):
            check("用户目录展开后仍在指定隔离位置",
                  oj.journal_dir() == (tmp / "log-override").resolve())
        check("仅查看路径不创建覆盖目录", not (tmp / "log-override").exists())

        # ---- 8. 去掉覆盖后回到默认落点 ----
        os.environ.pop(ENV, None)
        check("无覆盖时回到 .evolution/journal/",
              oj.journal_dir() == SKILL_ROOT / ".evolution" / "journal", str(oj.journal_dir()))
    finally:
        os.environ.pop(ENV, None)
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- 9. 全程没碰真实日志目录 ----
    after = snapshot()
    check("默认 .evolution/journal 路径、大小和修改时间不变", after == before)

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print("\n%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
