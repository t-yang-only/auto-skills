#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""回归：调用账本（.evolution/stats/skill-usage-<host>.jsonl）的隔离链。

为什么要有这一套
----------------
账本落在 `.evolution/`，会随私有库推到 GitHub 并在多端共享。任何一次回归若把
探针路由写进真实账本，代价不是「多一行」而是「跨端共享的统计被污染 + 触发一次
真实推送」。`skill_usage.stats_dir()` 已有四级隔离优先级，但**没有任何判据**锁住
它——谁改坏了、谁新写了个不隔离的探针，都不会有东西报错。

因此这里锁两件事：
  甲（行为）四级优先级各自生效，且默认落点没被改坏；
  乙（静态）任何会真跑 `auto_router.py` / `nm_register.py` / `wizard_setup.py`
     的回归套件，必须带上至少一个隔离记号。

乙段是「守卫的守卫」：它不跑那些套件（跑一次要几分钟且互相耦合），只按源码形状
判定。调用目标仍按字面量匹配，拼接生成的名字可能漏报，注释也可能命中；
隔离记号须有对应的语法结构。静态检查不证明执行顺序、条件分支或实际隔离目录，
因此另有 L11 负向对照，运行时仍须用独立的目录和环境。

用法：python scripts/_test_ledger_isolation.py
退出码：0 全过；1 有用例失败。
"""
from __future__ import annotations

import ast
import importlib.util
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

PASS = 0
FAIL = 0
FAILS: list[str] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        FAILS.append(f"{name} :: {detail}")
        print(f"  [FAIL] {name}  {detail}")


def _load_skill_usage():
    """直接按路径载入，避免依赖 cwd 与 sys.path 顺序。"""
    spec = importlib.util.spec_from_file_location("skill_usage_uut", HERE / "skill_usage.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader, "无法载入 skill_usage.py"
    spec.loader.exec_module(mod)
    return mod


_VARS = (
    "AUTO_SKILLS_STATS_DIR",
    "AUTO_SKILLS_REGISTRY_DIR",
    "AUTO_SKILLS_JOURNAL_DIR",
    "AUTO_SKILLS_DB_ISOLATE",
)


def _clean_env() -> dict:
    return {k: os.environ.pop(k, None) for k in _VARS}


def _restore(saved: dict) -> None:
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


# --------------------------------------------------------------------------
# 甲：行为段
# --------------------------------------------------------------------------

def case_behavior() -> None:
    su = _load_skill_usage()
    real = (ROOT / ".evolution" / "stats").resolve()

    saved = _clean_env()
    try:
        # L1 基线：都没设时落真实目录（说明默认没被改坏）
        got = su.stats_dir().resolve()
        ck("L1 无隔离变量时落真实账本目录", got == real, f"got={got} want={real}")

        # L2 STATS_DIR 最高优先
        tmp = Path(tempfile.gettempdir()).resolve() / "_ledger_L2"
        os.environ["AUTO_SKILLS_STATS_DIR"] = str(tmp)
        ck("L2 STATS_DIR 生效", su.stats_dir() == tmp.resolve(), f"got={su.stats_dir()}")

        # L7 四个全设时仍以 STATS_DIR 为准
        os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(tmp / "reg")
        os.environ["AUTO_SKILLS_JOURNAL_DIR"] = str(tmp / "jrn")
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(tmp / "db" / "iso.db")
        ck("L7 四变量同设 → STATS_DIR 优先", su.stats_dir() == tmp.resolve(), f"got={su.stats_dir()}")
        os.environ.pop("AUTO_SKILLS_STATS_DIR", None)

        # L3 REGISTRY_DIR 次之（登记库隔离必须连带账本，否则 _test_registry 会写真实账本）
        got = su.stats_dir()
        ck("L3 只设 REGISTRY_DIR → 跟随其 stats/",
           got == (tmp / "reg" / "stats").resolve(), f"got={got}")

        # L8 REGISTRY + JOURNAL 同设 → REGISTRY 优先
        os.environ.pop("AUTO_SKILLS_REGISTRY_DIR", None)
        got = su.stats_dir()
        ck("L8 只设 JOURNAL_DIR → 跟随其 stats/",
           got == (tmp / "jrn" / "stats").resolve(), f"got={got}")
        os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(tmp / "reg")
        ck("L8b REGISTRY+JOURNAL 同设 → REGISTRY 优先",
           su.stats_dir() == (tmp / "reg" / "stats").resolve(), f"got={su.stats_dir()}")
        os.environ.pop("AUTO_SKILLS_REGISTRY_DIR", None)
        os.environ.pop("AUTO_SKILLS_JOURNAL_DIR", None)

        # L5 DB_ISOLATE 是绝对路径 → 取其父目录的 stats/
        got = su.stats_dir()
        ck("L5 DB_ISOLATE(绝对路径) → 父目录/stats",
           got == Path(str(tmp / "db")) / "stats", f"got={got}")

        # L6 非绝对路径必须**不被照收**：历史上有人写 "1"，照收会在 cwd 造 <cwd>/stats
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = "1"
        got = su.stats_dir().resolve()
        ck("L6 DB_ISOLATE 非绝对路径被忽略（不落到 cwd/stats）",
           got == real, f"got={got} want={real}")
        ck("L6b 且不得在 cwd 造出 stats/", not (Path.cwd() / "stats").exists(),
           f"{(Path.cwd() / 'stats')} 存在")

        # L9 空白字符串等同未设
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = "   "
        ck("L9 空白值等同未设", su.stats_dir().resolve() == real, f"got={su.stats_dir()}")
        os.environ.pop("AUTO_SKILLS_DB_ISOLATE", None)

        # L10a 目录变量支持 `~/` 与相对路径（与 project_registry/op_journal 一致）：
        # 必须**真的生效**，不许静默回落真实账本——那会把「调用方要求的隔离」变成污染。
        for var, label in (("AUTO_SKILLS_STATS_DIR", "STATS_DIR"),
                           ("AUTO_SKILLS_REGISTRY_DIR", "REGISTRY_DIR"),
                           ("AUTO_SKILLS_JOURNAL_DIR", "JOURNAL_DIR")):
            _clean_env()
            os.environ[var] = "relative/nope"
            got = su.stats_dir()
            # 精确断言到「cwd/relative/nope(/stats)」：弱断言（is_absolute + 含 relative）
            # 在 cwd 本身含 "relative" 时会被静默回落真实账本蒙混过关（agy 第 48 轮 2.5）。
            _base = (Path.cwd() / "relative" / "nope").resolve()
            want = _base if label == "STATS_DIR" else _base / "stats"
            ck(f"L10a {label} 的相对路径必须生效（解析成 cwd 下的绝对路径）",
               got == want, f"got={got} want={want}")
        _clean_env()
        os.environ["AUTO_SKILLS_STATS_DIR"] = "~/__ledger_tilde_probe__"
        got = su.stats_dir()
        ck("L10a2 目录变量支持 ~/（展开成用户主目录）",
           "__ledger_tilde_probe__" in str(got) and "~" not in str(got), f"got={got}")
        _clean_env()
        ck("L10a3 上述探针都不得在 cwd 留下目录（stats_dir 只算路径不建目录）",
           not (Path.cwd() / "relative").exists(), f"{(Path.cwd() / 'relative')} 存在")

        # L12 stats_file 与 stats_dir 同源、形状可辨
        os.environ["AUTO_SKILLS_STATS_DIR"] = str(tmp)
        sf = su.stats_file()
        ck("L12 stats_file 落在 stats_dir 内且为 skill-usage-*.jsonl",
           sf.parent == tmp.resolve() and sf.name.startswith("skill-usage-") and sf.suffix == ".jsonl",
           f"got={sf}")
        os.environ.pop("AUTO_SKILLS_STATS_DIR", None)
    finally:
        _clean_env()
        _restore(saved)


# --------------------------------------------------------------------------
# 乙：静态段（谁会真跑路由/认领，就必须带隔离记号）
# --------------------------------------------------------------------------

# 判据按「是否碰账本」而不是「是否出现某个子命令字面量」。靠子命令猜测必然漏
# （agy 第 45 轮复核实证）：
#   · auto_router.py 不带子命令 = 默认走路由（build_smart_plan + maybe_auto_sync）
#   · auto_router.py claim/done/board… 转发给 nm_register，同样记账
#   · nm_register.py 的 claim 成功、done 两处会 _bump_skill_usage → record_invocation；
#     board/gc/whoami/log/renew/check-file/release 与失败的 claim 不写该账本
#   · `import auto_router; build_smart_plan(...)` 连 ".py" 都不出现
#   · 还有直接调 `skill_usage.record_route/record_invocation` 的写法（不经过任何脚本名）
# 因此「提及即需隔离」才是正确口径；只读/仅注释用法用 ALLOW 逐条豁免（须给可核查理由）。
SPAWN_HINTS = (
    "auto_router.py",
    "nm_register.py",
    "wizard_setup.py",
    "tool_onboarder.py",
    # 模块名形态（`import auto_router` / `_su.maybe_auto_sync`）
    "auto_router",
    "nm_register",
    "tool_onboarder",
    "wizard_setup",
    # 直接写账本的函数用下面的正则（SPAWN_PATTERNS）判，不在这里加 `skill_usage`
    # 这种过宽的模块名——变异 M47-5 证实它冗余（写明只读导入会被它误拦），
    # 而 getattr/别名/函数引用三种绕过由 `record_route` / `record_invocation` 两条正则全覆盖。
)
# 与 SPAWN_HINTS 并联的正则记号（\b 之后不许紧跟 `_router` 这类后缀）
SPAWN_PATTERNS = (
    r"\brecord_route\b(?!_router)",
    r"\brecord_invocation\b",
)
ISO_TOKENS = (
    *_VARS,
    "isolate_journal",
    "isolate_registry",
    "isolate_database",
    "isolate_stats",
    "isolate_coordination",
)
SELF = "_test_ledger_isolation.py"

# 提到这些脚本但**确实不写账本**的套件。每条都必须带可核查的理由：
# 判定标准是「该套件走的路径在记账点之前就 return 了，或只调只读 API」。
# 白名单会被 L10c 反向扫描：文件里不再出现目标脚本时，这条豁免必须删掉（防腐）。
ALLOW: dict[str, str] = {
    "_test_aoci_cognition.py": (
        "只跑 `auto_router.py aoci …`；aoci 子命令在 main() 的 aoci 分支里 dispatch 后"
        "直接 return/exit，早于同函数里的 build_smart_plan 与 maybe_auto_sync"
    ),
    "_test_untrusted_text.py": (
        "只在字符串样本里出现 `auto_router.py:224` 这个说明位置，从不执行该脚本"
    ),
    "_test_check_surface.py": (
        "只在模块 docstring 里列举「同一件事的三处」时提到 wizard_setup/tool_onboarder，不执行"
    ),

    "_test_silent_failures.py": (
        "只在 docstring 里说明 nm_register 锁释放失败会静默，不执行该脚本"
    ),
    "_test_discovery_fallback.py": (
        "全部提及都在注释与文档样例字符串里（判据是检查文档有没有写出纳管命令"
        "`python scripts/auto_router.py install-skill`）；本文件只 import "
        "json/pathlib/re/shutil/sys/tempfile/time/unicodedata，既不 import auto_router、"
        "也不导入 subprocess，不会写入真实调用账本"
    ),
}


def _mentions(text: str) -> bool:
    """该文本是否提到任一「会写账本」的脚本/模块/函数。"""
    if any(h in text for h in SPAWN_HINTS):
        return True
    return any(re.search(p, text) for p in SPAWN_PATTERNS)


def _has_isolation(text: str) -> bool:
    """找出助手调用或环境设置语法，拒绝只在注释、导入和读取中出现的记号。"""
    if not any(t in text for t in ISO_TOKENS):
        return False
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return False

    def key(node):
        return isinstance(node, ast.Constant) and node.value in _VARS

    helpers = set(ISO_TOKENS).difference(_VARS)
    key_groups = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Tuple, ast.List)):
            if any(key(item) for item in node.value.elts):
                key_groups.update(t.id for t in node.targets if isinstance(t, ast.Name))
        if isinstance(node, ast.ImportFrom) and node.module == "_test_isolation":
            helpers.update(item.asname for item in node.names if item.name in helpers and item.asname)

    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) and key(node.slice):
            return True
        if isinstance(node, ast.Dict) and any(key(item) for item in node.keys):
            return True
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if name in helpers:
            return True
        if name in ("dict", "update") and any(kw.arg in _VARS for kw in node.keywords):
            return True
        if name == "setdefault" and len(node.args) >= 2 and key(node.args[0]):
            return True
        # 部署夹具统一用 dict.fromkeys(keys, 临时目录) 设置多项环境变量。
        if (name == "fromkeys" and len(node.args) >= 2 and isinstance(node.args[0], ast.Name)
                and node.args[0].id in key_groups):
            return True
    return False


def _scan_violations(text_of: dict, allow: dict | None = None) -> tuple[list[str], list[str], list[str]]:
    """返回 (违规文件, 已隔离/已豁免的文件, 已失效的白名单条目)。

    allow 参数供负向对照注入假白名单；默认用模块级 ALLOW。
    """
    allow = ALLOW if allow is None else allow
    bad: list[str] = []
    ok: list[str] = []
    _pat = [re.compile(p) for p in SPAWN_PATTERNS]
    for name, text in text_of.items():
        if name == SELF:
            continue
        hits = [h for h in SPAWN_HINTS if h in text]
        hits += [p.pattern for p in _pat if p.search(text)]
        if not hits:
            continue
        if _has_isolation(text):
            ok.append(name)
        elif name in allow:
            ok.append(f"{name}[豁免]")
        else:
            bad.append(f"{name}({','.join(hits)})")
    # 失效＝文件已不存在、或不再提目标（豁免无对象）、或已自己带上隔离记号（豁免多余）
    stale = [n for n in allow
             if n not in text_of
             or not _mentions(text_of.get(n, ""))
             or _has_isolation(text_of.get(n, ""))]
    return bad, ok, stale


def case_static() -> None:
    files = sorted(p.name for p in HERE.glob("_test_*.py"))
    text_of = {n: (HERE / n).read_text(encoding="utf-8", errors="replace") for n in files}

    bad, ok, stale = _scan_violations(text_of)
    ck("L10 碰这四个脚本的套件都带隔离记号或显式豁免",
       not bad, f"未隔离: {bad}")
    print(f"         已隔离/已豁免: {ok or '（无）'}")
    ck("L10b 每条豁免都写明了可核查理由（不得只写「豁免」）",
       all(len(reason.strip()) >= 20 for reason in ALLOW.values()),
       f"过短: {[k for k, v in ALLOW.items() if len(v.strip()) < 20]}")
    ck("L10c 白名单无失效条目（文件不再提及目标脚本、或已自带隔离记号，都须删该条）",
       not stale, f"失效: {stale}")

    # ---- L11 负向对照：证明这条静态判定不是空转，且三种「看起来像只读」的形状都抓得住 ----
    fake = {
        # ① 显式 route 子命令
        "_test_fake_bad.py": 'subprocess.run([sys.executable, "scripts/auto_router.py", "route"])',
        # ② 已隔离
        "_test_fake_good.py": ('os.environ["AUTO_SKILLS_STATS_DIR"] = tmp\n'
                               'subprocess.run([sys.executable, "scripts/auto_router.py", "route"])'),
        # ③ 完全不碰这些脚本
        "_test_fake_irrelevant.py": 'subprocess.run(["git", "status"])',
        # ④ 不带子命令的 CLI（默认就走路由 → 写账本；agy 第 45 轮实证）
        "_test_fake_noargs.py": 'subprocess.run([sys.executable, "scripts/auto_router.py", "帮我修bug"])',
        # ⑤ nm_register 的 claim/done（不出现 route 字面量，但 record_invocation 写同一账本）
        "_test_fake_claim.py": 'subprocess.run([sys.executable, "scripts/nm_register.py", "claim"])',
        # ⑥ 模块名形态：连 ".py" 都不出现
        "_test_fake_module.py": 'import auto_router\nplan = auto_router.build_smart_plan(q)\n',
    }
    bad2, ok2, stale2 = _scan_violations(fake)
    ck("L11 负向对照：未隔离的 route 调用必被抓",
       len(bad2) >= 1 and bad2[0].startswith("_test_fake_bad.py("), f"got={bad2}")
    ck("L11b 负向对照：已隔离样本放行", ok2 == ["_test_fake_good.py"], f"got={ok2}")
    ck("L11c 负向对照：不碰这些脚本的样本不误报",
       not any("irrelevant" in x for x in bad2 + ok2), f"bad={bad2} ok={ok2}")
    ck("L11c2 负向对照：不带子命令的 CLI 也必被抓（默认即路由）",
       any(x.startswith("_test_fake_noargs.py") for x in bad2), f"bad={bad2}")
    ck("L11c3 负向对照：nm_register claim 必被抓（无 route 字面量也记账）",
       any(x.startswith("_test_fake_claim.py") for x in bad2), f"bad={bad2}")
    ck("L11c4 负向对照：import 模块名形态也必被抓",
       any(x.startswith("_test_fake_module.py") for x in bad2), f"bad={bad2}")
    # 直接调账本函数（根本不提脚本名）也必须被抓；近似名（record_router_audit_db）不许误报
    _direct = {"_test_fake_direct.py": "import skill_usage\n"
                                        "skill_usage.record_route('q', 'FAST_PATH', ['ponytail'])\n"}
    _near = {"_test_fake_near.py": "import db_sync\ndb_sync.record_router_audit_db('q', {})\n"}
    ck("L11c5 负向对照：直接调 skill_usage.record_route 必被抓",
       any("direct" in x for x in _scan_violations(_direct)[0]),
       f"{_scan_violations(_direct)[0]}")
    ck("L11c6 负向对照：record_router_audit_db（审计表）不算账本写入",
       not _scan_violations(_near)[0], f"{_scan_violations(_near)[0]}")
    # 不带字面量、靠 getattr / 别名导入 / 函数引用写账本的三种合法 Python 写法
    _bypass = {
        "_test_fake_getattr.py": 'import skill_usage as su\n'
                                 'getattr(su, "record_route")("q", "FAST_PATH", ["ponytail"])\n',
        "_test_fake_alias.py": 'from skill_usage import record_route as rr\n'
                               'rr("q", "FAST_PATH", ["retro"])\n',
        "_test_fake_ref.py": 'import skill_usage as su\nfn = su.record_invocation\nfn(["caveman"])\n',
    }
    _missed = [n for n, t in _bypass.items() if not _scan_violations({n: t})[0]]
    ck("L11c7 负向对照：getattr/别名/函数引用写账本都必须被抓",
       not _missed, f"漏检: {_missed}")
    # 协同助手必须真的被调用。仅提及名字、导入、读取环境都不能代替设置隔离。
    claim = 'subprocess.run(["python", "nm_register.py", "claim"])\n'
    coord = {
        "_test_coord_direct.py": 'from _test_isolation import isolate_coordination\n'
                                 'isolate_coordination("direct")\n' + claim,
        "_test_coord_module.py": 'import _test_isolation\n'
                                 '_test_isolation.isolate_coordination("module")\n' + claim,
    }
    coord_bad = {
        "_test_coord_missing.py": claim,
        "_test_coord_import.py": "from _test_isolation import isolate_coordination\n" + claim,
        "_test_coord_comment.py": "# isolate_coordination()\n" + claim,
        "_test_coord_string.py": 'print("isolate_coordination()")\n' + claim,
        "_test_coord_typo.py": "isolate_coordination_skipped()\n" + claim,
        "_test_coord_env_read.py": 'os.environ.get("AUTO_SKILLS_STATS_DIR")\n' + claim,
    }
    violations, isolated, _ = _scan_violations({**coord, **coord_bad}, allow={})
    ck("L11c8 共用协同助手的直接与模块调用都识别", set(isolated) == set(coord), str(isolated))
    ck("L11c9 未隔离或只有文字记号的协同调用必须报告",
       {x.split("(", 1)[0] for x in violations} == set(coord_bad), str(violations))

    # 腐化检查与豁免分支是否真的活着：靠注入假白名单验证（不能依赖真实 ALLOW 恰好为空/非空）
    ghost = {"_test_ghost.py": "已经删掉的文件"}
    _b3, _o3, stale3 = _scan_violations(fake, allow=ghost)
    ck("L11d 负向对照：白名单条目在无关文本集里被判失效（证明腐化检查是活的）",
       stale3 == ["_test_ghost.py"], f"got={stale3}")
    allow_hit = {"_test_fake_bad.py": "只读用法，不写账本（负向对照用）"}
    _b4, ok4, stale4 = _scan_violations(fake, allow=allow_hit)
    ck("L11e 负向对照：白名单能真的放行（豁免分支不是死代码）",
       "_test_fake_bad.py[豁免]" in ok4
       and not any(x.startswith("_test_fake_bad.py") for x in _b4)
       and stale4 == [],
       f"bad={_b4} ok={ok4} stale={stale4}")
    # 文件仍在、且仍提目标脚本，但已经自己补了隔离记号 → 该豁免多余，必须报失效
    redundant = dict(fake)
    redundant["_test_fake_bad.py"] = (
        'os.environ["AUTO_SKILLS_STATS_DIR"] = tmp\n'
        'subprocess.run([sys.executable, "scripts/auto_router.py", "route"])')
    _b5, _o5, stale5 = _scan_violations(redundant, allow=allow_hit)
    ck("L11f 负向对照：已自带隔离记号的豁免条目仍被判失效（豁免不得长期残留）",
       stale5 == ["_test_fake_bad.py"], f"got={stale5}")


def main() -> int:
    print("=" * 66)
    print("回归：调用账本隔离链（skill_usage.stats_dir + 套件静态隔离）")
    print("=" * 66)
    print("[甲] 行为：四级隔离优先级")
    case_behavior()
    print("[乙] 静态：谁真跑路由，谁就必须带隔离记号")
    case_static()
    print("-" * 66)
    if FAIL:
        print(f"结果：{PASS} 通过 / {FAIL} 失败")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print(f"结果：{PASS}/{PASS} ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
