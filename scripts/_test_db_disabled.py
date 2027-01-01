#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""database.enabled=false 状态回归（2026-11-30 独立评审后补）。

为什么需要它：仓库里所有落库相关回归（_test_isolation / _test_conn_reuse /
_test_cli_smoke / _test_concurrent_claim / _test_failover）都靠环境变量或改写
隔离副本把 enabled 强置为 True。这里单独验证关闭落库的两个边界。

  1. _import_refs_raw 没有流开关 → --import-refs 抛 DatabaseUnavailable，被外层
     except 捕获后既刷 db_sync_errors.log，又往待补传队列塞一条永远补不出去的
     记录（库是"按配置关闭"而非"暂时连不上"，重放只累加 attempts，满 5 进死信）。
  2. spool_replay 没有总开关检查 → --flush-spool 在停用态会把完好的积压逐条
     attempts+1，烧成 dead.jsonl。

本用例把 db_config 与 _state_dir 换成内存/临时实现，因此：
  * 不连任何数据库；
  * 不改 .evolution 下任何真实文件（错误日志、暂存、健康态、清理节流都写到临时目录）。

**路径纪律**：暂存/死信/错误日志一律通过 db_sync 自己的取址函数（_spool_file /
_dead_file / _state_dir）取，绝不硬编码 `<state>/pending.jsonl`——真实布局是
`<state>/db_spool/pending.jsonl`，硬编码会让断言查错文件而变成空跑
（本文件第一版就踩了这个坑，靠变异检查才发现）。

用法：python scripts/_test_db_disabled.py
退出码：0 全通过；1 有失败项。
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import db_sync  # noqa: E402

FAILS = []


def ck(name, cond, detail=""):
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           "" if cond else "   <- %s" % (detail,)))
    if not cond:
        FAILS.append(name)


def _lines(p: Path):
    if not p.exists():
        return []
    return [x for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def main():
    work = Path(tempfile.mkdtemp(prefix="as-disabled-"))
    state = work / "state"
    state.mkdir(parents=True, exist_ok=True)
    _real_err = SCRIPT_DIR.parent / ".evolution" / "db_sync_errors.log"
    _real_before = _real_err.read_bytes() if _real_err.exists() else None

    # 一个只有 references 数组的参考文献模块，让 _import_refs_raw 能走到真正
    # 落库那一步（否则它会在"找不到 references"处提前 return，测不到要害）。
    ref_mod = work / "ref_mod.py"
    ref_mod.write_text(
        'references_100 = ["[1] 测试机构. 测试标题[EB/OL]. 2026-01-01. https://example.invalid/x"]\n',
        encoding="utf-8")

    _orig_cfg = db_sync.db_config
    _orig_state = db_sync._state_dir
    _claim = db_sync.record_task_claim_db
    _done = db_sync.record_task_done_db
    try:
        # 内存补丁：不读真实 config.yaml，也不写真实 .evolution
        db_sync.db_config = lambda: {"enabled": False, "type": "mysql", "streams": {}}
        db_sync._state_dir = lambda: state

        # 补丁生效后才能拿到真实落点
        spool = db_sync._spool_file()
        dead = db_sync._dead_file()
        err_log = state / "db_sync_errors.log"

        print("\n[0] 落点自检（防止断言查错文件而空跑）")
        ck("暂存落点在临时目录内", str(spool).startswith(str(work)), spool)
        ck("暂存真实布局含 db_spool 子目录", spool.parent.name == "db_spool", spool)
        ck("死信与暂存同目录", dead.parent == spool.parent, dead)

        # 预置一条**正常积压**，attempts=4（max_attempts=5，再碰一次就进死信）
        spool.parent.mkdir(parents=True, exist_ok=True)
        seeded = {"stream": "task_claim", "fn": "record_task_claim_db",
                  "args": [{"task_id": "DISABLED-GUARD-1", "agent": "selfcheck"}],
                  "kwargs": {}, "attempts": 4}
        spool.write_text(json.dumps(seeded, ensure_ascii=False) + "\n", encoding="utf-8")
        ck("预置积压写入成功", len(_lines(spool)) == 1, _lines(spool))

        print("\n[1] 开关判定")
        ck("is_db_enabled() 为假", db_sync.is_db_enabled() is False)
        ck("六条流全部关闭",
           all(not db_sync.is_stream_enabled(s) for s in db_sync.STREAM_TABLES),
           [s for s in db_sync.STREAM_TABLES if db_sync.is_stream_enabled(s)])

        print("\n[1b] 配置层读不出来 ⇒ 按停用处理（fail-closed，2026-12-17）")
        # 真实事故：缺 pyyaml 的解释器（gcloud 自带 python 3.14）跑 nm-skills 时，
        # load_config 只能返回默认配置（里面没有 database 段）→ db_config() 得到 {}，
        # 旧代码 `cfg.get("enabled", True)` 把「读不到」判成「启用」，于是
        # database.enabled=false 的机器仍真去连库：RuntimeError「未安装 pymysql」、
        # 熔断打开、错误日志涨到 4975 行、暂存打满 2000 条后开始丢记录。
        db_sync.db_config = lambda: {}
        ck("空配置 ⇒ is_db_enabled() 为假（不得回落成开启）",
           db_sync.is_db_enabled() is False)
        ck("空配置 ⇒ 六条流全部关闭",
           all(not db_sync.is_stream_enabled(s) for s in db_sync.STREAM_TABLES),
           [s for s in db_sync.STREAM_TABLES if db_sync.is_stream_enabled(s)])

        # 正对照：有 database 段但缺 enabled 键时仍按开启（老配置兼容，不许被本次修法连带改掉）
        db_sync.db_config = lambda: {"type": "mysql", "host": "h", "user": "u",
                                     "streams": {}}
        ck("有配置段但缺 enabled 键 ⇒ 仍按开启（老配置兼容）",
           db_sync.is_db_enabled() is True)

        # 空配置下写入口必须零副作用：不建连、不记错、不进暂存
        db_sync.db_config = lambda: {}
        _before_spool = len(_lines(spool))
        _before_err = err_log.read_bytes() if err_log.exists() else b""
        ck("空配置下 record_task_claim_db 返回 False",
           db_sync.record_task_claim_db({"task_id": "EMPTY-CFG"}, "probe-root") is False)
        ck("空配置下 record_tool_trace_db 返回 False",
           db_sync.record_tool_trace_db("s", "t", action="empty_cfg") is False)
        ck("空配置下暂存未新增", len(_lines(spool)) == _before_spool,
           (len(_lines(spool)), _before_spool))
        _after_err = err_log.read_bytes() if err_log.exists() else b""
        ck("空配置下错误日志未新增", _after_err == _before_err,
           _after_err.decode("utf-8", "replace")[:120])

        # 走**真实**配置层：把 yaml 摘掉（等价于缺 pyyaml），真 db_config() 必须是 {}。
        # 必须先摘掉 AutoSkills 的隔离库环境变量：db_config() 在隔离态下**故意**短路
        # 成「enabled=True + sqlite」，不会去读配置层——带着它跑这两条断言，测的是隔离
        # 路径而不是「配置读不出来」，批量 sweep 里会红（2026-12-17 实测）。
        import config_manager as _cm
        _iso_env = os.environ.pop("AUTO_SKILLS_DB_ISOLATE", None)
        _orig_yaml = _cm.yaml
        db_sync.db_config = _orig_cfg
        try:
            _cm.yaml = None
            _cm.invalidate_config_cache()
            _real_cfg = db_sync.db_config()
            _real_enabled = db_sync.is_db_enabled()
        finally:
            _cm.yaml = _orig_yaml
            _cm.invalidate_config_cache()
            if _iso_env is not None:
                os.environ["AUTO_SKILLS_DB_ISOLATE"] = _iso_env
        ck("缺 pyyaml 时真实 db_config() 得到空配置", _real_cfg == {}, _real_cfg)
        ck("缺 pyyaml 时真实 is_db_enabled() 为假", _real_enabled is False)

        db_sync.db_config = lambda: {"enabled": False, "type": "mysql", "streams": {}}

        print("\n[2] 连接层")
        raised = None
        try:
            db_sync.get_db_connection()
        except Exception as e:  # noqa: BLE001 —— 就是要抓它抛什么
            raised = e
        ck("get_db_connection 抛 DatabaseUnavailable",
           isinstance(raised, db_sync.DatabaseUnavailable), type(raised).__name__)

        print("\n[3] 写入入口零副作用（返回假值、不建连、不记错、不进暂存）")
        ck("record_task_claim_db 返回 False",
           db_sync.record_task_claim_db(
               {"task_id": "DISABLED-GUARD-1", "agent": "selfcheck"}, r"D:\selfcheck") is False)
        ck("record_task_done_db 返回 False",
           db_sync.record_task_done_db(
               {"task_id": "DISABLED-GUARD-1", "agent": "selfcheck"}, r"D:\selfcheck") is False)
        ck("record_tool_trace_db 返回 False",
           db_sync.record_tool_trace_db("selfcheck-skill", "selfcheck-tool",
                                        action="guard_probe", user_query="q") is False)
        ck("record_router_audit_db 返回 False",
           db_sync.record_router_audit_db("q", {"pipeline": []}) is False)
        ck("sync_skills_registry_to_db 返回 0",
           db_sync.sync_skills_registry_to_db() == 0)
        ck("cleanup_expired_traces 返回 0",
           db_sync.cleanup_expired_traces(days=30, force=True) == 0)

        print("\n[4] 参考文献导入不刷错误日志、不进暂存（评审漏点 1）")
        got = db_sync.import_academic_references_file(str(ref_mod))
        ck("import_academic_references_file 返回 0", got == 0, got)
        ck("错误日志未被写入", not err_log.exists() or err_log.stat().st_size == 0,
           err_log.read_text(encoding="utf-8")[:200] if err_log.exists() else "")
        _l4 = _lines(spool)
        ck("暂存未被新增（仍只有预置那 1 条）", len(_l4) == 1, _l4[:3])

        print("\n[5] 补传入口不消耗已有积压（评审漏点 2）")
        ok, bad = db_sync.spool_replay(limit=100000)
        ck("spool_replay 返回 (0, 0)", (ok, bad) == (0, 0), (ok, bad))
        _l5 = _lines(spool)
        ck("积压条数未变", len(_l5) == 1, _l5)
        _att = json.loads(_l5[0]).get("attempts") if _l5 else None
        ck("attempts 未被递增（仍是 4，未触顶 5）", _att == 4, _att)
        ck("死信队列仍为空", len(_lines(dead)) == 0, _lines(dead))

        print("\n[5b] 库开着、仅某条流被停用时：停用流原样保留，启用流照常推进")
        # 这是与 [5] 不同的闸门：[5] 验的是「库整体停用」在第一道闸就 return；
        # 这里库是启用的，靠 per-stream 开关停用 task_claim，必须走到循环里的
        # `_stream` 分支才不会把它当写失败去累加 attempts（codex 复核 P2）。
        db_sync.db_config = lambda: {"enabled": True, "type": "mysql",
                                     "streams": {"task_claim": False}}
        ck("库是启用的", db_sync.is_db_enabled() is True)
        ck("task_claim 被配置停用", db_sync.is_stream_enabled("task_claim") is False)
        ck("未配置的 task_done 仍开启", db_sync.is_stream_enabled("task_done") is True)

        # 对照组：同一批里两条 —— 停用流（应保留）+ 启用流（应失败一次）
        def _fake_ok(*a, **k):
            return True

        def _fake_fail(*a, **k):
            return False

        db_sync.record_task_claim_db = _fake_ok
        db_sync.record_task_done_db = _fake_fail
        seeded2 = [
            {"stream": "task_claim", "fn": "record_task_claim_db", "args": [], "kwargs": {},
             "attempts": 4},
            {"stream": "task_done", "fn": "record_task_done_db", "args": [], "kwargs": {},
             "attempts": 4},
        ]
        with open(spool, "w", encoding="utf-8") as f:
            for it in seeded2:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
        ck("对照组预置 2 条", len(_lines(spool)) == 2, len(_lines(spool)))

        ok2, bad2 = db_sync.spool_replay(limit=100000)
        ck("spool_replay 返回 (0, 1)：停用的没算成功也没算失败",
           (ok2, bad2) == (0, 1), (ok2, bad2))

        rows = [json.loads(x) for x in _lines(spool)]
        by_stream = {r.get("stream"): r for r in rows}
        ck("停用流条目仍在暂存里", "task_claim" in by_stream, list(by_stream))
        ck("停用流 attempts 未被递增（仍是 4，未触顶 5）",
           (by_stream.get("task_claim") or {}).get("attempts") == 4,
           (by_stream.get("task_claim") or {}).get("attempts"))
        dead_rows = [json.loads(x) for x in _lines(dead)]
        ck("死信只收启用流那 1 条", len(dead_rows) == 1, dead_rows[:2])
        ck("进死信的是启用流那条，attempts 已触顶 5",
           len(dead_rows) == 1 and dead_rows[0].get("stream") == "task_done"
           and dead_rows[0].get("attempts") == 5,
           dead_rows[:1])
        ck("启用流的失败条目已离开暂存", "task_done" not in by_stream, list(by_stream))
        ck("停用流的 stream 没有进死信",
           all(d.get("stream") != "task_claim" for d in dead_rows), dead_rows[:2])

        print("\n[5c] 停用流不许占满 limit 造成队头阻塞")
        # agy 第 56 轮 #8：50 条停用 router_audit 排在前面时，limit=5 的
        # spool_replay 会一条启用记录都轮不到（返回 (0,0)、51 条原地不动）。
        # 修法是「停用只 keep、不计数」，因此这里把启用流放在第 51 位也必须被重放。
        db_sync.db_config = lambda: {"enabled": True, "type": "mysql",
                                     "streams": {"router_audit": False}}
        db_sync.record_task_claim_db = _fake_ok
        hol = [{"stream": "router_audit", "fn": "record_router_audit_db", "args": [], "kwargs": {},
                "attempts": 0} for _ in range(50)]
        hol.append({"stream": "task_claim", "fn": "record_task_claim_db", "args": [], "kwargs": {},
                    "attempts": 0})
        with open(spool, "w", encoding="utf-8") as f:
            for it in hol:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
        ck("队头场景预置 51 条（50 停用 + 1 启用）", len(_lines(spool)) == 51,
           len(_lines(spool)))

        hol_ok, hol_bad = db_sync.spool_replay(limit=5)
        ck("limit=5 仍能重放到被排在后面的启用流（成功=1）", hol_ok == 1, (hol_ok, hol_bad))
        hol_left = [json.loads(x) for x in _lines(spool)]
        ck("50 条停用记录原样保留",
           sum(1 for r in hol_left if r.get("stream") == "router_audit") == 50,
           len(hol_left))
        ck("启用记录已离开暂存",
           sum(1 for r in hol_left if r.get("stream") == "task_claim") == 0, len(hol_left))

        print("\n[5d] spool_replay 必须防重入（落库函数执行期间 guard 持有）")
        # agy 第 57 轮 high：外层每调一次落库函数，get_db_connection() 内部都可能
        # 触发 _maybe_replay() 再进一次 spool_replay()，内层跑完用 _write_spool()
        # 覆盖外层仍在处理的 items —— 同一条记录落库两次、已重放的又复活。
        # 判据必须在**落库函数内部**读 guard，只测返回值抓不到这个重入窗口。
        db_sync.db_config = lambda: {"enabled": True, "type": "mysql", "streams": {}}
        _seen = {}

        def _probe_guard(*a, **k):
            _seen["guard"] = db_sync._REPLAY_GUARD["running"]
            return True

        db_sync.record_task_claim_db = _probe_guard
        with open(spool, "w", encoding="utf-8") as f:
            f.write(json.dumps({"stream": "task_claim", "fn": "record_task_claim_db",
                                "args": [], "kwargs": {}, "attempts": 0},
                               ensure_ascii=False) + "\n")
        _g = db_sync.spool_replay(limit=5)
        ck("落库函数执行期间 guard 已持有", _seen.get("guard") is True, _seen)
        ck("返回后 guard 已释放", db_sync._REPLAY_GUARD["running"] is False)
        ck("该条被重放成功", _g == (1, 0), _g)
        ck("暂存已清空", len(_lines(spool)) == 0, _lines(spool))

        print("\n[5e] 落库失败提示必须走 stderr（stdout 留给 JSON 计划）")
        # agy 第 57 轮：`record_task_claim_db` 失败时 print 到 stdout，会把
        # `auto_router route` 的 JSON 计划挤掉。子进程里替换 get_db_connection 让它抛错，
        # 再分别看两个流——只断言「有输出」抓不到流向错误。
        import subprocess as _sp
        _probe = Path(work) / "print_probe.py"
        _probe.write_text(
            "import sys\n"
            "sys.path.insert(0, r'%s')\n"
            "import db_sync\n"
            "import pathlib\n"
            "db_sync._state_dir = lambda: pathlib.Path(r'%s')\n"
            "db_sync.db_config = lambda: {'enabled': True, 'type': 'mysql', 'streams': {}}\n"
            "def _boom(*a, **k): raise RuntimeError('mock db fail')\n"
            "db_sync.get_db_connection = _boom\n"
            "db_sync.record_task_claim_db({'task_id': 'PRINT-PROBE'}, r'D:\\x')\n"
            % (str(SCRIPT_DIR), str(state)), encoding="utf-8")
        _r = _sp.run([sys.executable, "-X", "utf8", str(_probe)],
                     capture_output=True, text=True, encoding="utf-8", errors="replace")
        # 只看输出会漏掉「子进程本身崩了但 stderr 里恰好有那个词」（codex F041 / agy F28）。
        ck("探针子进程正常退出（rc=0）", _r.returncode == 0,
           "rc=%d %s" % (_r.returncode, (_r.stderr or "")[-160:]))
        ck("落库失败提示不在 stdout", "自动落库" not in (_r.stdout or ""),
           repr((_r.stdout or "")[:160]))
        ck("落库失败提示在 stderr", "自动落库" in (_r.stderr or ""),
           repr((_r.stderr or "")[:160]))

        # 复原成「库停用」，让后面的 [6]/[7] 回到停用态
        db_sync.db_config = lambda: {"enabled": False, "type": "mysql", "streams": {}}

        # 种一份「停用前留下 3 次失败」的健康态：停用态必须压过历史失败，
        # 否则「已停用 + degraded」会同时出现。
        (state / "db_health.json").write_text(
            json.dumps({"consecutive_failures": 3,
                        "last_error": "RuntimeError: mock db fail",
                        "last_error_at": "2026-12-15T00:00:00"},
                       ensure_ascii=False), encoding="utf-8")
        print('\n[6] --doctor 如实报告「停用」而不是「失败」')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            db_sync.print_db_doctor()
        out = buf.getvalue()
        ck("打印了「已停用」", "已停用" in out, out[-300:])
        ck("没有把停用误报成「失败」", "实时连通性         : 失败" not in out, out[-300:])
        ck("停用态不再报 degraded", "degraded" not in out, out[-300:])
        ck("停用态不再报「当前仍失败」", "当前仍失败" not in out, out[-300:])
        ck("当前状态行写明已停用",
           "当前状态" in out and "已停用" in out.split("当前状态", 1)[1][:60], out[-300:])

        print("\n[7] 收尾后真实状态未被触碰")
        _real_after = _real_err.read_bytes() if _real_err.exists() else None
        ck("真实 .evolution/db_sync_errors.log 一个字节都没变", _real_after == _real_before,
           "before=%s after=%s" % (None if _real_before is None else len(_real_before),
                                   None if _real_after is None else len(_real_after)))
        _probe_log = state / "db_sync_errors.log"
        ck("探针确实把错误日志写进了隔离目录（否则上面那条是空跑）",
           _probe_log.exists() and "[record_task_claim_db]" in _probe_log.read_text(
               encoding="utf-8", errors="replace") and "mock db fail" not in _probe_log.read_text(
               encoding="utf-8", errors="replace"),
           sorted(p.name for p in state.rglob("*") if p.is_file()))
    finally:
        db_sync.db_config = _orig_cfg
        db_sync._state_dir = _orig_state
        db_sync.record_task_claim_db = _claim
        db_sync.record_task_done_db = _done

    print()
    if FAILS:
        print("FAILED: %d 项 —— %s" % (len(FAILS), ", ".join(FAILS)))
        return 1
    print("ALL PASS —— 停用态：零建连、零错误日志、零暂存新增、零积压消耗")
    return 0


if __name__ == "__main__":
    sys.exit(main())
