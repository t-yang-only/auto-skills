#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""回归：成员的「按名字可调用」契约。

为什么要有这一套
----------------
用户按名字点单（`/caveman`、`/using-superpowers`、`用 systematic-debugging 审 PR`）是最直接
的调用方式。这条路要成立，链条上每一环都得对：

  成员名 → resolve_member_path() → 一个**可读**的 SKILL.md → frontmatter（合法 YAML）
  里 name 与成员名一致 → description 非空可用 → **路由层真的会派到它自己**

最后一环是 agy 第 45 轮复核指出的缺口：前四环都对了，成员也可能根本派不到自己
（baseline 成员没有词表、或词表只覆盖名字的一部分而被别的长匹配抢走）。所以本套件
分两段：[甲] 静态寻址与 frontmatter，[乙] 路由层可达性。

判定口径刻意选成「结构性可判」的几条：不评价文案质量，只保证寻址链自洽、名字真能派到。

用法：python scripts/_test_member_contract.py
退出码：0 全过；1 有用例失败。
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

# 本套件会调 build_smart_plan（路由层可达性），它会写内部技能调用账本。
# 必须先隔离，否则每跑一次就污染真实账本（_test_ledger_isolation 会连带判它未隔离）。
_SANDBOX = tempfile.TemporaryDirectory(prefix="member_contract-stats-")
_ISO_DIR = _SANDBOX.name
sys.dont_write_bytecode = True
os.environ["AUTO_SKILLS_STATS_DIR"] = _ISO_DIR
os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(Path(_ISO_DIR) / "members.sqlite")
os.environ["AUTO_SKILLS_JOURNAL_DIR"] = str(Path(_ISO_DIR) / "journal")
os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(Path(_ISO_DIR) / "registry")
os.environ["AUTO_SKILLS_SYNC_DISABLE"] = "1"

try:
    import yaml  # type: ignore
except Exception:  # 缺 pyyaml 时退化成正则解析（判据会标出这一点）
    yaml = None

PASS = 0
FAIL = 0
FAILS: list[str] = []
SKIPS: list[str] = []


def skip(name: str, detail: str = "") -> None:
    """前置条件缺失（本机缺 pyyaml），判据未执行——独立记账并进退出码。

    以前这些分支只 print 一行 [SKIP]，尾部照样「ALL PASS」+ return 0，
    4 条 YAML 形状判据（N11/N12/N17/N18/N22）没跑却算通过。
    """
    SKIPS.append(f"{name} :: {detail}" if detail else name)
    print(f"  [SKIP] {name}{('  -- ' + detail) if detail else ''}")


def ck(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        FAILS.append(f"{name} :: {detail}")
        print(f"  [FAIL] {name}  {detail}")


def _load_router():
    spec = importlib.util.spec_from_file_location("ar_contract", HERE / "auto_router.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader, "无法载入 auto_router.py"
    spec.loader.exec_module(mod)
    from _test_runtime_helpers import add_missing_optional_fixtures
    mod._optional_fixtures = add_missing_optional_fixtures(mod, _ISO_DIR)
    return mod


# --------------------------------------------------------------------------
# 纯函数：给 (成员名, SKILL.md 路径) 判契约，返回问题列表。
# 负向对照直接喂假文件，所以它必须与真实成员解耦。
# --------------------------------------------------------------------------

_SCALAR_RE = {
    "name": re.compile(r"^name:[ \t]*(.+?)[ \t]*$", re.M),
    "description": re.compile(r"^description:[ \t]*(.+?)[ \t]*$", re.M),
}


def _fallback_scalar(fm: str, key: str):
    m = _SCALAR_RE[key].search(fm)
    if not m:
        return None
    return m.group(1).strip().strip("'\"")


def check_skill_md(member: str, path: Path) -> list[str]:
    """返回该 SKILL.md 违反契约的问题清单（空 = 通过）。

    口径（每条都对应一个负向对照用例）：
      · `---` 必须在**第一行**——前置空行会让「先 strip 再判」的实现放行，
        而 tool_onboarder / _test_registry 都按首行判，两者会不一致（假绿来源）。
      · frontmatter 必须是**合法 YAML 映射**——`description: "未闭合` 这类写法
        用正则能捞到字面量，只有 YAML 解析才抓得住。
      · 反斜杠结尾**不单独判**：合法 YAML 里 `"…\\"` 解析出来就是以反斜杠结尾的值，
        原先按原文判会误报；裸 `\\` 结尾本身就解析不过，由 YAML 那条兜住。
    """
    probs: list[str] = []
    if not path.is_file():
        return [f"SKILL.md 不存在: {path}"]
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        probs.append("文件带 UTF-8 BOM（部分 frontmatter 解析器认不出 ---）")
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return probs + ["frontmatter 起始 --- 不在第一行（前置空行或缺失）"]
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return probs + ["frontmatter 未闭合"]
    fm = "\n".join(lines[1:end])
    # 制表符必须在 YAML 解析**之前**按原文判：解析可能直接失败（裸制表符就是非法 YAML），
    # 也可能把它折成空格——两种情况解析后的值里都看不见它了（N10 靠这条才抓得住）。
    if re.search(r"^description:[ \t]*[^\n]*\t", fm, re.M):
        probs.append("description 含制表符（会破坏单行 YAML）")

    data = None
    if yaml is not None:
        try:
            data = yaml.safe_load(fm)
        except Exception as e:  # noqa: BLE001 - 解析失败本身就是判定结果
            return probs + [f"frontmatter 不是合法 YAML: {type(e).__name__}"]
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return probs + ["frontmatter 不是 YAML 映射"]
    name = data.get("name") if isinstance(data, dict) else _fallback_scalar(fm, "name")
    desc = data.get("description") if isinstance(data, dict) else _fallback_scalar(fm, "description")

    if name is None or (isinstance(name, str) and not name.strip()):
        probs.append("frontmatter 缺 name")
    elif not isinstance(name, str):
        probs.append("name 不是字符串")
    elif name != member:
        probs.append(f"name 与成员名不一致: frontmatter='{name}' 成员='{member}'")

    if desc is None or (isinstance(desc, str) and not desc.strip()):
        probs.append("frontmatter 缺 description")
    elif not isinstance(desc, str):
        probs.append("description 不是单行字符串")
    else:
        if len(desc.strip()) < 10:
            probs.append(f"description 过短({len(desc.strip())} 字符)")
        if "\n" in desc:
            probs.append("description 不是单行（多行会破坏成员清单的一行式展示）")
    return probs


def dup_names(names: list[str]) -> list[str]:
    """重名成员（重名会让按名字调用落到不确定的一个）。"""
    seen: dict[str, int] = {}
    for n in names:
        seen[n] = seen.get(n, 0) + 1
    return sorted(n for n, c in seen.items() if c > 1)


def weird_names(names: list[str]) -> list[str]:
    """不能作路径/命令行标识的名字（含空白或路径分隔符）。"""
    return [n for n in names if re.search(r"[\s/\\]", n) or not n.strip()]


# --------------------------------------------------------------------------
# 甲：真实成员
# --------------------------------------------------------------------------

def case_members() -> None:
    ar = _load_router()
    if ar._optional_fixtures:
        print(f"  [INFO] 未安装的可选项只使用临时元数据测试路由：{ar._optional_fixtures}")
    members = ar.get_all_members()
    names = [m[0] for m in members]
    ck("C1 成员清单可枚举且非空", len(members) >= 40, f"len={len(members)}")

    bad_resolve: list[str] = []
    bad_contract: list[str] = []
    for m in members:
        name = m[0]
        path, origin = ar.resolve_member_path(name)
        if not path or not Path(path).is_file():
            bad_resolve.append(f"{name}(origin={origin})")
            continue
        probs = check_skill_md(name, Path(path))
        if probs:
            bad_contract.append(f"{name}: {'; '.join(probs)}")

    ck("C2 每个成员都能解析到可读的 SKILL.md", not bad_resolve, f"{bad_resolve[:5]}")
    ck("C3 每个 SKILL.md 的 frontmatter 合法且 name 与成员名一致、description 可用",
       not bad_contract, f"{bad_contract[:3]}")
    ck("C4 成员名唯一", not dup_names(names), f"重名: {dup_names(names)}")
    ck("C5 成员名不含空白或路径分隔符", not weird_names(names), f"{weird_names(names)}")

    # ---- 路由层可达性：名字必须真的派得到它自己 ----
    def _pipeline(q: str) -> tuple[str, list[str]]:
        plan = ar.build_smart_plan(q, "auto")
        return plan.get("primary_focus", ""), [p["skill"] for p in plan.get("pipeline", [])]

    miss_slash: list[str] = []
    miss_bare: list[str] = []
    for name in names:
        _, got = _pipeline("/" + name)
        if name not in got:
            miss_slash.append(f"{name}->{got}")
        # 裸提及只对「可辨识名字」成立（含连字符或长度 ≥10），与 _name_hit 的口径一致。
        # 查询必须短到落 FAST 档：长查询会进 FULL 档，那里 baseline 成员本来就无条件入列，
        # 判据会被掩护成永远通过（M45a-2 第一次就是这样漏掉的）。
        if "-" in name or len(name) >= 10:
            _, got2 = _pipeline(name)
            if name not in got2:
                miss_bare.append(f"{name}(裸名)->{got2}")
    ck("C6 每个成员被 /名字 点名时必进入 pipeline", not miss_slash, f"{miss_slash[:4]}")
    ck("C7 可辨识名字（含连字符或 ≥10 字符）被裸点名时必进入 pipeline",
       not miss_bare, f"{miss_bare[:4]}")

    # 短问句的极速通道里，点名的那一个必须是唯一成员（不能被别人按最长命中抢走）
    plan = ar.build_smart_plan("/caveman", "auto")
    ck("C8 极速通道下 /名字 只派它自己",
       plan.get("task_tier") == "FAST_PATH"
       and [p["skill"] for p in plan.get("pipeline", [])] == ["caveman"],
       f"tier={plan.get('task_tier')} got={[p['skill'] for p in plan.get('pipeline', [])]}")

    # 名字长的成员会落 FULL 档；单一点名时 primary_focus 必须指向它，而不是被
    # 名字里的连字符子词抢走（agy 第 46 轮第 2 项：implement/code-review 子词）。
    long_named = [n for n in names if len("/" + n) > 18]
    bad_primary = []
    for n in long_named:
        p = ar.build_smart_plan("/" + n, "auto")
        got = [x["skill"] for x in p.get("pipeline", [])]
        if n in got and p.get("primary_focus") != n:
            bad_primary.append(f"{n}->{p.get('primary_focus')}")
    ck("C9 长名成员被 /名字 点名时必须是 primary_focus",
       not bad_primary, f"{bad_primary[:4]}")

    # 显式否定必须压住按名点单：「不用 X」「别用 /X」不许还派出 X
    neg_cases = [
        ("不用 find-skills，直接写代码", "find-skills"),
        ("不要用 code-review，直接修bug", "code-review"),
        ("不用 /retro，直接改代码", "retro"),
        ("别用 ponytail，按正常写法实现", "ponytail"),
    ]
    neg_bad = []
    for q, name in neg_cases:
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if name in got:
            neg_bad.append(f"{q}->{got}")
    ck("C10 「不用 X」/「别用 /X」必须压住按名点单", not neg_bad, f"{neg_bad[:3]}")

    # 路径 / URL / 正则 / 邮箱里的名字不算点名。分两层断言，避免把「词表本来就
    # 匹配该字符串」的既有行为算到点名头上：
    #   ① baseline 成员没有词表，只能靠点名进来 —— 出现在路径里就是真漏（必须为假）；
    #   ② 其余诱饵只断言「没有走按名点单这条支路」（why 不以「按名点单」开头）。
    p_dec = ar.build_smart_plan("看 tools/using-superpowers/SKILL.md 是什么", "auto")
    ck("C11 路径里的 baseline 成员不算点名",
       "using-superpowers" not in [x["skill"] for x in p_dec.get("pipeline", [])],
       f"{[x['skill'] for x in p_dec.get('pipeline', [])]}")

    # 诱饵**按边界分组**，每组只由一处守卫负责。原写法 5 条里 4 条被 left 挡住，
    # 把 right 整段删掉仍 36/36（agy 第 48 轮 2.1-A 实测），等于判据空转。
    # 这里直接单测 `_name_hit` 返回 None：绕开词表，才能隔离「边界」这一件事。
    decoys = [
        # 只由 left 负责（名字左侧是路径分隔符 / 邮箱 @，右侧是空白）
        ("看 tools/using-superpowers 是什么", "using-superpowers"),
        ("打开 a/retro 这个小工具", "retro"),
        ("给 user@wizard 发邮件报错", "wizard"),
        # 只由 right 负责（名字右侧是路径/正则/查询字符）
        ("看 /retro/x.py 的写法", "retro"),
        ("检查 /caveman_old 的定义", "caveman"),
        ("看 /retro.py 的内容", "retro"),
        ("看 /100x/g 为什么报错", "100x"),
        # 两侧都要（url 前缀 + 查询串）
        ("看 https://a.co/wizard?id=1 报错", "wizard"),
    ]
    leak = [f"{name}@{q}" for q, name in decoys
            if ar._name_hit(name, q, ar._match_text(q)) is not None]
    ck("C12 路径/URL/正则/邮箱：left 与 right 各自都不得放行点名", not leak, f"{leak[:4]}")

    # 反方向：英文句末的 `.` / `?` 不能因为「排斥路径」而一起被废掉（agy 第 48 轮 2.1-B）
    tail_ok = []
    for q in ("use /using-superpowers.", "use /using-superpowers?"):
        if ar._name_hit("using-superpowers", q, ar._match_text(q)) is None:
            tail_ok.append(q)
        elif "using-superpowers" not in [x["skill"] for x in
                                         ar.build_smart_plan(q, "auto").get("pipeline", [])]:
            tail_ok.append(q + "(未派)")
    ck("C15 句末标点的 /名字 仍算点名", not tail_ok, f"{tail_ok[:3]}")

    # `@` 前缀不能被裸名分支绕过：`user@code-review` 是邮箱域名，不是点单
    p_mail = ar.build_smart_plan("发给 user@code-review 看下", "auto")
    ck("C16 邮箱形态 @域名 不得触发裸名点单",
       ar._name_hit("code-review", "发给 user@code-review 看下",
                    ar._match_text("发给 user@code-review 看下")) is None
       and p_mail.get("primary_focus") != "code-review",
       f"primary={p_mail.get('primary_focus')}")

    # 「不用」后面跟实义动词时，否定的是那件事、不是这个成员——后半句还在正常用它。
    # 这一条与 C10 是一对：C10 防「否定被忽略」，C13 防「否定扩得太宽」。
    keep_cases = [
        ("不用改 playwright 配置，帮我用 playwright 跑端到端测试", "playwright"),
        ("不用写 research 文档了，直接帮我调研一下这个 API", "research"),
        ("别改 code-review 规则，帮我 review 这段代码", "code-review"),
    ]
    lost = []
    for q, name in keep_cases:
        p = ar.build_smart_plan(q, "auto")
        got = [x["skill"] for x in p.get("pipeline", [])]
        if name not in got:
            lost.append(f"{q}->{got}")
        elif q.startswith(("不用改 playwright", "不用写 research")):
            # 单任务句补检头条：光在 pipeline 里还可能是被别的成员抢了 focus
            if p.get("primary_focus") != name:
                lost.append(f"{q}->focus={p.get('primary_focus')}")
    ck("C13 否定动词不等于否定成员（后半句仍在用它）", not lost, f"{lost[:3]}")

    # 只出现在 coordination 阶段的成员被唯一点名时，头条也必须指向它
    p_nm = ar.build_smart_plan("请用 /nm-skills 查看当前的任务认领台账", "auto")
    ck("C14 只出现在 coordination 的唯一点名也要占住 primary_focus",
       p_nm.get("primary_focus") == "nm-skills", f"primary={p_nm.get('primary_focus')}")

    # `别`/`停止`/`禁止` 常是别的词的尾字：缺左边界会把正常句子整句杀光
    # （agy 第 48 轮 2.2 给了六条实测误杀）。
    false_kill = [
        ("特别用 /caveman 回答", "caveman"),
        ("分别用 playwright 和 code-review 检查", "playwright"),
        ("分别派给 /nm-skills 处理台账", "nm-skills"),
        ("识别 /code-review 报错原因", "code-review"),
        ("服务停止 code-review 帮忙查下问题", "code-review"),
        ("已停止 ponytail 自动重构", "ponytail"),
    ]
    killed = []
    for q, name in false_kill:
        # 只断言 _name_vetoed 这一层：通用 _VETO 对这些句子本来就有自己的意图否决
        # （playwright 遇「检查」、nm-skills 遇「派给」），混进 dispatch 断言就测不到被测点。
        if ar._name_vetoed(name, q, ar._match_text(q)):
            killed.append(f"{q}->{name}")
    ck("C17 普通中文词（特别/分别/识别/服务停止）不得误杀点名", not killed, f"{killed[:3]}")
    # dispatch 层再验两条不被 _VETO 干扰的：误杀若存在，这两个成员会整批消失。
    for q2, name2 in (("特别用 /caveman 回答", "caveman"),
                      ("服务停止 code-review 帮忙查下问题", "code-review")):
        got2 = [x["skill"] for x in ar.build_smart_plan(q2, "auto").get("pipeline", [])]
        ck(f"C17b 误杀修复后在 dispatch 层可见：{name2}", name2 in got2, f"{q2}->{got2}")

    # 反方向：空白分隔、全角空格、跳过/不再/不用去 都必须能压住
    must_veto = [
        ("禁止 使用 /caveman，直接修bug", "caveman"),
        ("停止 使用 playwright，直接修bug", "playwright"),
        ("不用\u3000/retro，直接修bug", "retro"),
        ("跳过 /retro，直接修bug", "retro"),
        ("不再用 /retro，直接修bug", "retro"),
        ("不用去 /retro，直接修bug", "retro"),
        ("跳过 /code-review，直接修bug", "code-review"),
    ]
    leaked = []
    for q, name in must_veto:
        if not ar._name_vetoed(name, q, ar._match_text(q)):
            leaked.append(f"{q}->{name}")
        elif name in [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]:
            leaked.append(f"{q}->{name}(仍派)")
    ck("C18 空白/全角空格/跳过/不再/不用去 都必须压住点名", not leaked, f"{leaked[:3]}")

    # 跨子句：首子句暂缓、次子句明确使用同一成员时，不许整句杀光
    p_cross = ar.build_smart_plan("先不用 playwright，写完代码再用 playwright 跑一下测试", "auto")
    ck("C19 跨子句否定只作用于它自己的子句",
       "playwright" in [x["skill"] for x in p_cross.get("pipeline", [])],
       f"{[x['skill'] for x in p_cross.get('pipeline', [])]}")

    # find 分支曾自写正则：路径/URL 里的成员被当能力描述拉进流水线（agy 第 48 轮 2.1-C）
    find_leak = []
    for q in ("有没有能处理 a/code-review/x.py 的 skill",
              "有没有能分析 https://a.co/code-review?id=1 的 skill"):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if "code-review" in got:
            find_leak.append(f"{q}->{got}")
    ck("C20 找技能时路径/URL 里的成员不算能力", not find_leak, f"{find_leak[:2]}")
    # 反方向：大写与汉字紧邻的点名不许丢
    for q, name in (("帮我找一个能代替 /CAVEMAN 的 skill，另外看下怎么用", "caveman"),
                    ("有没有能帮我用 /caveman的 skill", "caveman")):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        ck(f"C20b 找技能时 {name} 的大小写/汉字紧邻点单仍生效", name in got, f"{q}->{got}")

    # 头条不许被「退出的人格层」或「只是拿来对比的成员」抢走（agy 第 48 轮 2.3）
    p_gf = ar.build_smart_plan("正常模式，退出 /talk-like-girlfriend，直接帮我重构这个认证模块", "auto")
    p_vs = ar.build_smart_plan("对比一下 code-review 和 retro 哪个技能更好", "auto")
    ck("C21 退出的模式与对比对象都不得占 primary_focus",
       p_gf.get("primary_focus") != "talk-like-girlfriend"
       and p_vs.get("primary_focus") not in ("code-review", "retro"),
       f"gf={p_gf.get('primary_focus')} vs={p_vs.get('primary_focus')}")

    # 汉字紧邻斜杠是最容易被 `\w` 吃掉的一侧：`\w` 含汉字，`用/retro` 会被判成
    # 「贴着单词」而漏掉（agy 第 48 轮 2.1-A 实测把 wordish 退回 `\w` 后 14/14 仍绿）。
    for q22, n22 in (("用/using-superpowers", "using-superpowers"),
                     ("用/retro 写个小工具函数", "retro")):
        got22 = [x["skill"] for x in ar.build_smart_plan(q22, "fast").get("pipeline", [])]
        ck(f"C22 汉字紧邻斜杠的点名也要命中：{q22}", n22 in got22, f"got={got22}")


# --------------------------------------------------------------------------
# 乙：负向对照（守卫的守卫：每条判定都必须有一个能被抓到的假输入）
# --------------------------------------------------------------------------

def case_negative_controls() -> None:
    tmp = Path(tempfile.mkdtemp(dir=_ISO_DIR, prefix="contract_neg_"))
    try:
        def mk(sub: str, content: str, *, bom: bool = False) -> Path:
            d = tmp / sub
            d.mkdir()
            p = d / "SKILL.md"
            if bom:
                p.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))
            else:
                p.write_text(content, encoding="utf-8")
            return p

        def has(probs: list[str], key: str) -> bool:
            return any(key in x for x in probs)

        # N1 name 不一致
        p1 = mk("mismatch", "---\nname: other-skill\ndescription: 这是一个足够长的说明文字用于判定\n---\n\n正文\n")
        ck("N1 name 不一致必须被报出", has(check_skill_md("wanted-skill", p1), "不一致"),
           f"{check_skill_md('wanted-skill', p1)}")

        # N2 带 BOM
        p2 = mk("bom", "---\nname: bom-skill\ndescription: 这是一个足够长的说明文字用于判定\n---\n", bom=True)
        ck("N2 BOM 必须被报出", has(check_skill_md("bom-skill", p2), "BOM"))

        # N3 完全没有 frontmatter
        p3 = mk("nofm", "# 标题\n\n没有 frontmatter\n")
        ck("N3 缺 frontmatter 必须被报出",
           has(check_skill_md("nofm", p3), "不在第一行"))

        # N4 description 过短
        p4 = mk("short", "---\nname: short-skill\ndescription: 短\n---\n")
        ck("N4 description 过短必须被报出",
           has(check_skill_md("short-skill", p4), "过短"))

        # N5 合规文件必须零问题（防「一律报错」的假守卫）
        p5 = mk("good", "---\nname: good-skill\ndescription: 这是一个足够长的正常说明文字\n---\n\n正文\n")
        ck("N5 合规文件必须零问题", check_skill_md("good-skill", p5) == [],
           f"{check_skill_md('good-skill', p5)}")

        # N6 前置空行：strip 后看着有 frontmatter，但首行不是 ---（真实工具会判「无描述」）
        p6 = mk("leadblank", "\n\n---\nname: lead_blank\ndescription: 这是一个足够长的说明文字用于判定\n---\n")
        ck("N6 frontmatter 前有空行必须被报出",
           has(check_skill_md("lead_blank", p6), "不在第一行"),
           f"{check_skill_md('lead_blank', p6)}")

        # N7 未闭合
        p7 = mk("unclosed", "---\nname: unclosed-skill\ndescription: 这是一个足够长的说明文字用于判定\n")
        ck("N7 frontmatter 未闭合必须被报出",
           has(check_skill_md("unclosed-skill", p7), "未闭合"))

        # N8 缺 name
        p8 = mk("noname", "---\ndescription: 这是一个足够长的说明文字用于判定\n---\n")
        ck("N8 缺 name 必须被报出", has(check_skill_md("x", p8), "缺 name"))

        # N9 缺 description
        p9 = mk("nodesc", "---\nname: nodesc\n---\n")
        ck("N9 缺 description 必须被报出", has(check_skill_md("nodesc", p9), "缺 description"))

        # N10 description 含制表符
        p10 = mk("tab", "---\nname: tab-skill\ndescription: 这里有\t制表符且足够长吧\n---\n")
        ck("N10 制表符必须被报出", has(check_skill_md("tab-skill", p10), "制表符"))

        # N11 非法 YAML（引号未闭合）：正则能捞到字面量，只有 YAML 解析抓得住
        p11 = mk("badyaml", '---\nname: badyaml\n---\n')
        p11.write_text('---\nname: badyaml\ndescription: "引号没收口而且足够长的一段话\n---\n',
                       encoding="utf-8")
        if yaml is None:
            skip("N11 非法 YAML 必须被报出", "本机缺 pyyaml")
        else:
            ck("N11 非法 YAML 必须被报出", has(check_skill_md("badyaml", p11), "YAML"))

        # N12/N17/N18/N22 依赖 YAML **解析后的形状**（映射 / 列表 / int / 块标量）。
        # 本机缺 pyyaml 时 yaml is None，这四条会落到正则兜底分支，得到与形状无关的
        # 结论（实测：N18 返回空清单、N12 报「缺 description」），表现为 4 条假红。
        # 与 N11 保持一致：缺 pyyaml 就 SKIP，不要把环境缺陷报成判据失败。
        _yaml_skips: list[str] = []

        def yck(label: str, probs: list[str], want: str) -> None:
            if yaml is None:
                _yaml_skips.append(label)
                skip(label, "本机缺 pyyaml，无法构造 YAML 形状")
            else:
                ck(label, has(probs, want), f"{probs}")

        # N12 description 不是单行字符串（YAML 映射）
        p12 = mk("multiline", "---\nname: multi\ndescription:\n  a: b\n---\n")
        yck("N12 description 非字符串必须被报出", check_skill_md("multi", p12), "不是单行字符串")

        # N13/N14：C4/C5 的纯函数判据（假清单注入，证明不是永远为空）
        ck("N13 重名必须被报出", dup_names(["a", "b", "a"]) == ["a"], f"{dup_names(['a','b','a'])}")
        _weird_cases = ["ok-name", "bad name", "bad/name", "bad\\name", " "]
        ck("N14 含空白/分隔符的名字必须被报出",
           weird_names(_weird_cases) == ["bad name", "bad/name", "bad\\name", " "],
           f"{weird_names(_weird_cases)}")

        # N15 合法 YAML 里「以反斜杠结尾」的值不得误报（原按原文判会假红）
        p15 = mk("backslash", '---\nname: bs\ndescription: "结尾是个转义反斜杠 \\\\"\n---\n')
        ck("N15 合法 YAML 的反斜杠结尾不得误报", check_skill_md("bs", p15) == [],
           f"{check_skill_md('bs', p15)}")

        # N16 空 frontmatter（只有分隔线）→ 缺 name / 缺 description
        p16 = mk("emptyfm", "---\n---\n")
        ck("N16 空 frontmatter 必须报缺 name",
           has(check_skill_md("x", p16), "缺 name"), f"{check_skill_md('x', p16)}")

        # N17 frontmatter 不是映射（YAML 列表）
        p17 = mk("listfm", "---\n- a\n- b\n---\n")
        yck("N17 frontmatter 非映射必须被报出", check_skill_md("x", p17), "不是 YAML 映射")

        # N18 name 不是字符串（YAML 把 123 解析成 int）
        p18 = mk("intname", "---\nname: 123\ndescription: 这是一个足够长的说明文字用于判定\n---\n")
        yck("N18 name 非字符串必须被报出", check_skill_md("123", p18), "不是字符串")

        # N19/N20 空字符串（键在但值为空，与「缺键」是两条不同分支）
        p19 = mk("emptyname", '---\nname: ""\ndescription: 这是一个足够长的说明文字用于判定\n---\n')
        ck("N19 name 为空串必须被报出", has(check_skill_md("x", p19), "缺 name"),
           f"{check_skill_md('x', p19)}")
        p20 = mk("emptydesc", '---\nname: emptydesc\ndescription: ""\n---\n')
        ck("N20 description 为空串必须被报出",
           has(check_skill_md("emptydesc", p20), "缺 description"), f"{check_skill_md('emptydesc', p20)}")

        # N21 SKILL.md 不存在
        ck("N21 文件不存在必须被报出",
           has(check_skill_md("ghost", tmp / "no-such" / "SKILL.md"), "不存在"),
           f"{check_skill_md('ghost', tmp / 'no-such' / 'SKILL.md')}")

        # N22 description 是多行块标量（合法 YAML，但不是单行 → 会破坏成员清单一行式展示）
        p22 = mk("blockdesc", "---\nname: blockdesc\ndescription: |\n  第一行够长\n  第二行够长\n---\n")
        yck("N22 多行 description 必须被报出", check_skill_md("blockdesc", p22), "不是单行")
        if _yaml_skips:
            # 只提示，不重复记账（每条的 SKIP 已由 skip() 记进 SKIPS）
            print(f"  （缺 pyyaml，{len(_yaml_skips)} 条 YAML 形状判据未执行；"
                  f"`python -m pip install pyyaml` 后可全跑）")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def case_round49() -> None:
    """第 49 轮独立复核报出的 7 项：每项都有一个只有它自己能失守的诱饵。"""
    ar = _load_router()

    # ---- C23：`?`/`.` 只应在**紧跟 ASCII 单词字符**时排斥 ----
    # 诱饵只由 right 负责（名字左侧是空白，left 挡不住）：删掉 `(?!\?[...])`
    # 时这条必红——第 49 轮 M3c 变异就是这样逃逸的（旧诱饵左侧都有 `/`）。
    right_only = [
        ("看 /wizard?id=1 报错", "wizard"),
        ("看 /retro?q=x 的内容", "retro"),
        ("看 /caveman.py 的写法", "caveman"),
    ]
    leak_q = [f"{n}@{q}" for q, n in right_only
              if ar._name_hit(n, q, ar._match_text(q)) is not None]
    ck("C23 只由 right 负责的 ?/. 诱饵不得放行点名", not leak_q, f"{leak_q[:4]}")

    # 反方向：`?`/`.` 后紧跟汉字是中文句子的常态（`\w` 含汉字会把这类整批漏掉）
    miss_cjk = []
    for _m in ar.get_all_members():
        _n = _m[0]
        for _q in (f"用/{_n}?真的吗", f"用/{_n}.对吗"):
            if ar._name_hit(_n, _q, ar._match_text(_q)) is None:
                miss_cjk.append(f"{_n}@{_q}")
                break
    ck("C23b ?/. 后紧跟汉字仍算点名（全成员）", not miss_cjk, f"{miss_cjk[:4]}")

    # ---- C24：找技能句里的**裸成员名**不得当能力派进流水线 ----
    # 把 find 分支的 bare=False 改成 True 时这条必红（第 49 轮 M4 逃逸）。
    got = [x["skill"] for x in ar.build_smart_plan(
        "有没有能帮我做 code-review 的 skill", "auto").get("pipeline", [])]
    ck("C24 找技能句中的裸成员名不得派进流水线", "code-review" not in got, f"{got}")

    # ---- C25：极速通道里退出人格后，人格成员不得再劫持 ----
    # 删掉 FAST_PATH 的 explicit+persona 排除时这条必红（第 49 轮 M13 逃逸）。
    # 必须用**不带逗号**的句子：`/gf off，写个小函数` 会走完整流水线，测不到极速档那处排除。
    got = [x["skill"] for x in ar.build_smart_plan("/gf off 写个小函数", "auto").get("pipeline", [])]
    ck("C25 极速通道退出人格后不得再派该人格成员",
       "talk-like-girlfriend" not in got, f"{got}")

    # ---- C26：否决的跨子句判定必须带名字边界 ----
    revived = [q for q, n in (
        ("不用 /100x，用 /100x-solo", "100x"),
        ("不用 /code-review，用 /requesting-code-review", "code-review"),
        ("不用 /retro，写个 retrospective", "retro"),
        ("不用 /retro，看 tools/retro/a.py", "retro"),
        ("不用 /caveman，看 tools/caveman/a.py", "caveman"),
    ) if not ar._name_vetoed(n, q, ar._match_text(q))]
    ck("C26 后缀/派生/路径形态不得复活被否决的成员", not revived, f"{revived[:3]}")

    # ---- C27：中文礼貌/时序前缀不得让否定失效 ----
    lost = [q for q, n in (
        ("先别用 /retro，直接改代码", "retro"),
        ("请别用 /caveman，直接回答", "caveman"),
        ("请勿使用 /retro，直接改代码", "retro"),
        ("这里禁止使用 /caveman，直接回答", "caveman"),
        ("请停止使用 /retro，直接改代码", "retro"),
    ) if not ar._name_vetoed(n, q, ar._match_text(q))]
    ck("C27 先别/请别/请勿/禁止/停止 都必须压住点名", not lost, f"{lost[:3]}")

    killed = [q for q, n in (
        ("特别用 /retro 写个小工具", "retro"),
        ("分别用 /retro 和 /code-review", "retro"),
        ("识别 /retro 的规则", "retro"),
        ("这个服务停止 /retro 的调用", "retro"),
    ) if ar._name_vetoed(n, q, ar._match_text(q))]
    ck("C27b 普通中文词不得被否定表误杀", not killed, f"{killed[:3]}")

    # ---- C28：人格层按**成员**关闭，不连坐 ----
    off_names = ar._persona_off_members("/gf off，用 /caveman")
    ck("C28 退出 gf 不得连坐 caveman",
       set(off_names) == {"talk-like-girlfriend"}, f"{set(off_names)}")
    _cav = set(ar._persona_off_members("退出 /caveman，直接重构"))
    ck("C28d 退出 caveman 必须被识别", _cav == {"caveman"}, f"{_cav}")
    got = [x["skill"] for x in ar.build_smart_plan(
        "退出 /caveman，直接帮我重构这个认证模块", "auto").get("pipeline", [])]
    ck("C28e 退出的 caveman 不得进流水线", "caveman" not in got, f"{got}")
    got = [x["skill"] for x in ar.build_smart_plan(
        "/gf off，用 /caveman 简洁回答这个问题", "auto").get("pipeline", [])]
    ck("C28b 关掉 gf 后 caveman 仍要派", "caveman" in got, f"{got}")
    got = [x["skill"] for x in ar.build_smart_plan(
        "退出 /talk-like-girlfriend，直接帮我重构这个认证模块", "auto").get("pipeline", [])]
    ck("C28c 退出的人格成员不得进流水线", "talk-like-girlfriend" not in got, f"{got}")

    # ---- C29：单点名头条不被普通副词压掉，真对比问句仍不替用户选 ----
    head_bad = [q for q, want in (
        ("这个认证模块比较复杂，用 /incremental-implementation 一步步修改",
         "incremental-implementation"),
        ("还是用 /incremental-implementation 实现这个认证模块吧",
         "incremental-implementation"),
        ("这里有类似的问题，用 /receiving-code-review 处理一下",
         "receiving-code-review"),
    ) if ar.build_smart_plan(q, "auto").get("primary_focus") != want]
    ck("C29 比较/还是/类似 不得压掉单点名头条", not head_bad, f"{head_bad[:2]}")

    cmp_bad = [q for q in (
        "code-review 跟 retro 谁更好",
        "code-review 与 retro 有什么不同",
        "compare code-review and retro",
    ) if ar.build_smart_plan(q, "auto").get("primary_focus") in ("code-review", "retro")]
    ck("C29b 成员对比问句不得替用户选中其一", not cmp_bad, f"{cmp_bad[:2]}")

    # ---- C30：找技能链路：URL 里的成员名不是能力，推荐问法不能漏出领域成员 ----
    url_bad = []
    for q in (
        "有没有能分析 https://a.co/search?q=code-review 的 skill",
        "有没有能分析 https://a.co/search?q=gh-fix-ci 的 skill",
        "有没有能分析 https://a.co/skillnet?id=1 的 skill",
        "有没有能分析 https://a.co/skill-discovery/x.py 的 skill",
        "找个能处理 https://a.co/retro?id=1 的 skill",
    ):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if "find-skills" not in got:
            url_bad.append(f"{q} 缺 find-skills -> {got}")
        elif any(s in got for s in ("code-review", "gh-fix-ci", "skillnet",
                                    "skill-discovery", "retro")):
            url_bad.append(f"{q} -> {got}")
    ck("C30 URL 里的成员名不得当能力，且必须落到 find-skills", not url_bad, f"{url_bad[:2]}")

    got = [x["skill"] for x in ar.build_smart_plan(
        "有什么比较好的能做代码评审的技能推荐吗", "auto").get("pipeline", [])]
    ck("C30b 技能推荐问法不得漏出领域成员",
       "find-skills" in got and "code-review" not in got, f"{got}")

    # ---- C31：URL 里的成员名在**任意模式**下都不是能力 ----
    url_leak = []
    for q, bad in (
        ("帮我看看 https://a.co/x?ref=code-review 这个链接打不开", "code-review"),
        ("这个页面 https://a.co/p?id=skillnet 加载不出来", "skillnet"),
        ("帮我看看 https://a.co/x?ref=retro 这个链接打不开", "retro"),
    ):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if bad in got:
            url_leak.append(f"{q} -> {got}")
    ck("C31 报链接打不开时 URL 里的成员名不得被当成能力", not url_leak, f"{url_leak[:2]}")

    # URL 掩码用的是 \x00U<k>\x00 占位符，绝不能出现在 pipeline / why / 落库摘要里。
    leak_nul = []
    for q in ("有没有能分析 https://a.co/search?q=code-review 的 skill",
              "找个能处理 https://a.co/retro?id=1 的 skill"):
        blob = repr(ar.build_smart_plan(q, "auto"))
        if "\\x00" in blob or "\x00" in blob:
            leak_nul.append(q)
    ck("C31b URL 占位符不得泄漏进 pipeline/why", not leak_nul, f"{leak_nul[:2]}")


def case_round50() -> None:
    """第 50 轮独立复核报出的 6 项：URL/路径掩码、找技能引导词、否定词边界、
    人格退出、对比语义、占位符注入。"""
    ar = _load_router()

    # ---- C32：URL 与**文件路径**里的成员名都不是本轮能力 ----
    leak = []
    for q, bad in (
        ("有没有能审代码的 skill，顺便分析 https://b.co/y?q=code-review", "code-review"),
        ("有没有能审代码并且分析 https://example.com/very/long/path/to/repo/issues/12345 的 skill",
         "code-review"),
        ("帮我看看 a/code-review/x.py 打不开", "code-review"),
        ("这个文件 tools/skillnet/README.md 加载不出来", "skillnet"),
        ("有没有能处理 src/services/auth/middleware/code-review/handler.py 的 skill",
         "code-review"),
    ):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if bad in got:
            leak.append(f"{q} -> {got}")
    ck("C32 URL/路径里的成员名不得被当成能力", not leak, f"{leak[:2]}")

    # 长 URL 也不能把 skill_mode 撑丢（`{0,40}` 窗口）
    q = "有没有能审代码并且分析 https://example.com/very/long/path/to/repo/issues/12345 的 skill"
    ck("C32b 长 URL 不破坏 find 模式判定",
       ar._skill_object_mode(q, ar._match_text(q)) == "find",
       ar._skill_object_mode(q, ar._match_text(q)))

    # ---- C33：找技能的引导词必须与成员词表同步（否则 skill_mode=find 但无人可派 → []）----
    empty = []
    for q in ("求一个能审代码的skill",
              "哪里有能做代码评审的技能",
              "推荐一个能自动分析报错日志的技能"):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if "find-skills" not in got:
            empty.append(f"{q} -> {got}")
    ck("C33 求/哪里有/推荐 必须落到 find-skills（不得空流水线）", not empty, f"{empty[:2]}")

    # ---- C34：否定词的复合词边界（两组互为约束）----
    must = []
    for q in ("就别用 /retro，直接改代码",
              "以后都别用 /retro，直接改代码",
              "这个别用 /retro，直接改代码",
              "这个任务别用 /retro，直接改代码",
              "这部分别用 /retro，直接改代码",
              "这轮全别用 /retro，直接改代码",
              "已禁止使用 /retro，直接改代码",
              "已被禁止使用 /retro，直接改代码"):
        if not ar._name_vetoed("retro", q, ar._match_text(q)):
            must.append(q)
    ck("C34 就别/都别/全别/这个别/任务别/部分别/已禁止 都必须压住", not must, f"{must[:3]}")

    must_not = []
    for q, n in (("还没停止 /code-review 的调用", "code-review"),
                 ("不能判别 /code-review 是否适用", "code-review"),
                 ("临别用 /retro 总结一下", "retro"),
                 ("分别派给 /nm-skills 处理台账", "nm-skills"),
                 ("分别用 /retro 和 /code-review", "retro")):
        if ar._name_vetoed(n, q, ar._match_text(q)):
            must_not.append(q)
    ck("C34b 没停止/判别/临别/分别 不得被否定表误杀", not must_not, f"{must_not[:3]}")

    # ---- C35：人格层 why 文案与退出说法 ----
    p = ar.build_smart_plan("/gf off，用 /caveman 简洁回答这个问题", "auto")
    whys = {x["skill"]: x["why"] for x in p.get("pipeline", [])}
    ck("C35 caveman 的 why 不得写成「退出模式」",
       "退出模式" not in (whys.get("caveman") or ""), whys.get("caveman"))

    still = []
    for q in ("退出女朋友模式，直接重构这个认证模块",
              "关闭女友模式，直接重构这个认证模块",
              "关闭洞穴人模式，直接重构这个认证模块",
              "stop caveman，直接重构这个认证模块",
              "stop girlfriend mode，直接重构这个认证模块",
              "不用 /gf，写个小函数",
              "不用洞穴人模式，写个小函数"):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if "talk-like-girlfriend" in got or "caveman" in got:
            still.append(f"{q} -> {got}")
    ck("C35b 七种人格退出说法都不得再派该人格", not still, f"{still[:2]}")

    # ---- C36：对比/选型问句不得替用户选中其一 ----
    picked = []
    for q in ("在 code-review 和 retro 里选哪个",
              "用 code-review 还是用 retro",
              "code-review 和 retro 到底有啥区别啊",
              "code-review 跟 retro 哪个适合这个项目",
              "comparison of code-review and retro",
              "difference between code-review and retro",
              "code-review versus retro, which is better",
              "有没有类似 /code-review 的工具",
              "比较 code-review 和 retro 一下",
              "code-review 跟 retro 的区别是什么"):
        pf = ar.build_smart_plan(q, "auto").get("primary_focus")
        if pf in ("code-review", "retro"):
            picked.append(f"{q} -> {pf}")
    ck("C36 对比/选型问句不得替用户选中其一", not picked, f"{picked[:2]}")

    # 反向：子串成员（requesting-/receiving-code-review）不能被数成两个成员
    ck("C36b 子串成员不得被数成两个（去重叠）",
       ar._distinct_named("用 /requesting-code-review 处理", ["code-review", "requesting-code-review"])
       == ["requesting-code-review"],
       ar._distinct_named("用 /requesting-code-review 处理", ["code-review", "requesting-code-review"]))

    # ---- C37：占位符注入不崩 + URL 里的词不否决 ----
    crashed = None
    try:
        ar.build_smart_plan("帮我\x00U0\x00写代码", "auto")
    except Exception as exc:
        crashed = f"{type(exc).__name__}: {exc}"
    ck("C37 输入自带占位符形态不得崩溃", crashed is None, f"{crashed}")

    got = [x["skill"] for x in ar.build_smart_plan(
        "帮我用 code-review 看下 https://a.co/x?err=报错", "auto").get("pipeline", [])]
    ck("C37b URL 里的『报错』不得否决 code-review", "code-review" in got, f"{got}")


def case_round51() -> None:
    """第 51 轮独立复核报出的 7 项：中英交界 URL、找技能兜底、对比语义窗口、
    去重叠一致性、否定词边界、人格别名。"""
    ar = _load_router()

    # ---- C38：中英交界的 URL 不能被 `_match_text` 撕裂 ----
    leaked = []
    q1 = "帮我看看 https://a.co/x?q=测试code-review 这个链接打不开"
    if "code-review" in [x["skill"] for x in ar.build_smart_plan(q1, "auto").get("pipeline", [])]:
        leaked.append(q1)
    ck("C38 URL 里紧跟汉字/粘连的成员名不得泄漏", not leaked, f"{leaked[:2]}")

    q2 = "帮我用 code-review 看下 https://a.co/x?err=a报错"
    got = [x["skill"] for x in ar.build_smart_plan(q2, "auto").get("pipeline", [])]
    ck("C38b URL 里的「报错」不得否决句外点名的 code-review", "code-review" in got, f"{got}")

    # ---- C39：找技能兜底必须存在，且必须尊重否决 ----
    got = [x["skill"] for x in ar.build_smart_plan(
        "帮我查一下能做代码评审的skill", "auto").get("pipeline", [])]
    ck("C39 找技能句不得空流水线（find-skills 兜底）", "find-skills" in got, f"{got}")

    q = "用 skillnet 搜一下有没有现成的技能"
    got = [x["skill"] for x in ar.build_smart_plan(q, "full").get("pipeline", [])]
    ck("C39b 兜底不得绕过否决（指名 skillnet 时不许塞 find-skills）",
       "find-skills" not in got and "skillnet" in got, f"{got}")

    # ---- C40：对比语义的窗口与英文形态 ----
    miss = [q for q in ("用 code-review 还是用 retro",
                        "比较 code-review 和 retro 一下",
                        "compare code-review and retro")
            if not ar._CMP_Q.search(q)]
    ck("C40 用X还是用Y / 比较X和Y / compare 都要算对比", not miss, f"{miss[:2]}")

    fast = [q for q in ("看下用 code-review 还是用 retro",
                        "看下比较 code-review 和 retro")
            if ar.build_smart_plan(q, "auto").get("task_tier") != "FULL_SDLC"]
    ck("C40b 对比问句必须升到完整流程（两侧都给出）", not fast, f"{fast[:2]}")

    # ---- C41：去重叠与掩码一致性 ----
    dn = ar._distinct_named("对比两次 requesting-code-review 和上次 requesting-code-review",
                            ["code-review", "requesting-code-review"])
    ck("C41 同一长名出现两次不得翻倍计数", dn == ["requesting-code-review"], f"{dn}")

    p = ar.build_smart_plan("用 /retro 审一下 tools/code-review/x.py 写个脚本", "auto")
    ck("C41b 路径里的成员名不得抢走点名头条",
       p.get("primary_focus") == "retro", p.get("primary_focus"))

    q = "查 tools/code-review/x.py 和 /retro 的差异"
    ck("C41c 路径里的成员名不得触发假升档",
       ar.build_smart_plan(q, "auto").get("task_tier") == "FAST_PATH",
       ar.build_smart_plan(q, "auto").get("task_tier"))

    # ---- C42：否定词豁免与人格别名 ----
    bad_fp = [q for q, n in (("分别给我派 /nm-skills 处理", "nm-skills"),
                             ("分别帮我调用 /code-review", "code-review"),
                             ("分别继续用 /retro", "retro"),
                             ("尚未停止使用 /code-review", "code-review"))
              if ar._name_vetoed(n, q, ar._match_text(q))]
    ck("C42 分别给我/帮我/继续、尚未停止 不得误杀", not bad_fp, f"{bad_fp[:3]}")

    bad_fn = [q for q in ("这类别用 /retro，直接改代码",
                          "发报告别用 /retro，直接改代码",
                          "这轮都停止使用 /retro，直接改代码",
                          "现在就停止使用 /retro，直接改代码")
              if not ar._name_vetoed("retro", q, ar._match_text(q))]
    ck("C42b 这类/发报告/都/就 后面接否定仍要压住", not bad_fn, f"{bad_fn[:3]}")

    still = []
    for q in ("不用女朋友语气，帮我写个小函数",
              "不要用女友模式，直接修bug",
              "不要用洞穴人模式，直接修bug"):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if "talk-like-girlfriend" in got or "caveman" in got:
            still.append(f"{q} -> {got}")
    ck("C42c 不用女朋友语气/不要用女友模式 都必须排除人格", not still, f"{still[:2]}")



def case_round52() -> None:
    """第 52 轮独立复核报出的 6 项阻塞，以及上一轮守卫的变异逃逸补丁。

    这一轮的核心教训：**行为改了不等于有判据**——C43..C48 每条都对应一处
    曾经「源码看着对、变异删掉也不红」的守卫。
    """
    ar = _load_router()

    # ---- C43：make 兜底不是免死金牌 ----
    bad = []
    for q in ("搭一个别改SKILL.md的skill", "写一个别写给agent看的文档的skill"):
        for mode in ("auto", "fast"):
            got = [x["skill"] for x in ar.build_smart_plan(q, mode).get("pipeline", [])]
            if "writing-for-agents" in got:
                bad.append(f"{q}/{mode} -> {got}")
    ck("C43 造技能兜底不得绕过否决（显式否掉时不许派回 writing-for-agents）",
       not bad, f"{bad[:2]}")

    got = [x["skill"] for x in ar.build_smart_plan(
        "帮我找一个能做代码评审的 skill，别用 skillnet", "auto").get("pipeline", [])]
    ck("C43b 用户否掉 skillnet 时找技能仍落 find-skills（否决自身不得把流水线清空）",
       "find-skills" in got, f"{got}")

    got = [x["skill"] for x in ar.build_smart_plan(
        "帮我找一个能做代码评审的 skill，别用 find-skills", "auto").get("pipeline", [])]
    ck("C43c 兜底不得绕过按名否决（别用 find-skills 时不塞 find-skills）",
       "find-skills" not in got, f"{got}")

    # ---- C44：_STYLE_ONLY 的窗口靠压扁占位符解决，不能靠放宽窗口 ----
    slow = [q for q in ("看下这段代码，按最简单的方式做",
                        "看下这段代码，按照最简方案来做",
                        "查下日志报错，按最简单的方式做")
            if ar.build_smart_plan(q, "auto").get("task_tier") != "FAST_PATH"]
    ck("C44 正常风格限定句（7~10 字修饰）不得假升档", not slow, f"{slow[:2]}")

    ck("C44b 占位符在定长窗口判定前压成单字符",
       ar._squash_ph("\x00U12\x00") == "\x01", repr(ar._squash_ph("\x00U12\x00")))

    # 压扁是**必要**的：不压扁时 4 字符占位符把「测」挤出 6 字窗口，
    # `用 <URL> 测一下` 被判成纯风格限定（真活被吞）。
    ck("C44c 压扁后「用 <占位符> 测一下」不得被判成纯风格限定",
       ar._NOT_A_TASK.match(ar._squash_ph("用 \x01 测一下")) is None,
       "squashed=%r" % (ar._NOT_A_TASK.match(ar._squash_ph("用 \x01 测一下")),))

    # ---- C45：_clause_lost_member 的整句基准必须吃掩码文本 ----
    bad = []
    for q in ("查 tools/systematic-debugging/x.py 用 /retro，再继续用 /retro",
              "查一下 https://a.co/x?q=systematic-debugging 用 /retro，再继续用 /retro",
              "查一下 /retro，和 tools/systematic-debugging/x.py"):
        p = ar.build_smart_plan(q, "auto")
        if p.get("task_tier") != "FAST_PATH":
            bad.append(f"{q} -> {p.get('task_tier')}")
    ck("C45 路径/URL 里的成员名不得让「丢掉成员」判定恒成立", not bad, f"{bad[:2]}")

    # ---- C46：_CMP_Q 与 _name_vetoed 的掩码一致性 ----
    p = ar.build_smart_plan("用 /incremental-implementation 实现 https://a.co/compare/v1", "auto")
    ck("C46 URL 里的 compare 不得压掉唯一点名头条",
       p.get("primary_focus") == "incremental-implementation", p.get("primary_focus"))

    got = [x["skill"] for x in ar.build_smart_plan(
        "帮我审一下这段代码 https://a.co/x?q=不用/code-review", "auto").get("pipeline", [])]
    ck("C46b URL 参数里的『不用 X』不得否决句内的同一个成员", "code-review" in got, f"{got}")

    # ---- C47：分别 / 停止 的误杀与真否决 ----
    bad = [f"{q}/{n}" for q, n in (("分别 /retro 和 /code-review", "retro"),
                                   ("分别 code-review 和 retro", "code-review"),
                                   ("不要停止使用 /code-review", "code-review"),
                                   ("不能停止使用 /code-review", "code-review"),
                                   ("尚未停止使用 /code-review", "code-review"))
           if ar._name_vetoed(n, q, ar._match_text(q))]
    ck("C47 分别直连名字、不要/不能停止使用 都不得误杀", not bad, f"{bad[:2]}")

    still = [f"{q}/{n}" for q, n in (("这部分别用 /retro", "retro"),
                                     ("都停止使用 /retro", "retro"),
                                     ("现在就停止使用 /code-review", "code-review"))
             if not ar._name_vetoed(n, q, ar._match_text(q))]
    ck("C47b 真否决仍要压住（这部分别用 / 都停止 / 现在就停止）", not still, f"{still[:2]}")

    # ---- C48：_distinct_named 的左边界与全量 span 登记 ----
    names = [m[0] for m in ar.get_all_members()]
    dn = ar._distinct_named("xcode-review 和 /retro", names)
    ck("C48 粘连的成员名（xcode-review）不得算第二个成员", dn == ["retro"], f"{dn}")

    # 长名出现两次、短名只作为它的子串出现：内层 `break` 只登记第一处时，
    # 第二处里的 `code-review` 会被数成第二个成员。
    dn = ar._distinct_named("requesting-code-review 和 requesting-code-review",
                            ["code-review", "requesting-code-review"])
    ck("C48b 同一长名出现两次必须登记全部 span（子串名不得被数成第二个）",
       dn == ["requesting-code-review"], f"{dn}")

    # ---- C40c：`different` 不能是裸词（会把「实现一个 different 功能」当对比） ----
    ck("C40c `different` 必须带比较对象才算对比",
       (not ar._CMP_Q.search("用 /incremental-implementation 实现一个 different 功能"))
       and bool(ar._CMP_Q.search("difference between code-review and retro")),
       "bare=%r ctx=%r" % (ar._CMP_Q.search("实现一个 different 功能"),
                           ar._CMP_Q.search("difference between a and b")))

    # ---- C42d：人格退出的别名全覆盖 ----
    still = []
    for q in ("不用 girlfriend mode，直接重构这个认证模块",
              "别再当我女朋友了，直接重构这个认证模块",
              "不用极简模式，直接重构这个认证模块"):
        got = [x["skill"] for x in ar.build_smart_plan(q, "auto").get("pipeline", [])]
        if "talk-like-girlfriend" in got or "caveman" in got:
            still.append(f"{q} -> {got}")
    ck("C42d girlfriend mode / 别再当女朋友 / 极简模式 都必须排除人格", not still, f"{still[:2]}")

    # ---- C49：Windows 反斜杠路径里的成员名不是能力 ----
    got = [x["skill"] for x in ar.build_smart_plan(
        "有没有能处理 src\\code-review\\x.py 的 skill", "auto").get("pipeline", [])]
    ck("C49 Windows 反斜杠路径里的成员名不得当成能力",
       "code-review" not in got and "find-skills" in got, f"{got}")

    # ---- C43d：FULL 档的 find 兜底同样不得绕过按名否决 ----
    got = [x["skill"] for x in ar.build_smart_plan(
        "帮我找一个能做代码评审的 skill，别用 find-skills，再帮我重构这个模块",
        "auto").get("pipeline", [])]
    ck("C43d FULL 档 find 兜底也不得绕过按名否决", "find-skills" not in got, f"{got}")

    # ---- C46c：URL 里的对比词不得让双点名句假升档 ----
    q = "看 /retro 和 /code-review https://a.co/compare/v1"
    ck("C46c URL 里的对比词不得让双点名句假升档",
       ar.build_smart_plan(q, "auto").get("task_tier") == "FAST_PATH",
       ar.build_smart_plan(q, "auto").get("task_tier"))

    # ---- C50：文件名与邮箱里的成员名不是第二个成员 ----
    dn = ar._distinct_named("对比 code-review.py 和 /retro", names)
    ck("C50 文件名里的成员名不算第二个成员", dn == ["retro"], f"{dn}")

    dn = ar._distinct_named("发到 user@retro 和 /code-review", names)
    ck("C50b 邮箱里的成员名不算第二个成员", dn == ["code-review"], f"{dn}")

    # ---- C51：URL 后紧跟的中文不能被吞进占位符 ----
    got = [x["skill"] for x in ar.build_smart_plan(
        "看看https://a.co/x报错了怎么修", "auto").get("pipeline", [])]
    ck("C51 URL 后紧连的中文不得被吞成空流水线", "systematic-debugging" in got, f"{got}")

    ck("C51b 只有全中文尾巴才回吐（含 ASCII 的查询参数仍整体掩码）",
       ar._mask_urls("https://a.co/x?q=测试code-review")[0].count("code-review") == 0,
       repr(ar._mask_urls("https://a.co/x?q=测试code-review")[0]))

    # ---- C52：否定 skillnet 之后，找技能必须落到 find-skills（agy 第 53 轮问题 1）----
    for _q in ("帮我找一个能做代码评审的 skill，不需要用 skillnet",
               "帮我找一个能做代码评审的 skill，别用 skillnet 搜",
               "帮我找一个能做代码评审的 skill，别再用 skillnet",
               "帮我找一个能做代码评审的 skill，不要让 skillnet 找",
               "帮我找一个能做代码评审的 skill，别去用 skillnet"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C52 否定了 skillnet 仍要落 find-skills: " + _q[-14:],
           "find-skills" in _g and "skillnet" not in _g, f"{_g}")

    # ---- C53：「X + 停止使用」是继续用，不得误杀被点的成员（agy 第 53 轮问题 2）----
    for _q in ("不用停止使用 /code-review", "不需要停止使用 /code-review",
               "没必要停止使用 /code-review", "别再停止使用 /code-review",
               "不应该停止使用 /code-review"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C53 " + _q, "code-review" in _g, f"{_g}")

    # ---- C54：纯风格限定 vs 真有第二件事（agy 第 53 轮问题 3）----
    _p = ar.build_smart_plan("看下这段代码，按最简单的方式做", "auto")
    ck("C54 裸「做」仍是纯风格限定（不得假升档）",
       _p["task_tier"] == "FAST_PATH", f"{_p['task_tier']}")
    for _q, _must in (("看下这段代码，用 /retro", "retro"),
                      ("看下这段代码，用 /wizard", "wizard"),
                      ("看下这段代码，用最简单的方式写单测", "test-driven-development")):
        _p = ar.build_smart_plan(_q, "auto")
        _g = [x["skill"] for x in _p.get("pipeline", [])]
        ck("C54 " + _q, _p["task_tier"] != "FAST_PATH" and _must in _g and "code-review" in _g,
           f"{_p['task_tier']} {_g}")

    # ---- C55：URL 里的 then 不得拆成两件事、URL 路径里的中文不得触发人格退出 ----
    _a = [x["skill"] for x in ar.build_smart_plan("帮我审一下这段代码，有报错风险吗", "full")["pipeline"]]
    _b = [x["skill"] for x in ar.build_smart_plan(
        "帮我审一下这段代码 https://a.co/then/v1，有报错风险吗", "full")["pipeline"]]
    ck("C55 URL 里的并列词不得把单件事拆成两件", _a == _b, f"{_a} vs {_b}")
    _g = [x["skill"] for x in ar.build_smart_plan(
        "用 /talk-like-girlfriend 看下 https://a.co/退出女友", "auto").get("pipeline", [])]
    ck("C55b URL 路径里的中文不得触发人格退出", "talk-like-girlfriend" in _g, f"{_g}")

    # ---- C57：斜杠形态指名 skillnet 时不得再带出 find-skills（变异 M6）----
    _g = [x["skill"] for x in ar.build_smart_plan(
        "让 /skillnet 上有没有代码评审技能", "auto").get("pipeline", [])]
    ck("C57 `/skillnet` 指名后不得再派 find-skills",
       "skillnet" in _g and "find-skills" not in _g, f"{_g}")

    # ---- C58：「不用 / 别使用 skillnet」也是否定（后顾曾检查错位置）----
    for _q in ("帮我找一个能做代码评审的 skill，不用 skillnet",
               "帮我找一个能做代码评审的 skill，不用 /skillnet",
               "帮我找一个能做代码评审的 skill，别使用 skillnet"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C58 " + _q[-12:], "find-skills" in _g and "skillnet" not in _g, f"{_g}")

    # ---- C59：URL 后接的汉语句子（带句法助词 / 查询串里接着写）都要回到正文 ----
    for _q, _must in (("用 https://a.co/x?id=1做个ppt", "ppt-skill"),
                      ("有没有能分析https://a.co/x?id=1的skill", "find-skills"),
                      ("看下 https://a.co/x?id=1为什么报错?", "systematic-debugging"),
                      ("看看 https://a.co/x?id=1报错了怎么修", "systematic-debugging")):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C59 " + _q[-14:], _must in _g, f"{_g}")

    # ---- C60：中文路径段本身留掩码 / 后续路径段与查询串不得被当正文 ----
    _g = [x["skill"] for x in ar.build_smart_plan(
        "帮我看看 https://a.co/中文/code-review 这个链接打不开", "auto").get("pipeline", [])]
    ck("C60 中文路径里的成员名不得泄漏", "code-review" not in _g, f"{_g}")
    _p = ar.build_smart_plan("用 /talk-like-girlfriend 看下 https://a.co/项目/退出女友?a=1", "auto")
    _g = [x["skill"] for x in _p.get("pipeline", [])]
    ck("C60b URL 里后段的路径/查询不得触发人格退出",
       "talk-like-girlfriend" in _g and _p.get("persona_off") is not True,
       f"{_g} persona_off={_p.get('persona_off')}")

    # ---- C61：英文词界（client/click 不是 cli；/100x-solo 不是 100x）----
    for _q, _bad in (("client 报错怎么修", "cli-creator"),
                     ("click 按钮没反应", "cli-creator")):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C61 " + _q, _bad not in _g, f"{_g}")
    _g = [x["skill"] for x in ar.build_smart_plan("用 /100x-solo 写个工具函数", "auto").get("pipeline", [])]
    ck("C61c 点 /100x-solo 不得连带 100x", "100x" not in _g and "100x-solo" in _g, f"{_g}")

    # ---- C62：档位判定与 persona_off 必须吃掩码（URL 不计字数）----
    _a = ar.build_smart_plan("看下这个", "auto")["task_tier"]
    _b = ar.build_smart_plan("看下 https://a.co/重构", "auto")["task_tier"]
    ck("C62 URL 文本不得把短指令抬成完整流程", _a == _b, f"{_a} vs {_b}")

    # ---- C63：非 ASCII 文件路径要整段掩码 ----
    for _q in ("用 /code-review 看下 src\\报错\\a.txt", "用 /code-review 看下 src/报错/a.txt"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C63 " + _q[-14:], "code-review" in _g and "systematic-debugging" not in _g, f"{_g}")

    # ---- C64：「不要再停止 / 不用再停止」是继续用 ----
    for _q in ("不要再停止使用 /code-review", "不用再停止使用 /code-review"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C64 " + _q, "code-review" in _g, f"{_g}")

    # ---- C65：风格限定里的「审/查」是真活（动词+宾语守卫要覆盖它们）----
    for _q, _must in (("看下这段代码，用最简单的方式审安全", "security-best-practices"),
                      ("看下这段代码，用最简单的方式查资料", "research")):
        _p = ar.build_smart_plan(_q, "auto")
        _g = [x["skill"] for x in _p.get("pipeline", [])]
        ck("C65 " + _q[-10:], _p["task_tier"] != "FAST_PATH" and _must in _g and "code-review" in _g,
           f"{_p['task_tier']} {_g}")

    # ---- C66/C67：显式「不想做」不得反向派该成员（对照句必须仍然派）----
    _g = [x["skill"] for x in ar.build_smart_plan("不想写单元测试，直接改代码", "auto").get("pipeline", [])]
    ck("C66 「不想写单元测试」不得派 TDD", "test-driven-development" not in _g, f"{_g}")
    _g = [x["skill"] for x in ar.build_smart_plan("修一下单元测试", "auto").get("pipeline", [])]
    ck("C66b 对照：修单元测试仍要派 TDD", "test-driven-development" in _g, f"{_g}")
    _g = [x["skill"] for x in ar.build_smart_plan("不想头脑风暴，直接改代码", "auto").get("pipeline", [])]
    ck("C67 「不想头脑风暴」不得派 brainstorming", "brainstorming" not in _g, f"{_g}")
    _g = [x["skill"] for x in ar.build_smart_plan("帮我做头脑风暴", "auto").get("pipeline", [])]
    ck("C67b 对照：主动要求头脑风暴仍要派", "brainstorming" in _g, f"{_g}")

    # ---- C68/C69：界面/退出码类排障要命中；但裸「没反应」不得把非软件对象判成排障 ----
    for _q in ("click 按钮没反应", "exit code 1 怎么修"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C68 " + _q, "systematic-debugging" in _g, f"{_g}")
    _g = [x["skill"] for x in ar.build_smart_plan("蓝牙耳机连上没反应", "auto").get("pipeline", [])]
    ck("C69 裸「没反应」不得把非软件对象判成排障", "systematic-debugging" not in _g, f"{_g}")

    # ---- C70：`status code` 不是「写代码」；`跑pytest报错` 归排障 ----
    _g = [x["skill"] for x in ar.build_smart_plan("status code 502 怎么排查", "auto").get("pipeline", [])]
    ck("C70 status code 不得派 ponytail", "ponytail" not in _g and "systematic-debugging" in _g, f"{_g}")
    _g = [x["skill"] for x in ar.build_smart_plan("跑pytest报错怎么修", "auto").get("pipeline", [])]
    ck("C70b 跑pytest报错归排障", "systematic-debugging" in _g and "test-driven-development" not in _g, f"{_g}")
    _g = [x["skill"] for x in ar.build_smart_plan("不想跑单元测试", "auto").get("pipeline", [])]
    ck("C70c 「不想跑单元测试」不得派 TDD", "test-driven-development" not in _g, f"{_g}")

    # ---- C71：查询串里的中文是参数值时不得回吐（否则「报错」去否决点名成员）----
    for _q in ("帮我用 code-review 看下 https://a.co/x?err=严重报错",
               "帮我用 code-review 看下 https://a.co/x?err=为什么报错",
               "帮我用 code-review 看下 https://a.co/x?err=a报错"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C71 " + _q[-16:], "code-review" in _g and "systematic-debugging" not in _g, f"{_g}")
    _p = ar.build_smart_plan("用 /talk-like-girlfriend 看下 https://a.co/x?action=退出女友", "auto")
    _g = [x["skill"] for x in _p.get("pipeline", [])]
    ck("C71b 参数值里的退出词不得触发人格退出",
       "talk-like-girlfriend" in _g and _p.get("persona_off") is not True, f"{_g}")

    # ---- C72：URL/路径首段的中文 + 数字/字母不是正文 ----
    for _q in ("用 /talk-like-girlfriend 看下 https://a.co/退出女友1",
               "帮我用 /code-review 看下 https://a.co/报错v2"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C72 " + _q[-14:], not ("systematic-debugging" in _g and "code-review" not in _g), f"{_g}")

    # ---- C73：短前缀 URL 与 2 段中文路径 ----
    for _q, _must in (("用 ftp://x做个ppt", "ppt-skill"), ("用 www.t.c做个ppt", "ppt-skill")):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C73 " + _q, _must in _g, f"{_g}")
    for _q in ("用 /code-review 看下 报错/a.txt", "用 /code-review 看下 /报错/a.txt",
               "用 /code-review 看下 src\\中文目录\\报错"):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C73b " + _q[-14:], "code-review" in _g and "systematic-debugging" not in _g, f"{_g}")

    # ---- C56：URL 后紧连的中文（路径段 / 查询串）仍要回到正文（agy 第 53 轮问题 5）----
    for _q, _must in (("有没有能分析https://a.co/x的skill", "find-skills"),
                      ("用 https://a.co/x做个ppt", "ppt-skill"),
                      ("看下 https://a.co/x为什么报错?", "systematic-debugging"),
                      ("看看 https://a.co/x?id=1报错了怎么修", "systematic-debugging")):
        _g = [x["skill"] for x in ar.build_smart_plan(_q, "auto").get("pipeline", [])]
        ck("C56 " + _q, _must in _g, f"{_g}")


def main() -> int:
    print("=" * 66)
    print("回归：成员「按名字可调用」契约（寻址 → SKILL.md → frontmatter → 路由可达）")
    print("=" * 66)
    print("[甲] 真实成员")
    case_members()
    print("[乙] 负向对照（证明判定不是空转）")
    case_negative_controls()
    print("[丙] 第 49 轮独立复核回归（否决/边界/人格/头条/找技能）")
    case_round49()
    print("[丁] 第 50 轮独立复核回归（掩码/引导词/否定边界/人格/对比/注入）")
    case_round50()
    print("[戊] 第 51 轮独立复核回归（撕裂URL/找技能兜底/对比窗口/去重叠/否定边界/人格别名）")
    case_round51()
    print("[己] 第 52 轮独立复核回归（make兜底否决/风格窗口/掩码一致性/分别停止/去重叠span）")
    case_round52()
    print("-" * 66)
    if FAIL:
        print(f"结果：{PASS} 通过 / {FAIL} 失败")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    if SKIPS:
        print(f"结果：{PASS}/{PASS} 通过，另有 {len(SKIPS)} 项前置条件缺失、判据未执行")
        for s in SKIPS:
            print(f"  [SKIP] {s}")
        if "--allow-skip" in sys.argv:
            print("[WARN] --allow-skip：跳过项按放行处理")
            return 0
        print(f"NOT PASS: {len(SKIPS)} 项判据未执行"
              f"（确认本机确实无法满足可加 --allow-skip）")
        return 3
    print(f"结果：{PASS}/{PASS} ALL PASS")
    return 0


if __name__ == "__main__":
    import config_manager
    import db_sync
    with _SANDBOX, config_manager.read_only_config():
        try:
            sys.exit(main())
        finally:
            db_sync.close_db_pool()
