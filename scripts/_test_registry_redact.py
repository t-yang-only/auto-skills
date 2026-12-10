#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_registry_redact.py — 登记库脱敏契约（codex 第 29 轮裁决 C：混合）
================================================================================

契约
----
1. **局部遮蔽**：边界可完整判定的凭据只改命中那一段（`sk-…`、`glpat-…`、
   `AKIA…`、`xoxo-…`、单行 Bearer、URL 的 userinfo、敏感 query 参数值、敏感赋值）。
2. **字段级整条隐去**：已识别出凭据但值域不可可靠界定的整个字符串换成固定占位符
   （PEM 头、跨行赋值、引号未闭合、裸 `user:pw@host`、只有解码后才显形的凭据、
   六轮后仍未收敛的编码）。
3. **正常文本一字不动**：普通邮箱、`@alice`、SCP 远端、`example.com`、`80%`、
   `%20`、`%FF`、无凭据信号的 `%0A`、`TASK-2026-12-01T09:14:02`。
4. **两条不变量**：完整识别先于截断；`_redact` 幂等（事件流会二次处理）。
5. **写入级不得绕行**：`register_event(project=…)` 的 name / purpose / key_points /
   remote、目录 basename 别名，都必须脱敏后才进 project.json、两种索引与 profile.md。

为什么要有第 5 条：只在 `_redact_tree` 那一层加强，事件文件会看着干净，而快照、
索引与派生档案仍是原值——codex 把这条单列为「独立写入绕行」。

跑法
----
    python scripts/_test_registry_redact.py        # 全绿 exit=0，且不碰真实登记库
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

_TMP = Path(tempfile.mkdtemp(prefix="autoskills-redact-"))      # 登记库
_WORK = Path(tempfile.mkdtemp(prefix="autoskills-redact-work-"))  # 被测项目的 fixture
os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(_TMP)
os.environ.pop("AUTO_SKILLS_REGISTRY_DISABLE", None)

import project_registry as pr  # noqa: E402

# 隔离生效前就把 enabled 钉死：本用例只验脱敏，不验开关。
pr._cfg_registry_enabled = lambda: True  # type: ignore[assignment]

W = pr._WHOLE_HIDE
CHECKS = 0
FAILS = []


def ck(name, cond, detail=""):
    global CHECKS
    CHECKS += 1
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           "" if cond else ("   <- %s" % (detail,))))
    if not cond:
        FAILS.append(name)


def section(title):
    print("\n%s" % title)


# 所有合成凭据都含 LEAK，便于用一条断言扫全树。
SK = "sk-LEAKSK1234567890"
GL = "glpat-LEAKGL1234567890"
AWS = "AKIAQAZWSXEDCRFVTGBH"
PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIELEAKBODY\n-----END RSA PRIVATE KEY-----"
BARE = "deploy:LEAKPW123@10.1.2.3"
ENC = "%74oken%3DLEAKENC123"
BEARER = "Bearer LEAKBEARER1234567890"
QUERY = "https://api.example.com/v1?page=2&token=LEAKQTOKEN123"
URLUI = "mysql://root:LEAKDBPW@db.internal:3306/app"
ASSIGN = "password: LEAKPWD456"
ASSIGN_Q = 'api_key="LEAKAPIKEY789"'
REMOTE = "https://oauth2:LEAKGITTOKEN@github.com/o/r.git"

FUNCTION_CASES = [
    # (输入, 期望, 说明)
    (SK, "***", "sk 令牌"),
    (GL, "***", "glpat 令牌"),
    (AWS, "***", "AWS Access Key ID"),
    ("xoxo-1234567890-abcdef", "***", "Slack xoxo"),
    (BEARER, "Bearer ***", "单行 Bearer"),
    (URLUI, "mysql://***@db.internal:3306/app", "URL userinfo 局部"),
    (QUERY, "https://api.example.com/v1?page=2&token=***", "敏感 query 参数值"),
    (ASSIGN, "password: ***", "敏感赋值单行值"),
    (ASSIGN_Q, 'api_key="***"', "带引号敏感赋值"),
    (PEM, W, "PEM 头 → 整条"),
    ("password:\n  LEAKPWD001", W, "跨行赋值 → 整条"),
    ("pass\nword = LEAKPWD002", W, "键名被换行拆开 → 整条"),
    (ENC, W, "解码后才显形 → 整条"),
    (BARE, W, "裸 user:pw@host → 整条"),
    ('password: "unclosed', W, "引号未闭合 → 整条"),
    # codex PR#9 第 1 条：局部遮蔽做不到的形态必须整条隐去
    ("password: |\n  LEAKBLOCK", W, "YAML 块值 → 整条"),
    ("password: abc\\", W, "反斜杠续行 → 整条"),
    ("passw\nord=LEAKSPLIT", W, "任意位置拆开的键名 → 整条"),
    ("%42earer LEAKBEARER1234567890", W, "编码后的 Bearer 关键词 → 整条"),
    ("https://u:pw@PART1\nPART2@host/a", W, "跨行 userinfo → 整条"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln", "***", "独立 JWT"),
    # codex PR#9 第 2 条：局部替换必须按完整值域、一次替换
    ("password=***LEAKTAIL", "password=***", "已有星号也要整段替换"),
    ("password=token=LEAKA abc token=LEAKB", "password=*** abc token=***",
     "重叠值域只替换一次"),
    ("password=one,stage=prod", "password=***,stage=prod", "结构化分隔符保留"),
    ("key: documentation", "key: documentation", "弱键 + 普通英文词"),
    ("key: deployment%20notes", "key: deployment%20notes", "弱键 + 编码空格"),
    ("https://host/?key=language", "https://host/?key=language", "query 弱键 + 普通值"),
    ("https://host/a%20b?token=LEAKQ", "https://host/a%20b?token=***",
     "解码不触发整条"),
    ("key: abc123def456789", "key: ***", "弱键 + 真令牌"),
    ("password\uff1aLEAKFW1", "password\uff1a***", "全角冒号（中文写法）"),
    ("password\uff1dLEAKFW2", "password\uff1d***", "全角等号"),
    # 正常文本必须原样
    ("alice@example.com", "alice@example.com", "普通邮箱"),
    ("a+b@example.co.uk", "a+b@example.co.uk", "带 + 的邮箱（曾因 JWT 判据过松被遮）"),
    ("@alice", "@alice", "裸 @"),
    ("git@example.com:team/repo", "git@example.com:team/repo", "SCP 远端"),
    ("example.com", "example.com", "主机名"),
    ("80%", "80%", "百分号"),
    ("%20", "%20", "编码空格"),
    ("%FF", "%FF", "非法编码"),
    ("%0A", "%0A", "无凭据信号的编码换行"),
    ("TASK-2026-12-01T09:14:02", "TASK-2026-12-01T09:14:02", "任务号"),
    ("key: 路由与缓存", "key: 路由与缓存", "弱键 + 中文正常笔记"),
    ("auth: 无需鉴权", "auth: 无需鉴权", "弱键 + 中文正常笔记 2"),
]


def tree_text(root: Path) -> str:
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            try:
                out.append(p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                out.append("")
    return "\n".join(out)


def main():
    # ---------------------------------------------------------------- T1 函数级
    section("T1 函数级矩阵（局部遮蔽 / 整条隐去 / 正常文本原样）")
    for raw, want, why in FUNCTION_CASES:
        got = pr._redact(raw)
        ck(why, got == want, "got=%r want=%r" % (got[:60], want[:60]))

    # ---------------------------------------------------------------- T2 幂等
    section("T2 幂等（_redact 会被事件流二次处理）")
    for raw in (SK, ASSIGN, QUERY, "alice@example.com", PEM, BARE, "%20",
                'password="123456789"', "password=one,stage=prod",
                "x" * 300 + " " + SK):
        for lim in (0, 12, 40, 400):
            a = pr._redact(raw, lim)
            b = pr._redact(a, lim)
            ck("幂等 lim=%d %s" % (lim, raw[:16].replace("\n", "\\n")), a == b,
               "%r != %r" % (a[:40], b[:40]))

    # ---------------------------------------------------------------- T3 截断
    section("T3 完整识别先于截断（截断不得把凭据切成半截）")
    long_tok = "ghp_" + "A" * 40
    got = pr._redact("前" * 40 + long_tok, 20)
    ck("截断结果不含凭据片段", long_tok[:10] not in got and "ghp_" not in got, got)
    got = pr._redact(SK, 3)
    ck("limit 短于占位符时不回吐原文", got == "***"[:3] or got == "***", got)

    # ---------------------------------------------------------------- T4 写入级：project= 绕行
    section("T4 写入级：project= 提供的字段不得绕过脱敏")
    work = _WORK / "work-a"
    work.mkdir(parents=True, exist_ok=True)
    info = {
        "name": "正常项目名 " + SK,
        "path": str(work),
        "top": str(work),
        "purpose": "正常描述ABC " + ASSIGN,
        "key_points": ["正常要点 " + GL, AWS],
        "remote": REMOTE,
        "remote_normalized": "github.com/plain/repo",
    }
    ok = pr.register_event("claim", actor="probe", project=info, note="备注 " + ENC,
                           nm={"task_name": "任务 " + BARE},
                           aliases=["别名 " + GL], key_points=["参数要点 " + AWS])
    ck("register_event 返回成功", ok is True)

    text = tree_text(_TMP)
    ck("写入结果不含任何合成凭据（LEAK 零命中）", "LEAK" not in text,
       "命中位置见下：%s" % [str(p) for p in _TMP.rglob("*")
                        if p.is_file() and "LEAK" in p.read_text(encoding="utf-8", errors="replace")])
    ck("普通文本仍然保留（正常描述ABC）", "正常描述ABC" in text)
    ck("普通名称仍然保留（正常项目名）", "正常项目名" in text)

    pj = list(_TMP.rglob("project.json"))
    ck("project.json 已生成", len(pj) >= 1)
    if pj:
        data = json.loads(pj[0].read_text(encoding="utf-8"))
        ck("project.json 的 repo 保留 host/path（userinfo 只遮凭据段）",
           "github.com" in json.dumps(data.get("repo") or {}, ensure_ascii=False),
           str(data.get("repo")))
        pid_a = data.get("pid")
    else:
        pid_a = None

    # ---------------------------------------------------------------- T5 重复登记
    section("T5 重复登记：事件追加、PID 稳定、别名不重复写")
    before = tree_text(_TMP).count('"stage"')
    ok2 = pr.register_event("done", actor="probe", project=info, note="第二次 " + SK)
    ck("第二次登记返回成功", ok2 is True)
    after = tree_text(_TMP).count('"stage"')
    ck("事件数增加", after > before, "before=%d after=%d" % (before, after))
    if pid_a:
        ck("同一项目 PID 稳定", pid_a in tree_text(_TMP))
    ck("重复登记后仍无凭据", "LEAK" not in tree_text(_TMP))

    # ---------------------------------------------------------------- T6 detect_project 路径
    section("T6 写入级：走 detect_project 的常规路径同样脱敏")
    work_b = _WORK / "work-b"
    work_b.mkdir(parents=True, exist_ok=True)
    (work_b / "README.md").write_text("# 正常项目B\n\n" + ASSIGN + "\n", encoding="utf-8")
    ok3 = pr.register_event("note", project_dir=str(work_b), actor="probe",
                            note="目录路径备注 " + BARE, name="名字 " + ENC)
    ck("detect_project 路径登记成功", ok3 is True)
    ck("仍无凭据", "LEAK" not in tree_text(_TMP))

    # ---------------------------------------------------------------- T7 rebuild
    section("T7 rebuild：从事件流重建后仍无凭据")
    try:
        res = pr.rebuild()
        ck("rebuild 未抛异常", isinstance(res, dict), type(res).__name__)
    except Exception as e:  # noqa: BLE001
        ck("rebuild 未抛异常", False, "%s: %s" % (type(e).__name__, e))
    ck("rebuild 后仍无凭据", "LEAK" not in tree_text(_TMP))
    ck("rebuild 后普通文本仍在", "正常描述ABC" in tree_text(_TMP))

    # ---------------------------------------------------------------- T8 遗留明文
    section("T8 历史遗留明文：读入即清洗（rebuild 必须能当修复入口）")
    pj_paths = list(_TMP.rglob("project.json"))
    ck("有 project.json 可供注入", bool(pj_paths))
    legacy = "sk-LEGACYLEAK12345678"
    if pj_paths:
        p = pj_paths[0]
        d = json.loads(p.read_text(encoding="utf-8"))
        d["purpose"] = "旧版作用 " + legacy
        d["key_points"] = ["旧版要点 " + legacy]
        d["names"] = ["旧版名 " + legacy]
        d["aliases"] = ["旧版别名 " + legacy]
        p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        ck("注入后磁盘上确有明文（否则本用例不具判别力）",
           "LEGACYLEAK" in p.read_text(encoding="utf-8"))
        pr.rebuild()
        ck("rebuild 后全树无遗留明文", "LEGACYLEAK" not in tree_text(_TMP))
        pr.register_event("note", project=info, note="第三条")
        ck("合并路径后全树无遗留明文", "LEGACYLEAK" not in tree_text(_TMP))

        # 事件行本身是历史事实，不重写；但派生视图（project.json/索引/profile/summary）
        # 绝不能把事件里的旧明文带出来。
        evs = sorted(_TMP.rglob("events-*.jsonl"))
        ck("有事件文件可供注入", bool(evs))
        if evs:
            with evs[0].open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"v": 1, "at": pr.now_iso(), "stage": "note",
                                     "pid": d["pid"], "note": "事件里的旧明文 " + legacy},
                                    ensure_ascii=False) + "\n")
            pr.rebuild()
            derived = "\n".join(
                q.read_text(encoding="utf-8", errors="replace")
                for q in _TMP.rglob("*")
                if q.is_file() and not q.name.startswith("events-"))
            ck("事件里的遗留明文不进派生视图", "LEGACYLEAK" not in derived)

    # ---------------------------------------------------------------- T9 路径落盘
    section("T9 写入级：路径与顶层路径落盘时必须脱敏")
    tok_dir = _WORK / ("sk-LEAKPATH1234567890")
    tok_dir.mkdir(parents=True, exist_ok=True)
    ok9 = pr.register_event("note",
                            project={"path": str(tok_dir), "top": str(tok_dir),
                                     "remote_normalized": "github.com/plain/pathcase"},
                            note="路径用例")
    ck("路径用例登记成功", ok9 is True)
    ck("路径里的令牌不进任何文件（tree 零命中）", "LEAKPATH" not in tree_text(_TMP))

    # ---------------------------------------------------------------- T10 身份
    section("T10 身份：pid 必须由原始身份派生，不能被脱敏塌成同一个")
    id_a = pr.identity_of({"remote_normalized": "github.com/o/one"})
    id_b = pr.identity_of({"remote_normalized": "github.com/o/two"})
    ck("不同远端 → 不同身份", id_a != id_b)
    ck("不同远端 → 不同 pid", pr.pid_of(id_a)[0] != pr.pid_of(id_b)[0])
    ck("同一身份 → 稳定 pid", pr.pid_of(id_a) == pr.pid_of(id_a))
    ck("路径身份不被脱敏影响",
       pr.identity_of({"top": "D:/x/one"}) == pr.identity_of({"top": "D:/x/one"}))

    # ---------------------------------------------------------------- 汇总
    print("\nRESULT: %s（%d 项断言）" % ("PASS" if not FAILS else "FAIL %s" % FAILS, CHECKS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
        shutil.rmtree(_WORK, ignore_errors=True)
    sys.exit(rc)
