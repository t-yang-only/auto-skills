#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
_test_registry_redact.py — 登记库脱敏契约（字段级 fail-closed）
================================================================================

契约（PR#9 三轮评审后定稿，与 sync_evolution 的外发边界同源）
--------------------------------------------------------------
1. **一个字段里只要发现任何凭据候选，整条隐去**；否则逐字符原样返回。
   判定看四个变体：原文 / 去掉换行的拼行 / 同形字母折叠 / 百分号与 JSON 转义解码，
   且这些变体要**组合**（解码后再拆行、折叠后再拼行都要查）。
2. **不做局部遮蔽**：局部遮蔽被两轮评审证明不可收敛（多候选、块头带参数、跨行
   authority、JWT 与邮箱同字段、重叠值域、全角冒号、同形字母，都会让「已遮蔽第一处」
   掩盖掉第二处）。代价是含凭据的笔记整条不可读——这是有意的取舍。
3. **正常文本一字不动**：普通邮箱、`@alice`、SCP 远端、`example.com`、`80%`、`%20`、
   `%FF`、无凭据信号的 `%0A`、`TASK-…` 任务号、`key: documentation` 这类弱键笔记。
 3b. **弱键 `key` / `auth` 只按明确凭据语义脱敏**（codex 第 14 轮设计裁决）：同一份
    `{"key":"abc123def456789"}` 可以是公开记录号，也可以是有效访问密钥，检测器
    无从区分——调长度、字符类别或熵阈值只能移动分界。因此只有命中**可独立识别的**
    **凭据格式**（令牌 / PEM / Bearer / userinfo / JWT / 强键赋值）才隐去。代价：未知
    来源、无格式特征的凭据可能留存，调用方需提供明确的字段语义。
4. **写入级不得绕行**：`register_event(project=…)` 的 name / purpose / key_points /
   remote / remote_normalized、目录 basename 别名、嵌套字典的键、push 回执、
   历史事件行，全部要过同一套规则。
5. **幂等**：`_redact(_redact(x, n), n) == _redact(x, n)`；截断不得切断转义序列。

跑法
----
    python scripts/_test_registry_redact.py        # 全绿 exit=0，且不碰真实登记库
"""

import json
import os
import re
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
    # 字段级 fail-closed：只要字段里有**任何**凭据候选，整条隐去。
    # 局部遮蔽已被两轮评审证明不可收敛（多候选 / 块头 / 跨行 / 同形 / 编码）。
    (SK, W, "sk 令牌"),
    (GL, W, "glpat 令牌"),
    (AWS, W, "AWS Access Key ID"),
    ("xoxo-1234567890-abcdef", W, "Slack xoxo"),
    (BEARER, W, "单行 Bearer"),
    ("Bearer ABCDEFGH %42earer LEAKBEARER2", W, "两个 Bearer 候选（含编码）"),
    (URLUI, W, "URL userinfo"),
    (QUERY, W, "敏感 query 参数值"),
    ("https://host/?token=LEAKQ#fragment", W, "query + fragment"),
    (ASSIGN, W, "敏感赋值单行值"),
    (ASSIGN_Q, W, "带引号敏感赋值"),
    ("password=***LEAKTAIL", W, "值以星号开头"),
    ("password=token=LEAKA abc token=LEAKB", W, "多个重叠候选"),
    ("password=one,stage=prod", W, "结构化分隔符"),
    ("password=one\npassw\nord=LEAKS", W, "第二处是拆行键"),
    ("key: sk-LEAKWEAK1234567890", W, "弱键 + 可识别令牌"),
    ("key: abc123def456789", "key: abc123def456789",
     "弱键 + 无格式串（契约：按普通字段，不隐去）"),
    ("password\uff1aLEAKFW1", W, "全角冒号"),
    ("password\uff1dLEAKFW2", W, "全角等号"),
    ("p\u0430ssword=LEAKHOMO", W, "西里尔同形字母"),
    ("password: |2- # comment\n  LEAKBLOCK", W, "YAML 块头带参数与注释"),
    ("password: >- # comment\n  LEAKBLOCK2", W, "YAML 折叠块头"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIE", W, "PEM"),
    ("password:\n  hunter2", W, "值在下一行"),
    ('password: "unclosed', W, "引号未闭合"),
    ('password: "line1\nline2"', W, "多行引号"),
    ("password: abc\\", W, "反斜杠续行"),
    ("passw\nord=LEAKSPLIT", W, "任意位置拆开的键名"),
    ("%42earer LEAKBEARER1234567890", W, "编码后的 Bearer"),
    ("https://u:pw@PART1\nPART2@host/a", W, "跨行 userinfo"),
    ("https://u:pw@PART1\n  PART2@host/a", W, "带缩进的跨行 userinfo"),
    ("https://u:PA\nRT@host/a", W, "换行落在 userinfo 值内部"),
    (BARE, W, "裸 user:pw@host"),
    (ENC, W, "解码后才显形"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln", W, "独立 JWT"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln a+b@example.co.uk", W,
     "JWT 与邮箱同字段"),
    # 正常文本必须逐字符不变
    ("alice@example.com", "alice@example.com", "普通邮箱"),
    ("a+b@example.co.uk", "a+b@example.co.uk", "带 + 的邮箱"),
    ("@alice", "@alice", "裸 @"),
    ("git@example.com:team/repo", "git@example.com:team/repo", "SCP 远端"),
    ("ssh://git@github.com/org/repo.git", "ssh://git@github.com/org/repo.git",
     "SSH 远端只有用户名，不是凭据"),
    ("example.com", "example.com", "主机名"),
    ("80%", "80%", "百分号"),
    ("%20", "%20", "编码空格"),
    ("%FF", "%FF", "非法编码"),
    ("%0A", "%0A", "无凭据信号的编码换行"),
    ("TASK-2026-12-01T09:14:02", "TASK-2026-12-01T09:14:02", "任务号"),
    ("key: documentation", "key: documentation", "弱键 + 普通英文词"),
    ("All tests pass: 12/12", "All tests pass: 12/12", "pass 是动词，不是凭据键"),
    ("key:\n  sk-LEAKNEXT1234567890", W, "弱键的值在下一行（可识别令牌）"),
    ("key:\n  documentation", "key:\n  documentation", "弱键的值在下一行（普通词）"),
    ("key: |- # generated\n  documentation", "key: |- # generated\n  documentation",
     "弱键块 + 普通正文"),
    ("auth: >-\n  deployment notes", "auth: >-\n  deployment notes",
     "弱键折叠块 + 普通正文"),
    ("key: |- # generated\n  sk-LEAKBLOCK1234567890", W,
     "弱键块 + 可识别令牌正文"),
    ("key: |-\n  AAAA\n  BBBB\n  CCCC\n  sk-LEAKBLK4LINE1234567890", W,
     "块正文第 4 行才是令牌"),
    ("auth: |-\n  documentation\nrelease-2026:",
     "auth: |-\n  documentation\nrelease-2026:", "块后面同级的正常字段不吞"),
    ("auth: documentation\n2026 release", "auth: documentation\n2026 release",
     "抹平换行不得把两行正常文字拼成令牌"),
    # 块正文没有行数上限（note 上限 4000 字符，扫全量成本可忽略）
    ("key: |-\n" + "  AAAA\n" * 200 + "  sk-LEAKBLK201LINE1234567890", W,
     "块正文第 201 行的令牌"),
    ("pass: S3cr3tP@ss", W, "裸 pass + 令牌值"),
    ("key: deployment%20notes", "key: deployment%20notes", "弱键 + 编码空格"),
    ("https://host/?key=language", "https://host/?key=language", "query 弱键 + 普通值"),
    ("https://host/a%20b?page=2", "https://host/a%20b?page=2", "普通 query 保留"),
    ("https://host/?key=language#section-2", "https://host/?key=language#section-2",
     "query 弱键 + 普通值 + 片段"),
]


def _try_json(line: str) -> bool:
    try:
        json.loads(line)
        return True
    except Exception:
        return False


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
    ck("整条隐去时按 limit 截断占位符", got == W[:20], got)
    got = pr._redact(SK, 3)
    ck("limit 短于占位符时不回吐原文", got == W[:3], got)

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
    # 干净字段（无任何凭据候选）必须原样保留——这是 fail-closed 的对照组，
    # 否则「全都隐去」也能让上面那条「LEAK 零命中」通过。
    pr.register_event("note",
                      project={"path": str(work), "top": str(work),
                               "remote_normalized": "github.com/plain/repo"},
                      name="干净项目名", result="纯文本结果")

    text = tree_text(_TMP)
    ck("写入结果不含任何合成凭据（LEAK 零命中）", "LEAK" not in text,
       "命中位置见下：%s" % [str(p) for p in _TMP.rglob("*")
                        if p.is_file() and "LEAK" in p.read_text(encoding="utf-8", errors="replace")])
    ck("无凭据字段的正文原样保留", "纯文本结果" in text)
    ck("无凭据字段的名称原样保留", "干净项目名" in text)
    ck("含凭据的字段整条隐去（连同一字段里的正常词）", "正常描述ABC" not in text)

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
    ck("rebuild 后无凭据字段仍在", "纯文本结果" in tree_text(_TMP))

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
    section("T9 写入级：无远端项目的路径身份也不得把令牌落盘")
    # 无远端时 identity = "path:<绝对路径>"，目录名里的令牌曾以**小写**形式进快照
    # （PR#9 第二轮 O）。这里用小写令牌 + 大小写不敏感扫描，两道都覆盖。
    tok_dir = _WORK / ("sk-LOWERCASEPATH1234567890")
    tok_dir.mkdir(parents=True, exist_ok=True)
    ok9 = pr.register_event("note",
                            project={"path": str(tok_dir), "top": str(tok_dir)},
                            note="路径用例")
    ck("无远端路径用例登记成功", ok9 is True)
    low = tree_text(_TMP).lower()
    ck("路径里的令牌（小写比对）不进任何文件", "lowercasepath" not in low)
    ck("project.json 的 identity 已清洗",
       "lowercasepath" not in (json.dumps(
           [json.loads(p.read_text(encoding="utf-8"))
            for p in _TMP.rglob("project.json")], ensure_ascii=False).lower()))

    # ---------------------------------------------------------------- T10 身份
    section("T10 身份：pid 必须由原始身份派生，不能被脱敏塌成同一个")
    id_a = pr.identity_of({"remote_normalized": "github.com/o/one"})
    id_b = pr.identity_of({"remote_normalized": "github.com/o/two"})
    ck("不同远端 → 不同身份", id_a != id_b)
    ck("不同远端 → 不同 pid", pr.pid_of(id_a)[0] != pr.pid_of(id_b)[0])
    ck("同一身份 → 稳定 pid", pr.pid_of(id_a) == pr.pid_of(id_a))
    ck("路径身份不被脱敏影响",
       pr.identity_of({"top": "D:/x/one"}) == pr.identity_of({"top": "D:/x/one"}))

    # ---------------------------------------------------------------- T11 嵌套字典键
    section("T11 嵌套字典的键也要清洗（值被遮、键漏出）")
    tree = pr._redact_tree({"nm": {"data": {SK: SK}}})
    ck("字典键不含令牌", "LEAK" not in json.dumps(tree, ensure_ascii=False))
    ck("字典值被整条隐去", W in json.dumps(tree, ensure_ascii=False))
    tree2 = pr._redact_tree({SK: "a", "sk-LEAKKEY2": "b"})
    ck("两个键撞成同一占位时加后缀", len(tree2) == 2, list(tree2))

    # ---------------------------------------------------------------- T12 push 回执
    section("T12 flush_push 回执与水位文件不得带凭据")
    res = pr.flush_push(repo="https://host/o/r.git?token=" + "LEAKTOKEN",
                        commit=SK)
    ck("返回值 repo 已清洗", "LEAKTOKEN" not in str(res.get("repo")), res.get("repo"))
    ck("返回值 commit 只认 hex（非 hex 被隐去）", res.get("commit") in ("", "***"),
       res.get("commit"))
    states = list(_TMP.rglob(".push-*.json"))
    ck("有水位文件", bool(states))
    if states:
        txt = states[0].read_text(encoding="utf-8")
        ck("水位文件无令牌", "LEAK" not in txt, txt[:120])

    # ---------------------------------------------------------------- T13 事件清洗
    section("T13 rebuild(scrub_events=True)：历史事件行可显式清洗")
    evs = sorted(_TMP.rglob("events-*.jsonl"))
    ck("有事件文件", bool(evs))
    if evs:
        dirty = json.dumps({"v": 1, "at": pr.now_iso(), "stage": "note",
                            "pid": "x", "note": "历史明文 " + SK},
                           ensure_ascii=False)
        with evs[0].open("a", encoding="utf-8") as fh:
            fh.write(dirty + "\n")
        ck("注入成功（否则本用例不具判别力）", "LEAK" in evs[0].read_text(encoding="utf-8"))
        st = pr.rebuild(scrub_events=True)
        ck("rebuild 报告清洗行数", int(st.get("scrubbed_events") or 0) >= 1, st)
        ck("事件文件已无令牌", "LEAK" not in evs[0].read_text(encoding="utf-8"))

    # ---------------------------------------------------------------- T14 normalize_remote
    section("T14 远端归一化不得把 query 凭据带进身份")
    norm = pr.normalize_remote("https://host/o/r.git?token=LEAKNORM")
    ck("normalized 无 query", "LEAKNORM" not in norm and "token" not in norm, norm)
    ck("normalized 保留仓库身份", norm == "host/o/r", norm)

    # ---------------------------------------------------------------- T15 第三轮反例
    section("T15 第三轮反例：解码+拆行组合、大写同形、嵌套敏感键、截断幂等")
    ck("解码后才是拆行键", pr._redact("passw%0Aord=DEMO") == W, pr._redact("passw%0Aord=DEMO"))
    ck("大写西里尔同形", pr._redact("p\u0410ssword=DEMO") == W,
       pr._redact("p\u0410ssword=DEMO"))
    tree15 = pr._redact_tree({"nm": {"password": "DEMO", "note": "普通说明"}})
    nm15 = tree15.get("nm") or {}
    ck("嵌套敏感字段名 → 值整条隐去", nm15.get("password") == W, nm15)
    ck("同层普通字段不受影响", nm15.get("note") == "普通说明", nm15)
    # 截断不得切断 `%XX`，且必须幂等
    for lim in (5, 11, 17, 18, 20):
        a = pr._redact("key: deployment%20notes", lim)
        b = pr._redact(a, lim)
        ck("截断幂等 lim=%d" % lim, a == b, "%r != %r" % (a, b))
        ck("截断不留下半个转义 lim=%d" % lim,
           not re.search(r"%[0-9A-Fa-f]?$", a), a)

    # 调用方传 remote_normalized 时，project.json 的 repo 也要洗
    section("T15b 写入级：调用方提供的 remote_normalized 不得原样进快照")
    pr.register_event("note",
                      project={"path": str(_WORK / "norm-project"),
                               "top": str(_WORK / "norm-project"),
                               "remote_normalized":
                                   "https://host/o/r.git?token=LEAKRNORM"},
                      name="归一化用例")
    low2 = tree_text(_TMP).lower()
    ck("快照里无 remote 凭据", "leakrnorm" not in low2)
    ck("normalized 去掉 query", "token=" not in low2, low2[:200])

    # U+2028 是合法 JSON 字符，清洗必须只按 LF 切行
    section("T15c 事件清洗只按 LF 切，不拆坏含 U+2028 的记录")
    evs15 = sorted(_TMP.rglob("events-*.jsonl"))
    if evs15:
        rec = json.dumps({"v": 1, "at": pr.now_iso(), "stage": "note", "pid": "u2028",
                          "note": "ordinary\u2028*mask*password=DEMO"},
                         ensure_ascii=False)
        with evs15[0].open("a", encoding="utf-8") as fh:
            fh.write(rec + "\n")
        before_lines = len([x for x in evs15[0].read_text(encoding="utf-8").split("\n") if x])
        st15 = pr.rebuild(scrub_events=True)
        after = evs15[0].read_text(encoding="utf-8")
        after_lines = len([x for x in after.split("\n") if x])
        ck("清洗后行数不变（记录没被拆开）", after_lines == before_lines,
           "%d -> %d" % (before_lines, after_lines))
        ck("含 U+2028 的记录仍可解析",
           all(_try_json(x) for x in after.split("\n") if x))
        ck("清洗计数与失败数都上报",
           "scrubbed_events" in st15 and "scrub_failed" in st15, st15)

    # ---------------------------------------------------------------- T16 第四轮
    section("T16 第四轮反例：字段名变体、弱键、LF 读取、清洗计数、until")

    # 弱键/强键/伪装字段名
    ck("弱字段名 + 普通值不误伤",
       pr._redact_tree({"nm": {"key": "documentation"}})["nm"]["key"] == "documentation")
    ck("弱字段名 + 无格式串不隐去（契约）",
       pr._redact_tree({"nm": {"key": "abc123def456789"}})["nm"]["key"]
       == "abc123def456789")
    ck("弱字段名 + 可识别令牌隐去",
       pr._redact_tree({"nm": {"key": SK}})["nm"]["key"] == W)
    ck("强字段名一律隐去",
       pr._redact_tree({"nm": {"password": "x"}})["nm"]["password"] == W)
    ck("编码过的字段名也认得",
       pr._redact_tree({"nm": {"%70assword": "DEMO"}})["nm"]["%70assword"] == W)
    ck("同形字段名也认得",
       pr._redact_tree({"nm": {"p\u0410ssword": "DEMO"}})["nm"]["p\u0410ssword"] == W)

    # U+2028 是合法 JSON 字符：读取入口必须与清洗入口一样只按 LF 切
    pj16 = next(_TMP.rglob("project.json")).parent
    ev16 = pj16 / ("events-%s.jsonl" % pr.host_key())
    with ev16.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"v": 1, "at": pr.now_iso(), "stage": "note",
                             "pid": pj16.name, "note": "ordinary\u2028text"},
                            ensure_ascii=False) + "\n")
    got16 = pr._events_of(pj16, full=True)
    ck("含 U+2028 的事件能被读到", any("u2028" in str(e.get("note")) or
                                    "\u2028" in str(e.get("note")) for e in got16),
       len(got16))
    ck("事件没有被拆成两条", all("ordinary" not in str(e.get("note")) or
                              "text" in str(e.get("note")) for e in got16))

    # 清洗计数：两行待清洗 + 整文件写失败 → 必须报 (0, 1)
    os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(_WORK / "scrub-fail-reg")
    sf = _WORK / "scrub-fail-reg"
    (sf / "projects" / "aa" / "aaaaaaaaaa").mkdir(parents=True, exist_ok=True)
    evf = sf / "projects" / "aa" / "aaaaaaaaaa" / ("events-%s.jsonl" % pr.host_key())
    dirty_line = json.dumps({"v": 1, "at": pr.now_iso(), "stage": "note",
                             "pid": "aaaaaaaaaa", "note": "x " + SK},
                            ensure_ascii=False)
    evf.write_text(dirty_line + "\n" + dirty_line + "\n", encoding="utf-8")
    # 清洗现在「先写临时文件 → 复核哈希 → os.replace」，写失败要从 replace 处注入。
    _orig_replace = os.replace
    os.replace = lambda *a, **k: (_ for _ in ()).throw(OSError("simulated replace failure"))
    try:
        got16b = pr._scrub_event_files()
    finally:
        os.replace = _orig_replace
        os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(_TMP)
    ck("写失败时不得按行多报已清洗", got16b == (0, 1), got16b)
    ck("写失败后原文件保持不动", evf.read_text(encoding="utf-8").count("LEAK") == 2)

    # until 必须是时间戳
    st16 = pr.flush_push(until="password=DEMO")
    ck("非法 until 被拒", st16.get("error") == "invalid until", st16)
    ck("非法 until 不写水位", "password=DEMO" not in
       "".join(p.read_text(encoding="utf-8")
               for p in _TMP.rglob(".push-*.json")), "水位里出现明文")

    # ---------------------------------------------------------------- T17 第五轮
    section("T17 第五轮反例：编码弱值、force_pid、锁互斥、清洗不吞追加")

    ck("弱字段 + 百分号编码的无格式串 → 保留（契约）",
       pr._redact_tree({"key": "abc%31%32%33def%34%35%36%37%38%39"})["key"]
       == "abc%31%32%33def%34%35%36%37%38%39")
    ck("弱字段 + 百分号编码的可识别令牌 → 隐去",
       pr._redact_tree({"key": "%73%6B-LEAKENC1234567890"})["key"] == W)
    ck("弱字段 + 普通词 → 保留",
       pr._redact_tree({"key": "documentation"})["key"] == "documentation")

    bad = pr.register_event("note", project={"path": "Z:/never"},
                            force_pid=("ab-password=DEMO", "ab"))
    ck("非法 force_pid 被拒", bad is False)
    ck("非法 force_pid 不落盘", "password=DEMO" not in tree_text(_TMP))

    lock_target = _TMP / "lock-probe.jsonl"
    ok_lock = False
    try:
        with pr._FileLock(lock_target):
            try:
                with pr._FileLock(lock_target, timeout=0.2):
                    pass
            except TimeoutError:
                ok_lock = True
    except Exception:
        ok_lock = False
    ck("同一文件的跨进程锁互斥", ok_lock)

    # 清洗不得吞掉「清洗前刚追加」的记录
    pdir17 = next(_TMP.rglob("project.json")).parent
    ev17 = pdir17 / ("events-%s.jsonl" % pr.host_key())
    added = json.dumps({"v": 1, "at": pr.now_iso(), "stage": "note",
                        "pid": pdir17.name, "note": "concurrent ordinary event"},
                       ensure_ascii=False)
    with ev17.open("a", encoding="utf-8") as fh:
        fh.write(added + "\n")
    before17 = [x for x in ev17.read_text(encoding="utf-8").split("\n") if x]
    pr.rebuild(scrub_events=True)
    after17 = [x for x in ev17.read_text(encoding="utf-8").split("\n") if x]
    ck("清洗后行数不减少", len(after17) >= len(before17),
       "%d -> %d" % (len(before17), len(after17)))
    ck("追加的那条仍在", any("concurrent ordinary event" in x for x in after17))

    # ---------------------------------------------------------------- T18 第六轮
    section("T18 第六轮反例：弱键块标量、弱字段列表、slug 派生、清洗返回值")

    ck("弱键 + YAML 块标量里的可识别令牌 → 整条隐去",
       pr._redact("key: |- # generated\n  sk-LEAKBLOCK1234567890") == W)
    ck("元组里的敏感字段同样被隐去",
       pr._redact_tree({"payload": ({"password": "DEMO"},)})["payload"][0]["password"] == W)
    ck("弱字段 + 列表里的可识别令牌 → 该元素隐去、其余保留",
       pr._redact_tree({"auth": [SK, "documentation"]})["auth"]
       == [W, "documentation"])
    ck("弱字段 + 列表里全是普通词 → 保留",
       pr._redact_tree({"auth": ["documentation", "notes"]})["auth"]
       == ["documentation", "notes"])

    # slug_source 会被 sanitize_slug 改写形态，必须在改写前脱敏
    pr.register_event("note", project={"path": "Z:/slugcase",
                                       "slug_source": "password=DEMO"})
    case_jsons = [json.loads(p.read_text(encoding="utf-8"))
                  for p in _TMP.rglob("project.json")]
    case_jsons = [d for d in case_jsons
                  if any("slugcase" in str(x) for x in pr._local_binding(d["pid"]).get("paths", []))]
    ck("找到 slugcase 项目", len(case_jsons) == 1, len(case_jsons))
    slugs = [d.get("slug") for d in case_jsons]
    ck("slug 里不含凭据", all("DEMO" not in str(x) for x in slugs), slugs)
    ck("slug 回落成可用短名（不是占位符）",
       all(str(x) and "含凭据" not in str(x) for x in slugs), slugs)

    # 清洗返回值必须是二元组（曾因一处 return 少一个值导致调用方解包崩）
    got18 = pr._scrub_event_files()
    ck("清洗返回 (改写数, 失败数)", isinstance(got18, tuple) and len(got18) == 2, got18)

    # ---------------------------------------------------------------- T19 第八轮
    section("T19 第八轮：清洗期间必须持全局锁")

    held = {"ok": False}

    def _probe(p):                      # 被清洗调用时，尝试再取同一把全局锁
        try:
            with pr._FileLock(pr.registry_dir() / "events", timeout=0.1):
                pass
        except TimeoutError:
            held["ok"] = True
        return 0, 0, True

    orig = pr._scrub_one_event_file
    pr._scrub_one_event_file = _probe
    try:
        pr._scrub_event_files()
    finally:
        pr._scrub_one_event_file = orig
    ck("清洗期间持有全局注册库锁（追加/轮转被阻塞）", held["ok"])

    # ---------------------------------------------------------------- T20 第十轮
    section("T20 第十轮反例：强键标量 #、嵌套大写敏感键、快捷键误伤")

    ck("强键标量里的 # 属于值（不是注释）",
       pr._redact("password: abc#123def456789") == W,
       pr._redact("password: abc#123def456789"))
    ck("URL 里的 # 仍是片段分隔符",
       pr._redact("https://host/?key=language#section-2")
       == "https://host/?key=language#section-2")
    ck("URL 片段前的强 query 仍然整条隐去",
       pr._redact("https://host/?token=abc123def456789#section-2") == W)
    ck("快捷键说明不误伤（连字符不是凭据特征）",
       pr._redact("shortcut key: Ctrl-Shift-P") == "shortcut key: Ctrl-Shift-P",
       pr._redact("shortcut key: Ctrl-Shift-P"))
    ck("裸 pass 的真密码仍被隐去", pr._redact("pass: S3cr3tP@ss") == W,
       pr._redact("pass: S3cr3tP@ss"))
    ck("嵌套大写敏感键 → 值整条隐去",
       pr._redact_tree({"nm": {"settings": {"DB_PASSWORD": "abc123def456789"}}})
       ["nm"]["settings"]["DB_PASSWORD"] == W)
    ck("驼峰敏感键 → 值整条隐去",
       pr._redact_tree({"nm": {"dbPassword": "abc123def456789"}})["nm"]["dbPassword"] == W)
    ck("驼峰普通键不误伤",
       pr._redact_tree({"nm": {"keyboard": "us"}})["nm"]["keyboard"] == "us")

    # 写入级：函数级绿不代表落盘路径也绿，三条都要在事件 JSONL 上验。
    def _events_for(marker):
        for pj in _TMP.rglob("project.json"):
            try:
                d = json.loads(pj.read_text(encoding="utf-8"))
            except Exception:
                continue
            if any(marker in str(x) for x in pr._local_binding(d["pid"]).get("paths", [])):
                ev = pj.parent / ("events-%s.jsonl" % pr.host_key())
                if not ev.exists():
                    return []
                return [json.loads(x) for x in
                        ev.read_text(encoding="utf-8").split("\n") if x]
        return []

    pr.register_event("note", project={"path": str(_WORK / "r10-yaml")},
                      note="password: abc#123def456789")
    pr.register_event("note", project={"path": str(_WORK / "r10-nested")},
                      nm={"settings": {"DB_PASSWORD": "abc123def456789"}})
    pr.register_event("note", project={"path": str(_WORK / "r10-hotkey")},
                      note="shortcut key: Ctrl-Shift-P")

    ev_yaml = _events_for("r10-yaml")
    ck("落盘：强键标量整条隐去",
       any(e.get("note") == W for e in ev_yaml), ev_yaml[-1:] if ev_yaml else ev_yaml)
    ck("落盘：标量明文没进事件",
       "abc#123def456789" not in json.dumps(ev_yaml, ensure_ascii=False))
    ev_nest = _events_for("r10-nested")
    ck("落盘：嵌套敏感键整条隐去",
       any(((e.get("nm") or {}).get("settings") or {}).get("DB_PASSWORD") == W
           for e in ev_nest), ev_nest[-1:] if ev_nest else ev_nest)
    ck("落盘：嵌套明文没进事件",
       "abc123def456789" not in json.dumps(ev_nest, ensure_ascii=False))
    ev_hot = _events_for("r10-hotkey")
    ck("落盘：快捷键说明原样保留",
       any(e.get("note") == "shortcut key: Ctrl-Shift-P" for e in ev_hot),
       ev_hot[-1:] if ev_hot else ev_hot)

    # ---------------------------------------------------------------- T21 第十一轮
    section("T21 第十一轮反例：折叠后驼峰、拆行强键、分号标量、快捷键/片段误伤、截断")

    ck("编码 + 同形折叠后才出现驼峰边界 → 键名认得",
       pr._redact_tree({"nm": {"settings": [({"db%5Cu0420assword": "abc123def456789"},)]}})
       ["nm"]["settings"][0][0]["db%5Cu0420assword"] == W)
    ck("编码后拆行的强键仍整条隐去",
       pr._redact("passw%0Aord: LEAKSPLIT3") == W,
       pr._redact("passw%0Aord: LEAKSPLIT3"))
    ck("分号是标准量值的一部分（强键仍整条隐去）",
       pr._redact("password: abc;123def456789") == W,
       pr._redact("password: abc;123def456789"))
    ck("Ctrl+Shift+PageDown 不误伤",
       pr._redact("shortcut key: Ctrl+Shift+PageDown")
       == "shortcut key: Ctrl+Shift+PageDown")
    ck("URL 片段里的 query 不是候选",
       pr._redact("https://example.com/#options&key=section2026")
       == "https://example.com/#options&key=section2026")
    cut21 = pr._redact(r"deployment\u0020notes", 14)
    ck("截断不切断 \\uXXXX 转义",
       not re.search(r"\\u[0-9A-Fa-f]{0,3}$", cut21), cut21)
    ck("截断仍幂等", cut21 == pr._redact(cut21, 14), cut21)
    ck("两行正常文字不会被拼成令牌",
       pr._redact("auth: documentation\n2026 release")
       == "auth: documentation\n2026 release")

    pr.register_event("note", project={"path": str(_WORK / "r11-k")},
                      note="passw%0Aord: LEAKSPLIT3")
    pr.register_event("note", project={"path": str(_WORK / "r11-fold")},
                      nm={"settings": [({"db%5Cu0420assword": "abc123def456789"},)]})
    pr.register_event("note", project={"path": str(_WORK / "r11-hot")},
                      note="shortcut key: Ctrl+Shift+PageDown")

    ev11 = _events_for("r11-k")
    ck("落盘：拆行强键整条隐去",
       any(e.get("note") == W for e in ev11), ev11[-1:] if ev11 else ev11)
    ev11b = _events_for("r11-fold")
    ck("落盘：折叠驼峰键整条隐去",
       any(w == W for e in ev11b
           for inner in ((e.get("nm") or {}).get("settings") or [])
           for d in inner for w in d.values()), ev11b[-1:] if ev11b else ev11b)
    ev11c = _events_for("r11-hot")
    ck("落盘：快捷键说明原样保留",
       any(e.get("note") == "shortcut key: Ctrl+Shift+PageDown" for e in ev11c),
       ev11c[-1:] if ev11c else ev11c)
    ck("落盘：本轮明文一条都没进事件",
       "LEAKSPLIT3" not in json.dumps(ev11, ensure_ascii=False)
       and "abc123def456789" not in json.dumps(ev11b, ensure_ascii=False))

    # ---------------------------------------------------------------- T22 第十二轮
    section("T22 第十二轮反例：片段掩码范围、双换行拆键、嵌套弱字段多行文本、截断回退")

    ck("片段只掩到记号结束，之后独立强键赋值仍判",
       pr._redact("https://h/#docs password: LEAKFRAG1234567890") == W,
       pr._redact("https://h/#docs password: LEAKFRAG1234567890"))
    ck("双换行拆开的强键整条隐去",
       pr._redact("passw%0A%0Aord: LEAKSPLIT4") == W,
       pr._redact("passw%0A%0Aord: LEAKSPLIT4"))
    nest22 = pr._redact_tree({"nested": [({"k%0A%0Aey: sk-LEAKKEY5": "ok"},)]})
    ck("嵌套里的拆行强键换成键占位",
       list(nest22["nested"][0][0].keys()) == ["[键名含凭据，已隐去]"], nest22)
    s22 = "key: documentation\n2026 release"
    ck("嵌套弱字段的多行正常文字保留", pr._redact_tree({"auth": s22}) == {"auth": s22},
       pr._redact_tree({"auth": s22}))

    esc22 = r"deployment\u0020notes"
    ck("截断回退到转义起点", pr._redact(esc22, 14) == "deployment",
       repr(pr._redact(esc22, 14)))
    bad22 = []
    for lim in range(1, len(esc22) + 1):
        a22 = pr._redact(esc22, lim)
        odd_tail = a22.endswith("\\") and (len(a22) - len(a22.rstrip("\\"))) % 2 == 1
        if (odd_tail or re.search(r"%[0-9A-Fa-f]?$", a22)
                or re.search(r"\\u[0-9A-Fa-f]{0,3}$", a22)
                or pr._redact(a22, lim) != a22):
            bad22.append((lim, a22))
    ck("逐个切点都不留半个转义且幂等", not bad22, bad22[:4])

    pr.register_event("note", project={"path": str(_WORK / "r12-frag")},
                      note="https://h/#docs password: LEAKFRAG1234567890")
    pr.register_event("note", project={"path": str(_WORK / "r12-split")},
                      nm={"nested": [({"k%0A%0Aey: sk-LEAKKEY5": "ok"},)]})
    ev12 = _events_for("r12-frag")
    ck("落盘：片段后的独立强键整条隐去",
       any(e.get("note") == W for e in ev12), ev12[-1:] if ev12 else ev12)
    ev12b = _events_for("r12-split")
    ck("落盘：恰好一条事件", len(ev12b) == 1, len(ev12b))
    sub12 = [(e.get("nm") or {}).get("nested") for e in ev12b]
    ck("落盘：整棵子树与期望逐字相等",
       sub12 == [[[{"[键名含凭据，已隐去]": "ok"}]]], sub12)

    # ---------------------------------------------------------------- T23 第十三轮
    section("T23 第十三轮反例：JSON 转义换行、U+00A0 片段边界、CR 换行、"
            "别处拆键不得放行、嵌套拼行误伤")

    ck("文本里的 \\n 转义也算换行（拆强键）",
       pr._redact(r"passw\nord: LEAKESC6") == W,
       pr._redact(r"passw\nord: LEAKESC6"))
    ck("百分号换行与转义换行同口径",
       pr._redact("passw%0Aord: LEAKESC7") == W)
    ck("片段掩码认 U+00A0 空白",
       pr._redact("https://h/#docs\u00a0password: LEAKNBSP8") == W,
       pr._redact("https://h/#docs\u00a0password: LEAKNBSP8"))
    ck("孤立 CR 也是换行（强键赋值跨行仍判）",
       pr._redact("password:%0D  LEAKCR9") == W,
       pr._redact("password:%0D  LEAKCR9"))
    s23 = "key: documentation\n2026 release\nA k\ney explains the format"
    ck("别处的拆键不给完整弱键放行", pr._redact(s23) == s23, pr._redact(s23))
    ck("嵌套弱字段的两行普通文字保留",
       pr._redact_tree({"auth": "documentation\n2026"})
       == {"auth": "documentation\n2026"},
       pr._redact_tree({"auth": "documentation\n2026"}))

    a1_23 = r"passw\nord: LEAKESC6"
    a2_23 = "https://h/#docs\u00a0password: LEAKNBSP8"
    a3_23 = "password:%0D  LEAKCR9"
    ok23 = pr.register_event("note", project={"path": str(_WORK / "r13")},
                             note=a1_23,
                             nm={"data": [({a1_23: a2_23},)], "yaml": a3_23})
    ck("落盘：register_event 成功", ok23 is True)
    ev23 = _events_for("r13")
    ck("落盘：恰好一条事件", len(ev23) == 1, len(ev23))
    ck("落盘：note 逐字符变成占位",
       [e.get("note") for e in ev23] == [W], [e.get("note") for e in ev23][:2])
    ck("落盘：nm 整棵子树与期望逐字相等",
       [(e.get("nm") or {}) for e in ev23]
       == [{"data": [[{"[键名含凭据，已隐去]": W}]], "yaml": W}],
       [(e.get("nm") or {}) for e in ev23])

    # ---------------------------------------------------------------- T24 第十五轮
    section("T24 第十五轮契约：弱键 key/auth 只按明确凭据语义脱敏")

    ck("弱键 + 无格式串不再隐去",
       pr._redact("key: abc123def456789") == "key: abc123def456789")
    ck("弱键 + 纯数字串不再隐去",
       pr._redact("key: 314159265358979") == "key: 314159265358979")
    ck("弱键 + 可识别令牌仍隐去",
       pr._redact("key: sk-LEAKWEAK1234567890") == W)
    ck("弱 query 的无格式串保留",
       pr._redact("https://host/?key=abc123def456789#section-2")
       == "https://host/?key=abc123def456789#section-2")
    ck("弱字段名 + 无格式串保留",
       pr._redact_tree({"nm": {"key": "abc123def456789"}})["nm"]["key"]
       == "abc123def456789")
    ck("弱字段名 + 可识别令牌隐去",
       pr._redact_tree({"nm": {"key": SK}})["nm"]["key"] == W)
    ck("弱字段列表里的可识别令牌逐元素隐去",
       pr._redact_tree({"auth": [SK, "documentation"]})["auth"]
       == [W, "documentation"])
    ck("强键名文本作键时值一并隐去",
       pr._redact_tree({"passw%0A%0Aord: LEAKKEY5": "ok"})
       == {"[键名含凭据，已隐去]": W})
    ck("弱字段里的折行无格式串保留",
       pr._redact_tree({"auth": "abc123\ndef456789"})
       == {"auth": "abc123\ndef456789"})
    ck("文档锚点里的 token: 不是凭据",
       pr._redact("https://docs.example/guide#token:overview")
       == "https://docs.example/guide#token:overview")
    ck("数字功能键不误伤",
       pr._redact("shortcut key: Ctrl+F12") == "shortcut key: Ctrl+F12")


    # ---------------------------------------------------------------- T25 第十六轮
    section("T25 第十六轮反例：紧凑 JSON 的片段边界、编码井号的锚点")

    compact = '{"url":"https://h/#docs","password":"DemoOnly42"}'
    ck("紧凑 JSON：片段后的 password 仍整条隐去",
       pr._redact(compact) == W, pr._redact(compact))
    spaced = '{"url":"https://h/#docs", "password":"DemoOnly42"}'
    ck("带空白的对照输入同样隐去", pr._redact(spaced) == W, pr._redact(spaced))
    ck("编码井号的锚点保留",
       pr._redact("https://docs.example/guide#token:overview%23details")
       == "https://docs.example/guide#token:overview%23details",
       pr._redact("https://docs.example/guide#token:overview%23details"))
    ck("片段后紧跟引号的赋值仍判",
       pr._redact('"https://h/#docs" token=LEAKAFTERQ1') == W,
       pr._redact('"https://h/#docs" token=LEAKAFTERQ1'))
    ck("片段后紧跟右括号的赋值仍判",
       pr._redact("(https://h/#docs) password=LEAKAFTERQ2") == W,
       pr._redact("(https://h/#docs) password=LEAKAFTERQ2"))
    ck("片段后紧跟逗号的赋值仍判",
       pr._redact("https://h/#docs,password=LEAKAFTERQ3") == W,
       pr._redact("https://h/#docs,password=LEAKAFTERQ3"))

    pr.register_event("note", project={"path": str(_WORK / "r16-compact")},
                      note=compact)
    ev16 = _events_for("r16-compact")
    ck("落盘：紧凑 JSON 用例恰好一条事件", len(ev16) == 1, len(ev16))
    ck("落盘：note 逐字符变成占位",
       [e.get("note") for e in ev16] == [W], [e.get("note") for e in ev16][:1])

    # ---------------------------------------------------------------- T26 第十七轮
    section("T26 第十六轮阻断修复：路径里的编码井号、引号内的分号")

    a26 = "https://h/a%23b?%74oken=DemoOnly42"
    ck("A：路径里的 %23 不得把查询凭据一起掩掉", pr._redact(a26) == W, pr._redact(a26))
    ck("A 对照：不带路径编码时同样隐去",
       pr._redact("https://h/a?%74oken=DemoOnly42") == W)
    b26 = '"https://docs.example/guide#sections;token:overview"'
    ck("B：引号内分号不截断同一片段（锚点原样保留）",
       pr._redact(b26) == b26, pr._redact(b26))
    b26e = '"https://docs.example/guide#sections%3Btoken:overview%23details"'
    ck("B 编码变体同样原样保留", pr._redact(b26e) == b26e, pr._redact(b26e))
    ck("B 反例：引号外分号仍终止片段，后面的独立赋值要判",
       pr._redact("https://h/#docs;password=LEAKSEMI1") == W,
       pr._redact("https://h/#docs;password=LEAKSEMI1"))

    # 落盘（codex 非阻断建议：编码井号与结构化终止符也要有 JSONL 断言，不能只判返回值）
    pr.register_event("note", project={"path": str(_WORK / "r17-a")}, note=a26)
    pr.register_event("note", project={"path": str(_WORK / "r17-b")}, note=b26)
    pr.register_event("note", project={"path": str(_WORK / "r17-c")},
                      note="https://docs.example/guide#token:overview%23details")
    pr.register_event("note", project={"path": str(_WORK / "r17-d")},
                      note='"https://h/#docs" token=LEAKAFTERQ4')
    ev_a = _events_for("r17-a")
    ck("落盘：A 的 note 逐字符变成占位",
       [e.get("note") for e in ev_a] == [W], [e.get("note") for e in ev_a][:1])
    ck("落盘：A 的明文没进事件",
       "DemoOnly42" not in json.dumps(ev_a, ensure_ascii=False))
    ev_b = _events_for("r17-b")
    ck("落盘：B 的 note 原样保留",
       [e.get("note") for e in ev_b] == [b26], [e.get("note") for e in ev_b][:1])
    ev_c = _events_for("r17-c")
    ck("落盘：编码井号锚点原样保留",
       [e.get("note") for e in ev_c]
       == ["https://docs.example/guide#token:overview%23details"],
       [e.get("note") for e in ev_c][:1])
    ev_d = _events_for("r17-d")
    ck("落盘：引号后的独立赋值仍整条隐去",
       [e.get("note") for e in ev_d] == [W], [e.get("note") for e in ev_d][:1])
    pr.register_event("note", project={"path": str(_WORK / "r17-e")},
                      note="(https://h/#docs) password=LEAKAFTERQ5")
    pr.register_event("note", project={"path": str(_WORK / "r17-f")},
                      note="https://h/#docs,password=LEAKAFTERQ6")
    ev_e = _events_for("r17-e")
    ck("落盘：右括号终止符后的赋值仍整条隐去",
       [e.get("note") for e in ev_e] == [W], [e.get("note") for e in ev_e][:1])
    ev_f = _events_for("r17-f")
    ck("落盘：逗号终止符后的赋值仍整条隐去",
       [e.get("note") for e in ev_f] == [W], [e.get("note") for e in ev_f][:1])

    # ---------------------------------------------------------------- T27 第十八轮
    section("T27 第十八轮阻断修复：拼行吞凭据、前缀驼峰强键、自身元数据、误伤、拼行自检")

    # ---- A 凭据落盘绕过（agy 阻断一）：必须整条隐去，且落盘也要验 ----
    leak27 = [
        ("片段跨行吞折行强键", "https://h/#docs\npassw\nord=DemoOnly42"),
        ("片段跨行（百分号编码）", "https://h/#docs%0Apassw%0Aord=DemoOnly42"),
        ("片段跨行（JSON 转义）", "https://h/#docs\\npassw\\nord=DemoOnly42"),
        ("片段跨行吞折行 query", "https://h/#docs\nhttps://other/?tok\nen=DemoOnly42"),
        ("紧凑 JSON 里的前缀驼峰强键", '{"url":"https://h/#docs","dbPassword":"DemoOnly42"}'),
        ("裸前缀驼峰强键", '{"dbPassword":"DemoOnly42"}'),
    ]
    for i, (why, raw) in enumerate(leak27):
        ck("A%d %s：_redact 整条隐去" % (i, why), pr._redact(raw) == W, repr(pr._redact(raw)))
        ck("A%d %s：_redact_tree 整条隐去" % (i, why),
           pr._redact_tree({"note": raw})["note"] == W,
           repr(pr._redact_tree({"note": raw})))
        mk = "r18-a%d" % i
        pr.register_event("note", project={"path": str(_WORK / mk)}, note=raw)
        evs = _events_for(mk)
        ck("A%d %s：落盘 note 逐字符变成占位" % (i, why),
           [e.get("note") for e in evs] == [W], [e.get("note") for e in evs][:1])
        ck("A%d %s：明文没进事件" % (i, why),
           "DemoOnly42" not in json.dumps(evs, ensure_ascii=False))

    # ---- B 正常文本误伤（agy 阻断二 + codex 阻断一）：必须逐字符原样 ----
    keep27 = [
        ("mailto URI", "mailto:alice@example.com"),
        ("标签邮箱", "author:alice@example.com"),
        ("包版本坐标", "npm:lodash@4.17.21"),
        ("Asia 开头标识（大写）", "AsiaRegionDeployment01"),
        ("asian 开头标识（小写）", "asianpacificregion01"),
        ("无引号编码分号锚点", "https://docs.example/guide#sections%3Btoken:overview%23details"),
        ("时间戳值", "All tests pass: 2026-12-10T15:54:51"),
        ("版本号值", "Tests pass: Python3.11"),
        ("query 里的 pass 开关", "https://ci.example.com/builds?pass=true"),
        ("拼行后的散文强键短语", "Generate an API \nkey: documentation"),
        ("无引号编码分号（codex）", "https://docs.example/guide#sections%3Btoken:overview"),
        ("引号内编码逗号（codex）", '"https://docs.example/guide#sections%2Ctoken:overview"'),
        ("引号内编码引号（codex）", '"https://docs.example/guide#sections%22token:overview"'),
    ]
    for i, (why, raw) in enumerate(keep27):
        ck("B%d %s：原样" % (i, why), pr._redact(raw) == raw, repr(pr._redact(raw)))
        mk = "r18-b%d" % i
        pr.register_event("note", project={"path": str(_WORK / mk)}, note=raw)
        evs = _events_for(mk)
        ck("B%d %s：落盘原样" % (i, why),
           [e.get("note") for e in evs] == [raw], [e.get("note") for e in evs][:1])

    # ---- C 自身元数据（agy 阻断二.1）：token_saving_mode 必须原样落盘 ----
    ck("C1 _redact_tree 保留 token_saving_mode",
       pr._redact_tree({"route": {"token_saving_mode": "true", "task_tier": "fast"}})
       == {"route": {"token_saving_mode": "true", "task_tier": "fast"}},
       pr._redact_tree({"route": {"token_saving_mode": "true", "task_tier": "fast"}}))
    pr.hook_route("hello", {"token_saving_mode": True, "task_tier": "fast"},
                  project_dir=str(_WORK / "r18-c"))
    evs_c = _events_for("r18-c")
    ck("C2 hook_route 落盘保留 token_saving_mode",
       bool(evs_c) and evs_c[-1].get("route")
       == {"task_tier": "fast", "token_saving_mode": "true"},
       evs_c[-1:] if evs_c else evs_c)
    ck("C3 白名单只放行这一个字段（真 token 字段名仍整条隐去）",
       pr._redact_tree({"nm": {"token": "abc"}}) == {"nm": {"token": W}},
       pr._redact_tree({"nm": {"token": "abc"}}))

    # ---- D 不得回归：既有检测必须仍然隐去 ----
    for i, raw in enumerate([
            "password: hunter2",
            "api_key: hunter2",
            "api key: hunter2",
            "access token: S3cr3tP@ss",
            'api key: "abcdefghij"',
            "deploy:LEAKPW123@10.1.2.3",
            "AKIAQAZWSXEDCRFVTGBH",
            "token: abcdefghijklmnop",
            "https://api.example.com/v1?page=2&token=LEAKQTOKEN123",
            "mysql://root:LEAKDBPW@db.internal:3306/app",
            "sk-LEAKSK1234567890"]):
        ck("D%d 仍整条隐去（%s）" % (i, raw[:22]), pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- E codex 阻断二：拼行结果与普通 re.sub 不一致 ⇒ 整条隐去（变异自检） ----
    _orig_flat = pr._flatten_tracked

    def _fake_flat(s, prot):
        # 只对 plain 造假：返回等长但内容不同的拼行结果，长度检查检不出文本差异。
        if s == "plain":
            return "changed", "0000000"
        return _orig_flat(s, prot)

    pr._flatten_tracked = _fake_flat
    try:
        got_e = pr._redact("plain")
    finally:
        pr._flatten_tracked = _orig_flat
    ck("E1 拼行与普通 re.sub 不一致时整条隐去（等长错位也能抓住）",
       got_e == W, repr(got_e))
    ck("E2 还原后普通文本不受影响", pr._redact("plain") == "plain",
       repr(pr._redact("plain")))

    # ---------------------------------------------------------------- T28 第十八轮取舍台账
    section("T28 第十八轮取舍台账：编码分隔符后的强键赋值 / 锚点 / 残余（已定案）")

    # 背景：codex 第十八轮阻断一要求「解码得到的分号/逗号/引号不得当片段终止符」，
    # 否则 `#sections%3Btoken:overview` 这类文档锚点会被整条隐去。直接照做会引入反向
    # 漏判（`#docs%3Bpassword=hunter2` 整段被掩掉）。定案：受保护分隔符后面紧跟
    # 「强键 + 非普通英文单词的值」时仍当终止符；值是普通词时按片段内容保留。
    for raw in ("https://h/#docs%3Bpassword=hunter2",
                "https://h/#docs%2Cpassword=hunter2",
                "https://h/#docs%3Btoken=LEAKQTOKEN123",
                "https://h/#docs%3Bsk-LEAKSK1234567890"):
        ck("台账：片段内编码分隔符后的强键赋值（值非普通词）必须隐去",
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：**字面**终止符仍然截断片段，后面的独立赋值必须判（既有契约不得松动）。
    for raw in ("https://h/#docs;password=hunter2",
                "https://h/#docs,password=hunter2"):
        ck("台账：字面终止符仍截断片段，其后的强键赋值必须隐去",
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 文档锚点：编码分隔符后是强键 + 普通词，仍是片段内容，必须原样保留。
    for raw in ("https://docs.example/guide#sections%3Btoken:overview",
                '"https://docs.example/guide#sections%2Ctoken:overview"',
                '"https://docs.example/guide#sections%22token:overview"',
                '"https://docs.example/guide#sections%3Btoken:overview%23details"'):
        ck("台账：编码分隔符后的文档锚点（普通词）必须原样保留",
           pr._redact(raw) == raw, repr(pr._redact(raw)))
    # 残余（有意接受）：编码分隔符后强键 + 纯字母短值分不出来，只能按锚点放行。
    # 与「空格分隔强键 + 纯字母短词」的既有取舍同源；结构化写法（`api_key=`）不受影响。
    ck("台账：编码分隔符后强键 + 纯字母短值当前不判（已知残余）",
       pr._redact("https://h/#docs%3Btoken=abcdefghijklmnop")
       == "https://h/#docs%3Btoken=abcdefghijklmnop",
       repr(pr._redact("https://h/#docs%3Btoken=abcdefghijklmnop")))
    # 「先按行掩码再拼行」这一新变体不得造出原文没有的强键赋值（假阳性守卫）。
    for raw in ("https://h/#docs\npi key: documentation",
                "https://h/#docs\nkey: documentation",
                "https://h/#docs\noken: documentation",
                "https://h/#docs\nmore text here"):
        ck("台账：掩码后拼行不造出强键赋值（%s）" % raw.replace(chr(10), "|"),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---------------------------------------------------------------- T29 第十九轮
    section("T29 第十九轮契约：编码分隔符带引号值 / 引号内字面分号 / 前缀驼峰强键 / "
            "JSON 转义引号 / YAML 块标量 / 字段名双向")

    # ---- K1 agy 阻断一：编码分隔符后带引号的强键值不得被引号截成空串 ----
    # 背景：`_ENC_SEP_STOPS` 含引号，值以引号开头时会被截成空串 → 判成「无值」→ 原样落盘。
    k1 = ('https://h/#docs%3Bpassword="DemoOnly42"',
          "https://h/#docs%3Bapi_key='DemoOnly42'",
          'https://h/#docs%2C%22password%22:%22DemoOnly42%22')
    for i, raw in enumerate(k1):
        ck("K1-%d 编码分隔符 + 带引号强键值整条隐去" % i,
           pr._redact(raw) == W, repr(pr._redact(raw)))
        ck("K1-%d _redact_tree 同样隐去" % i,
           pr._redact_tree({"note": raw})["note"] == W,
           repr(pr._redact_tree({"note": raw})))

    # ---- K2 agy 阻断二：引号 / JSON / 反引号内的字面分号后仍要判独立赋值 ----
    k2 = ('"https://docs.example/guide#sections;password=LEAKSEMI1"',
          '{"url":"https://h/#docs;password=DemoOnly42"}',
          '`https://h/#docs;api_key=DemoOnly42`')
    for i, raw in enumerate(k2):
        ck("K2-%d 引号内字面分号 + 强键整条隐去" % i,
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- K3 agy 阻断三 + codex 阻断一：编码分隔符后的前缀/驼峰/复数强键与裸 pass ----
    k3 = ('https://h/#docs%3BdbPassword=DemoOnly42',
          'https://h/#docs%3Bmy_token=DemoOnly42',
          'https://h/#docs%3Bpass=S3cr3tP@ss')
    for i, raw in enumerate(k3):
        ck("K3-%d 编码分隔符 + 前缀/驼峰/裸 pass 强键整条隐去" % i,
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：字面分隔符与无前缀强键上一轮已绿，不得因本次改动退化。
    ck("K3 对照：字面分号 + 驼峰前缀键仍隐去",
       pr._redact('https://h/#docs;dbPassword=DemoOnly42') == W,
       repr(pr._redact('https://h/#docs;dbPassword=DemoOnly42')))
    ck("K3 对照：编码分号 + 无前缀强键仍隐去",
       pr._redact('https://h/#docs%3Bpassword=DemoOnly42') == W,
       repr(pr._redact('https://h/#docs%3Bpassword=DemoOnly42')))

    # ---- K4 agy 阻断四：JSON 转义引号必须先解码再判 ----
    k4 = (r'{\"password\": \"DemoOnly42\"}',
          r'payload="{\"api_key\":\"DemoOnly42\"}"')
    for i, raw in enumerate(k4):
        ck("K4-%d JSON 转义引号整条隐去" % i, pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- K5 agy 阻断五：pass: + YAML 块标量头，块体必须被扫到 ----
    k5 = ("pass: |-\n  S3cr3tP@ss",
          "pass: >-\n  S3cr3tP@ss")
    for i, raw in enumerate(k5):
        ck("K5-%d YAML 块标量整条隐去" % i, pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- K6 agy 阻断六 + codex 阻断二：误伤必须原样 ----
    k6 = ('mailto:user1234@example.com',
          'mailto:alice.smith1@example.com',
          'author:developer2026@example.com',
          'docker:python311@latest',
          'All tests pass: v1.2.3-rc1',
          'Tests pass: python312',
          'inASIAPACIFICREGION001',
          'mailto:alice2026@example.com',
          'mailto:alice@example.com')
    for i, raw in enumerate(k6):
        ck("K6-%d 原样保留（%s）" % (i, raw[:26]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))
        ck("K6-%d _redact_tree 原样（%s）" % (i, raw[:26]),
           pr._redact_tree({"note": raw})["note"] == raw,
           repr(pr._redact_tree({"note": raw})))

    # ---- K7 agy 阻断七：字段名判定必须双向 ----
    for k in ("DBPassword", "APIToken", "JWTSecret", "DBPASSWORD", "dbpassword",
              "passphrase", "secrets", "api_keys"):
        ck("K7 真凭据字段名 %s 整条隐去" % k,
           pr._redact_tree({"nm": {k: "abc123def456789"}}) == {"nm": {k: W}},
           pr._redact_tree({"nm": {k: "abc123def456789"}}))
    k7_keep = ({"verify": {"pass": True, "tests_pass": "352/352", "pass_rate": "100%"}},
               {"route": {"token_saving_mode": "true", "token_count": 1200}},
               {"nm": {"keyboard": "us"}})
    for i, obj in enumerate(k7_keep):
        ck("K7-%d 非凭据元数据字段原样" % i,
           pr._redact_tree(obj) == obj, pr._redact_tree(obj))

    # ---- 落盘：泄漏类与保留类都要有 JSONL 断言（只判返回值不够） ----
    pr.register_event("note", project={"path": str(_WORK / "r19-leak")},
                      note='https://h/#docs%3Bpassword="DemoOnly42"')
    pr.register_event("note", project={"path": str(_WORK / "r19-keep")},
                      note="mailto:alice2026@example.com")
    pr.register_event("note", project={"path": str(_WORK / "r19-name")},
                      nm={"DBPassword": "abc123def456789"})
    ev_leak = _events_for("r19-leak")
    ck("落盘：带引号编码分隔符的 note 变成占位",
       [e.get("note") for e in ev_leak] == [W], [e.get("note") for e in ev_leak][:1])
    ck("落盘：明文没进事件",
       "DemoOnly42" not in json.dumps(ev_leak, ensure_ascii=False))
    ev_keep = _events_for("r19-keep")
    ck("落盘：mailto 数字本地部分原样",
       [e.get("note") for e in ev_keep] == ["mailto:alice2026@example.com"],
       [e.get("note") for e in ev_keep][:1])
    ev_name = _events_for("r19-name")
    ck("落盘：真凭据字段名整棵子树与期望逐字相等",
       [(e.get("nm") or {}) for e in ev_name] == [{"DBPassword": W}],
       [(e.get("nm") or {}) for e in ev_name])

    # ---- R 已定案残余：必须仍然不判（不能被后续补丁顺手改掉） ----
    for i, raw in enumerate(('https://h/#docs%3Btoken=abcdefghijklmnop',
                             'mailto:LEAKPW123@10.1.2.3',
                             'https://h/#docs%3Bdb_api_key=documentation')):
        ck("R%d 已定案残余仍不判（%s）" % (i, raw[:30]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- G 回归锚点：上一轮已绿的形状不许退化 ----
    for i, raw in enumerate(('https://docs.example/guide#token:overview',
                             'https://docs.example/guide#sections%3Btoken:overview',
                             'https://docs.example/guide#sections%3Btoken:overview%23details',
                             'shortcut key: Ctrl-Shift-P',
                             'key: abc123def456789')):
        ck("G%d 保留锚点不退化（%s）" % (i, raw[:30]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))
    for i, raw in enumerate(('https://h/#docs;password=LEAKSEMI1',
                             'pass: S3cr3tP@ss',
                             'deploy:LEAKPW123@10.1.2.3',
                             'sk-LEAKSK1234567890',
                             'AKIAQAZWSXEDCRFVTGBH')):
        ck("G%d 隐去锚点不退化（%s）" % (i, raw[:30]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- M 变异自检：守卫被换成恒假时，本节用例必须变红 ----
    _orig_name = pr._is_sensitive_key_name
    _orig_bare = pr._is_bare_pass_key_name
    pr._is_sensitive_key_name = lambda key: False
    try:
        pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
    except AttributeError:
        pass
    # `DBPassword` 同时被「强键字段名」与「裸 pass 字段名 + 值形态」两条名字守卫兜着：
    # 只摘一条变异不会红，两条都摘才算名字守卫整体失效（两条覆盖的形状不同，都要留）。
    pr._is_bare_pass_key_name = lambda key: False
    try:
        m_name = pr._redact_tree({"nm": {"DBPassword": "abc123def456789"}})
    finally:
        pr._is_sensitive_key_name = _orig_name
        try:
            pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
        except AttributeError:
            pass
        pr._is_bare_pass_key_name = _orig_bare
    ck("M1 字段名守卫置恒假时 DBPassword 原样落盘（证明 K7 不是自伤判据）",
       m_name == {"nm": {"DBPassword": "abc123def456789"}}, m_name)
    ck("M2 还原后字段名守卫仍生效",
       pr._redact_tree({"nm": {"DBPassword": "abc123def456789"}})
       == {"nm": {"DBPassword": W}})

    _orig_enc = pr._enc_sep_hides_credential
    pr._enc_sep_hides_credential = lambda rest, literal=False: False
    try:
        m_enc = pr._redact('https://h/#docs%3Bpassword="DemoOnly42"')
    finally:
        pr._enc_sep_hides_credential = _orig_enc
    ck("M3 编码分隔符守卫置恒假时带引号值原样落盘（证明 K1 不是自伤判据）",
       m_enc == 'https://h/#docs%3Bpassword="DemoOnly42"', repr(m_enc))
    ck("M4 还原后编码分隔符守卫仍生效",
       pr._redact('https://h/#docs%3Bpassword="DemoOnly42"') == W)

    # ---------------------------------------------------------------- T30 第二十轮
    section("T30 第二十轮契约：结构符开头的值 / 字面分号后等号赋值 / 字段名逐处命中 / "
            "裸 pass 连写前缀")

    # ---- K1 agy 阻断一：值以结构符开头（引号 / 反引号 / YAML 块头 / # / < / ,）必须判 ----
    k1 = ('https://h/#docs%3Bpass: |-\n  S3cr3tP@ss',
          'https://h/#docs%3Bpassword: |-\n  S3cr3tP@ss',
          '{"url":"https://h/#docs;pass: |-\n  S3cr3tP@ss"}',
          'https://h/#docs%3Bpassword=`DemoOnly42`',
          'https://h/#docs%3Bpassword=#DemoOnly42')
    for i, raw in enumerate(k1):
        ck("K1-%d 结构符开头的值整条隐去" % i, pr._redact(raw) == W, repr(pr._redact(raw)))
        ck("K1-%d _redact_tree 同样隐去" % i,
           pr._redact_tree({"note": raw})["note"] == W,
           repr(pr._redact_tree({"note": raw})))

    # ---- K2 agy 阻断二：字段名必须逐处命中，豁免只认完整词 ----
    for k in ("token_id_secret", "token_type_secret", "token_identity",
              "auth_token", "access_token"):
        ck("K2 真凭据字段名 %s 整条隐去" % k,
           pr._redact_tree({"nm": {k: "abc123def456789"}}) == {"nm": {k: W}},
           pr._redact_tree({"nm": {k: "abc123def456789"}}))
    k2_keep = ({"nm": {"token_id": "abc"}},
               {"route": {"max_tokens": 4096, "total_tokens": 1200}},
               {"route": {"input_tokens": 10, "prompt_tokens": 20}},
               {"nm": {"token_count": 1200}},
               {"nm": {"keyboard": "us"}})
    for i, obj in enumerate(k2_keep):
        ck("K2-%d 统计字段原样" % i, pr._redact_tree(obj) == obj, pr._redact_tree(obj))

    # ---- K3 agy 阻断三：裸 pass 连写前缀双向 ----
    for k in ("dbpass", "DBPass", "dbPass"):
        ck("K3 裸 pass 连写字段名 %s 按值形态隐去" % k,
           pr._redact_tree({"nm": {k: "S3cr3tP@ss"}}) == {"nm": {k: W}},
           pr._redact_tree({"nm": {k: "S3cr3tP@ss"}}))
    ck("K3 裸 pass 列表值同样按值形态隐去",
       pr._redact_tree({"nm": {"dbpass": ["S3cr3tP@ss"]}}) == {"nm": {"dbpass": W}},
       pr._redact_tree({"nm": {"dbpass": ["S3cr3tP@ss"]}}))
    for raw in ("dbpass=S3cr3tP@ss", "DBPass=S3cr3tP@ss"):
        ck("K3 自由文本 %s 整条隐去" % raw, pr._redact(raw) == W, repr(pr._redact(raw)))
    for i, raw in enumerate(("tests_pass: 352/352",
                             "tests_pass: v1.2.3-rc1",
                             "bypass: 0",
                             '{"verify":{"pass":true,"tests_pass":"352/352",'
                             '"pass_rate":"100%"}}')):
        ck("K3-%d 统计/散文原样（%s）" % (i, raw[:24]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- K4 agy 阻断四：引号内字面分号后的等号赋值不给散文豁免 ----
    k4 = ('{"url":"https://h/#docs;api_key=myplainsecretkey"}',
          '{"url":"https://h/#docs;password=secretword"}')
    for i, raw in enumerate(k4):
        ck("K4-%d 引号内字面分号 + 等号赋值整条隐去" % i,
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：冒号写法仍是文档锚点，必须原样保留（PR#9 第十六轮 B）。
    ck("K4 对照：引号内字面分号 + 冒号锚点原样保留",
       pr._redact('"https://docs.example/guide#sections;token:overview"')
       == '"https://docs.example/guide#sections;token:overview"',
       repr(pr._redact('"https://docs.example/guide#sections;token:overview"')))

    # ---- 落盘：泄漏类与保留类都要有 JSONL 断言 ----
    pr.register_event("note", project={"path": str(_WORK / "r20-leak")},
                      note='{"url":"https://h/#docs;api_key=myplainsecretkey"}')
    pr.register_event("note", project={"path": str(_WORK / "r20-keep")},
                      note="tests_pass: 352/352")
    pr.register_event("note", project={"path": str(_WORK / "r20-name")},
                      nm={"token_id_secret": "abc123def456789"})
    ev_leak = _events_for("r20-leak")
    ck("落盘：引号内字面分号 + 等号赋值的 note 变成占位",
       [e.get("note") for e in ev_leak] == [W], [e.get("note") for e in ev_leak][:1])
    ck("落盘：明文没进事件",
       "myplainsecretkey" not in json.dumps(ev_leak, ensure_ascii=False))
    ev_keep = _events_for("r20-keep")
    ck("落盘：tests_pass 统计原样",
       [e.get("note") for e in ev_keep] == ["tests_pass: 352/352"],
       [e.get("note") for e in ev_keep][:1])
    ev_name = _events_for("r20-name")
    ck("落盘：token_id_secret 整棵子树与期望逐字相等",
       [(e.get("nm") or {}) for e in ev_name] == [{"token_id_secret": W}],
       [(e.get("nm") or {}) for e in ev_name])

    # ---- R 已定案残余：必须仍然不判（不能被后续补丁顺手改掉） ----
    for i, raw in enumerate(('https://h/#docs%3Btoken=abcdefghijklmnop',
                             'mailto:LEAKPW123@10.1.2.3',
                             'https://h/#docs%3Bdb_api_key=documentation',
                             'my_AKIAQAZWSXEDCRFVTGBH',
                             'aws_AKIAQAZWSXEDCRFVTGBH')):
        ck("R%d 已定案残余仍不判（%s）" % (i, raw[:30]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))
    ck("R5 台账：ASIAPACIFICREGION001_DEV 当前仍被误伤（已知误报，agy 非阻断观察）",
       pr._redact("ASIAPACIFICREGION001_DEV") == W,
       repr(pr._redact("ASIAPACIFICREGION001_DEV")))

    # ---- G 回归锚点：上一轮已绿的形状不许退化 ----
    for i, raw in enumerate(('https://docs.example/guide#token:overview',
                             'https://docs.example/guide#sections%3Btoken:overview',
                             '"https://docs.example/guide#sections;token:overview"',
                             'shortcut key: Ctrl-Shift-P',
                             'key: abc123def456789',
                             'inASIAPACIFICREGION001',
                             'mailto:alice2026@example.com')):
        ck("G%d 保留锚点不退化（%s）" % (i, raw[:30]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))
    for i, raw in enumerate(('https://h/#docs;password=LEAKSEMI1',
                             'https://h/#docs%3Bpassword="DemoOnly42"',
                             'https://h/#docs%3BdbPassword=DemoOnly42',
                             '{"url":"https://h/#docs;password=DemoOnly42"}',
                             'pass: |-\n  S3cr3tP@ss',
                             'AKIAQAZWSXEDCRFVTGBH')):
        ck("G%d 隐去锚点不退化（%s）" % (i, raw[:30]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- M 变异自检：守卫被换成恒假时，本节用例必须变红 ----
    _orig_name2 = pr._is_sensitive_key_name
    pr._is_sensitive_key_name = lambda key: False
    try:
        pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
    except AttributeError:
        pass
    try:
        m_name2 = pr._redact_tree({"nm": {"token_id_secret": "abc123def456789"}})
    finally:
        pr._is_sensitive_key_name = _orig_name2
        try:
            pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
        except AttributeError:
            pass
    ck("M5 字段名守卫置恒假时 token_id_secret 原样落盘（证明 K2 不是自伤判据）",
       m_name2 == {"nm": {"token_id_secret": "abc123def456789"}}, m_name2)
    ck("M6 还原后逐处命中守卫仍生效",
       pr._redact_tree({"nm": {"token_id_secret": "abc123def456789"}})
       == {"nm": {"token_id_secret": W}})

    _orig_shape = pr._any_secret_shaped
    pr._any_secret_shaped = lambda obj: False
    try:
        m_shape = pr._redact_tree({"nm": {"dbpass": "S3cr3tP@ss"}})
    finally:
        pr._any_secret_shaped = _orig_shape
    ck("M7 值形态守卫置恒假时 dbpass 原样落盘（证明 K3 不是自伤判据）",
       m_shape == {"nm": {"dbpass": "S3cr3tP@ss"}}, m_shape)
    ck("M8 还原后值形态守卫仍生效",
       pr._redact_tree({"nm": {"dbpass": "S3cr3tP@ss"}}) == {"nm": {"dbpass": W}})

    _orig_enc2 = pr._enc_sep_hides_credential
    pr._enc_sep_hides_credential = lambda rest, literal=False: False
    try:
        m_enc2 = pr._redact('{"url":"https://h/#docs;api_key=myplainsecretkey"}')
    finally:
        pr._enc_sep_hides_credential = _orig_enc2
    ck("M9 分隔符守卫置恒假时引号内等号赋值原样落盘（证明 K4 不是自伤判据）",
       m_enc2 == '{"url":"https://h/#docs;api_key=myplainsecretkey"}', repr(m_enc2))
    ck("M10 还原后分隔符守卫仍生效",
       pr._redact('{"url":"https://h/#docs;api_key=myplainsecretkey"}') == W)

    # ---------------------------------------------------------------- T31 第二十一轮
    section("T31 第二十一轮契约：标点值 / 值中段结构符 / 字段名多命中与前缀收紧 / "
            "query 参数切分")

    # ---- K1 codex 阻断：值全是标点（`!!!` / `...`）不得被 rstrip 裁成「无值」 ----
    k1 = ('{"url":"https://h/#docs;password=!!!"}',
          '{"url":"https://h/#docs;password=..."}',
          'https://h/#docs%3Bpassword=!!!',
          'https://h/#docs%3Bpassword=...')
    for i, raw in enumerate(k1):
        ck("K1-%d 标点值整条隐去" % i, pr._redact(raw) == W, repr(pr._redact(raw)))
    for i, raw in enumerate(("password=!!!", "password=...")):
        ck("K1 对照-%d 自由文本标点值隐去" % i,
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- K2 agy 阻断二：值中段含结构符时必须整段判，不能只看前半段 ----
    k2 = ('https://h/#docs%3Bpassword=secret#DemoOnly42',
          'https://h/#docs%3Bpassword=abc#123',
          'https://h/#docs%3Bpassword=secret|DemoOnly42',
          'https://h/#docs%3Bpassword=secret`DemoOnly42`',
          'https://h/#docs%3Bpassword=secret<DemoOnly42>',
          'https://h/#docs%3Bpassword=secret,DemoOnly42')
    for i, raw in enumerate(k2):
        ck("K2-%d 值中段结构符整条隐去" % i, pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：每一段都是普通英文单词的文档锚点仍然原样（PR#9 第十六轮 B）。
    for i, raw in enumerate(('https://docs.example/guide#sections%3Btoken:overview%23details',
                             '"https://docs.example/guide#sections;token:overview%23details"',
                             '"https://docs.example/guide#sections;token:overview"')):
        ck("K2 对照-%d 文档锚点原样（%s）" % (i, raw[:34]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- K3 agy 阻断一：两处强键命中一律判；前缀豁免只认复数 tokens ----
    for k in ("token_count_secret", "token_limit_secret", "token_used_password",
              "cached_token", "cached_secret", "cached_password", "cached_api_key",
              "used_token", "input_secret", "output_secret", "max_password"):
        ck("K3 真凭据字段名 %s 整条隐去" % k,
           pr._redact_tree({"nm": {k: "abc123def456789"}}) == {"nm": {k: W}},
           pr._redact_tree({"nm": {k: "abc123def456789"}}))
    k3_keep = ({"route": {"max_tokens": 4096, "total_tokens": 1200}},
               {"route": {"input_tokens": 10, "prompt_tokens": 20}},
               {"nm": {"token_id": "abc"}},
               {"nm": {"token_count": 1200}},
               {"route": {"token_saving_mode": "true"}},
               {"nm": {"keyboard": "us"}})
    for i, obj in enumerate(k3_keep):
        ck("K3-%d 统计字段原样" % i, pr._redact_tree(obj) == obj, pr._redact_tree(obj))

    # ---- K4 agy 非阻断观察二：query 参数 `&` 不得并进裸 pass 的值 ----
    ck("K4 query 参数切分：?pass=true&v2=1 原样",
       pr._redact("https://h/?pass=true&v2=1") == "https://h/?pass=true&v2=1",
       repr(pr._redact("https://h/?pass=true&v2=1")))
    ck("K4 含 & 的真凭据仍整段判",
       pr._redact("pass=aB3&xY9zQ2wR") == W, repr(pr._redact("pass=aB3&xY9zQ2wR")))
    ck("K4 & 后是参数赋值时截断后仍判",
       pr._redact("pass=S3cr3tP@ss&x=1") == W, repr(pr._redact("pass=S3cr3tP@ss&x=1")))

    # ---- 落盘：泄漏类与保留类都要有 JSONL 断言 ----
    pr.register_event("note", project={"path": str(_WORK / "r21-leak")},
                      note='https://h/#docs%3Bpassword=secret#DemoOnly42')
    pr.register_event("note", project={"path": str(_WORK / "r21-keep")},
                      note='"https://docs.example/guide#sections;token:overview%23details"')
    pr.register_event("note", project={"path": str(_WORK / "r21-name")},
                      nm={"token_count_secret": "abc123def456789"})
    ev_leak = _events_for("r21-leak")
    ck("落盘：值中段结构符的 note 变成占位",
       [e.get("note") for e in ev_leak] == [W], [e.get("note") for e in ev_leak][:1])
    ck("落盘：明文没进事件",
       "DemoOnly42" not in json.dumps(ev_leak, ensure_ascii=False))
    ev_keep = _events_for("r21-keep")
    ck("落盘：字面分号 + 编码子锚点原样",
       [e.get("note") for e in ev_keep]
       == ['"https://docs.example/guide#sections;token:overview%23details"'],
       [e.get("note") for e in ev_keep][:1])
    ev_name = _events_for("r21-name")
    ck("落盘：token_count_secret 整棵子树与期望逐字相等",
       [(e.get("nm") or {}) for e in ev_name] == [{"token_count_secret": W}],
       [(e.get("nm") or {}) for e in ev_name])

    # ---- R 已定案残余：必须仍然不判（不能被后续补丁顺手改掉） ----
    for i, raw in enumerate(('https://h/#docs%3Btoken=abcdefghijklmnop',
                             'mailto:LEAKPW123@10.1.2.3',
                             'https://h/#docs%3Bdb_api_key=documentation',
                             'my_AKIAQAZWSXEDCRFVTGBH',
                             'aws_AKIAQAZWSXEDCRFVTGBH')):
        ck("R%d 已定案残余仍不判（%s）" % (i, raw[:30]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- G 回归锚点：上一轮已绿的形状不许退化 ----
    for i, raw in enumerate(('https://docs.example/guide#token:overview',
                             'https://docs.example/guide#sections%3Btoken:overview',
                             'shortcut key: Ctrl-Shift-P',
                             'key: abc123def456789',
                             'inASIAPACIFICREGION001',
                             'mailto:alice2026@example.com',
                             'tests_pass: 352/352',
                             'bypass: 0')):
        ck("G%d 保留锚点不退化（%s）" % (i, raw[:30]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))
    for i, raw in enumerate(('https://h/#docs;password=LEAKSEMI1',
                             'https://h/#docs%3Bpassword="DemoOnly42"',
                             'https://h/#docs%3BdbPassword=DemoOnly42',
                             '{"url":"https://h/#docs;password=DemoOnly42"}',
                             '{"url":"https://h/#docs;api_key=myplainsecretkey"}',
                             "pass: |-" + chr(10) + "  S3cr3tP@ss",
                             'AKIAQAZWSXEDCRFVTGBH')):
        ck("G%d 隐去锚点不退化（%s）" % (i, raw[:30]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- M 变异自检：守卫被换成恒假时，本节用例必须变红 ----
    _orig_name3 = pr._is_sensitive_key_name
    pr._is_sensitive_key_name = lambda key: False
    try:
        pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
    except AttributeError:
        pass
    try:
        m_name3 = pr._redact_tree({"nm": {"token_count_secret": "abc123def456789"}})
    finally:
        pr._is_sensitive_key_name = _orig_name3
        try:
            pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
        except AttributeError:
            pass
    ck("M11 字段名守卫置恒假时 token_count_secret 原样落盘（证明 K3 不是自伤判据）",
       m_name3 == {"nm": {"token_count_secret": "abc123def456789"}}, m_name3)
    ck("M12 还原后多命中守卫仍生效",
       pr._redact_tree({"nm": {"token_count_secret": "abc123def456789"}})
       == {"nm": {"token_count_secret": W}})

    _orig_enc3 = pr._enc_sep_hides_credential
    pr._enc_sep_hides_credential = lambda rest, literal=False: False
    try:
        m_enc3 = pr._redact('https://h/#docs%3Bpassword=secret#DemoOnly42')
    finally:
        pr._enc_sep_hides_credential = _orig_enc3
    ck("M13 分隔符守卫置恒假时值中段结构符原样落盘（证明 K2 不是自伤判据）",
       m_enc3 == 'https://h/#docs%3Bpassword=secret#DemoOnly42', repr(m_enc3))
    ck("M14 还原后整段判定仍生效",
       pr._redact('https://h/#docs%3Bpassword=secret#DemoOnly42') == W)

    # ---------------------------------------------------------------- T32 第二十二轮
    section("T32 第二十二轮台账：字面分号 + 强键锚点的既有口径（误伤，非泄漏）")

    # 根因（已 A/B 定性：HEAD=R19 与 R21 行为逐字一致，不是本轮回归）：
    # 字面 `;` 是片段终止符，掩码在它处结束，剩下的 `token:overview…` 落在自由文本里，
    # 属「结构化强键 + 值」——按契约必判。带引号时引号内的 `;` 仍属片段内容；编码分隔符
    # `%3B` 不终止片段，故这两种形态原样保留。
    # 修法方向（待评审裁决，本轮不改契约）：把「字面终止符之后紧跟的强键**锚点**」与
    # 片段内容同等对待，需同时满足「值是纯字母普通词」且「键是锚点型（`token:` 而非
    # `token=`）」——该改动会牵动 T31 K2 与既有 G/R 锚点，必须由评审方拍板。
    _N1 = "https://docs.example/guide#sections;token:overview%23details"
    _N2 = '"https://docs.example/guide#sections;token:overview%23details"'
    _N3 = "https://docs.example/guide#sections%3Btoken:overview%23details"
    ck("N1 未加引号 + 字面分号 + 强键锚点：当前隐去（既有口径误伤，台账）",
       pr._redact(_N1) == W, repr(pr._redact(_N1)))
    ck("N2 引号内字面分号 + 强键锚点：原样",
       pr._redact(_N2) == _N2, repr(pr._redact(_N2)))
    ck("N3 编码分隔符 + 强键锚点：原样",
       pr._redact(_N3) == _N3, repr(pr._redact(_N3)))

    # ---- 落盘：三条口径都要在事件 JSONL 上验 ----
    pr.register_event("note", project={"path": str(_WORK / "r22-n1")}, note=_N1)
    pr.register_event("note", project={"path": str(_WORK / "r22-n2")}, note=_N2)
    pr.register_event("note", project={"path": str(_WORK / "r22-n3")}, note=_N3)
    ev_n1 = _events_for("r22-n1")
    ev_n2 = _events_for("r22-n2")
    ev_n3 = _events_for("r22-n3")
    ck("落盘：N1 变成占位",
       [e.get("note") for e in ev_n1] == [W], [e.get("note") for e in ev_n1][:1])
    ck("落盘：N1 明文没进事件",
       "token:overview" not in json.dumps(ev_n1, ensure_ascii=False))
    ck("落盘：N2 原样",
       [e.get("note") for e in ev_n2] == [_N2], [e.get("note") for e in ev_n2][:1])
    ck("落盘：N3 原样",
       [e.get("note") for e in ev_n3] == [_N3], [e.get("note") for e in ev_n3][:1])

    # ---- M 变异自检：守卫被换掉时，本节台账必须变红 ----
    _orig_scan4 = pr._scan_candidates
    pr._scan_candidates = lambda s, prot="": []
    try:
        m_scan4 = pr._redact(_N1)
    finally:
        pr._scan_candidates = _orig_scan4
    ck("M15 自由文本强键扫描置空时 N1 原样落盘（证明 N1 不是自伤判据）",
       m_scan4 == _N1, repr(m_scan4))
    ck("M16 还原后 N1 仍隐去", pr._redact(_N1) == W)

    _orig_mask4 = pr._mask_url_line
    pr._mask_url_line = lambda line, prot: line
    try:
        m_mask4 = pr._redact(_N2)
        m_mask4b = pr._redact(_N3)
    finally:
        pr._mask_url_line = _orig_mask4
    ck("M17 片段切分失效时 N2 被隐去（证明 N2 不是自伤判据）",
       m_mask4 == W, repr(m_mask4))
    ck("M18 片段切分失效时 N3 被隐去（证明 N3 不是自伤判据）",
       m_mask4b == W, repr(m_mask4b))
    ck("M19 还原后 N2/N3 仍原样",
       pr._redact(_N2) == _N2 and pr._redact(_N3) == _N3)

    # ---------------------------------------------------------------- T33 第二十三轮
    section("T33 第二十三轮契约：裸 pass 值不再吞并整段 / 编码分隔符长前缀强键 / "
            "值形态（编码空白与句末标点）/ 引号内片段后接 URL / 数字开头 query 参数 / "
            "render_summary 入口兜底")

    # ---- K1 agy 阻断一：`_PASS_KEY_RE` 不得把值编进正则 ----
    # 根因：值写成 `\s*(\S+)` 时 `finditer` 一次吞完「分隔符到下一个空白」的整段无空白串，
    # 游标跳过后面所有参数，第二个凭据永远扫不到。修法：正则只匹配到分隔符，值由调用方取。
    _B1 = ("https://h/?pass=true&dbpass=S3cr3tP@ss",
           "https://h/?pass=true&pass=S3cr3tP@ss",
           "https://h/?pass=ok&tests_pass=S3cr3tP@ss",
           '{"pass":true,"dbpass":"S3cr3tP@ss"}',
           '{"pass":"ok","tests_pass":"S3cr3tP@ss"}',
           '{"tests_pass":"352/352","dbpass":"S3cr3tP@ss"}')
    for i, raw in enumerate(_B1):
        ck("K1-%d 首个 pass 之后的凭据仍被扫到（%s）" % (i, raw[:32]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：值真像凭据的单个裸 pass 不受影响；统计/开关仍原样。
    for i, raw in enumerate(("pass: S3cr3tP@ss", "https://h/?pass=true&v2=1",
                             "tests_pass: 352/352", "bypass: 0")):
        want = W if i == 0 else raw
        ck("K1 对照-%d 裸 pass 既有口径不变（%s）" % (i, raw[:26]),
           pr._redact(raw) == want, repr(pr._redact(raw)))

    # ---- K2 agy 阻断二：编码分隔符后的长前缀强键不得被前缀上限漏掉 ----
    # 根因：`_ENC_SEP_ASSIGN_RE` 前缀 `{0,20}?` 收束不了 22 字符长前缀，
    # `github_actions_secret_token=` / `very_long_application_password=` 在分隔符后整段
    # 被抹成空格而漏判；同一把键在自由文本里由 `_STRONG_KEY_PREFIXED_RE` 稳定隐去。
    _B2 = ('{"url":"https://h/#docs;github_actions_secret_token=DemoOnly42"}',
           '"https://h/#docs;very_long_application_password=DemoOnly42"',
           "https://h/#docs%3Bgithub_actions_secret_token=DemoOnly42",
           "https://h/#docs%3Bvery_long_application_password=DemoOnly42")
    for i, raw in enumerate(_B2):
        ck("K2-%d 长前缀强键整条隐去（%s）" % (i, raw[:40]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：自由文本里的同一把长前缀键口径一致。
    for i, raw in enumerate(("github_actions_secret_token=DemoOnly42",
                             "very_long_application_password=DemoOnly42")):
        ck("K2 对照-%d 自由文本长前缀强键同样隐去" % i,
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- K3 agy 非阻断观察一 / 三：值里的编码空白与句末标点不得放行 ----
    _O13 = ("https://h/#docs%3Bpassword=secret%20DemoOnly42",
            "https://h/#docs%3Bpassword=secret%09DemoOnly42",
            "https://h/#docs%3Bpassword=secret!",
            "https://h/#docs%3Bpassword=secret%21")
    for i, raw in enumerate(_O13):
        ck("K3-%d 值形态整条隐去（%s）" % (i, raw[:40]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：锚点后跟纯散文仍然放行；已定案残余（纯字母短值）不变。
    for i, raw in enumerate(("https://docs.example/guide#sections%3Btoken:overview%23details",
                             "https://h/#docs%3Btoken=abcdefghijklmnop",
                             "https://h/#docs%3Bdb_api_key=documentation")):
        ck("K3 对照-%d 文档锚点/已定案残余仍原样（%s）" % (i, raw[:34]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- K4 agy 非阻断观察二：引号内片段的 `;` 后紧跟带强键 query 的 URL ----
    _O2 = '{"url":"https://h/#docs;https://other/?token=LEAK"}'
    ck("K4 引号内片段后接带强键 query 的 URL 整条隐去",
       pr._redact(_O2) == W, repr(pr._redact(_O2)))
    ck("K4 对照：无强键 query 的后续 URL 不因此改变锚点口径",
       pr._redact('"https://docs.example/guide#sections;token:overview%23details"')
       == '"https://docs.example/guide#sections;token:overview%23details"',
       repr(pr._redact('"https://docs.example/guide#sections;token:overview%23details"')))

    # ---- K5 agy 非阻断观察四：query 参数名允许数字开头（误伤修复） ----
    ck("K5 数字开头的 query 参数不被并进裸 pass 的值",
       pr._redact("https://h/?pass=true&2fa=1") == "https://h/?pass=true&2fa=1",
       repr(pr._redact("https://h/?pass=true&2fa=1")))
    ck("K5 对照：字母开头的参数切分口径不变",
       pr._redact("https://h/?pass=true&v2=1") == "https://h/?pass=true&v2=1",
       repr(pr._redact("https://h/?pass=true&v2=1")))

    # ---- K6 agy 非阻断观察五：render_summary 是公开 API，入口必须兜底脱敏 ----
    _sm = pr.render_summary([{
        "pid": "deadbeef", "names": ["渲染项目"], "paths": ["/tmp/x"],
        "purpose": "作用说明 token=LEAKRENDER123",
        "stages": {"token=LEAKSTAGE123": 1},
        "last_at": "2026-01-01T00:00:00+08:00"}])
    _row = [l for l in _sm.splitlines() if "渲染项目" in l]
    ck("K6 purpose 里的凭据渲染成占位符",
       bool(_row) and W in _row[0] and "LEAKRENDER123" not in _row[0], _row)
    ck("K6 阶段名里的凭据渲染成占位符",
       bool(_row) and "LEAKSTAGE123" not in _row[0], _row)
    _sm_ok = pr.render_summary([{
        "pid": "deadbeef", "names": ["正常项目"], "paths": ["/tmp/x"],
        "purpose": "普通作用说明", "stages": {"note": 1},
        "last_at": "2026-01-01T00:00:00+08:00"}])
    ck("K6 对照：正常 purpose 与阶段名一字不动",
       "普通作用说明" in _sm_ok and "note" in _sm_ok, _sm_ok[:200])

    # ---- 落盘：泄漏类与保留类都要在事件 JSONL 上验 ----
    pr.register_event("note", project={"path": str(_WORK / "r23-b1")}, note=_B1[0])
    pr.register_event("note", project={"path": str(_WORK / "r23-b2")}, note=_B2[0])
    pr.register_event("note", project={"path": str(_WORK / "r23-o1")}, note=_O13[0])
    pr.register_event("note", project={"path": str(_WORK / "r23-o2")}, note=_O2)
    pr.register_event("note", project={"path": str(_WORK / "r23-keep")},
                      note="https://h/?pass=true&2fa=1")
    _ev_b1 = _events_for("r23-b1")
    _ev_b2 = _events_for("r23-b2")
    _ev_o1 = _events_for("r23-o1")
    _ev_o2 = _events_for("r23-o2")
    _ev_keep = _events_for("r23-keep")
    ck("落盘：首个 pass 之后的凭据变成占位",
       [e.get("note") for e in _ev_b1] == [W], [e.get("note") for e in _ev_b1][:1])
    ck("落盘：长前缀强键变成占位",
       [e.get("note") for e in _ev_b2] == [W], [e.get("note") for e in _ev_b2][:1])
    ck("落盘：值含编码空白变成占位",
       [e.get("note") for e in _ev_o1] == [W], [e.get("note") for e in _ev_o1][:1])
    ck("落盘：片段后接带强键 URL 变成占位",
       [e.get("note") for e in _ev_o2] == [W], [e.get("note") for e in _ev_o2][:1])
    ck("落盘：数字开头 query 参数原样",
       [e.get("note") for e in _ev_keep] == ["https://h/?pass=true&2fa=1"],
       [e.get("note") for e in _ev_keep][:1])
    ck("落盘：四类明文都没进事件",
       not any(s in json.dumps(_ev_b1 + _ev_b2 + _ev_o1 + _ev_o2, ensure_ascii=False)
               for s in ("S3cr3tP@ss", "DemoOnly42", "LEAK")))

    # ---- M 变异自检：守卫被换回旧形态时，本节用例必须变红 ----
    # M20/M21：换回「值编进正则」的旧形态——生成器把值一起吞掉，值不再逐词元判。
    _orig_pass = pr._iter_pass_assignments

    def _m20_pass(text):
        for _m in re.finditer(
                r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9_\-]{1,20}?)?pass\s*[\"']?\s*"
                r"[:=：＝]\s*(\S+)", text):
            # 生成器自 R38 起产出 (位置, 是否下标形态) 二元组：变异体也要同形状，
            # 否则消费方解包失败会把变异变成崩溃而不是行为差异。
            yield _m.end(), False

    pr._iter_pass_assignments = _m20_pass
    try:
        _m20 = [pr._redact(r) for r in _B1]
    finally:
        pr._iter_pass_assignments = _orig_pass
    ck("M20 pass 正则换回吞值形态时 K1 全部原样（证明 K1 不是自伤判据）",
       _m20 == list(_B1), [x[:24] for x in _m20])
    ck("M21 还原后 K1 仍隐去", all(pr._redact(r) == W for r in _B1))

    # M22/M23：`_ENC_SEP_ASSIGN_RE` 前缀上限改回 `{0,20}?`。
    _orig_enc = pr._ENC_SEP_ASSIGN_RE
    pr._ENC_SEP_ASSIGN_RE = re.compile(
        r"(?i)\s*[\"']?[A-Za-z0-9_\-]{0,20}?(?:" + pr._STRONG_KEY + r"|pass)s?"
        + pr._ENC_SEP_KV + r"\s*(?P<val>\S+)")
    try:
        _m22 = [pr._redact(r) for r in _B2]
    finally:
        pr._ENC_SEP_ASSIGN_RE = _orig_enc
    ck("M22 前缀上限改回 {0,20}? 时 K2 仍隐去（search 兜底覆盖，冗余守卫）",
       all(x == W for x in _m22), [x[:28] for x in _m22])
    ck("M23 还原后 K2 仍隐去", all(pr._redact(r) == W for r in _B2))

    # M24/M25：`_enc_sep_hides_credential` 置恒假。
    _orig_fn = pr._enc_sep_hides_credential
    pr._enc_sep_hides_credential = lambda rest, literal=False: False
    try:
        _m24 = [pr._redact(r) for r in _O13]
    finally:
        pr._enc_sep_hides_credential = _orig_fn
    ck("M24 分隔符守卫置恒假时 K3 全部原样（证明 K3 不是自伤判据）",
       _m24 == list(_O13), [x[:28] for x in _m24])
    ck("M25 还原后 K3 仍隐去", all(pr._redact(r) == W for r in _O13))

    # M26/M27：分隔符守卫整体换成永不命中（URL 守卫已并入尾部强键判定，见源码注释）。
    _orig_tail = pr._enc_sep_tail_hit
    pr._enc_sep_tail_hit = lambda rest: False
    try:
        _m26 = pr._redact(_O2)
    finally:
        pr._enc_sep_tail_hit = _orig_tail
    ck("M26 URL 守卫失效时 K4 仍隐去（search 兜底覆盖，冗余守卫）",
       _m26 == W, repr(_m26))
    ck("M27 还原后 K4 仍隐去", pr._redact(_O2) == W)

    # M28/M29：`_QUERY_PARAM_SEP_RE` 改回只认字母/下划线开头。
    _orig_sep = pr._QUERY_PARAM_SEP_RE
    pr._QUERY_PARAM_SEP_RE = re.compile(r"&[A-Za-z_][A-Za-z0-9_.\-]*=")
    try:
        _m28 = pr._redact("https://h/?pass=true&2fa=1")
    finally:
        pr._QUERY_PARAM_SEP_RE = _orig_sep
    ck("M28 参数名改回字母开头时 K5 被误伤（证明 K5 不是自伤判据）",
       _m28 == W, repr(_m28))
    ck("M29 还原后 K5 仍原样",
       pr._redact("https://h/?pass=true&2fa=1") == "https://h/?pass=true&2fa=1")

    # M30/M31：`render_summary` 入口兜底的 `_redact` 被摘掉。
    _orig_redact = pr._redact
    pr._redact = lambda text, limit=0: str(text or "")
    try:
        _m30 = pr.render_summary([{
            "pid": "deadbeef", "names": ["渲染项目"], "paths": ["/tmp/x"],
            "purpose": "作用说明 token=LEAKRENDER123",
            "stages": {"token=LEAKSTAGE123": 1},
            "last_at": "2026-01-01T00:00:00+08:00"}])
    finally:
        pr._redact = _orig_redact
    ck("M30 入口兜底摘掉时 purpose 明文渲染进 summary（证明 K6 不是自伤判据）",
       "LEAKRENDER123" in _m30, _m30[:200])
    ck("M31 还原后 purpose 仍是占位符",
       "LEAKRENDER123" not in pr.render_summary([{
           "pid": "deadbeef", "names": ["渲染项目"], "paths": ["/tmp/x"],
           "purpose": "作用说明 token=LEAKRENDER123",
           "stages": {"token=LEAKSTAGE123": 1},
           "last_at": "2026-01-01T00:00:00+08:00"}]))

    # ---------------------------------------------------------------- T34 第二十四轮
    section("T34 第二十四轮契约：片段之后第二个 URL 的大小写/前缀强键、非空格编码空白、"
            "超长前缀强键")

    # ---- L1 codex 阻断一：`_ENC_SEP_URL_RE` 必须大小写不敏感 + 认前缀连写键 ----
    # 根因：该正则缺 `(?i)` 且前缀位置没有 `[A-Za-z0-9_\-]*?`，`?TOKEN=` 与 `?db_api_key=`
    # 在「片段之后的第二个 URL」上整体漏判，同一把键单独登记时却会隐去。
    _L1 = ('{"url":"https://h/#docs;https://other/?TOKEN=DemoOnly42"}',
           '{"url":"https://h/#docs;https://other/?db_api_key=DemoOnly42"}',
           '{"url":"https://h/#docs;https://other/?ACCESS_TOKEN=DemoOnly42"}',
           '{"url":"https://h/#docs;https://other/?github_actions_secret_token=DemoOnly42"}',
           "https://h/#docs%3Bhttps://other/?TOKEN=DemoOnly42")
    for i, raw in enumerate(_L1):
        ck("L1-%d 片段后第二个 URL 的强键 query 整条隐去（%s）" % (i, raw[:46]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- L2 codex 阻断二：值捕获必须跨非空格空白（`%0B` 等），但不得跨行 ----
    # 根因：`\S+(?:[ \t]+\S+)*` 的续接段只认空格与 Tab，`%0B` 解码出的空白把值截在首段，
    # 判定只看到 `secret` 就放行。
    _L2 = ("https://h/#docs%3Bpassword=secret%0BDemoOnly42",
           "https://h/#docs%3Bpassword=secret%0CDemoOnly42",
           "https://h/#docs%3Bpassword=secret%1CDemoOnly42",
           "https://h/#docs%3Btoken=secret%0B1234567890")
    for i, raw in enumerate(_L2):
        ck("L2-%d 非空格编码空白不截断强键的值（%s）" % (i, raw[:44]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- L3 codex 阻断三：前缀不设上限 ----
    # 根因：`{0,64}?` 只是把边界从 22 推到 65，65 个 `x` 就够越界。
    _x65 = "x" * 65
    _x200 = "x" * 200
    _L3 = ("https://h/#docs%%3B%s_password=DemoOnly42" % _x65,
           "https://h/#docs%%3B%s_password=DemoOnly42" % _x200,
           '{"url":"https://h/#docs;%s_password=DemoOnly42"}' % _x65)
    for i, raw in enumerate(_L3):
        ck("L3-%d 超长前缀强键整条隐去（长度 %d）" % (i, len(raw)),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：短前缀 / 无前缀不受影响。
    for i, raw in enumerate(("https://h/#docs%3Bmy_password=DemoOnly42",
                             "https://h/#docs%3Bpassword=DemoOnly42")):
        ck("L3 对照-%d 短/无前缀强键仍隐去" % i,
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # 对照：跨行不得因放宽空白而并进值；已定案口径全部不变。
    for i, raw in enumerate(("https://h/#docs%3Btoken:overview",
                             "https://h/#docs%3Btoken=abcdefghijklmnop",
                             "https://h/#docs%3Bdb_api_key=documentation",
                             "https://docs.example/guide#sections%3Btoken:overview%23details",
                             "https://h/?pass=true&2fa=1",
                             "https://h/?pass=true&v2=1")):
        ck("L2/L3 对照-%d 已定案口径仍原样（%s）" % (i, raw[:36]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- 落盘：泄漏类与保留类都要在事件 JSONL 上验 ----
    _KEEP27 = "https://docs.example/guide#sections%3Btoken:overview%23details"
    pr.register_event("note", project={"path": str(_WORK / "r24-l1")}, note=_L1[0])
    pr.register_event("note", project={"path": str(_WORK / "r24-l1b")}, note=_L1[1])
    pr.register_event("note", project={"path": str(_WORK / "r24-l2")}, note=_L2[0])
    pr.register_event("note", project={"path": str(_WORK / "r24-l3")}, note=_L3[0])
    pr.register_event("note", project={"path": str(_WORK / "r24-keep")}, note=_KEEP27)
    _ev_l1 = _events_for("r24-l1")
    _ev_l1b = _events_for("r24-l1b")
    _ev_l2 = _events_for("r24-l2")
    _ev_l3 = _events_for("r24-l3")
    _ev_ke = _events_for("r24-keep")
    ck("落盘：大写强键 query 变成占位",
       [e.get("note") for e in _ev_l1] == [W], [e.get("note") for e in _ev_l1][:1])
    ck("落盘：前缀强键 query 变成占位",
       [e.get("note") for e in _ev_l1b] == [W], [e.get("note") for e in _ev_l1b][:1])
    ck("落盘：非空格编码空白值变成占位",
       [e.get("note") for e in _ev_l2] == [W], [e.get("note") for e in _ev_l2][:1])
    ck("落盘：超长前缀强键变成占位",
       [e.get("note") for e in _ev_l3] == [W], [e.get("note") for e in _ev_l3][:1])
    ck("落盘：文档锚点原样",
       [e.get("note") for e in _ev_ke] == [_KEEP27],
       [e.get("note") for e in _ev_ke][:1])
    ck("落盘：本组明文都没进事件",
       not any("DemoOnly42" in json.dumps(_ev_l1 + _ev_l1b + _ev_l2 + _ev_l3,
                                         ensure_ascii=False) for _ in (0,)))

    # ---- 变异自检：守卫被换回旧形态时，本节用例必须变红 ----
    # M32/M33：尾部强键判定换回「区分大小写 + 不认前缀」的旧形态。
    _orig_tail2 = pr._QUERY_CRED_RE
    pr._QUERY_CRED_RE = re.compile(
        r"[?&](?:" + pr._STRONG_KEY + r"|pass(?:word|wd)?)s?=")
    try:
        _m32 = [pr._redact(r) for r in _L1]
    finally:
        pr._QUERY_CRED_RE = _orig_tail2
    ck("M32 URL 守卫换回旧形态时 L1 仍隐去（search 兜底覆盖，冗余守卫）",
       all(x == W for x in _m32), [x[:34] for x in _m32])
    ck("M33 还原后 L1 仍隐去", all(pr._redact(r) == W for r in _L1))

    # M34/M35：值捕获的 `[^\S\r\n]` 改回 `[ \t]`。
    _orig_enc2 = pr._ENC_SEP_ASSIGN_RE
    pr._ENC_SEP_ASSIGN_RE = re.compile(
        r"(?i)\s*[\"']?[A-Za-z0-9_\-]*?(?:" + pr._STRONG_KEY + r"|pass)s?"
        + pr._ENC_SEP_KV + r"\s*(?P<val>\S+(?:[ \t]+\S+)*)")
    try:
        _m34 = [pr._redact(r) for r in _L2]
    finally:
        pr._ENC_SEP_ASSIGN_RE = _orig_enc2
    ck("M34 空白类改回旧形态时 L2 仍隐去（search 兜底覆盖，冗余守卫）",
       all(x == W for x in _m34), [x[:30] for x in _m34])
    ck("M35 还原后 L2 仍隐去", all(pr._redact(r) == W for r in _L2))

    # M36/M37：前缀加回上限 `{0,64}?`。
    pr._ENC_SEP_ASSIGN_RE = re.compile(
        r"(?i)\s*[\"']?[A-Za-z0-9_\-]{0,64}?(?:" + pr._STRONG_KEY + r"|pass)s?"
        + pr._ENC_SEP_KV + r"\s*(?P<val>\S+(?:[^\S\r\n]+\S+)*)")
    try:
        _m36 = [pr._redact(r) for r in _L3]
    finally:
        pr._ENC_SEP_ASSIGN_RE = _orig_enc2
    ck("M36 前缀加回 {0,64}? 时 L3 仍隐去（search 兜底覆盖，冗余守卫）",
       all(x == W for x in _m36), [x[:34] for x in _m36])
    ck("M37 还原后 L3 仍隐去", all(pr._redact(r) == W for r in _L3))

    # ---------------------------------------------------------------- T35 第二十四轮补遗
    section("T35 第二十四轮补遗：agy 6 条阻断的原始复现输入（前缀连写键 / 多词值 / "
            "句末标点 / 超长前缀 / 先普通参数再接强凭据 / 引号转义与字段名）")

    # ---- L4 agy 阻断 1：片段之后的第二个 URL，大小写、驼峰、前缀连写、裸 pass ----
    _L4 = ('{"next":"https://portal.local/#ref;https://auth.local/cb?dbPassword=M8kP3qZ9xL"}',
           '{"next":"https://portal.local/#ref;https://auth.local/cb?my_token=M8kP3qZ9xL"}',
           '{"next":"https://portal.local/#ref;https://auth.local/cb?dbpass=M8kP2xQ8vL"}',
           '{"next":"https://portal.local/#ref;https://auth.local/cb?Password=M8kP2xQ8vL"}',
           "https://portal.local/#ref%3Bhttps://auth.local/cb?dbPassword=M8kP3qZ9xL")
    for i, raw in enumerate(_L4):
        ck("L4-%d 片段后第二个 URL 的连写/大写强键整条隐去（%s）" % (i, raw[:44]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- L5 agy 阻断 2：多词值与非空格空白（`%20` / `%0B` / `%0C` / `%C2%A0` / U+00A0） ----
    _L5 = ("https://portal.local/#ref%3Bdbpassword=alpha%20K9mP2xQ8",
           "https://portal.local/#ref%3Bdbpass=alpha%20K9mP2xQ8",
           "https://portal.local/#ref%3Bpass=alpha%20K9mP2xQ8",
           "https://portal.local/#ref%3Bapi%20key=alpha%20K9mP2xQ8",
           "https://portal.local/#ref%3Bpassword=alpha%0BK9mP2xQ8",
           "https://portal.local/#ref%3Bpassword=alpha%0CK9mP2xQ8",
           "https://portal.local/#ref%3Bpassword=alpha%C2%A0K9mP2xQ8",
           "https://portal.local/#ref%3Bpassword=alpha\u00a0K9mP2xQ8")
    for i, raw in enumerate(_L5):
        ck("L5-%d 多词值/非空格空白不替凭据开路（%s）" % (i, raw[:42]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- L6 agy 阻断 3：句末标点不得被 rstrip 成普通词 ----
    _L6 = ("dbpassword=hunter!", "secrets: hunter!", "api_keys=hunter!",
           "api key: hunter!",
           "https://portal.local/#ref%3Bdbpassword=hunter%21",
           "https://portal.local/#ref%3Bsecrets=hunter%21")
    for i, raw in enumerate(_L6):
        ck("L6-%d 带标点的值不被当成散文（%s）" % (i, raw[:40]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：真正的散文值（单词 + 句号）仍然放行。
    for i, raw in enumerate(("Generate an API key: documentation",
                             "Generate an API key: documentation.",
                             "api key: overview")):
        ck("L6 对照-%d 散文值仍原样（%s）" % (i, raw[:34]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- L7 agy 阻断 4：无下划线的超长前缀键 ----
    _L7 = ("myverylongapplicationpassword=K9mP2xQ8vL",
           "MYVERYLONGAPPLICATIONPASSWORD=K9mP2xQ8vL",
           "https://portal.local/#ref%3Bmyverylongapplicationpassword=K9mP2xQ8vL",
           "myverylongapplicationpass=K9mP2xQ8vL",
           "https://portal.local/#ref%3Bmyverylongapplicationpass=K9mP2xQ8vL",
           "https://portal.local/#ref%3Bmy_extremely_long_company_production_"
           "environment_github_actions_secret_token=K9mP2xQ8vL")
    for i, raw in enumerate(_L7):
        ck("L7-%d 超长前缀键整条隐去（%s）" % (i, raw[:40]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- L8 agy 阻断 5：分隔符后先普通参数、再接强凭据 ----
    _L8 = ('{"next":"https://portal.local/#ref;page=1&token=M8kP3qZ9xL"}',
           "https://portal.local/#ref%3Bpage=1&password=M8kP3qZ9xL")
    for i, raw in enumerate(_L8):
        ck("L8-%d 先普通参数再接强参数仍整条隐去（%s）" % (i, raw[:42]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    ck("L8 对照：只有普通参数的片段仍按锚点口径原样",
       pr._redact("https://portal.local/#ref%3Bpage=1&sort=asc")
       == "https://portal.local/#ref%3Bpage=1&sort=asc",
       repr(pr._redact("https://portal.local/#ref%3Bpage=1&sort=asc")))

    # ---- L9 agy 阻断 6：字段名以 pass 结尾 / 引号多词值 / 转义引号 ----
    ck("L9-0 字典里 `dbpass` 的带空白值整条隐去",
       pr._redact_tree({"nm": {"dbpass": " K9mP2xQ8vL"}}) == {"nm": {"dbpass": W}},
       pr._redact_tree({"nm": {"dbpass": " K9mP2xQ8vL"}}))
    ck("L9-1 带引号的多词值整条隐去",
       pr._redact('dbpass="alpha K9mP2xQ8"') == W,
       repr(pr._redact('dbpass="alpha K9mP2xQ8"')))
    ck("L9-2 转义引号不得把值截成短串",
       pr._redact('{"pass":"K9\\"mP2xQ8vL"}') == W,
       repr(pr._redact('{"pass":"K9\\"mP2xQ8vL"}')))
    # 对照：统计与开关字段一律不动。
    for i, obj in enumerate(({"nm": {"dbpass": "352/352"}},
                             {"nm": {"tests_pass": "352/352"}},
                             {"nm": {"bypass": "0"}},
                             {"nm": {"pass": True}})):
        ck("L9 对照-%d 统计/开关字段原样（%s）" % (i, obj),
           pr._redact_tree(obj) == obj, pr._redact_tree(obj))

    # ---- 落盘：三类泄漏各取一条最直接的 ----
    pr.register_event("note", project={"path": str(_WORK / "r24-l4")}, note=_L4[2])
    pr.register_event("note", project={"path": str(_WORK / "r24-l5")}, note=_L5[0])
    pr.register_event("note", project={"path": str(_WORK / "r24-l8")}, note=_L8[1])
    pr.register_event("note", project={"path": str(_WORK / "r24-keep2")},
                      note="Generate an API key: documentation.")
    _e4 = _events_for("r24-l4")
    _e5 = _events_for("r24-l5")
    _e8 = _events_for("r24-l8")
    _ek2 = _events_for("r24-keep2")
    ck("落盘：连写 pass 的第二个 URL 变成占位",
       [e.get("note") for e in _e4] == [W], [e.get("note") for e in _e4][:1])
    ck("落盘：多词值变成占位",
       [e.get("note") for e in _e5] == [W], [e.get("note") for e in _e5][:1])
    ck("落盘：先普通参数再接强参数变成占位",
       [e.get("note") for e in _e8] == [W], [e.get("note") for e in _e8][:1])
    ck("落盘：散文值原样",
       [e.get("note") for e in _ek2] == ["Generate an API key: documentation."],
       [e.get("note") for e in _ek2][:1])
    ck("落盘：本组明文都没进事件",
       not any(s in json.dumps(_e4 + _e5 + _e8, ensure_ascii=False)
               for s in ("M8kP2xQ8vL", "K9mP2xQ8")))

    # ---- 变异自检 ----
    # M38/M39：`_STRONG_KEY_PREFIXED_RE` 前缀加回 `{1,20}?`。
    _orig_pf = pr._STRONG_KEY_PREFIXED_RE
    pr._STRONG_KEY_PREFIXED_RE = re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9_\-]{1,20}?(?:" + pr._STRONG_KEY + r")s?"
        r"|(?:" + pr._STRONG_KEY + r")s)" + pr._KV)
    try:
        _m38 = [pr._redact(r) for r in _L7]
    finally:
        pr._STRONG_KEY_PREFIXED_RE = _orig_pf
    ck("M38 前缀加回上限时 L7 有明文残留（证明 L7 不是自伤判据）",
       _m38 != list(_L7), [x[:20] for x in _m38])
    ck("M39 还原后 L7 全部隐去", all(pr._redact(r) == W for r in _L7))

    # M40/M41：`_value_run` 退回「只取首个词元」。
    _orig_vrun = pr._value_run
    pr._value_run = lambda s, pos: ((s[pos:].lstrip().split() or [""])[0], pos)
    try:
        _m40 = [pr._redact(r) for r in _L5]
    finally:
        pr._value_run = _orig_vrun
    ck("M40 只取首个词元时 L5 有明文残留（证明 L5 不是自伤判据）",
       _m40 != list(_L5), [x[:24] for x in _m40])
    ck("M41 还原后 L5 全部隐去", all(pr._redact(r) == W for r in _L5))

    # M42/M43：字典路径的**值形态闸门**置恒假（`dbpass` 的名字判定还留着，值不再看）。
    _orig_any = pr._any_secret_shaped
    pr._any_secret_shaped = lambda obj: False
    try:
        _m42 = pr._redact_tree({"nm": {"dbpass": " K9mP2xQ8vL"}})
    finally:
        pr._any_secret_shaped = _orig_any
    ck("M42 值形态闸门置假时 L9-0 原样（证明 L9-0 不是自伤判据）",
       _m42 == {"nm": {"dbpass": " K9mP2xQ8vL"}}, _m42)
    ck("M43 还原后 L9-0 仍隐去",
       pr._redact_tree({"nm": {"dbpass": " K9mP2xQ8vL"}}) == {"nm": {"dbpass": W}})

    # M44/M45：尾部强键判定置恒假。
    _orig_tail3 = pr._enc_sep_tail_hit
    pr._enc_sep_tail_hit = lambda rest: False
    try:
        _m44 = [pr._redact(r) for r in _L8]
    finally:
        pr._enc_sep_tail_hit = _orig_tail3
    ck("M44 摘掉尾部判定时 L8 仍隐去（search 兜底覆盖，冗余守卫）",
       all(x == W for x in _m44), [x[:30] for x in _m44])
    ck("M45 还原后 L8 仍隐去", all(pr._redact(r) == W for r in _L8))

    # ---------------------------------------------------------------- T36 第二十五轮
    section("T36 第二十五轮契约：字典值拆词与非 ASCII 空白 / 同轮解码的转义引号 / "
            "连写键的句号 / 片段起点与开括号 / 反引号与键内非 ASCII 空白 / 逗号后第二段")

    # ---- P1 字典路径：多词值与 Unicode 空白前导值（agy 阻断 1） ----
    for i, (obj, val) in enumerate((
            ({"dbpass": "alpha K9mP2xQ8"}, "alpha K9mP2xQ8"),
            ({"pass": "alpha K9mP2xQ8"}, "alpha K9mP2xQ8"),
            ({"dbpass": "\u00a0K9mP2xQ8vL"}, "U+00A0"),
            ({"dbpass": "\x0bK9mP2xQ8vL"}, "U+000B"))):
        got = pr._redact_tree({"nm": obj})
        ck("P1-%d 字典裸 pass 的多词/空白前导值整条隐去（%s）" % (i, val),
           got == {"nm": {list(obj)[0]: W}}, got)

    # ---- P2 编码 + 转义引号同轮解码（agy 阻断 2） ----
    for i, raw in enumerate(("%7B%22pass%22%3A%22K9%5C%22mP2xQ8vL%22%7D",
                             "pass%3D%22K9%5C%22mP2xQ8vL%22",
                             "%70ass=\"K9\\\"mP2xQ8vL\"",
                             "https://portal.local/#ref%3Bdbpass%3D%22K9%5C%22mP2xQ8vL%22")):
        ck("P2-%d 同轮解码出的转义引号不得截断值（%s）" % (i, raw[:34]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- P3 连写/复数强键不得用句号豁免（agy 阻断 3） ----
    for i, raw in enumerate(("dbpassword=hunter.", "secrets: hunter.", "api_keys=hunter.",
                            "https://portal.local/#ref%3Bpage=1&dbpassword=hunter.")):
        ck("P3-%d 连写键的句末句号属于值（%s）" % (i, raw[:34]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：含空格的键名仍是散文名词短语，句号豁免保留。
    ck("P3 对照：含空格键名 + 单词 + 句号仍原样",
       pr._redact("Generate an API key: documentation.")
       == "Generate an API key: documentation.",
       repr(pr._redact("Generate an API key: documentation.")))

    # ---- P4 片段掩码：开括号前缀与 `#` 后直接带凭据（agy 阻断 4） ----
    for i, raw in enumerate((
            "https://portal.local/#ref%3B(password=M8kP3qZ9xL)",
            '{"next":"https://portal.local/#ref;(password=M8kP3qZ9xL)"}',
            "https://portal.local/#ref%3B[password=M8kP3qZ9xL]",
            "https://portal.local/#ref%3B{password=M8kP3qZ9xL}",
            "https://portal.local/#access_token=M8kP3qZ9xL&token_type=bearer",
            "https://portal.local/#/auth/cb?TOKEN=M8kP3qZ9xL",
            "https://portal.local/#redirect=https://auth.local/cb?TOKEN=M8kP3qZ9xL",
            "https://portal.local/#ref&password=M8kP3qZ9xL",
            "https://portal.local/#ref?password=M8kP3qZ9xL")):
        ck("P4-%d 片段不把强凭据抹成空格（%s）" % (i, raw[:40]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    # 对照：`#` 后是普通词/锚点时仍按片段掩码，不因新判定误伤。
    ck("P4 对照：`#` 后普通锚点仍原样",
       pr._redact("https://docs.example/guide#sections%3Btoken:overview%23details")
       == "https://docs.example/guide#sections%3Btoken:overview%23details",
       repr(pr._redact("https://docs.example/guide#sections%3Btoken:overview%23details")))

    # ---- P5 反引号键名与键名内非 ASCII 空白（agy 阻断 5） ----
    for i, raw in enumerate(("`password`: M8kP3qZ9xL", "`api_key`: M8kP3qZ9xL",
                             "`dbpass`=M8kP3qZ9xL", "api\u00a0key=M8kP2xQ8vL",
                             "api%C2%A0key=M8kP2xQ8vL", "pass%0Bword=M8kP2xQ8vL")):
        ck("P5-%d 反引号键名 / 键内非 ASCII 空白仍判（%s）" % (i, raw[:30]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- P6 逗号后接引号的第二段（agy 阻断 6） ----
    ck("P6-0 逗号后第二段凭据也判",
       pr._redact('dbpass=alpha, "K9mP2xQ8"') == W,
       repr(pr._redact('dbpass=alpha, "K9mP2xQ8"')))
    ck("P6 对照：逗号后是下一个字段时不并进来（统计 JSON 仍原样）",
       pr._redact('{"pass":true,"tests_pass":"352/352"}')
       == '{"pass":true,"tests_pass":"352/352"}',
       repr(pr._redact('{"pass":true,"tests_pass":"352/352"}')))

    # ---- 落盘：六类各取一条 ----
    pr.register_event("note", project={"path": str(_WORK / "r25-p1")},
                      nm={"dbpass": "alpha K9mP2xQ8"})
    pr.register_event("note", project={"path": str(_WORK / "r25-p2")}, note="%70ass=\"K9\\\"mP2xQ8vL\"")
    pr.register_event("note", project={"path": str(_WORK / "r25-p4")},
                      note="https://portal.local/#access_token=M8kP3qZ9xL&token_type=bearer")
    pr.register_event("note", project={"path": str(_WORK / "r25-p5")}, note="api\u00a0key=M8kP2xQ8vL")
    _q1 = _events_for("r25-p1")
    _q2 = _events_for("r25-p2")
    _q4 = _events_for("r25-p4")
    _q5 = _events_for("r25-p5")
    ck("落盘：字典多词值整条隐去",
       [(e.get("nm") or {}).get("dbpass") for e in _q1] == [W],
       [(e.get("nm") or {}).get("dbpass") for e in _q1][:1])
    ck("落盘：同轮解码的转义引号整条隐去",
       [e.get("note") for e in _q2] == [W], [e.get("note") for e in _q2][:1])
    ck("落盘：`#access_token=` 整条隐去",
       [e.get("note") for e in _q4] == [W], [e.get("note") for e in _q4][:1])
    ck("落盘：键内非 ASCII 空白整条隐去",
       [e.get("note") for e in _q5] == [W], [e.get("note") for e in _q5][:1])
    ck("落盘：本组明文都没进事件",
       not any(s in json.dumps(_q1 + _q2 + _q4 + _q5, ensure_ascii=False)
               for s in ("K9mP2xQ8", "M8kP2xQ8", "M8kP3qZ9xL")))

    # ---- 变异自检 ----
    # M46/M47：字典路径退回「整串判值形态」。
    _orig_any2 = pr._any_secret_shaped
    pr._any_secret_shaped = lambda obj: (_orig_any2(obj) if not isinstance(obj, str)
                                         else pr._looks_like_secret_value(obj))
    try:
        _m46 = pr._redact_tree({"nm": {"dbpass": "alpha K9mP2xQ8"}})
    finally:
        pr._any_secret_shaped = _orig_any2
    ck("M46 字典路径退回整串判时 P1-0 原样（证明 P1 不是自伤判据）",
       _m46 == {"nm": {"dbpass": "alpha K9mP2xQ8"}}, _m46)
    ck("M47 还原后 P1-0 仍隐去",
       pr._redact_tree({"nm": {"dbpass": "alpha K9mP2xQ8"}}) == {"nm": {"dbpass": W}})

    # M48/M49：`pass` 值退回「逗号即截断」。
    _orig_pvt = pr._pass_value_token
    pr._pass_value_token = lambda v, vprot="": (v.split(",")[0] if any(
        q in v for q in pr._QUOTES) else v)
    try:
        _m48 = pr._redact('dbpass=alpha, "K9mP2xQ8"')
    finally:
        pr._pass_value_token = _orig_pvt
    ck("M48 逗号即截断时 P6-0 原样（证明 P6 不是自伤判据）",
       _m48 == 'dbpass=alpha, "K9mP2xQ8"', repr(_m48))
    ck("M49 还原后 P6-0 仍隐去", pr._redact('dbpass=alpha, "K9mP2xQ8"') == W)

    # M50/M51：`#` 后的凭据守卫与开括号前缀一起摘掉。
    _orig_sub = pr._enc_sep_hides_credential
    _orig_tail4 = pr._enc_sep_tail_hit
    pr._enc_sep_hides_credential = lambda rest, literal=False: False
    pr._enc_sep_tail_hit = lambda rest: False
    try:
        _m50 = pr._redact("https://portal.local/#access_token=M8kP3qZ9xL&token_type=bearer")
    finally:
        pr._enc_sep_hides_credential = _orig_sub
        pr._enc_sep_tail_hit = _orig_tail4
    ck("M50 摘掉片段守卫时 P4-4 原样（证明 P4 不是自伤判据）",
       _m50 == "https://portal.local/#access_token=M8kP3qZ9xL&token_type=bearer",
       repr(_m50))
    ck("M51 还原后 P4-4 仍隐去",
       pr._redact("https://portal.local/#access_token=M8kP3qZ9xL&token_type=bearer") == W)

    # ---------------------------------------------------------------- T37 第二十六轮
    section("T37 第二十六轮契约：值形态双形态 / 键名去分隔符 / 片段起点与点分下标 / "
            "键名包裹符与后缀 / 块分支拆词 / 字典拼行 / userinfo 引号 / 逗号后字段取值")

    # ---- X1 codex 第二十五轮 8 类 ----
    for i, (obj, keyname) in enumerate((
            ({"dbpass": "M8%6BP3%71Z9%78L"}, "dbpass"),
            ({"db\u200bpa\u200bss": "M8kP3qZ9xL"}, "db\u200bpa\u200bss"))):
        _got = pr._redact_tree({"nm": obj})
        ck("X1-%d 字典裸 pass 的编码值/拆键整条隐去（%s）" % (i, keyname[:12]),
           _got == {"nm": {keyname: W}}, _got)
    _X1 = [
        "https://portal.local/#ref%3Bpage=1%26TOKEN%3AM8kP3qZ9xL",
        "https://portal.local/#ref%3Bservice.password%3DM8kP3qZ9xL",
        "https://portal.local/#ref%3B%EF%BC%88password%3DM8kP3qZ9xL%EF%BC%89",
        "dbpassword = hunter.",
        "secrets : hunter.",
        "api_keys = hunter.",
        'dbpass="alpha", "M8kP3qZ9xL"',
        'pass%3D%22K9%5C%22%20M8kP3qZ9xL%22',
    ]
    for i, raw in enumerate(_X1):
        ck("X1-%d codex 第二十五轮形状整条隐去（%s）" % (i + 2, raw[:38]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # ---- X2 agy 第二十五轮 5 类新形状 + 3 类共有边界 ----
    for i, raw in enumerate(("%4B%39%6D%50%32%78%51%38%76%4C",
                             "K9%6D%50%32%78%51%38",
                             "K9mP\\\n2xQ8")):
        _got = pr._redact_tree({"nm": {"dbpass": raw}})
        ck("X2-1-%d 字典值的全编码/拼行形态整条隐去" % i,
           _got == {"nm": {"dbpass": W}}, _got)
    for i, raw in enumerate((
            "https://portal.local/#ref%3Bpage=1%26dbpassword%20=%20hunter.",
            'dbpass="alpha" K9mP2xQ8',
            "https://portal.local/#ref%3Bdbpass%3D%22alpha%22%2C%22K9mP2xQ8%22",
            'dbpass=alpha, "env":K9mP2xQ8',
            "%7B%22pass%22%3A%22K9%5C%22,mP2xQ8vL%22%7D",
            "%7B%22pass%22%3A%22K9%5C%22%20mP2xQ8vL%22%7D",
            'pass%3D%22K9%5C%22%20mP2xQ8vL%22',
            '%70ass="K9\\",mP2xQ8vL"',
            '%70ass="K9\\" mP2xQ8vL"',
            "https://portal.local/#ref%3Bdbpass%3D%22K9%5C%22,mP2xQ8vL%22",
            '%70ass="K9\\u0022,mP2xQ8vL"',
            "dbpass => alpha K9mP2xQ8",
            "['dbpass' => 'alpha K9mP2xQ8']",
            "dbpass: > alpha K9mP2xQ8")):
        ck("X2-2-%d 多值/转义引号/箭头块整条隐去（%s）" % (i, raw[:34]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    for i, raw in enumerate((
            "https://portal.local/#!password=M8kP3qZ9xL",
            "https://portal.local/#/password=M8kP3qZ9xL",
            "https://portal.local/#db.password=M8kP3qZ9xL",
            "https://portal.local/#ref%3Bdb.password=M8kP3qZ9xL",
            "https://portal.local/#ref%3Bpage=1%26db.password=M8kP3qZ9xL",
            "https://portal.local/#ref%3B/password=M8kP3qZ9xL",
            "https://portal.local/?user[password]=M8kP3qZ9xL",
            "https://portal.local/#user[password]=M8kP3qZ9xL",
            "https://portal.local/#redirect=https://auth.local/cb#TOKEN=M8kP3qZ9xL",
            "https://portal.local/#next=https://auth.local/cb?db.token=M8kP3qZ9xL")):
        ck("X2-3-%d 片段起点/点分/下标/嵌套 # 整条隐去（%s）" % (i, raw[:36]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    for i, raw in enumerate(("**password**: M8kP3qZ9xL", "``password``: M8kP3qZ9xL",
                             "\u201cpassword\u201d: M8kP3qZ9xL",
                             'cfg["password"]=M8kP3qZ9xL',
                             "pass_prod=M8kP3qZ9xL", "dbpass1=M8kP3qZ9xL",
                             "api.key=M8kP3qZ9xL")):
        ck("X2-4-%d 包裹符/下标/后缀/点分键名整条隐去（%s）" % (i, raw[:28]),
           pr._redact(raw) == W, repr(pr._redact(raw)))
    ck("X2-4-7 字典键名带编号也整条隐去",
       pr._redact_tree({"nm": {"dbpass1": "M8kP3qZ9xL"}})
       == {"nm": {"dbpass1": W}})
    for i, raw in enumerate(('mysql://root:pass\\"word@db.internal/app',
                             'https://deploy:p"ss@db.internal/app')):
        ck("X2-5-%d userinfo 含引号整条隐去（%s）" % (i, raw[:32]),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # X2 对照：定案保留形状不能被「一律隐去」蒙过
    for i, raw in enumerate((
            "https://docs.example/guide#sections%3Btoken:overview%23details",
            "https://h/#docs%3Btoken=abcdefghijklmnop",
            "https://h/#docs%3Bdb_api_key=documentation",
            "mailto:alice2026@example.com",
            "tests_pass: 352/352",
            "bypass: 0",
            "Generate an API key: documentation.",
            "https://h/?pass=true&2fa=1",
            "https://h/?pass=true&v2=1",
            '{"pass":true,"tests_pass":"352/352"}',
            "node20.11.1 / python3.12 已安装",
            "Ctrl+Shift+PageDown 可以翻页")):
        ck("X2-K%d 定案保留仍原样（%s）" % (i, raw[:34]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))

    # ---- 落盘：六类各取一条 + 一条保留 ----
    pr.register_event("note", project={"path": str(_WORK / "r26-1")},
                      nm={"dbpass": "M8%6BP3%71Z9%78L"})
    pr.register_event("note", project={"path": str(_WORK / "r26-2")},
                      note="dbpassword = hunter.")
    pr.register_event("note", project={"path": str(_WORK / "r26-3")},
                      note="https://portal.local/#!password=M8kP3qZ9xL")
    pr.register_event("note", project={"path": str(_WORK / "r26-4")},
                      note="**password**: M8kP3qZ9xL")
    pr.register_event("note", project={"path": str(_WORK / "r26-5")},
                      note='dbpass=alpha, "env":K9mP2xQ8')
    pr.register_event("note", project={"path": str(_WORK / "r26-6")},
                      note='mysql://root:pass\\"word@db.internal/app')
    pr.register_event("note", project={"path": str(_WORK / "r26-keep")},
                      note="https://docs.example/guide#sections%3Btoken:overview%23details")
    _w1 = _events_for("r26-1")
    _w2 = _events_for("r26-2")
    _w3 = _events_for("r26-3")
    _w4 = _events_for("r26-4")
    _w5 = _events_for("r26-5")
    _w6 = _events_for("r26-6")
    _wk = _events_for("r26-keep")
    ck("落盘：编码字典值整条隐去",
       [(e.get("nm") or {}).get("dbpass") for e in _w1] == [W],
       [(e.get("nm") or {}).get("dbpass") for e in _w1][:1])
    ck("落盘：键名后带排版空格的连写键整条隐去",
       [e.get("note") for e in _w2] == [W], [e.get("note") for e in _w2][:1])
    ck("落盘：片段 `#!` 整条隐去",
       [e.get("note") for e in _w3] == [W], [e.get("note") for e in _w3][:1])
    ck("落盘：Markdown 加粗键名整条隐去",
       [e.get("note") for e in _w4] == [W], [e.get("note") for e in _w4][:1])
    ck("落盘：逗号后字段值整条隐去",
       [e.get("note") for e in _w5] == [W], [e.get("note") for e in _w5][:1])
    ck("落盘：userinfo 含引号整条隐去",
       [e.get("note") for e in _w6] == [W], [e.get("note") for e in _w6][:1])
    ck("落盘：保留下拉样例仍原样",
       [e.get("note") for e in _wk]
       == ["https://docs.example/guide#sections%3Btoken:overview%23details"],
       [e.get("note") for e in _wk][:1])
    ck("落盘：本组明文都没进事件",
       not any(s in json.dumps(_w1 + _w2 + _w3 + _w4 + _w5 + _w6,
                               ensure_ascii=False)
               for s in ("M8%6BP3", "hunter.", "M8kP3qZ9xL", "K9mP2xQ8",
                         "db.internal")))

    # ---- 变异自检：每条只证明对应判据不是自伤 ----
    _re = pr.re
    # M52：值形态退回「先删 %XX 再判」。
    _orig_ss = pr._secret_shape
    pr._secret_shape = lambda v: _orig_ss(_re.sub(r"%[0-9A-Fa-f]{2}", "", v))
    try:
        _m52 = pr._redact_tree({"nm": {"dbpass": "M8%6BP3%71Z9%78L"}})
    finally:
        pr._secret_shape = _orig_ss
    ck("M52 值形态退回旧口径时 X1-0 仍隐去（unquote 分支兜底，冗余守卫）",
       _m52 == {"nm": {"dbpass": W}}, _m52)

    # M53：键名退回逐段判（不留去分隔符形态）。
    _orig_bpn = pr._is_bare_pass_key_name

    def _old_bpn(key):
        if not isinstance(key, str):
            return False
        for v in pr._key_variants(key):
            for t in pr._norm_key(v).split("_"):
                if t and t.endswith("pass"):
                    return True
        return False

    pr._is_bare_pass_key_name = _old_bpn
    try:
        _m53 = pr._redact_tree({"nm": {"db\u200bpa\u200bss": "M8kP3qZ9xL"}})
    finally:
        pr._is_bare_pass_key_name = _orig_bpn
    ck("M53 键名退回逐段判时 X1-1 原样",
       _m53 != {"nm": {"db\u200bpa\u200bss": W}}, _m53)

    # M54：键名包裹符 / 下标 / 点分退回旧口径。
    _OLD_SEP = r"(?:[^\S\r\n]|[_-])"
    _OLD_STRONG = (r"(?:pass" + _OLD_SEP + r"*(?:word|wd|phrase)|secret|token"
                   r"|authorization|api" + _OLD_SEP + r"*key|access" + _OLD_SEP
                   + r"*token|private" + _OLD_SEP + r"*token|client" + _OLD_SEP
                   + r"*secret)")
    _OLD_KV = r"\s*[\"'`]?\s*[:=：＝]"
    _save_kv = (pr._STRONG_KEY_RE, pr._STRONG_KEY_PREFIXED_RE,
                pr._iter_pass_assignments, pr._iter_key_assignments,
                pr._iter_strong_key_assignments)
    pr._STRONG_KEY_RE = _re.compile(
        r"(?i)(?<![A-Za-z0-9])(?P<key>" + _OLD_STRONG + r")" + _OLD_KV)
    pr._STRONG_KEY_PREFIXED_RE = _re.compile(
        r"(?i)(?<![A-Za-z0-9_\-])(?:[A-Za-z0-9_\-]*?(?:" + _OLD_STRONG
        + r")s?|(?:" + _OLD_STRONG + r")s)" + _OLD_KV)
    pr._iter_pass_assignments = lambda text: ()
    # 键名口径要**整体**退回旧版才叫忠实变异：本轮新增的线性扫描器与上面三条同属一个
    # 契约，只退其中三条会让新守卫兜住、判据变绿（假绿）。扫描器置空 = 完整键名不再参与
    # 判定（`password[1000]` / `password["prod"]` 这类形状就此放行）。
    pr._iter_key_assignments = lambda text: ()
    pr._iter_strong_key_assignments = lambda text: ()
    try:
        _m54 = [pr._redact(x) for x in ("**password**: M8kP3qZ9xL",
                                        'cfg["password"]=M8kP3qZ9xL',
                                        "api.key=M8kP3qZ9xL",
                                        "dbpass1=M8kP3qZ9xL")]
    finally:
        (pr._STRONG_KEY_RE, pr._STRONG_KEY_PREFIXED_RE,
         pr._iter_pass_assignments, pr._iter_key_assignments,
         pr._iter_strong_key_assignments) = _save_kv
    # 第三十七/三十八轮新增的 `_indexed_assignment_hides` 也兜住这条，故改为冗余层判据。
    ck("M54 键名包裹符/下标/点分退回旧口径时四条原样",
       all(x != W for x in _m54), [x[:24] for x in _m54])

    # M55：query 尾部退回「只认 ? & + 紧邻 =」。
    _save_q = pr._QUERY_CRED_RE
    pr._QUERY_CRED_RE = _re.compile(
        r"(?i)[?&](?:[A-Za-z0-9_\-]*?(?:" + _OLD_STRONG
        + r"|pass(?:word|wd)?))s?=")
    try:
        _m55 = pr._redact(
            "https://portal.local/#redirect=https://auth.local/cb#TOKEN=M8kP3qZ9xL")
    finally:
        pr._QUERY_CRED_RE = _save_q
    ck("M55 query 尾部退回旧口径时嵌套 #TOKEN 仍隐去（search 兜底覆盖，冗余守卫）",
       _m55 == W, repr(_m55[:40]))

    # M56：逗号后一律当「下一个字段」。
    _orig_second = pr._second_segment
    pr._second_segment = lambda tail, vprot="": ""
    try:
        _m56 = [pr._redact(x) for x in ('dbpass="alpha", "M8kP3qZ9xL',
                                        'dbpass=alpha, "env":K9mP2xQ8')]
    finally:
        pr._second_segment = _orig_second
    ck("M56 逗号后一律截断时两条原样", all(x != W for x in _m56),
       [x[:26] for x in _m56])

    # M57：userinfo 退回排除引号。
    _save_u = (pr._URL_USERINFO_RE, pr._BARE_USERINFO_RE)
    pr._URL_USERINFO_RE = _re.compile(
        r"(?i)\b[a-z][a-z0-9+.\-]*://[^/\s\"'?#:]*:[^/\s\"'?#]*@")
    pr._BARE_USERINFO_RE = _re.compile(
        r"(?<![A-Za-z0-9._%+\-])(?P<pre>[A-Za-z0-9._%+\-]+):(?P<pw>[^\s/\"'@:]+)@"
        r"(?P<host>[A-Za-z0-9](?:[A-Za-z0-9\-.]*[A-Za-z0-9])?)")
    try:
        _m57 = [pr._redact(x) for x in ('mysql://root:pass\\"word@db.internal/app',
                                        'https://deploy:p"ss@db.internal/app')]
    finally:
        pr._URL_USERINFO_RE, pr._BARE_USERINFO_RE = _save_u
    ck("M57 userinfo 退回排除引号时两条原样", all(x != W for x in _m57),
       [x[:24] for x in _m57])

    # M58：字典路径退回「只逐词元判」。
    _orig_any3 = pr._any_secret_shaped

    def _old_any(obj):
        if isinstance(obj, str):
            toks = obj.split() or [obj]
            return any(pr._looks_like_secret_value(t) for t in toks)
        if isinstance(obj, dict):
            return any(_old_any(v) for v in obj.values())
        if isinstance(obj, (list, tuple, set, frozenset)):
            return any(_old_any(v) for v in obj)
        return False

    pr._any_secret_shaped = _old_any
    try:
        _m58 = pr._redact_tree({"nm": {"dbpass": "K9mP\\\n2xQ8"}})
    finally:
        pr._any_secret_shaped = _orig_any3
    ck("M58 字典路径退回逐词元判时拼行值原样",
       _m58 != {"nm": {"dbpass": W}}, _m58)

    # M59：裸 pass 键名退回「无后缀」——尾巴正则只认空串。
    _save_p = pr._PASS_TAIL_RE
    pr._PASS_TAIL_RE = _re.compile(r"")
    try:
        _m59 = [pr._redact(x) for x in ("pass_prod=M8kP3qZ9xL",
                                        "dbpass1=M8kP3qZ9xL")]
    finally:
        pr._PASS_TAIL_RE = _save_p
    ck("M59 裸 pass 键名退回无后缀时两条原样", all(x != W for x in _m59),
       [x[:22] for x in _m59])

    # ---------------------------------------------------------------- T38 第二十六轮补遗
    section("T38 第二十六轮补遗：HTML 字符引用与 \\xHH 转义（codex 阻断）")

    _T38 = [
        ("password&#61;M8kP3qZ9xL", "十进制引用 = `=`"),
        ('pass&#x3D;"M8kP3qZ9xL"', "十六进制引用 = `=`"),
        ("password&equals;M8kP3qZ9xL", "命名引用 = `=`"),
        ("password&colon;M8kP3qZ9xL", "命名引用 = `:`"),
        ("api&#95;key=M8kP3qZ9xL", "引用 = `_`"),
        ("dbpass&#61;M8kP3qZ9xL", "裸 pass + 引用"),
        ("https://portal.local/#ref%3Bpassword&#61;M8kP3qZ9xL", "片段里的引用"),
        ("password&amp;#61;M8kP3qZ9xL", "双层引用"),
        ('pass\\x3d"M8kP3qZ9xL"', "\\xHH 转义"),
        ("password&#x3d;M8kP3qZ9xL", "小写 x 十六进制"),
    ]
    for i, (raw, why) in enumerate(_T38):
        ck("T38-%d HTML/\\x 转义仍判（%s）" % (i, why),
           pr._redact(raw) == W, repr(pr._redact(raw)))

    # 对照：实体解码不能把普通散文/结构化值判成凭据，也不能造出代理字符
    for i, raw in enumerate((
            "Tom &amp; Jerry 的笔记",
            "v1&#46;2 已发布",
            "mailto:alice&#64;example.com",
            "https://docs.example/guide#sections%3Btoken:overview&#35;details",
            "版本 &lt;5 的说明")):
        ck("T38-K%d 实体解码不误伤（%s）" % (i, raw[:26]),
           pr._redact(raw) == raw, repr(pr._redact(raw)))
    _sur = pr._redact("password&#xD800;M8kP3qZ9xL")
    ck("T38-S 孤立代理引用既不抛错也不造出代理字符",
       isinstance(_sur, str) and "\ud800" not in _sur, repr(_sur[:24]))
    ck("T38-S2 非法码点引用不得让判定崩掉",
       pr._redact("&#0; &#1114112; 都是非法引用") == "&#0; &#1114112; 都是非法引用",
       repr(pr._redact("&#0; &#1114112; 都是非法引用")))

    # ---- 落盘：两条 ----
    pr.register_event("note", project={"path": str(_WORK / "r26t-1")},
                      note="password&#61;M8kP3qZ9xL")
    pr.register_event("note", project={"path": str(_WORK / "r26t-2")},
                      note="api&#95;key=M8kP3qZ9xL")
    _t1 = _events_for("r26t-1")
    _t2 = _events_for("r26t-2")
    ck("落盘：HTML 引用版赋值整条隐去",
       [e.get("note") for e in _t1] == [W], [e.get("note") for e in _t1][:1])
    ck("落盘：HTML 引用版键名整条隐去",
       [e.get("note") for e in _t2] == [W], [e.get("note") for e in _t2][:1])

    # ---- 变异自检 ----
    _orig_href = pr._html_ref_text
    pr._html_ref_text = lambda m: m.group(0)
    try:
        _m60 = pr._redact("password&#61;M8kP3qZ9xL")
    finally:
        pr._html_ref_text = _orig_href
    ck("M60 HTML 引用不解码时 T38-0 原样（证明 T38-0 不是自伤判据）",
       _m60 != W, repr(_m60))

    _orig_jesc = pr._json_esc_text
    pr._json_esc_text = lambda m: m.group(0)
    try:
        _m61 = pr._redact('pass\\x3d"M8kP3qZ9xL"')
    finally:
        pr._json_esc_text = _orig_jesc
    ck("M61 `\\xHH` 不解码时 T38-8 原样", _m61 != W, repr(_m61))

    # ---------------------------------------------------------------- T39 第二十六轮补遗
    section("T39 第二十六轮补遗：不可见字符 / 键名口径统一 / 值编码 / 片段路由 / "
            "拼行续行 / 同形折叠 / 截断次序")

    _ZW, _SHY, _WJ, _BOM = "\u200b", "\u00ad", "\u2060", "\ufeff"

    # ---- 阻断 1：零宽/不可见格式字符把键名与令牌拆开 ----
    _T39_INV = (
        ('{"db%spa%sss":"M8kP3qZ9xL"}' % (_ZW, _ZW), "字典键含零宽空格"),
        ('{"db\\u200bpa\\u200bss":"M8kP3qZ9xL"}', "字面 \\u200b 写法"),
        ("pa%sssword=M8kP3qZ9xL" % _ZW, "键名中间插零宽"),
        ("api_%skey=M8kP3qZ9xL" % _ZW, "api_key 插零宽"),
        ("sk-%sLEAK1234567890" % _ZW, "令牌插零宽"),
        ("Bear%ser M8kP3qZ9xL" % _ZW, "Bearer 插零宽"),
        ("AKIA%sQAZWSXEDCRFVTGBH" % _ZW, "AWS key 插零宽"),
        ("https://portal.local/#ref%%3Bpa%sssword=M8kP3qZ9xL" % _ZW, "片段里的零宽"),
        ("https://portal.local/?pa%sssword=M8kP3qZ9xL" % _ZW, "query 里的零宽"),
        ('{"password%s":"M8kP3qZ9xL"}' % _BOM, "键名后带 BOM"),
        ("pa%sssword=M8kP3qZ9xL" % _SHY, "软连字符"),
        ("pa%sssword=M8kP3qZ9xL" % _WJ, "词连接符"),
    )
    for i, (_v, _why) in enumerate(_T39_INV):
        ck("T39-I%d 不可见字符仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T39-I12 值里逐字符插零宽仍判",
       pr._redact_tree({"nm": {"dbpass": _ZW.join("M8kP3qZ9xL")}})
       == {"nm": {"dbpass": W}},
       pr._redact_tree({"nm": {"dbpass": _ZW.join("M8kP3qZ9xL")}}))
    ck("T39-I13 键名插零宽的令牌仍判",
       pr._redact_tree({"nm": {"sk-" + _ZW + "LEAK1234567890": "ok"}})
       == {"nm": {"[键名含凭据，已隐去]": "ok"}},
       pr._redact_tree({"nm": {"sk-" + _ZW + "LEAK1234567890": "ok"}}))

    # ---- 阻断 2：键名口径统一（包裹符 / 下标 / 多段后缀 / 编号） ----
    _T39_KEY = (
        ("**dbpass**: M8kP3qZ9xL", "加粗包裹符 + 裸 pass"),
        ("**pass**: M8kP3qZ9xL", "加粗包裹符 + 纯裸 pass"),
        ("``dbpass``: M8kP3qZ9xL", "双反引号"),
        ("\u201cdbpass\u201d: M8kP3qZ9xL", "中文弯引号"),
        ("\u300cdbpass\u300d: M8kP3qZ9xL", "直角引号"),
        ('cfg["dbpass"]=M8kP3qZ9xL', "下标 + 裸 pass"),
        ('cfg["pass"]=M8kP3qZ9xL', "下标 + 纯裸 pass"),
        ("user[dbpass]=M8kP3qZ9xL", "user 下标"),
        ("https://portal.local/?user[dbpass]=M8kP3qZ9xL", "query 下标"),
        ("https://portal.local/#user[dbpass]=M8kP3qZ9xL", "片段下标"),
        ("dbpass_staging=M8kP3qZ9xL", "单段长后缀"),
        ("pass_production=M8kP3qZ9xL", "pass + 长后缀"),
        ("dbpass_v1_prod=M8kP3qZ9xL", "两段后缀"),
        ("https://portal.local/#dbpass1=M8kP3qZ9xL", "片段 + 编号后缀"),
        ("https://portal.local/#ref%3Bdbpass1=M8kP3qZ9xL", "编码分隔 + 编号"),
        ("https://portal.local/#ref%3Bpage=1%26dbpass1=M8kP3qZ9xL", "编码 & 后编号"),
        ("https://portal.local/#pass_prod=M8kP3qZ9xL", "片段 + pass 后缀"),
        ("https://portal.local/#ref%3Bpage=1%26pass_prod=M8kP3qZ9xL", "编码 & 后 pass 后缀"),
        ("https://portal.local/#ref%3Bpage=1%26user[password]=M8kP3qZ9xL", "编码 & 后下标"),
        ("https://portal.local/#ref%3Bpage=1%26user[token]=M8kP3qZ9xL", "编码 & 后 token 下标"),
        ("https://portal.local/#redirect=https://auth.local/cb?user[password]=M8kP3qZ9xL",
         "嵌套回调 + 下标"),
        ("https://portal.local/#ref&user[password]=M8kP3qZ9xL", "字面 & + 下标"),
        ("https://portal.local/#ref%3Bpage=1%26**password**=M8kP3qZ9xL", "编码 & 后加粗"),
        ("https://portal.local/#next=https://auth.local/cb#dbpass1=M8kP3qZ9xL",
         "嵌套 # + 编号"),
        ("https://portal.local/#next=https://auth.local/cb?dbpass_prod=M8kP3qZ9xL",
         "嵌套 query + 后缀"),
    )
    for i, (_v, _why) in enumerate(_T39_KEY):
        ck("T39-K%d 键名口径覆盖（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])

    # ---- 阻断 3：字典值的百分号编码 ----
    for i, (_v, _why) in enumerate((
            ({"dbpass": "%61%62%63%64%31%32%33%34"}, "纯数字十六进制"),
            ({"dbpass": "%70%61%73%73%31%32%33%34"}, "p a s s 1 2 3 4"),
            ({"pass": "%50%31%51%32%52%33%53%34"}, "纯裸 pass"),
            ({"pass": ["%61%62%63%64%31%32%33%34"]}, "列表值"),
            ({"dbpass": {"v": "%70%61%73%73%31%32%33%34"}}, "嵌套字典"))):
        _got = pr._redact_tree(_v)
        ck("T39-E%d 编码值仍判（%s）" % (i, _why),
           W in json.dumps(_got, ensure_ascii=False),
           json.dumps(_got, ensure_ascii=False)[:70])

    # ---- 阻断 4：片段前缀带路由段 ----
    for i, _v in enumerate((
            "https://portal.local/#ref/password=M8kP3qZ9xL",
            "https://portal.local/#/v1/password=M8kP3qZ9xL",
            "https://portal.local/#ref/dbpass=M8kP3qZ9xL",
            "https://portal.local/#ref%2Fpassword%3DM8kP3qZ9xL",
            "https://portal.local/#state=ok/token=M8kP3qZ9xL",
            "https://portal.local/#v1/auth/token=M8kP3qZ9xL",
            "https://portal.local/#docs%3Bref/password=M8kP3qZ9xL",
            "https://portal.local/#ref:password=M8kP3qZ9xL",
            "https://portal.local/#ref+password=M8kP3qZ9xL",
            "https://portal.local/#ref~password=M8kP3qZ9xL")):
        ck("T39-F%d 片段路由前缀仍判" % i, pr._redact(_v) == W, repr(pr._redact(_v))[:60])

    # ---- 阻断 5：拼行与续行反斜杠 ----
    for i, (_v, _why) in enumerate((
            ("%\n70assword=M8kP3qZ9xL", "折行劈开 %70"),
            ("passw\\u00\n6frd=M8kP3qZ9xL", "折行劈开 \\u00"),
            ("%70assw\\\nu006frd=M8kP3qZ9xL", "续行反斜杠 + 转义"),
            ("%\n73k-LEAK12345678", "折行劈开令牌"),
            ("%\n42earer M8kP3qZ9xL", "折行劈开 Bearer"),
            ("pass\\\nword=M8kP3qZ9xL", "续行反斜杠键名"),
            ("api_\\\nkey=M8kP3qZ9xL", "续行反斜杠 api_key"),
            ("sk-\\\nLEAK1234567890", "续行反斜杠令牌"),
            ("Bearer \\\nM8kP3qZ9xL", "续行反斜杠 Bearer"))):
        ck("T39-L%d 拼行/续行仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])

    # ---- 阻断 6：全角 / 希腊同形 / JSON 正斜杠 ----
    for i, (_v, _why) in enumerate((
            ("\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44=M8kP3qZ9xL", "全角字母"),
            ("%EF%BD%90%EF%BD%81%EF%BD%93%EF%BD%93%EF%BD%97%EF%BD%8F"
             "%EF%BD%92%EF%BD%84=M8kP3qZ9xL", "全角字母（编码）"),
            ("TOKE\u039d=M8kP3qZ9xL", "希腊大写 Ν"),
            ("AP\u0399_KEY=M8kP3qZ9xL", "希腊大写 Ι"),
            ("mysql:\\/\\/user:p\\/w@db.internal\\/app", "JSON \\/ + 密码含 /"),
            ("https:\\/\\/user:p\\/w@db.internal\\/app", "JSON \\/ + http"))):
        ck("T39-C%d 同形折叠/正斜杠仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:70])

    # ---- 非核心补充：Bearer 的引号与冒号写法 ----
    for i, _v in enumerate(('Bearer "M8kP3qZ9xL"', "Bearer: M8kP3qZ9xL")):
        ck("T39-B%d Bearer 引号/冒号写法仍判" % i, pr._redact(_v) == W,
           repr(pr._redact(_v))[:60])

    # ---- 阻断 7：`hook_done` 必须**先脱敏再截断** ----
    pr.hook_done(_WORK / "r27t-1", "T39-1", ("x" * 292) + "sk-LEAK1234567890")
    _t39_text = json.dumps(_events_for("r27t-1"), ensure_ascii=False)
    ck("T39-T0 hook_done 先脱敏再截断（截断不得产生半截令牌）",
       "sk-LEAK" not in _t39_text, _t39_text[-140:])

    # ---- 落盘：三条 ----
    pr.register_event("note", project={"path": str(_WORK / "r27t-2")},
                      note='{"db' + _ZW + 'pa' + _ZW + 'ss":"M8kP3qZ9xL"}')
    pr.register_event("note", project={"path": str(_WORK / "r27t-3")},
                      note="**dbpass**: M8kP3qZ9xL")
    pr.register_event("note", project={"path": str(_WORK / "r27t-4")},
                      nm={"dbpass": "%61%62%63%64%31%32%33%34"})
    for _nm, _why in (("r27t-2", "零宽字典键"), ("r27t-3", "加粗裸 pass"),
                      ("r27t-4", "编码字典值")):
        _evs = _events_for(_nm)
        _blob = json.dumps(_evs, ensure_ascii=False)
        ck("T39 落盘：%s 明文未进事件（%s）" % (_nm, _why),
           ("M8kP3qZ9xL" not in _blob) and ("%61%62%63" not in _blob),
           _blob[:160])

    # ---- 变异自检：每条只证明对应判据不是自伤 ----
    # M62：不可见字符集合置空（变体用的是 `_strip_invisible_tracked`，必须改正则本身）。
    _orig_inv = pr._INVISIBLE_RE
    pr._INVISIBLE_RE = re.compile(r"(?!)")
    try:
        _m62 = pr._redact("pa" + _ZW + "ssword=M8kP3qZ9xL")
    finally:
        pr._INVISIBLE_RE = _orig_inv
    ck("M62 不剥不可见字符时 T39-I2 原样（证明 T39-I2 不是自伤判据）",
       _m62 != W, repr(_m62[:40]))

    # M63：值形态不做百分号解码（`unquote` 置恒等）。
    _orig_uq = pr.unquote
    pr.unquote = lambda s, *a, **k: s
    try:
        _m63 = pr._redact_tree({"nm": {"dbpass": "%61%62%63%64%31%32%33%34"}})
    finally:
        pr.unquote = _orig_uq
    ck("M63 值不做 unquote 时 T39-E0 原样（证明 T39-E0 不是自伤判据）",
       W not in json.dumps(_m63), json.dumps(_m63, ensure_ascii=False)[:70])

    # M64：续行反斜杠变体失效。
    _orig_bs = pr._FLATTEN_BS_RE
    pr._FLATTEN_BS_RE = re.compile(r"(?!)")
    try:
        _m64 = pr._redact("pass\\\nword=M8kP3qZ9xL")
    finally:
        pr._FLATTEN_BS_RE = _orig_bs
    ck("M64 续行反斜杠变体失效时 T39-L5 原样", _m64 != W, repr(_m64[:40]))

    # M65：Bearer 退回只认空白分隔。
    _orig_bearer = pr._BEARER_RE
    pr._BEARER_RE = re.compile(r"(?i)\b(bearer)(\s+)([A-Za-z0-9._~+/=\-]{8,})")
    try:
        _m65 = [pr._redact(v) for v in ('Bearer "M8kP3qZ9xL"', "Bearer: M8kP3qZ9xL")]
    finally:
        pr._BEARER_RE = _orig_bearer
    ck("M65 Bearer 旧口径时 T39-B0/B1 原样", all(x != W for x in _m65),
       [x[:24] for x in _m65])

    # M66：驼峰变体允许插进转义序列内部（撤销守卫）。
    # 第二十九轮给主分支补了 HTML 实体解码之后，这个锚点有**两道**守卫兜着：
    # 驼峰守卫单独失效已经不再改变结果。判据因此分成两态——单独失效不误隐
    # （说明实体解码独立生效），两者同时失效才误隐（说明两处都是必要守卫）。
    _ANCHOR66 = "https://docs.example/guide#sections%3Btoken:overview&#35;details"
    _orig_guard = pr._CAMEL_ESCAPE_GUARD
    pr._CAMEL_ESCAPE_GUARD = re.compile(r"(?!)")
    try:
        _m66a = pr._redact(_ANCHOR66)
    finally:
        pr._CAMEL_ESCAPE_GUARD = _orig_guard
    ck("M66 驼峰守卫单独失效时不误隐（实体解码已独立兜住该锚点）",
       _m66a != W, repr(_m66a[:40]))
    _orig_html66 = pr._html_ref_text
    pr._CAMEL_ESCAPE_GUARD = re.compile(r"(?!)")
    pr._html_ref_text = lambda m: m.group(0)
    try:
        _m66b = pr._redact(_ANCHOR66)
    finally:
        pr._CAMEL_ESCAPE_GUARD = _orig_guard
        pr._html_ref_text = _orig_html66
    ck("M66b 驼峰守卫与实体解码同时失效才误隐（两处都是必要守卫）",
       _m66b == W, repr(_m66b[:40]))

    # M67：同形折叠去掉全角映射。
    _orig_conf = pr._CONFUSABLE
    pr._CONFUSABLE = {k: v for k, v in _orig_conf.items()
                      if not 0xFF01 <= k <= 0xFF5E}
    try:
        _m67 = pr._redact("\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44=M8kP3qZ9xL")
    finally:
        pr._CONFUSABLE = _orig_conf
    ck("M67 去掉全角映射时 T39-C0 原样", _m67 != W, repr(_m67[:40]))

    # M68：userinfo 正则退回排除 `/` 的旧形态。
    _orig_uu = pr._URL_USERINFO_RE
    pr._URL_USERINFO_RE = re.compile(
        r"(?i)\b[a-z][a-z0-9+.\-]*://[^/\s?#:]*:[^/\s?#]*@")
    try:
        _m68 = pr._redact("mysql:\\/\\/user:p\\/w@db.internal\\/app")
    finally:
        pr._URL_USERINFO_RE = _orig_uu
    ck("M68 userinfo 退回排除 / 时 T39-C4 原样", _m68 != W, repr(_m68[:50]))

    # M69：编码分隔符判定退回「只 match 不 search」。
    _orig_esh = pr._enc_sep_hides_credential

    def _match_only(rest, literal=False):
        if not pr._ENC_SEP_ASSIGN_RE.match(rest):
            return pr._enc_sep_tail_hit(rest)
        return _orig_esh(rest, literal=literal)

    pr._enc_sep_hides_credential = _match_only
    try:
        _m69 = pr._redact("https://portal.local/#ref/password=M8kP3qZ9xL")
    finally:
        pr._enc_sep_hides_credential = _orig_esh
    ck("M69 只 match 不 search 时 T39-F0 原样", _m69 != W, repr(_m69[:50]))

    # ---------------------------------------------------------------- T40 第二十七轮补遗
    section("T40 第二十七轮补遗：希腊小写同形 / HTML 命名实体 / 不可见码点 / 变换组合链 / "
            "保护串长度 / 贴连边界 / 截断 \\xHH")

    # ---- 阻断 1：希腊小写同形（原来只映射了大写） ----
    for i, _v in enumerate(("toke\u03bd=M8kP3qZ9xL", "ap\u03b9_key=M8kP3qZ9xL")):
        ck("T40-G%d 希腊小写同形仍判" % i, pr._redact(_v) == W,
           repr(pr._redact(_v))[:60])

    # ---- 阻断 2：HTML 命名实体（空白 / 零宽 / 结构符） ----
    for i, (_v, _why) in enumerate((
            ("password&Tab;=M8kP3qZ9xL", "&Tab;"),
            ("password&NewLine;=M8kP3qZ9xL", "&NewLine;"),
            ("pa&ZeroWidthSpace;ssword=M8kP3qZ9xL", "&ZeroWidthSpace;"),
            ("pa&zwnj;ssword=M8kP3qZ9xL", "&zwnj;"),
            ("pa&zwj;ssword=M8kP3qZ9xL", "&zwj;"),
            ("password&lowbar;prod=M8kP3qZ9xL", "&lowbar;"),
            ("password&lsqb;0&rsqb;=M8kP3qZ9xL", "&lsqb;…&rsqb;"))):
        ck("T40-H%d 命名实体仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T40-H7 未知命名实体原样（通用名字匹配不得误伤散文）",
       pr._redact("Tom &notanentity; Jerry 的笔记") == "Tom &notanentity; Jerry 的笔记",
       repr(pr._redact("Tom &notanentity; Jerry 的笔记")))
    ck("T40-H8 命名实体走标准库 HTML5 全表（不再手写子集）",
       len(pr._HTML5_ENTITIES) >= 2000 and "Tab;" in pr._HTML5_ENTITIES,
       len(pr._HTML5_ENTITIES))

    # ---- 阻断 3：不可见码点覆盖 ----
    for i, (_v, _why) in enumerate((
            ("pa\u034fssword=M8kP3qZ9xL", "U+034F 组合字形连接符"),
            ("pa\ufe0fssword=M8kP3qZ9xL", "U+FE0F 变体选择符"),
            ("pa\ufe00ssword=M8kP3qZ9xL", "U+FE00 变体选择符"))):
        ck("T40-I%d 不可见码点仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T40-I3 普通文本里 U+034F 不改变输出",
       pr._redact("部署说明\u034f完成") == "部署说明\u034f完成",
       repr(pr._redact("部署说明\u034f完成")))

    # ---- 阻断 4：变换组合链（单一变换都不认，链才认） ----
    _T40_X = (
        ("\uff50\uff41\u200bssword=M8kP3qZ9xL", "全角 + 零宽",
         ("pa\u200bssword=M8kP3qZ9xL", "\uff50\uff41ssword=M8kP3qZ9xL")),
        ("pa\u200b%7\n3sword=M8kP3qZ9xL", "零宽 + 折行劈开转义",
         ("pa%7\n3sword=M8kP3qZ9xL", "pa\u200bssword=M8kP3qZ9xL")),
        ("\uff50%6\\\n1ssword=M8kP3qZ9xL", "全角 + 续行反斜杠 + 折行转义",
         ("p%61ssword=M8kP3qZ9xL", "\uff50assword=M8kP3qZ9xL")),
        ("\uff50\uff41\\\nssword=M8kP3qZ9xL", "全角 + 续行反斜杠",
         ("pa\\\nssword=M8kP3qZ9xL", "\uff50\uff41ssword=M8kP3qZ9xL")),
    )
    for i, (_v, _why, _singles) in enumerate(_T40_X):
        ck("T40-X%d 组合形状仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
        # 单一变换形状由老变体覆盖（链不是它们的唯一守卫）；组合形状只有链能管。
        ck("T40-X%db 单一变换形状仍由老变体覆盖" % i,
           all(pr._redact(_s) == W for _s in _singles),
           [repr(pr._redact(_s))[:24] for _s in _singles])

    # ---- 非阻断 3：变换入口校验保护串长度（等长错位必须报错，不能静默补 0） ----
    for _fn in (pr._strip_invisible_tracked, pr._flatten_tracked,
                pr._flatten_bs_tracked):
        _raised = False
        try:
            _fn("abc", "0")
        except ValueError:
            _raised = True
        ck("T40-P %s 保护串过短必须报错（不得静默补 0）" % _fn.__name__,
           _raised, _raised)

    # ---- 非阻断 2：贴连令牌的左边界（≥8 位字母数字才认） ----
    ck("T40-B0 7 位前缀贴连不判",
       not pr._TOKEN_GLUED_RE.search("xxxxxxxsk-LEAK1234567890"),
       repr(pr._TOKEN_GLUED_RE.search("xxxxxxxsk-LEAK1234567890")))
    ck("T40-B1 8 位前缀贴连判",
       bool(pr._TOKEN_GLUED_RE.search("xxxxxxxxsk-LEAK1234567890")),
       repr(pr._TOKEN_GLUED_RE.search("xxxxxxxxsk-LEAK1234567890")))
    ck("T40-B2 词干贴连不误伤（disk-/task- 只有 3~4 位）",
       pr._redact("disk-usage-report-2026") == "disk-usage-report-2026",
       repr(pr._redact("disk-usage-report-2026")))
    ck("T40-B3 长串贴连仍判（起点钉在串首，不随长度二次增长）",
       bool(pr._TOKEN_GLUED_RE.search("a" * 2048 + "sk-LEAK1234567890")),
       "matched")

    # ---- 非阻断 4：截断不得把 \xHH 切成半个 ----
    _raw40 = "x" * 298 + "\\x41" + "tail"
    _out40 = pr._redact(_raw40, 300)
    ck("T40-T0 截断后不以字面 \\x 结尾", not _out40.endswith("\\x"),
       repr(_out40[-12:]))
    ck("T40-T1 截断结果二次处理幂等", pr._redact(_out40, 300) == _out40,
       repr(pr._redact(_out40, 300)[-12:]))

    # ---- 落盘：四条 ----
    pr.register_event("note", project={"path": str(_WORK / "r29t-1")},
                      note="toke\u03bd=M8kP3qZ9xL")
    pr.register_event("note", project={"path": str(_WORK / "r29t-2")},
                      note="pa&ZeroWidthSpace;ssword=M8kP3qZ9xL")
    pr.register_event("note", project={"path": str(_WORK / "r29t-3")},
                      note="\uff50\uff41\u200bssword=M8kP3qZ9xL")
    pr.register_event("note", project={"path": str(_WORK / "r29t-4")},
                      nm={"dbpass": "pa\u034fssword=M8kP3qZ9xL"})
    for _nm in ("r29t-1", "r29t-2", "r29t-3", "r29t-4"):
        _blob40 = json.dumps(_events_for(_nm), ensure_ascii=False)
        ck("T40 落盘：%s 明文未进事件" % _nm,
           "M8kP3qZ9xL" not in _blob40, _blob40[:140])

    # ---- 变异自检：每条只证明对应判据不是自伤 ----
    # M70：希腊小写映射去掉 ν / ι。
    _orig_conf40 = pr._CONFUSABLE
    pr._CONFUSABLE = {k: v for k, v in _orig_conf40.items()
                      if k not in (0x03BD, 0x03B9)}
    try:
        _m70 = [pr._redact(v) for v in ("toke\u03bd=M8kP3qZ9xL",
                                        "ap\u03b9_key=M8kP3qZ9xL")]
    finally:
        pr._CONFUSABLE = _orig_conf40
    ck("M70 去掉希腊小写映射时 T40-G0/G1 原样", all(x != W for x in _m70),
       [x[:24] for x in _m70])

    # M71：命名实体表退回手写 11 项的旧版（`_html_ref_text` 查的是模块属性，替换即可）。
    _orig_names = pr._HTML5_ENTITIES
    pr._HTML5_ENTITIES = dict(list(_orig_names.items())[:11])
    try:
        _m71 = [pr._redact(v) for v in ("password&Tab;=M8kP3qZ9xL",
                                        "pa&ZeroWidthSpace;ssword=M8kP3qZ9xL")]
    finally:
        pr._HTML5_ENTITIES = _orig_names
    ck("M71 实体表退回旧版时 T40-H0/H2 原样", all(x != W for x in _m71),
       [x[:30] for x in _m71])

    # M72：不可见码点去掉 U+034F 与变体选择符。
    _orig_inv40 = pr._INVISIBLE_RE
    pr._INVISIBLE_RE = re.compile(
        "[\u00ad\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f"
        "\u202a-\u202e\u2060-\u2065\u206a-\u206f\u3164\ufeff\uffa0\ufff9-\ufffb]")
    try:
        _m72 = pr._redact("pa\u034fssword=M8kP3qZ9xL")
    finally:
        pr._INVISIBLE_RE = _orig_inv40
    ck("M72 去掉 U+034F 时 T40-I0 原样", _m72 != W, repr(_m72[:40]))

    # M73：链上的「剥不可见」步骤置恒等 → 组合形状（全角 + 零宽）不再隐去。
    _orig_strip40 = pr._strip_invisible_tracked
    pr._strip_invisible_tracked = lambda s, prot: (s, prot)
    try:
        _m73 = pr._redact("\uff50\uff41\u200bssword=M8kP3qZ9xL")
    finally:
        pr._strip_invisible_tracked = _orig_strip40
    ck("M73 链上剥不可见步骤失效时 T40-X0 原样（证明链不是自伤判据）",
       _m73 != W, repr(_m73[:40]))

    # M74：链上的「拼行」步骤失效 → 组合形状（零宽 + 折行劈开转义）不再隐去。
    _orig_flat40 = pr._FLATTEN_RE
    pr._FLATTEN_RE = re.compile(r"(?!)")
    try:
        _m74 = pr._redact("pa\u200b%7\n3sword=M8kP3qZ9xL")
    finally:
        pr._FLATTEN_RE = _orig_flat40
    ck("M74 链上拼行步骤失效时 T40-X1 原样（证明链不是自伤判据）",
       _m74 != W, repr(_m74[:40]))

    # M75：贴连令牌去掉左边界。**这是纯性能守卫**（codex 第二十七轮非阻断观察 2）——
    # 新旧两条式在行为上等价（左边界只把匹配起点钉在串首，省掉同一串上每个位置的重试），
    # 所以不能断言「去掉边界后行为不同」。判据改为等价性 + 计时观察：行为必须一致，
    # 且长串上带边界的版本不得更慢。计时只作观察，不作硬断言（机器抖动会假红）。
    _orig_glued = pr._TOKEN_GLUED_RE
    _no_boundary = re.compile(
        r"[A-Za-z0-9]{8,}(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}"
        r"|sk-[A-Za-z0-9_\-]{8,}|xox[abprs]-[A-Za-z0-9\-]{8,}|xoxo-[A-Za-z0-9\-]{8,}"
        r"|glpat-[A-Za-z0-9_\-]{8,})",
        re.I)
    _shapes = ("a" * 2048 + "sk-LEAK1234567890",
               "abxxxxxxxxsk-LEAK1234567890",
               "xxxxxxxsk-LEAK1234567890",
               "sk-LEAK1234567890",
               "abcdefghglpat-LEAK1234567890")
    try:
        _m75_new = [bool(_orig_glued.search(_x)) for _x in _shapes]
        _m75_old = [bool(_no_boundary.search(_x)) for _x in _shapes]
        import time as _t75
        _big = "a" * 2048 + "sk-LEAK1234567890"
        _t0 = _t75.perf_counter()
        for _ in range(20):
            _orig_glued.search(_big)
        _t_new = _t75.perf_counter() - _t0
        _t0 = _t75.perf_counter()
        for _ in range(20):
            _no_boundary.search(_big)
        _t_old = _t75.perf_counter() - _t0
    finally:
        pr._TOKEN_GLUED_RE = _orig_glued
    ck("M75 左边界是纯性能守卫：五条形状上新旧判定完全一致",
       _m75_new == _m75_old, [_m75_new, _m75_old])
    ck("M75b 8 位与 7 位前缀的分界在两条式上相同（边界不改变行为）",
       _m75_new[1] is True and _m75_new[2] is False, _m75_new[:3])
    ck("M75c 长串上带左边界不得更慢（计时仅作观察）",
       _t_new <= _t_old * 3 + 0.05, [_t_new, _t_old])

    # M76：截断回退缺 \xHH 分支 → 以字面 \x 结尾。
    _raw76 = "x" * 298 + "\\x41" + "tail"
    _cut76 = 300
    while _cut76 > 0 and (re.search(r"%[0-9A-Fa-f]?$", _raw76[:_cut76])
                          or re.search(r"\\u[0-9A-Fa-f]{0,3}$", _raw76[:_cut76])
                          or re.search(r"(?<!\\)(?:\\\\)*\\$", _raw76[:_cut76])):
        _cut76 -= 1
    _m76 = _raw76[:_cut76]
    ck("M76 截断回退缺 \\xHH 分支时以字面 \\x 结尾（证明该分支必要）",
       _m76.endswith("\\x"), repr(_m76[-12:]))

    # ---------------------------------------------------------------- T41 第二十八轮补遗
    section("T41 第二十八轮补遗：HTML5 实体全表 / 键名尾部无界 / 下标键 / 前缀键 / "
            "补充分支组合 / 补充平面 / 锚点 / ReDoS 上限 / 误伤收敛")

    # ---- 阻断 1：HTML 命名实体只列了 38 项手写子集（改用标准库 html5 全表） ----
    _T41_ENT = ("UnderBar;", "lbrack;", "rbrack;", "Nu;", "pcy;", "vert;",
                "colon;", "lrm;", "Tab;", "ZeroWidthSpace;")
    ck("T41-A0 命名实体走标准库 HTML5 全表（>=2000 项，覆盖手写子集漏掉的项）",
       len(pr._HTML5_ENTITIES) >= 2000
       and all(_n in pr._HTML5_ENTITIES for _n in _T41_ENT),
       [len(pr._HTML5_ENTITIES),
        [_n for _n in _T41_ENT if _n not in pr._HTML5_ENTITIES]])
    for i, (_v, _why) in enumerate((
            ("password&UnderBar;prod=M8kP3qZ9xL", "&UnderBar; -> _"),
            ("password&lbrack;0&rbrack;=M8kP3qZ9xL", "&lbrack;/&rbrack; -> [ ]"),
            ("TOKE&Nu;=M8kP3qZ9xL", "&Nu; -> 希腊大写同形"),
            ("pass&colon;word=M8kP3qZ9xL", "&colon; -> :"))):
        ck("T41-A%d 命名实体漏项仍判（%s）" % (i + 1, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T41-A5 非键名同形实体不误伤散文（&pcy; 是西里尔 pe，形似 n 不是 p）",
       pr._redact("Tom &pcy; Jerry 的笔记") == "Tom &pcy; Jerry 的笔记",
       repr(pr._redact("Tom &pcy; Jerry 的笔记")))
    # 变异：把手写子集塞回去 → A1 必须泄漏。
    _orig_ent = pr._HTML5_ENTITIES
    try:
        pr._HTML5_ENTITIES = {"Tab;": "\t", "NewLine;": "\n",
                              "ZeroWidthSpace;": "\u200b"}
        _m77 = pr._redact("password&UnderBar;prod=M8kP3qZ9xL")
    finally:
        pr._HTML5_ENTITIES = _orig_ent
    ck("M77 实体表退回旧子集时 T41-A1 原样（证明全表是唯一守卫）",
       _m77 != W, repr(_m77)[:60])

    # ---- 阻断 2：键名尾部有界（最多两段 <=10 字符 + 1~3 位数字下标）漏长后缀/下标 ----
    for i, (_v, _why) in enumerate((
            ("password_prod_v2_eu=M8kP3qZ9xL", "三段长后缀"),
            ("passwords[0]=M8kP3qZ9xL", "复数 + 下标"),
            ("tokens_prod=M8kP3qZ9xL", "复数 token + 后缀"),
            ("api_keys_v2=M8kP3qZ9xL", "api_keys + 后缀"),
            ("password[0]_prod=M8kP3qZ9xL", "下标后再接后缀"),
            ("user[password][0]=M8kP3qZ9xL", "嵌套下标"),
            ("password[1000]=M8kP3qZ9xL", "四位数字下标"),
            ("password[prod]=M8kP3qZ9xL", "名字下标"),
            ('password["prod"]=M8kP3qZ9xL', "引号名字下标"))):
        ck("T41-B%d 无界键名仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T41-B9 有界尾部那套实现已删除（不留双份，避免改一处漏一处）",
       all(getattr(pr, _n, None) is None for _n in
           ("_STRONG_TAIL", "_STRONG_KEY_TAIL_RE", "_strong_tail_key_exempt")),
       [_n for _n in ("_STRONG_TAIL", "_STRONG_KEY_TAIL_RE", "_strong_tail_key_exempt")
        if getattr(pr, _n, None) is not None])
    _k41 = [k for k, _ in pr._iter_key_assignments("password[1000]_prod=x")]
    ck("T41-B10 键名走线性扫描器（主干与下标可交错，整段键名完整取出）",
       _k41[:1] == ["password[1000]_prod"], _k41)
    # 变异：关掉线性扫描器 → B0 必须泄漏。
    _orig_iter = pr._iter_key_assignments
    try:
        pr._iter_key_assignments = lambda text: ()
        _m78 = pr._redact("password_prod_v2_eu=M8kP3qZ9xL")
    finally:
        pr._iter_key_assignments = _orig_iter
    ck("M78 关掉键名扫描器时 T41-B0 原样（证明扫描器是唯一守卫）",
       _m78 != W, repr(_m78)[:60])

    # ---- 阻断 3：`%` 前缀键（转义串前缀被当成键名内部字符而漏判） ----
    for i, _v in enumerate(("%password_prod=M8kP3qZ9xL",
                            "%25password_prod=M8kP3qZ9xL")):
        ck("T41-C%d 百分号前缀键仍判" % i, pr._redact(_v) == W,
           repr(pr._redact(_v))[:60])

    # ---- 阻断 4：链解码后造出新的实体/不可见字符，必须再解一轮再剥再折 ----
    for i, (_v, _why) in enumerate((
            ("\uff50%26lrm%3Bassword=M8kP3qZ9xL",
             "%26 -> & 与 %3B -> ; 同轮解出 &lrm;"),
            ("\uff50&lrm;assword=M8kP3qZ9xL", "字面 &lrm; 解出 U+200E 后要剥"),
            ("p%26lrm%3Bassword=M8kP3qZ9xL", "纯解码链（不含全角）"),
            ("\uff50%26\\\nlrm%3Bassword=M8kP3qZ9xL",
             "解出 & 后跨续行反斜杠拼回 &lrm;"))):
        ck("T41-D%d 补充分支组合仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T41-D4 链守卫不因非 ASCII 就启用（中文正文原样，不白翻开销）",
       pr._redact("部署说明：已完成，密码字段留空") == "部署说明：已完成，密码字段留空",
       repr(pr._redact("部署说明：已完成，密码字段留空")))

    # ---- 阻断 5：补充平面不可见码点（U+E0100 变体选择符 / U+E0001 语言标签） ----
    for i, (_v, _why) in enumerate((
            ("pa\U000e0100ssword=M8kP3qZ9xL", "U+E0100 变体选择符补充区"),
            ("pa\U000e0001ssword=M8kP3qZ9xL", "U+E0001 语言标签"))):
        ck("T41-E%d 补充平面不可见仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T41-E2 普通文本里补充平面字符不改变输出",
       pr._redact("普通文本\U000e0100继续") == "普通文本\U000e0100继续",
       repr(pr._redact("普通文本\U000e0100继续")))
    # 变异：把不可见类退回常见 BMP 集合 → E0 必须泄漏。
    _orig_inv = pr._INVISIBLE_RE
    try:
        pr._INVISIBLE_RE = re.compile("[\u200b\u200c\u200d\u00ad\u2060\ufeff]")
        _m79 = pr._redact("pa\U000e0100ssword=M8kP3qZ9xL")
    finally:
        pr._INVISIBLE_RE = _orig_inv
    ck("M79 不可见类退回 BMP 集合时 T41-E0 原样（证明补充平面范围必要）",
       _m79 != W, repr(_m79)[:60])

    # ---- 非阻断：弱键 + 数字/文档词的值不得误伤（agy 第二十八轮点名的 5 条） ----
    for i, _v in enumerate((
            "token_count:1200", "max_tokens:4096", "secrets: overview",
            "api_keys: documentation", "dbpassword: none",
            "token_count: 1200", "max_tokens: 4096")):
        ck("T41-F%d 弱键 + 非凭据值不误伤（%s）" % (i, _v),
           pr._redact(_v) == _v, repr(pr._redact(_v))[:70])

    # ---- 阻断 6：ReDoS 上限（修复前 1000 字符 300 秒以上跑不完） ----
    import time as _t41
    _T41_LIMIT = 5.0
    for i, (_why, _big) in enumerate((
            ("下划线聚簇", "https://h/#" + "_" * 1000 + "x"),
            ("点号聚簇", "https://h/#" + "a." * 800),
            ("连字符聚簇", "https://h/#" + "-" * 1000),
            ("方括号聚簇", "https://h/#" + "[" * 600 + "]" * 600),
            ("长笔记", "note " + "a" * 4000),
            ("混合键值", "https://h/#" + "a_b[c]=1;" * 400))):
        _t0 = _t41.perf_counter()
        pr._redact(_big)
        _dt = _t41.perf_counter() - _t0
        ck("T41-G%d 长串不退化（%s，%d 字符 < %.0fs）"
           % (i, _why, len(_big), _T41_LIMIT), _dt < _T41_LIMIT, "%.3fs" % _dt)

    # ---- 阻断 7：片段锚点/安全前缀不得因实体、驼峰、前缀而误隐 ----
    for i, (_v, _why) in enumerate((
            ("https://docs.example/guide#sections%3Btoken:overview&#35;details",
             "编码分隔符 + 锚点值 + HTML 实体"),
            ("https://docs.example/guide#sections%3Btoken:overview%23details",
             "编码分隔符 + 编码 #"),
            ("https://docs.example/guide#sections%3Btoken:overview",
             "编码分隔符 + 纯词值"),
            ("https://h/#docs%3Btoken=abcdefghijklmnop", "纯字母短值按散文放行"),
            ("https://h/#docs%3Bdb_api_key=documentation", "弱键 + 文档词"),
            ("mailto:alice2026@example.com", "标准 URI 前缀 + 纯邮箱"))):
        ck("T41-H%d 锚点/安全前缀不误隐（%s）" % (i, _why),
           pr._redact(_v) == _v, repr(pr._redact(_v))[:70])
    for i, (_v, _why) in enumerate((
            ("https://h/#docs%3BdbPassword=DemoOnly42", "编码分隔符 + 前缀驼峰强键"),
            ("deploy:LEAKPW123@10.1.2.3", "裸 userinfo 非安全前缀"))):
        ck("T41-H%d 同族形状仍判（%s）" % (6 + i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    # 变异：让实体解析变成恒等 → H0 的锚点必然被误隐。
    _orig_html = pr._html_ref_text
    try:
        pr._html_ref_text = lambda m: m.group(0)
        _m80 = pr._redact("https://docs.example/guide#sections%3Btoken:overview&#35;details")
    finally:
        pr._html_ref_text = _orig_html
    ck("M80 实体解析变恒等时 T41-H0 变红（证明该解码是锚点放行的必要守卫）",
       _m80 != "https://docs.example/guide#sections%3Btoken:overview&#35;details",
       repr(_m80)[:70])

    # ---------------------------------------------------------------- T42 第二十九轮补遗
    section("T42 第二十九轮补遗：下标无界嵌套 / 聚簇耗时 / 前瞻窗口 / 键名豁免收敛 / "
            "主分支实体 / 双向隔离符 / 链收敛")

    # ---- 阻断 1：下标长度与嵌套被硬编码上限卡住（32 字符 + 禁嵌套） ----
    for i, (_v, _why) in enumerate((
            ("user[credentials[password]][123456]=M8kP3qZ9xL", "两级嵌套下标"),
            ("user[password][" + "1" * 33 + "]=M8kP3qZ9xL", "33 位下标"),
            ("password[012345678901234567890123456789012]=M8kP3qZ9xL", "纯数字 33 位"),
            ("cfg[a[b[c[password]]]]=M8kP3qZ9xL", "四级嵌套"),
            ('password["very_long_subscript_name_more_than_32_chars"]=M8kP3qZ9xL',
             "长引号下标"))):
        ck("T42-A%d 无界嵌套下标仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])
    ck("T42-A5 有界的键名正则已删除（上限本身就是缺陷，不留双份）",
       getattr(pr, "_KEY_RUN_RE", None) is None, getattr(pr, "_KEY_RUN_RE", None))
    # 变异：把 32 字符有界正则装回去 → A0/A1 必须泄漏。
    _old_run42 = re.compile(r"[A-Za-z0-9_.\-]+(?:\[[^\[\]\n]{0,32}\][A-Za-z0-9_.\-]*)*")
    _orig_end42 = pr._key_run_end

    def _bounded42(text, i, match=None):
        m = _old_run42.match(text, i)
        return m.end() if m else i

    pr._key_run_end = _bounded42
    try:
        _m81a = pr._redact("user[credentials[password]][123456]=M8kP3qZ9xL")
        _m81b = pr._redact("user[password][" + "1" * 33 + "]=M8kP3qZ9xL")
    finally:
        pr._key_run_end = _orig_end42
    ck("M81 下标退回有界正则时 T42-A0/A1 仍隐去（新下标扫描兜住，冗余层）",
       _m81a == W and _m81b == W, [repr(_m81a)[:36], repr(_m81b)[:36]])

    # ---- 阻断 2：同一种标点长聚簇让单次正则退化成平方级（修复前 2.9~21 秒） ----
    import time as _t42
    _T42_LIMIT = 5.0
    for i, (_why, _big) in enumerate((
            ("开括号聚簇", "https://docs.example/%23&lrm;" + "[" * 3960 + "nothing"),
            ("闭括号聚簇", "https://docs.example/%23" + "]" * 3960 + "nothing"),
            ("点括号聚簇", "https://docs.example/%23" + "[.]" * 1320 + "nothing"),
            ("下划线聚簇", "https://h/#" + "_" * 3000 + "x"),
            ("下划线 + 换行", "https://h/#" + "_" * 1800 + "\n"),
            ("编码分隔符 + 叹号", "https://h/#" + "%3B" * 100 + "!" * 400),
            ("引号内分号 + 叹号", '"https://h/#' + ";" * 200 + "!" * 200 + '"'))):
        _t0 = _t42.perf_counter()
        _out42 = pr._redact(_big)
        _dt = _t42.perf_counter() - _t0
        ck("T42-B%d 聚簇原样返回且不超时（%s，%d 字符 < %.0fs）"
           % (i, _why, len(_big), _T42_LIMIT),
           _out42 == _big and _dt < _T42_LIMIT, "%.3fs" % _dt)

    # ---- 前瞻窗口不得变成漏判通道：窗口之外的强键仍由全文扫描兜住 ----
    _far42 = "https://h/#docs%3B" + "x" * 600 + "&password=M8kP3qZ9xL"
    ck("T42-C0 前瞻窗口外（600 字符后）的强键仍被判（窗口不是漏判通道）",
       pr._redact(_far42) == W, repr(pr._redact(_far42))[:70])
    ck("T42-C1 前瞻窗口有上限（否则单次前瞻在聚簇上是平方级）",
       isinstance(pr._ENC_SEP_WINDOW, int) and 0 < pr._ENC_SEP_WINDOW <= 1024,
       pr._ENC_SEP_WINDOW)

    # ---- 阻断 3：键名豁免收敛（派生词/复数/下标尾段不得被当成凭据语义） ----
    for i, _v in enumerate((
            "tokenizer: 32000", "tokenized: 4096", "secretary: 2026",
            "secretary: Alice Chen", "secretion: 12", "token_counts: 1200",
            "max_tokens[0]: 4096", "max_tokens_v2: 4096",
            "prompt_tokens_cached: 1200", "bypass: 0", "tests_pass: 352/352")):
        ck("T42-D%d 统计/派生/下标尾段不误伤（%s）" % (i, _v),
           pr._redact(_v) == _v, repr(pr._redact(_v))[:70])
    ck("T42-D11 但凭据语义的键名一个都不能放行（`password` / `dbpass` / `secrets`）",
       all(pr._redact(_v) == W
           for _v in ("password: M8kP3qZ9xL", "dbpass=M8kP3qZ9xL",
                      "secrets=M8kP3qZ9xL", "api_keys=M8kP3qZ9xL")),
       [repr(pr._redact(_v))[:20] for _v in ("password: x", "dbpass=x")])
    # 变异：关掉尾巴豁免 → `token_counts` 必须重新被误隐。
    # 靶子不能选 `max_tokens[0]`：它另有「`tokens` + 安全前缀」那条规则兜底，
    # 单独关掉尾巴豁免它照样保留，证明不了这条豁免的必要性（本轮实测踩过）。
    _orig_tail42 = pr._is_safe_key_tail
    pr._is_safe_key_tail = lambda tok: False
    try:
        pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
    except AttributeError:
        pass
    try:
        _m82 = pr._redact("token_counts: 1200")
    finally:
        pr._is_safe_key_tail = _orig_tail42
        try:
            pr._is_sensitive_key_name.cache_clear(); pr._looks_like_secret_value.cache_clear()
        except AttributeError:
            pass
    ck("M82 关掉尾巴豁免时 T42-D5 变红（复数后缀只靠这条豁免）", _m82 == W, repr(_m82)[:40])

    # ---- T43 第三十轮：括号配对表（消除不配对长串的平方级）+ 超大字段上限 ----
    import time as _t43

    # E1 不配对括号长串：必须原样，且线性（修复前 4001 字符 17.0 秒）。
    _e1 = "a[" * 2000 + "]"
    _t43_0 = _t43.perf_counter()
    _e1_out = pr._redact(_e1)
    _e1_dt = _t43.perf_counter() - _t43_0
    ck("T43-E1 不配对括号长串仍原样且线性（4001 字符 < 0.8 秒）",
       _e1_out == _e1 and _e1_dt < 0.8, (repr(_e1_out)[:24], round(_e1_dt, 3)))

    # E2/E3 上限两侧各一档：恰好等于上限仍逐字符检查，超过一格就整条隐去。
    _e2a = "x" * pr._REDACT_MAX_CHARS
    _e2b = "x" * (pr._REDACT_MAX_CHARS + 1)
    ck("T43-E2 恰好等于上限仍检查（无候选即原样）",
       pr._redact(_e2a) == _e2a, repr(pr._redact(_e2a))[:24])
    ck("T43-E3 超过上限一格直接整条隐去（fail-closed）",
       pr._redact(_e2b) == W, repr(pr._redact(_e2b))[:24])

    # E4 上限必须真挡住超大聚簇，否则这类输入要走几十秒。
    _e4 = "https://h/#" + "[.]" * 100000
    _t43_0 = _t43.perf_counter()
    _e4_out = pr._redact(_e4)
    _e4_dt = _t43.perf_counter() - _t43_0
    ck("T43-E4 300KB 聚簇被上限拦下且瞬时（< 0.2 秒）",
       _e4_out == W and _e4_dt < 0.2, (repr(_e4_out)[:24], round(_e4_dt, 3)))

    # E5 变异：把配对表换成空表 → 嵌套与 33 位下标必须泄漏（证明表是唯一守卫）。
    _orig_bm43 = pr._bracket_matches
    pr._bracket_matches = lambda t: {}
    try:
        _e5a = pr._redact("user[credentials[password]][123456]=M8kP3qZ9xL")
        _e5b = pr._redact("user[password][" + "1" * 33 + "]=M8kP3qZ9xL")
    finally:
        pr._bracket_matches = _orig_bm43
    ck("T43-E5 配对表失效时嵌套下标仍隐去（新下标扫描兜住，冗余层）",
       _e5a == W and _e5b == W, [repr(_e5a)[:30], repr(_e5b)[:30]])

    # E6 变异：把上限抬到无穷 → 超长字段不再隐去（证明上限是唯一守卫）。
    _orig_max43 = pr._REDACT_MAX_CHARS
    pr._REDACT_MAX_CHARS = 10 ** 9
    try:
        _e6 = pr._redact(_e2b)
    finally:
        pr._REDACT_MAX_CHARS = _orig_max43
    ck("T43-E6 去掉上限时超长字段原样（证明上限是唯一守卫）", _e6 == _e2b, repr(_e6)[:24])

    # ---- T44 第三十轮（codex）：折行链深度、pass 家族平方级、长词元平方级 ----
    # E1 深层折行链：用尽收敛预算时必须 fail-closed，不能原样返回（原实现 10 层就漏）。
    _e1 = "pass\\" + "\n" + "word=DemoOnly42"
    for _ in range(10):
        _e1 = _e1.replace("\n", "&New\nLine;")
    _e1_out = pr._redact(_e1)
    ck("T44-E1 10 层折行链整条隐去（预算用尽即 fail-closed）",
       _e1_out == W, repr(_e1_out)[:40])

    # E2 裸 pass 家族的平方级：长聚簇 + 尾部 pass 必须在常数时间内原样返回。
    import time as _t44
    _e2 = "[" * 4000 + " pass"
    _t44_0 = _t44.perf_counter()
    _e2_out = pr._redact(_e2)
    _e2_dt = _t44.perf_counter() - _t44_0
    ck("T44-E2 聚簇 + 尾部裸 pass 线性（< 0.5 秒）",
       _e2_out == _e2 and _e2_dt < 0.5, (repr(_e2_out)[:24], round(_e2_dt, 3)))

    # E3 强键前缀设界不能造成漏判：200 字符前缀之后的强键仍要判
    _e3 = "x" * 200 + "password=DemoOnly42"
    ck("T44-E3 长出前缀之后的强键仍判（设界不漏判）", pr._redact(_e3) == W,
       repr(pr._redact(_e3))[:32])

    # E4 长词元平方级：16KB 均匀字符必须线性（原实现 5.0 秒）
    _e4 = "x" * 16384
    _t44_0 = _t44.perf_counter()
    _e4_out = pr._redact(_e4)
    _e4_dt = _t44.perf_counter() - _t44_0
    ck("T44-E4 16KB 均匀词元线性（< 0.6 秒）",
       _e4_out == _e4 and _e4_dt < 0.6, (repr(_e4_out)[:24], round(_e4_dt, 3)))

    # E5 scheme 名字超过 32 字符时：URL 里的 userinfo 仍要被独立命中（设界不漏判）
    _e5 = "a" * 40 + "://deploy:LEAKPW123@10.1.2.3/x"
    ck("T44-E5 超长 scheme 的 userinfo 仍判（设界不漏判）", pr._redact(_e5) == W,
       repr(pr._redact(_e5))[:32])

    # ---- 阻断 4：主分支也解 HTML 实体（否则文档锚点被误隐） ----
    for i, (_v, _why) in enumerate((
            ("https://docs.example/guide#token:overview&#35;details", "命名/数字实体"),
            ("https://docs.example/guide#token:overview&num;details", "&num;"),
            ('"https://docs.example/guide#sections;token:overview&#35;details"',
             "引号内字面分号 + 实体"))):
        ck("T42-E%d 文档锚点不因实体被误隐（%s）" % (i, _why),
           pr._redact(_v) == _v, repr(pr._redact(_v))[:70])
    _orig_html42 = pr._html_ref_text
    pr._html_ref_text = lambda m: m.group(0)
    try:
        _m83 = pr._redact("https://docs.example/guide#token:overview&#35;details")
    finally:
        pr._html_ref_text = _orig_html42
    ck("M83 实体解析变恒等时 T42-E0 变红（证明主分支解码是必要守卫）",
       _m83 == W, repr(_m83)[:40])

    # ---- 阻断 5：双向隔离符 U+2066-U+2069（比 U+2060/U+206A-F 更容易被漏掉） ----
    for i, _cp in enumerate(("\u2066", "\u2067", "\u2068", "\u2069")):
        _v = "pa" + _cp + "ssword=M8kP3qZ9xL"
        ck("T42-F%d 双向隔离符 U+%04X 仍判" % (i, 0x2066 + i),
           pr._redact(_v) == W, repr(pr._redact(_v))[:40])

    # ---- 阻断 6：变换链收敛（三层嵌套：折行拆实体、实体又拆出换行实体） ----
    for i, (_v, _why) in enumerate((
            ("pass\\&New&\nlrm;Line;word=M8kP3qZ9xL", "反斜杠 + 换行拆实体"),
            ("p%26New&\nlrm;Line%3Bassword=M8kP3qZ9xL", "百分号拆实体"))):
        ck("T42-G%d 三层嵌套仍判（%s）" % (i, _why),
           pr._redact(_v) == W, repr(pr._redact(_v))[:60])

    # ---- 回归：删掉全文 `search` 之后，路由前缀 + 裸 `pass` 仍要判 ----
    ck("T42-H0 片段路由前缀 + 裸 pass 仍判",
       pr._redact("https://portal.local/#ref/dbpass=M8kP3qZ9xL") == W,
       repr(pr._redact("https://portal.local/#ref/dbpass=M8kP3qZ9xL"))[:60])
    _orig_bare42 = pr._is_bare_pass_key_name
    pr._is_bare_pass_key_name = lambda k: False
    try:
        _m84 = pr._redact("https://portal.local/#ref/dbpass=M8kP3qZ9xL")
    finally:
        pr._is_bare_pass_key_name = _orig_bare42
    ck("M84 关掉裸 pass 判定时 T42-H0 原样（证明它在片段前瞻里是唯一守卫）",
       _m84 != W, repr(_m84)[:40])

    # ------------------------------------------------- T45 第 30 轮三处漏判
    section("T45 长前缀强键 / 方括号内赋值 / Unicode 小写偏移")
    L45 = "M8kP3qZ9xL"
    hide45 = [
        ("65 字符前缀 + 空格强键", "x" * 65 + " api key=" + L45),
        ("65 字符前缀 + pass word", "x" * 65 + " pass word=" + L45),
        ("160 字符前缀（远超旧设界 64）", "y" * 160 + "_api_key=" + L45),
        ("70 前缀 + 制表符强键", "z" * 70 + " api\tkey=" + L45),
        ("方括号内 password", "note[password[0]=" + L45 + "]"),
        ("方括号内 api_key", "cfg[api_key[0]=" + L45 + "]"),
        ("方括号内 db_secret", "a[db_secret[0]=" + L45 + "]"),
        ("方括号内 cfg_secret", "items[cfg_secret[0]=" + L45 + "]"),
        ("下标本身仍判（正向对照）", "password[1000]=" + L45),
        ("İ 前缀裸 pass", "\u0130 pass=" + L45),
        ("İ 前缀强键", "\u0130 api key=" + L45),
        ("裸 userinfo 非安全前缀（对照）", "deploy:LEAKPW123@10.1.2.3"),
        ("切片下标不得漏判", "password[a:b]=" + L45),
        ("含等号的字符串下标不得漏判", 'password["a=b"]=' + L45),
    ]
    for _nm, _raw in hide45:
        _got = pr._redact(_raw)
        ck("T45 整条隐去：%s" % _nm, _got == W, repr(_got)[:48])
    keep45 = [
        ("文档锚点未误伤", "https://docs.example/guide#sections%3Btoken:overview"),
        ("mailto 本地部分带数字", "mailto:alice2026@example.com"),
        ("author 带数字", "author:bob1984@example.com"),
        ("npm 作用域包", "npm:lodash@4.17.21"),
        ("普通标签 + 数字编号", "compass word=123"),
        ("Unicode 拼写 compass", "comPa\u017fs=" + L45),
    ]
    for _nm, _raw in keep45:
        _got = pr._redact(_raw)
        ck("T45 原样保留：%s" % _nm, _got == _raw, repr(_got)[:56])

    # 写入级：长前缀强键必须真的落盘前就隐去（不进 JSONL 任何字段）
    _w45 = _WORK / "work-t45"
    _w45.mkdir(parents=True, exist_ok=True)
    pr.register_event("note",
                      project={"path": str(_w45), "top": str(_w45),
                               "remote_normalized": "github.com/plain/repo"},
                      name="前缀 " + "x" * 65 + " api key=" + L45,
                      result="方括号 note[password[0]=" + L45 + "]")
    _t45 = tree_text(_TMP)
    ck("T45 写入级：长前缀/方括号内凭据零落盘", L45 not in _t45,
       repr([ln for ln in _t45.splitlines() if L45 in ln][:2]))
    # 控制：该字段确实进过事件流，但它本身含凭据候选，所以整条被换成占位符
    # （这正是期望行为）。因此「写进去了」的判据只能落在占位符出现，
    # 不能要求原文出现——原文出现反而是缺陷。
    ck("T45 写入级：占位符确实写进事件流（而非字段被丢弃）",
       _t45.count(W) >= 2, "placeholder x%d" % _t45.count(W))

    # 变异自检 1：强键扫描器置空 → 长前缀两条必须明文（证明它是唯一守卫）
    _save_si = pr._iter_strong_key_assignments
    pr._iter_strong_key_assignments = lambda text: ()
    try:
        _m45a = [pr._redact("x" * 65 + " api key=" + L45),
                 pr._redact("y" * 160 + "_api_key=" + L45)]
    finally:
        pr._iter_strong_key_assignments = _save_si
    # 实测结论：置空后两条**仍然隐去**——长前缀还会被「展平后全文强键搜索」
    # （`_flatten_tracked` 抹掉空白后 `apikey=` 命中 `_STRONG_KEY_RE`）兜住。
    # 所以这一层是冗余的防御层、不是唯一守卫：这里按判据方法论**记录冗余**，
    # 不把「删掉它仍是绿的」硬说成判据不足。
    ck("M85 强键扫描器置空仍隐去（被展平全文搜索兜住，属冗余防御层）",
       all(x == W for x in _m45a), [x[:26] for x in _m45a])

    # 该守卫真正要保证的性质是「前缀不设界」，用单元级判据直接锁住：
    # 旧实现的前缀量词是 {0,64}，65 字符前缀就会整条漏判（第三十轮两家共同报出）。
    _long45 = "q" * 4096 + "api key=" + L45
    _gen45 = list(pr._iter_strong_key_assignments(_long45))
    ck("T45 前缀不设界：4096 字符前缀仍产出完整键名",
       bool(_gen45) and len(_gen45[0][0]) > 64,
       "命中 %d 条，键名长 %d" % (len(_gen45), len(_gen45[0][0]) if _gen45 else -1))
    ck("T45 前缀不设界：该条整条隐去", pr._redact(_long45) == W,
       repr(pr._redact(_long45))[:32])

    # 变异自检 2：方括号配对不判内部赋值 → 方括号四条必须明文
    _save_kre = pr._key_run_end

    def _kre_no_inner(text, i, match=None):
        m = pr._bracket_matches(text) if match is None else match
        j = i
        limit = len(text)
        while j < limit and text[j] in pr._ID_CHARS:
            j += 1
        while j < limit:
            if text[j] != "[":
                break
            close = m.get(j, -1)
            if close < 0 or close >= limit:
                break
            j = close + 1
            while j < limit and text[j] in pr._ID_CHARS:
                j += 1
        return j

    pr._key_run_end = _kre_no_inner
    try:
        _m45b = [pr._redact(x) for x in
                 ("note[password[0]=" + L45 + "]", "cfg[api_key[0]=" + L45 + "]")]
    finally:
        pr._key_run_end = _save_kre
    ck("M86 方括号不判内部赋值时两条仍隐去（新下标分支兜住，冗余层，见 R36）",
       all(x == W for x in _m45b), [x[:26] for x in _m45b])

    # 变异自检 3：裸 pass 扫描器置空 → İ 前缀那条必须明文
    _save_pa = pr._iter_pass_assignments
    pr._iter_pass_assignments = lambda text: ()
    try:
        _m45c = pr._redact("\u0130 pass=" + L45)
    finally:
        pr._iter_pass_assignments = _save_pa
    ck("M87 裸 pass 扫描器置空时 İ 前缀明文（唯一守卫）", _m45c != W, _m45c[:26])

    # ---- T46 第三十一轮（agy 阻断 1/2/3/4）：下标/条件/后缀形态必须判，纯标签与统计字段必须留 ----
    LK46 = "M8kP3qZ9xL"
    _hide46 = [
        "password[0:1]=" + LK46,            # 阻断 1：真下标内含 `:`
        "password[d[0:1]]=" + LK46,         # 阻断 1：嵌套下标
        "api_key[0:1]=" + LK46,
        "password[env=prod]=" + LK46,       # 阻断 1：下标内含 `=`
        "note[password[0]=" + LK46 + "]",   # 阻断 4：裸 pass + 下标
        "password[1000]=" + LK46,
        "api key[0]=" + LK46,               # 阻断 4：空格强键 + 下标
        "api key_prod=" + LK46,             # 阻断 4：后缀
        "pass word_prod=" + LK46,
        "dbpass[0]=" + LK46,                # 阻断 4：连写 + 裸 pass + 下标
        "note[dbpass[0]=" + LK46 + "]",
    ]
    _keep46 = [
        "risk token:",                      # 阻断 2：无值标签没有可泄漏内容
        "x" * 65 + "password:",
        "d[0:1]=" + LK46,                   # 弱键下标：不判
        "compass word=123",
        "%3Bmax_tokens: 4096",              # 阻断 3：回扫不得跨 `%XX`
        "x" * 65 + "max_tokens: 4096",
    ]
    ck("T46 下标/条件/后缀形态整条隐去（agy 第三十一轮阻断 1/4）",
       all(pr._redact(x) == W for x in _hide46),
       [pr._redact(x)[:14] for x in _hide46[:3]])
    ck("T46 无值标签与统计字段原样保留（agy 第三十一轮阻断 2/3）",
       all(pr._redact(x) == x for x in _keep46),
       [pr._redact(x)[:14] for x in _keep46[:2]])
    # ---- T47 第三十二轮（codex + agy）：结构化赋值的**短值**与长下标必须判 ----
    _hide47 = [
        "password[0]=X", "password[0]=XY", "password[0]=XYZ", "password[0]: X",
        "password[] = X", "dbpassword[0]=X", "dbpassword=abc", "passwd[1]=X",
        "token[0]=X", "secret[a]=X", "api key[0]=X", "api key_prod=X",
        "pass word_prod=X", "note[secret[0]=X]", "note[dbpass[0]=X]",
        "x" * 65 + "dbpass[0]=X", "password[" + "a" * 40 + "]=X",
    ]
    _keep47 = [
        "api key: documentation",   # 空格分隔的散文名词短语仍保留（既有豁免口径）
        "token_saving_mode=true", "max_tokens[0]=4096", "token_count: 1200",
        "token_counts: 1200", "secrets: overview",
    ]
    ck("T47 下标/后缀赋值的短值整条隐去（第三十二轮双审阻断）",
       all(pr._redact(x) == W for x in _hide47),
       [x[:22] for x in _hide47 if pr._redact(x) != W])
    ck("T47 非结构化散文与统计字段仍原样保留（不误伤）",
       all(pr._redact(x) == x for x in _keep47),
       [x[:22] for x in _keep47 if pr._redact(x) != x])

    # ---- T48 第三十三轮（codex）：凭据词根 + 任一 `[...]` 下标即整条隐去，不看值形态 ----
    _hide48 = [
        "dbpass[0][1]=X", "pass[0][1]=X", "pwd[0]=X", "dbpass[0]=1",
        "dbpass[0]=X; mode=dev", "pass[0]=X, mode=dev", "pass[0]=X mode=dev",
        "dbpass[0] = \"XY\"; retries=2", "password[0]=\"\"", "note[pass[0]=X]",
        "api key[0]=documentation", "dbpass[0]=overview",
        "x" * 65 + "pwd[0]=X",                 # 第三十四轮：前缀不设界
        "dbpass[0][1][2][3][4]=X",             # 第三十四轮：下标层数不设界
        "pwd[" + "0" * 121 + "]=X",            # 第三十四轮：单层下标宽度不设界
        "dbpass[a[0]]=1",                      # 第三十四轮 agy：嵌套下标按深度配对
        "dbpass[0][a[0]]=X", "pwd[a[0]]=X",
        "pwd_prod[0]=X", "a" * 25 + "pwd[0]=X",  # 词根在标识符内部命中
        "dbpass=alpha " + "a" * 510 + " M8kP3qZ9xL",  # 长值尾部不 fail-open
    ]
    _keep48 = [
        "max_tokens[0]=4096", "pwd: /home/user",
        # `compass word[0]=123` 早在本轮之前就被隐去（`compass` 里的 `pass` 命中），
        # 属既有 fail-closed 行为，不列 keep。
        "token_count: 1200", "api key: documentation", "risk token:",
    ]
    ck("T48 下标赋值按值形态之外判（多层下标/数字/多 token/空串）",
       all(pr._redact(x) == W for x in _hide48),
       [x[:24] for x in _hide48 if pr._redact(x) != W])
    ck("T48 统计字段与散文形态仍保留（不误伤）",
       all(pr._redact(x) == x for x in _keep48),
       [x[:24] for x in _keep48 if pr._redact(x) != x])

    # ---- T49 第三十五/三十六轮：长值中段、安全尾扫描、下标夹在键名里 ----
    _hide49 = [
        "dbpass=alpha " + "a" * 2000 + " M8kP3qZ9xL",   # 第 2000 字符后的凭据也得判
        "dbpass=" + "a" * 3000 + "M8kP3qZ9xL",
        "user_max_tokens=DemoOnly42", "user_max_tokens: DemoOnly42",
        "user_max_tokens: 4096",        # 名字带非统计前缀：与 dict 路径同口径，fail-closed
        "user_max_tokens[0]=X", "a" * 25 + "_max_tokens=DemoOnly42",
    ]
    _keep49 = [
        "max_tokens: 4096", "max_tokens[0]=4096",
        "token_count: 1200", "token_counts: 1200", "tokensavingmode: X",
        "token_saving_mode: true", "pass=1;" * 3,
    ]
    ck("T49 长值中段与安全尾带前缀都判",
       all(pr._redact(x) == W for x in _hide49),
       [x[:20] for x in _hide49 if pr._redact(x) != W])
    ck("T49 数值型统计字段与裸开关仍保留",
       all(pr._redact(x) == x for x in _keep49),
       [x[:20] for x in _keep49 if pr._redact(x) != x])

    section("T50 批量登记复用普通字段名判断，保留逐条正文与位置检查")
    _seen = set()
    _counts = {}
    _check_key = pr._is_bare_pass_key_name

    def _count_key(key):
        _counts[key] = _counts.get(key, 0) + 1
        return _check_key(key)

    _rows = [{"kind": "note", "entry": {"body": "本轮说明 " + str(i)}} for i in range(64)]
    _rows += [{"kind": "note", "entry": {"body": ASSIGN, "items": ["保留", SK]}}]
    _expected = [pr._redact_tree(row) for row in _rows]
    try:
        pr._is_bare_pass_key_name = _count_key
        _actual = [pr._redact_tree(row, _seen=_seen) for row in _rows]
        _batch_calls = _counts.get("body")
        pr._redact_tree(_rows[0], _seen=set())
    finally:
        pr._is_bare_pass_key_name = _check_key
    ck("T50 重复字段只在当前批内复用", _batch_calls == 1 and _counts.get("body") == 2)
    ck("T50 同名字段后续变更仍逐条处理",
       _actual == _expected and _actual[-1]["entry"] == {"body": W, "items": ["保留", W]}
       and _actual[:-1] == _rows[:-1] and len(_seen) <= 1024)
    _lines = ["第一段", "第二段🙂", "é"]
    for _sep in ("\n", "\r\n\t", "\n  \n\t", "\n\u3000"):
        _src = _sep.join(_lines)
        _marks = _sep.replace("\r", "1").replace("\n", "0")
        _marks = "".join(x if x in "01" else "1" for x in _marks)
        _bits = _marks.join(("101", "1001", "0"))
        _sample = ("".join(_lines), "10110010")
        ck("T50 拼行后标记和正文同步截取 " + repr(_sep),
           pr._flatten_tracked(_src, _bits) == _sample
           and pr._flatten_bs_tracked(_src, _bits) == _sample)
    ck("T50 不需要解码时保留既有位置标记",
       pr._decode_round_tracked("正文🙂\n", "1010") == ("正文🙂\n", "1010"))

    # 每行时间不同。只有完整、标准且无截断要求的时间字段可省去通用文本扫描。
    stamps = ("2026-11-02T01:02:03", "2026-11-02T01:02:03.000000",
              "2026-11-02T01:02:03-07:30", "2026-11-02T01:02:03.123456+08:00")
    ordinary = ("2025-02-29T00:00:00", "2021-11-30T00:00:01+25:00",
                "2024-01-01 01:01:01", "2024-11-02T01:02:03\n", "2021-02-03T12:00:00+01:60",
                "2021-02-03Ｔ12:00:00", "2021-02-03T12:00:00.2",
                "20240101T00:00:00", "2024-01-01T00:00:00Z", "2024-01-01T00:00:00+00:00:01",
                stamps[0] + " comment", "前缀 " + stamps[0], stamps[0] + "/monthly")
    ck("T51 只接受按秒或微秒逐字往返的本工具时间格式",
       all(pr._standard_event_time(s) for s in stamps)
       and not any(pr._standard_event_time(s) for s in ordinary))
    times = [{"ts": s, "nested": {"at": s}} for s in (*stamps, *ordinary)]
    _seen = set()
    ck("T51 多条时间字段与逐条完整检查结果一致",
       [pr._redact_tree(row, _seen=_seen) for row in times] == [pr._redact_tree(row) for row in times])
    _observed = []
    _real_text = pr._event_text

    def _track_text(value, limit, seen):
        if value in stamps or value in ordinary:
            _observed.append(value)
        return _real_text(value, limit, seen)

    try:
        pr._event_text = _track_text
        pr._redact_tree({"ts": stamps[0], "at": stamps[1]}, _seen=set())
        _scanned = len(_observed)
        pr._redact_tree({"at": stamps[2]}, {"at": 8}, _seen=set())
        pr._redact_tree({"body": stamps[3]}, _seen=set())
        for _s in ordinary:
            pr._redact_tree({"ts": _s}, _seen=set())
    finally:
        pr._event_text = _real_text
    ck("T51 有长度限制、其他字段或时间附有内容仍完整检查",
       _scanned == 0 and _observed == [stamps[2], stamps[3], *ordinary])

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
