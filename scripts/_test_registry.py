# -*- coding: utf-8 -*-
"""台账与文档一致性回归测试。

覆盖 2026-09-22 修复的真实缺陷，防止复发：
  1. SKILL.md 带 UTF-8 BOM 会让 frontmatter 正则 ^--- 匹配失败，
     表现为 registry.json 里该技能 description = "无描述"。
  2. 文档里的技能计数与 tools/ 实际目录数脱节。

用法：python scripts/_test_registry.py
退出码：0 = 全部通过；1 = 有失败项。
"""
import io
import json
import glob
import os
import pathlib
import re
import shutil
import subprocess
import sys


# 本套件会 import 同目录模块、也会 spawn 子进程。不关掉字节码缓存，每跑一次就在
# scripts/ 下留一份 __pycache__（子进程若用 PATH 上的解释器，还会留下 cpython-311.pyc）。
# 测试不该污染工作树，所以这里同时管住自己（sys.dont_write_bytecode）与子进程（环境变量）。
sys.dont_write_bytecode = True
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
import tempfile

try:
    import yaml
except ImportError:
    # 缺 pyyaml 时任由顶层 import 崩溃，退出码会是 1（看起来像「有失败」），
    # 而真实原因是「判据未执行」——两者必须区分（agy F14 / codex F018）。
    print("  [SKIP] 本机缺 pyyaml：frontmatter 与配置契约判据无法执行")
    print("  NOT PASS: 依赖缺失，判据未执行"
          "（确认本机确实无法满足可加 --allow-skip 放行）")
    sys.exit(0 if "--allow-skip" in sys.argv else 3)

sys.stdout.reconfigure(encoding="utf-8")

# 登记库隔离：第 [14] 段会跑真实的 `auto_router.py route`，而 route 现在会自动
# 往 .evolution/registry/ 追加事件。它随私有库上云，跑一次文档测试就多三条
# 「改个错别字 / 更新 README / 加一行日志」的假记录 —— 必须隔离到临时目录。
from _test_isolation import isolate_registry

isolate_registry("doc-registry")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
REGISTRY = os.path.join(TOOLS, "registry.json")

PASS, FAIL, SKIPS = [], [], []
NA = []
# 隔离副本标记：_test_doc_tree_guards.py 会设它来验证断言有效性，
# 而那份副本里没有 .git / .evolution —— 依赖它们的判据在那边是「不适用」。
_IN_SANDBOX = os.environ.get("AUTOSKILLS_SANDBOX") == "1"

# 子进程使用独立的脚本、配置、HOME 和 SQLite。只查临时库，不访问生产数据库。
ROUTE_FIXTURE_QUERIES = ("改个错别字", "更新 README 的安装说明", "加一行日志")

# ---- description 触发条件词表：来源已抽到 skill_contract.py ----
# 2026-09-23 教训（保留在 skill_contract.py 里）：这套词表被临时重写过两次，
# 两次都漏了写法、安静地误报。此后它只能有一份——判据与纳管入口都 import 同一份，
# 否则「自检通过」检查的可能是另一份词表。
from skill_contract import (  # noqa: E402
    MIN_DESC_LEN,
    PLACEHOLDER_DESC_RE,
    TRIGGER_RE,
    TRIGGER_SAMPLES,
    WEAK_RE,
    WEAK_SAMPLES,
)


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append((name, detail))
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  -- " + detail) if detail else ""))


def skip(name, detail=""):
    """前置条件缺失、判据未执行：既不算通过也不算失败，独立记账并进退出码。

    以前这些分支写的是 check(name, True)，把「没测」粉饰成「通过」——
    环境一变（缺 pyyaml / 无数据库 / 快照不存在）就静默变绿，没人知道判据没跑。
    """
    SKIPS.append((name, detail))
    print("  [SKIP] %s%s" % (name, ("  -- " + detail) if detail else ""))


def na(name, detail=""):
    """此环境不适用：不算通过、不算失败，也不进退出码。

    与 skip() 的分界是「该不该修环境」：
      skip = 本机能满足却没满足（缺依赖、库该开却连不上）→ 进退出码，逼人处理；
      na   = 本来就不该在这里测（隔离副本没有 .git、功能在本机明确停用）。
    把两者混成一个状态，要么长期假红（沙箱里必然命中），要么退回 check(...,True)
    把真缺陷也粉饰掉。
    """
    if not detail:
        # A2 防线：没写原因的 N/A 与"把真判据悄悄改成 N/A"在输出上无法区分。
        # N/A 不进退出码，所以这里必须 fail-closed——宁可红一次，也不留静默通道。
        FAIL.append((name, "N/A 未写原因（不可审计，按失败处理）"))
        print("  [FAIL] %s  -- N/A 未写原因" % name)
        return
    NA.append((name, detail))
    print("  [N/A]  %s  -- %s" % (name, detail))


def env_skip(name, detail=""):
    """沙箱副本里记 N/A（副本本来就没有那东西），真实仓库根里记 SKIP。"""
    if _IN_SANDBOX:
        na(name, detail)
    else:
        skip(name, detail)


def has_bom(path):
    with open(path, "rb") as f:
        return f.read(3) == b"\xef\xbb\xbf"


def main():
    print("=" * 72)
    print("  台账与文档一致性回归测试")
    print("=" * 72)

    # ---- 1. registry.json 可解析 ----
    print("\n[1] registry.json 可解析")
    if not os.path.isfile(REGISTRY):
        check("registry.json 存在", False, REGISTRY)
        return report()
    reg = json.load(io.open(REGISTRY, encoding="utf-8"))
    check("registry.json 存在且可解析", True, "%d 条" % len(reg.get("tools", {})))

    tools = reg.get("tools", {})

    # ---- 2. 计数一致 ----
    print("\n[2] 技能计数一致")
    dirs = sorted(
        d for d in os.listdir(TOOLS)
        if os.path.isdir(os.path.join(TOOLS, d)) and not d.startswith((".", "_"))
    )
    check("tools_count 与实际目录数一致", reg.get("tools_count") == len(dirs),
          "registry=%s 实际=%d" % (reg.get("tools_count"), len(dirs)))
    check("注册条目数与目录数一致", len(tools) == len(dirs),
          "注册=%d 目录=%d" % (len(tools), len(dirs)))
    missing = [d for d in dirs if d not in tools]
    check("每个目录都已注册", not missing, "未注册: %s" % (", ".join(missing) if missing else "无"))

    # ---- 3. description 完整性（BOM bug 的回归判据）----
    print("\n[3] description 完整性（防 BOM 复发）")
    empty = [k for k, v in tools.items() if not v.get("description") or v["description"] == "无描述"]
    check("无 description 为空的技能", not empty, "异常: %s" % (", ".join(empty) if empty else "无"))

    # 占位描述守卫：description 是 agent 判断「何时加载」的唯一依据，
    # 形如 "Auto-onboarded skill x" 的占位等于技能不可被发现，必须拦在库外。
    # 正则来自 skill_contract.PLACEHOLDER_DESC_RE —— 纳管门禁用的是同一个常量，
    # 这里再写一份的话，入口放行的东西判据未必抓得住（反之也一样）。
    placeholder = [k for k, v in tools.items()
                   if PLACEHOLDER_DESC_RE.search(v.get("description", ""))]
    check("无占位/待完善 description", not placeholder,
          "占位: %s" % (", ".join(placeholder) if placeholder else "无"))

    bom_files = []
    for d in dirs:
        md = os.path.join(TOOLS, d, "SKILL.md")
        if os.path.isfile(md) and has_bom(md):
            bom_files.append(d + "/SKILL.md")
    check("无带 UTF-8 BOM 的 SKILL.md", not bom_files,
          "带 BOM: %s" % (", ".join(bom_files) if bom_files else "无"))

    # ---- 3b. 私有区占位守卫（与公共区是两份独立台账）----
    print("\n[3b] 私有区 description 占位守卫")
    cust_reg = os.path.join(ROOT, ".evolution", "custom_skills", "registry.json")
    if os.path.isfile(cust_reg):
        try:
            ctools = json.load(io.open(cust_reg, encoding="utf-8")).get("tools", {}) or {}
            cph = [k for k, v in ctools.items()
                   if PLACEHOLDER_DESC_RE.search((v or {}).get("description", ""))]
            check("私有区无占位 description（%d 条）" % len(ctools), not cph,
                  "占位: %s" % (", ".join(cph) if cph else "无"))
        except Exception as e:
            check("私有区 registry 可解析", False, str(e))
    else:
        na("私有区占位检查", "尚未登记任何私有技能")

    # ---- 3c. description 必须含触发条件 ----
    # description 是 agent 判断「何时加载本技能」的唯一依据；只写「能力是什么」
    # 而不写「什么时候用」，会让技能在真正需要时想不起来被加载。
    print("\n[3c] description 含触发条件线索")
    notrig = [k for k, v in tools.items() if not TRIGGER_RE.search(v.get("description", ""))]
    check("每个 description 都有触发条件", not notrig,
          "缺触发: %s" % (", ".join(notrig) if notrig else "无"))

    # ---- 4. 每个技能都有 SKILL.md ----
    print("\n[4] SKILL.md 齐备")
    no_md = [d for d in dirs if not os.path.isfile(os.path.join(TOOLS, d, "SKILL.md"))]
    check("每个技能目录都有 SKILL.md", not no_md,
          "缺失: %s" % (", ".join(no_md) if no_md else "无"))

    # ---- 5. 文档计数与实现一致 ----
    print("\n[5] 文档计数与实现一致")
    n = len(dirs)
    # 基准必须是「成员总数」而不是 tools/ 目录数：MEMBERS 里含两个不在 tools/ 的母技能
    # （hacker-skills / ppt-skill），旧判据拿目录数当基准，两者恰好都是 50 才一直没暴露；
    # 一旦成员增加而 tools/ 不变，文档写真实数字反而被判「过时」。
    try:
        _sd = os.path.dirname(os.path.abspath(__file__))
        if _sd not in sys.path:
            sys.path.insert(0, _sd)
        import skill_catalog as _catalog
        n_members = len(_catalog.MEMBERS)
    except Exception as exc:  # 取不到就退回目录数，并显式告警（不静默）
        check("能读取声明成员清单", False, type(exc).__name__)
        n_members = n
    for fn in ("SKILL.md", "README.md", "references/capability-map.md"):
        p = os.path.join(ROOT, fn)
        if not os.path.isfile(p):
            check("%s 存在" % fn, False)
            continue
        text = io.open(p, encoding="utf-8").read()
        # 抓「NN 个/大」形式的计数，排除年份等噪声
        counts = set()
        # 中文形式：「30 大顶流」「30 个高星」
        # 「通用」不能进关键词表：`50 个通用工具目录` 是 tools/ 规模描述，
        # 会被当成成员数误报（agy 第 44 轮 D1）。
        for m in re.finditer(r"(\d{2,3})\s*(?:个|大)\s*(?:顶流|高星|核心|成员|内置)", text):
            counts.add(int(m.group(1)))
        # 英文形式：「Bundles 30 top-tier」「Members 30」
        for m in re.finditer(r"(?:Bundles|Members|skills?)\s+(\d{2,3})\b", text):
            counts.add(int(m.group(1)))
        for m in re.finditer(r"\b(\d{2,3})\s+(?:top-tier|Self-Contained|universal workflow)", text):
            counts.add(int(m.group(1)))
        # 徽章 URL 形式：badge/Members-30%20Self--Contained
        for m in re.finditer(r"badge/[A-Za-z]+-(\d{2,3})(?:%20|\b)", text):
            counts.add(int(m.group(1)))
        # 文档里同时存在「成员数」与「tools/ 目录数」两种基准，两者都合法；
        # 其余数字才算过时（原式只认成员数，写出「50 个通用工具」会假红）。
        stale = sorted(c for c in counts if c not in (n_members, n))
        check("%s 计数与成员数 %d 一致（tools/ 目录 %d）" % (fn, n_members, n), not stale,
              "发现过时计数: %s（期望 %d）" % (stale if stale else "无", n_members))

    # ---- 6. capability-map 表格行数 ----
    print("\n[6] capability-map 表格行数")
    cm = os.path.join(ROOT, "references", "capability-map.md")
    if os.path.isfile(cm):
        rows = [ln for ln in io.open(cm, encoding="utf-8").read().split("\n")
                if re.match(r"^\|\s*\d{2}\s*\|", ln)]
        # 基准必须是成员数：矩阵列的是成员（含两个母技能），不是 tools/ 目录数。
        # 原式用 n（tools 目录数 50）与标题写的 52 互相打架（agy 第 44 轮 D2）。
        check("矩阵行数等于成员数", len(rows) == n_members,
              "表格 %d 行 vs 成员 %d 个（n=%d 是 tools/ 目录数，不是成员数）"
              % (len(rows), n_members, n))
        # 序号唯一
        seqs = [re.match(r"^\|\s*(\d{2})\s*\|", ln).group(1) for ln in rows]
        dup = sorted({s for s in seqs if seqs.count(s) > 1})
        check("序号无重复", not dup, "重复: %s" % (", ".join(dup) if dup else "无"))
    else:
        # 文档缺失时上面两条判据会静默消失（缺 capability-map.md 也是文档脱节）。
        check("矩阵行数等于成员数", False, "找不到 %s" % cm)
        check("序号无重复", False, "找不到 %s" % cm)

    # ---- 7. 文档目录树与实际顶层结构一致 ----
    # 目录树是读者理解项目布局的唯一入口；新增目录没写进树会长期不被发现。
    # .evolution 是私有进化区、agent_word 是 nm-skills 运行时台账，
    # 两者都是本地状态、文档有意不列；.git 是版本库元数据。
    print("\n[7] 文档目录树与实际顶层结构一致")
    ALLOW_OMIT = {".evolution", ".git", "agent_word"}
    # 备份/临时产物不是交付物：不写进文档树是正常的，不能因此报「树里缺」。
    # 实测教训：一旦有人在仓库根留了 .bak-* 或 .orig，本段会在任何真实破坏之前
    # 就变红，把「破坏被抓住」误报成「备份文件没写进文档」——负向测试因此失效。
    # 只排除「备份/临时后缀」与「未在树中声明的隐藏文件」两类；
    # .gitignore / .gitattributes 这类会写进树的隐藏文件必须保留在 actual 里，
    # 否则会反过来报「树里多出」。
    NOISE = re.compile(r"\.(bak|orig|tmp|temp|old|new|rej|patch|log)([-.].*)?$", re.I)
    actual = {d for d in os.listdir(ROOT)
              if d not in ALLOW_OMIT and not NOISE.search(d)}
    # 隐藏文件只在「树里明确列了它」时才参与比对（.gitattributes/.gitignore 属交付物，
    # 而编辑器残留的 .foo.swp 之类不该逼着文档去补条目）。
    listed_hidden = set()
    for _fn in ("README.md", "SKILL.md"):
        _p = os.path.join(ROOT, _fn)
        if not os.path.isfile(_p):
            continue
        _t = io.open(_p, encoding="utf-8").read().replace("\r\n", "\n")
        _m = re.search(r"```text\n(.*?)```", _t, re.DOTALL)
        if _m:
            for _ln in _m.group(1).split("\n"):
                _mm = re.match(r"^[├└]──\s+([^\s/]+)", _ln)
                if _mm and _mm.group(1).startswith("."):
                    listed_hidden.add(_mm.group(1))
    actual = {d for d in actual if not d.startswith(".")} | (listed_hidden & set(os.listdir(ROOT)))
    for fn in ("README.md", "SKILL.md"):
        p = os.path.join(ROOT, fn)
        if not os.path.isfile(p):
            check("%s 存在" % fn, False)
            continue
        # 容忍 CRLF：core.autocrlf=true 的机器上检出可能是 CRLF
        text = io.open(p, encoding="utf-8").read().replace("\r\n", "\n")
        m = re.search(r"```text\n(.*?)```", text, re.DOTALL)
        if not m:
            check("%s 有目录树代码块" % fn, False)
            continue
        listed = set()
        for ln in m.group(1).split("\n"):
            mm = re.match(r"^[├└]──\s+([^\s/]+)/?", ln)
            if mm:
                listed.add(mm.group(1))
        missing = sorted(actual - listed)
        extra = sorted(listed - actual)
        check("%s 目录树覆盖全部顶层" % fn, not missing,
              "树里缺: %s" % (", ".join(missing) if missing else "无"))
        check("%s 目录树无虚构条目" % fn, not extra,
              "树里多出: %s" % (", ".join(extra) if extra else "无"))


    # ---- 8. tools/ 目录树成员数等于台账技能数 ----
    # tools/ 段逐条列出全部成员；新增技能只改台账不改树，读者会以为项目里没有它。
    print("\n[8] tools/ 目录树成员数与台账一致")
    for fn in ("README.md", "SKILL.md"):
        fp = os.path.join(ROOT, fn)
        if not os.path.isfile(fp):
            continue
        text = io.open(fp, encoding="utf-8").read().replace("\r\n", "\n")
        m = re.search(r"```text\n(.*?)```", text, re.DOTALL)
        if not m:
            continue
        names, in_tools = [], False
        for ln in m.group(1).split("\n"):
            if re.match(r"^[\u251c\u2514]\u2500\u2500\s+tools/", ln):
                in_tools = True
                continue
            if in_tools and re.match(r"^[\u251c\u2514]\u2500\u2500\s+", ln):
                break
            if in_tools:
                mm = re.match(r"^\u2502\s*[\u251c\u2514]\u2500\u2500\s+([^\s/]+)/", ln)
                if mm:
                    names.append(mm.group(1))
        check("%s 工具树成员与台账逐名一致" % fn, sorted(names) == sorted(dirs),
              "多余或遗漏: %s" % sorted(set(names) ^ set(dirs)))
        check("%s 工具树成员数等于台账" % fn, len(names) == n,
              "树里 %d 个 vs 台账 %d 个" % (len(names), n))
    # ---- 9. scripts/ 目录树覆盖全部脚本 ----
    # 2026-09-22 实测：树里只列了 13 个脚本，实际有 17 个——opinion_request.py
    # 是用户可见功能却没进树，两个回归测试也不见踪影。
    print("\n[9] scripts/ 目录树覆盖全部脚本")
    scripts_dir = os.path.join(ROOT, "scripts")
    actual_scripts = set()
    if os.path.isdir(scripts_dir):
        actual_scripts = {f for f in os.listdir(scripts_dir) if f.endswith(".py")}
    for fn in ("README.md", "SKILL.md"):
        fp = os.path.join(ROOT, fn)
        if not os.path.isfile(fp):
            continue
        text = io.open(fp, encoding="utf-8").read().replace("\r\n", "\n")
        m = re.search(r"```text\n(.*?)```", text, re.DOTALL)
        if not m:
            continue
        listed, in_scripts = set(), False
        for ln in m.group(1).split("\n"):
            if re.match(r"^[\u251c\u2514]\u2500\u2500\s+scripts/", ln):
                in_scripts = True
                continue
            if in_scripts and re.match(r"^[\u251c\u2514]\u2500\u2500\s+", ln):
                break
            if in_scripts:
                mm = re.match(r"^\u2502\s*[\u251c\u2514]\u2500\u2500\s+([\w_]+\.py)", ln)
                if mm:
                    listed.add(mm.group(1))
        missing = sorted(actual_scripts - listed)
        check("%s 脚本树无过期条目" % fn, not listed - actual_scripts,
              "过期: %s" % sorted(listed - actual_scripts))
        check("%s 脚本树覆盖全部 .py" % fn, not missing,
              "未列出: %s" % (missing or "无"))

    # ---- 9b. references/ 目录树覆盖全部文档 ----
    # 2026-09-22 实测：scripts/ 与 tools/ 都有"树必须覆盖全部实际成员"的断言，
    # references/ 也应随新增文件同步更新，
    # 而 44 项断言全绿。同一类脱节必须被同一类断言拦住。
    print("\n[9b] references/ 目录树覆盖全部文档")
    refs_dir = os.path.join(ROOT, "references")
    actual_refs = set()
    if os.path.isdir(refs_dir):
        actual_refs = {f for f in os.listdir(refs_dir) if os.path.isfile(os.path.join(refs_dir, f))}
    for fn in ("README.md", "SKILL.md"):
        fp = os.path.join(ROOT, fn)
        if not os.path.isfile(fp):
            continue
        text = io.open(fp, encoding="utf-8").read().replace("\r\n", "\n")
        m = re.search(r"```text\n(.*?)```", text, re.DOTALL)
        if not m:
            continue
        listed = set()
        for ln in m.group(1).split("\n"):
            # 实测：references/ 的条目在树里是「4 空格 + ├──」而非「│   ├──」
            # （子层级用的是空格缩进不是竖线），所以前缀必须两种都认。
            mm = re.match(r"^[\s\u2502]*[\u251c\u2514]\u2500\u2500\s+(\S+\.md)", ln)
            if mm:
                listed.add(mm.group(1))
        # 只比对 references/ 下真实存在的文件，避免把别的目录同名文件算进来
        missing = sorted(actual_refs - listed)
        check("%s 引用树覆盖 references/ 全部文档" % fn, not missing,
              "未列出: %s" % (missing or "无"))

    # ---- 9c. config/ 与 template/ 树覆盖全部受跟踪文件 ----
    # 2026-09-22 实测：config/db.password.example 是受跟踪文件（新用户 clone 后
    # 必须看到它才知道要建 db.password），但两处树都没列；而 config/ 下真正该
    # 隐身的 db.password / gateway.token / gateway.url 是 ignored 的、不该进文档。
    # 所以判据是「受跟踪文件 ⊆ 树」，用 git ls-files 而不是 listdir。
    print("\n[9c] config/ 与 template/ 树覆盖全部受跟踪文件")
    try:
        _p9c = subprocess.run(
            ["git", "ls-files", "config", "template"],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        )
        tracked_files = [ln.strip() for ln in _p9c.stdout.replace("\r\n", "\n").split("\n") if ln.strip()]
        # 不查 returncode 时「git 不在 / 不在仓库里」会得到空 stdout，
        # 下面的 if tracked_files: 整段不执行 —— 两条判据被静默跳过却仍报 67/67。
        if _p9c.returncode != 0:
            if _IN_SANDBOX:
                # 沙箱只拷文档树、刻意不含 .git（否则会拖进 81MB 私有库），
                # 那里 git 必然 rc=128 —— 不适用，不能算 FAIL。
                na("[9c] config/ 与 template/ 树覆盖全部受跟踪文件",
                   "沙箱副本不含 .git，无法枚举受跟踪文件")
            else:
                check("git ls-files 可用", False,
                      "rc=%d %s" % (_p9c.returncode, (_p9c.stderr or "").strip()[:200]))
            tracked_files = []
        elif not tracked_files:
            skip("[9c] config/ 与 template/ 树覆盖全部受跟踪文件",
                 "git ls-files 返回空清单（无可判的受跟踪文件）")
    except Exception as e:
        tracked_files = []
        check("git ls-files 可用", False, str(e))
    if tracked_files:
        for fn in ("README.md", "SKILL.md"):
            fp = os.path.join(ROOT, fn)
            if not os.path.isfile(fp):
                continue
            text = io.open(fp, encoding="utf-8").read().replace("\r\n", "\n")
            m = re.search(r"```text\n(.*?)```", text, re.DOTALL)
            if not m:
                continue
            tree = m.group(1)
            missing = [p for p in tracked_files if os.path.basename(p) not in tree]
            check("%s 树列出 config/ 与 template/ 全部受跟踪文件" % fn, not missing,
                  "未列出: %s" % (missing or "无"))

    # ---- 9d. 配置范本必须覆盖实际配置的全部键 ----
    # 2026-09-22 实测：config.example.yaml 只有 49 个键，而实际配置有 76 个——
    # database.failover 全套 10 个、database.streams 六个开关、agent_gateway 六个，
    # 用户照范本根本配不出容错层与网关。范本是给用户看的唯一入口，脱节即功能不可达。
    print("\n[9d] 配置范本覆盖实际配置的全部键")
    try:
        import yaml as _yaml
    except ImportError:
        skip("配置范本键覆盖", "无 pyyaml")
        _yaml = None
    if _yaml is not None:
        def _flat(d, pre=""):
            out = set()
            for k, v in (d or {}).items():
                kp = "%s%s" % (pre, k)
                out.add(kp)
                if isinstance(v, dict):
                    out |= _flat(v, kp + ".")
            return out
        ex_p = os.path.join(ROOT, "config", "config.example.yaml")
        ov_p = os.path.join(ROOT, ".evolution", "config.yaml")
        if os.path.isfile(ex_p) and os.path.isfile(ov_p):
            try:
                with io.open(ex_p, encoding="utf-8") as f:
                    _ek = _flat(_yaml.safe_load(f))
                with io.open(ov_p, encoding="utf-8") as f:
                    _ok = _flat(_yaml.safe_load(f))
                _gap = sorted(_ok - _ek)
                check("config.example.yaml 覆盖实际配置全部键", not _gap,
                      "未文档化: %s" % (_gap if _gap else "无"))
            except Exception as _e:
                check("配置范本键覆盖", False, "解析失败: %s" % _e)
        else:
            if os.path.isfile(ex_p):
                na("配置范本键覆盖", "未启用私有覆盖层")
            else:
                check("配置范本存在", False, "config.example.yaml 缺失")

        # ---- 9e. 基础层与范本的键集双向一致 ----
        # 9d 只查「范本 ⊇ 覆盖层」一个方向，基础层 config/config.yaml 从未被检查，
        # 于是它缺整段 hk_channel 与 notifications.channels 时无人发现 —— 而基础层
        # 正是 clone 下来第一眼看到的那份。两个方向都要查。
        print("\n[9e] 基础配置与范本的键集双向一致")
        if _yaml is not None:
            bs_p = os.path.join(ROOT, "config", "config.yaml")
            if os.path.isfile(bs_p) and os.path.isfile(ex_p):
                try:
                    with io.open(bs_p, encoding="utf-8") as f:
                        _bk = _flat(_yaml.safe_load(f))
                    with io.open(ex_p, encoding="utf-8") as f:
                        _ek2 = _flat(_yaml.safe_load(f))
                    _miss = sorted(_ek2 - _bk)
                    _extra = sorted(_bk - _ek2)
                    check("config/config.yaml 有范本里的全部键", not _miss,
                          "基础层缺失: %s" % (_miss if _miss else "无"))
                    check("config/config.yaml 不含范本外的未文档化键", not _extra,
                          "范本缺失: %s" % (_extra if _extra else "无"))
                except Exception as _e2:
                    check("两份配置键集一致", False, "解析失败: %s" % _e2)
            else:
                env_skip("两份配置键集一致", "文件缺失")

    # ---- 10. 技能多根寻址：固定根优先 + 动态发现去重 ----
    # 只靠硬编码根会漏掉用户真正在用的 harness（实测本机 20+ 个根里有 17 个盲区），
    # 但「发现了根」和「解析优先级还对」是两件事，必须都断言。
    print("\n[10] 技能多根寻址（固定根优先 + 动态发现去重）")
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import auto_router as _ar

        fixed = [os.path.normcase(os.path.abspath(str(r))) for r in _ar.CANDIDATE_ROOTS]
        discovered = [os.path.normcase(os.path.abspath(str(r))) for r in _ar.discover_skill_roots()]
        allroots = [os.path.normcase(os.path.abspath(str(r))) for r in _ar.all_skill_roots()]

        # 隔离 HOME：里面放一个「只在非固定根里存在」的技能，用来证明动态发现真的生效。
        _fake_home = tempfile.mkdtemp(prefix="as-fakehome-")
        _probe_skill = os.path.join(_fake_home, ".fakeharness", "skills", "fake-harness-skill")
        os.makedirs(_probe_skill, exist_ok=True)
        with io.open(os.path.join(_probe_skill, "SKILL.md"), "w", encoding="utf-8", newline="\n") as _f:
            _f.write("---\nname: fake-harness-skill\ndescription: probe\n---\n")

        dup_all = sorted({r for r in allroots if allroots.count(r) > 1})
        check("全部技能根无重复", not dup_all,
              "重复: %s" % (", ".join(dup_all[:3]) if dup_all else "无"))
        check("动态根不与固定根重叠", not (set(discovered) & set(fixed)),
              "重叠: %s" % (", ".join(sorted(set(discovered) & set(fixed))[:3]) or "无"))
        check("固定根排在动态根之前",
              allroots[:len(fixed)] == fixed,
              "前 %d 个不是固定根原序" % len(fixed))
        if discovered:
            check("真实动态根均参与寻址", set(discovered).issubset(allroots))
        else:
            na("本机额外技能根", "未安装其他宿主，以下用独立 HOME 验证动态发现")

        # 内置 tools/ 必须赢过任何外部同名副本
        if os.path.isdir(_ar.INTERNAL_TOOLS):
            sample = sorted(d for d in os.listdir(_ar.INTERNAL_TOOLS)
                            if os.path.isdir(os.path.join(_ar.INTERNAL_TOOLS, d)))
            if sample:
                _p, _origin = _ar.resolve_member_path(sample[0])
                check("内置 tools 解析优先于外部根", _origin == "internal_tools",
                      "%s -> %s" % (sample[0], _origin))
        check("未知技能名解析为 missing",
              _ar.resolve_member_path("definitely-not-a-skill-xyz")[0] is None)

        # 解析结果必须落在声明的某个根下面 —— 防止「解析到了，但那个路径
        # 根本不在根列表里」（例如被缓存住、或拼出了越界路径）。
        _stray = []
        for _name in ("ponytail", "nm-skills", "test-driven-development"):
            _p, _o = _ar.resolve_member_path(_name)
            if _p is None:
                continue
            _pp = os.path.normcase(os.path.abspath(str(_p)))
            if not any(_pp.startswith(_r + os.sep) for _r in allroots):
                _stray.append("%s -> %s" % (_name, _p))
        check("解析结果都落在已声明的技能根内", not _stray,
              "; ".join(_stray[:2]) if _stray else "无越界")

        # 动态发现必须真的能解析到技能：在隔离 HOME 里造一个只存在于
        # 非固定根（.fakeharness/skills）的技能，要求它被解析到。
        # 只在固定根上断言的话，「动态发现」整个功能可以坏掉而测试全绿。
        _probe = subprocess.run(
            [sys.executable, "-c",
             "import sys, os; sys.path.insert(0, os.path.join(os.environ['AS_ROOT'], 'scripts'));"
             "import auto_router as a;"
             "p, o = a.resolve_member_path('fake-harness-skill');"
             "print(o); print(p); print(len(a.discover_skill_roots()))"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "AS_ROOT": ROOT, "HOME": _fake_home, "USERPROFILE": _fake_home},
        )
        _lines = [l for l in (_probe.stdout or "").splitlines() if l.strip()]
        check("隔离环境能发现一个动态根", _probe.returncode == 0 and _lines[-1:] == ["1"])
        _ok = len(_lines) >= 3 and _lines[0].strip() == "external_hub" and "fakeharness" in _lines[1]
        check("动态发现的根可被解析到", _ok,
              "stdout=%s stderr=%s" % ((_probe.stdout or "").strip()[:60],
                                       (_probe.stderr or "").strip()[:60]))
        shutil.rmtree(_fake_home, ignore_errors=True)
    except Exception as e:
        check("技能多根寻址可自检", False, "导入/执行失败: %s" % e)

    # ---- 11. 台账 description 不得与 SKILL.md 原文脱节 ----
    # registry.json 是 agent 挑技能时的唯一依据；在 SKILL.md 里改了 description
    # 却忘了重扫，台账就会静默过期（挑技能的人看到的是旧触发条件）。
    # 必须复用 tool_onboarder 自己的解析器 —— 自制正则会把 YAML 的块折叠标记
    # （">" / "|"）当成内容差异，实测误报 7/35。
    try:
        import tool_onboarder as _to
        _drift = []
        for _name, _info in reg["tools"].items():
            _f = pathlib.Path(ROOT) / _info["path"] / "SKILL.md"
            if not _f.exists():
                continue
            _live = " ".join(str(((_to.parse_skill_metadata(_f) or {}).get("description") or "")).split())
            _stored = " ".join(str(_info.get("description") or "").split())
            if _live and _live != _stored:
                _drift.append("%s: 台账=%s / 实际=%s" % (_name, _stored[:30], _live[:30]))
        check("台账 description 与 SKILL.md 一致", not _drift,
              "脱节 %d 个（跑 tool_onboarder.py --scan 重扫）: %s" % (len(_drift), "; ".join(_drift[:3])))
    except ImportError as e:
        check("台账 description 与 SKILL.md 一致", False, "无法导入 tool_onboarder: %s" % e)

    # ---- 12. 计数同步器的每条锚点都必须真的命中 ----
    # sync_skill_counts.py 靠「前缀 + 数字 + 后缀」定位要改的数字。改写文档时
    # 一句话被拆散，锚点就静默失效 —— 技能数从此不再被同步，而脚本仍然报
    # 「全部一致」，因为失效的锚点根本不在它的遍历结果里。这里逐条反向验证。
    try:
        import sync_skill_counts as _sc
        _dead = []
        for _rule in _sc.RULES:
            _rel, _pre, _suf = _rule[0], _rule[1], _rule[2]
            _f = pathlib.Path(ROOT) / _rel
            _body = _f.read_text(encoding="utf-8") if _f.exists() else ""
            _pat = re.escape(_pre) + r"(\d{1,3})" + re.escape(_suf)
            if len(re.findall(_pat, _body)) != 1:
                _dead.append(f"{_rel}: {_pre!r}+{_suf!r}")
        check("计数同步器的锚点全部命中", not _dead,
              "失效 %d/%d 条（改文档措辞后必须同步改 RULES）: %s"
              % (len(_dead), len(_sc.RULES), "; ".join(_dead[:3])))

        # 锚点活着 ≠ 数字对：直接问同步器「有没有脱节」（它覆盖两类基准）。
        # 另校验每条规则的基准标记合法——写错第 4 元素会静默回退成成员数
        # （agy 第 44 轮 D3：只做 rule[:3] 解包看不出这类错误）。
        _bad_basis = [r for r in _sc.RULES if len(r) > 3 and r[3] not in ("tools", "rules")]
        check("RULES 的基准标记合法（省略/tools/rules）", not _bad_basis,
              "非法基准: %s" % ([r[0] for r in _bad_basis][:3]))
        try:
            _ch, _det = _sc.sync(apply=False)
            check("计数同步器报无脱节（apply=False 的 changed=0）", _ch == 0 and not _det,
                  "脱节 %d 处: %s" % (_ch, _det[:3]))
        except Exception as _e:
            check("计数同步器可运行", False, "%s: %s" % (type(_e).__name__, _e))

        # 即使每条现存规则都可匹配，整条规则被删时仍会漏检。
        expected = {(file, basis) for file in (
            "README.md", "SKILL.md", "references/capability-map.md"
        ) for basis in ("members", "tools")}
        covered = [(r[0], r[3] if len(r) > 3 else "members") for r in _sc.RULES
                   if len(r) <= 3 or r[3] != "rules"]
        check("计数同步器覆盖三份文档的成员数与分发数",
              len(covered) == len(expected) and set(covered) == expected,
              f"预期 {len(expected)} 个独立位置，实际 {len(covered)} 个，缺少 {sorted(expected-set(covered))}")
    except ImportError as e:
        check("计数同步器的锚点全部命中", False, "无法导入 sync_skill_counts: %s" % e)

    # [13] 使用与部署命令相同的过滤、链接和文件内容判据。
    # 不读取 .evolution 中的用户正文，也不要求未初始化环境预先存在数据库或凭据。
    try:
        import wizard_setup as _ws
        if _IN_SANDBOX:
            na("部署同步检查", "文档夹具没有实际部署")
        else:
            _rows = _ws.check_deployment(verbose=False)
            _deployed = [r for r in _rows if r["status"] != "missing"]
            _bad = [(r["name"], r["status"]) for r in _deployed if r["status"] not in ("ok", "linked")]
            if _deployed:
                check("部署与仓库一致（%d 个根）" % len(_deployed), not _bad, str(_bad))
            else:
                na("部署同步检查", "还没有部署到本机客户端")
            _dist = pathlib.Path(ROOT) / ".dist" / "snapshot"
            if os.path.lexists(_dist):
                check("快照是独立目录", _dist.is_dir() and not _ws._is_link(_dist))
                _private = _ws._private_drift(_dist)
                check("快照与私有区共享同一份数据", not _private, str(_private))
                check("分发快照不含工作台账或仓库元数据",
                      not any(os.path.lexists(_dist / name) for name in ("agent_word", ".git", ".dist")))
            elif any(r["status"] == "linked" for r in _deployed):
                check("已链接的快照可达", False)
    except Exception as e:
        check("部署副本与仓库同步", False, type(e).__name__)

    # ---- [14] 路由入口一致性：CLI 与函数直调必须同档 ----
    # 存在的理由：`route` 子命令原先没在 main() 的子命令分发区登记，于是它落进
    # 兜底的 `" ".join(args.query)`，把子命令名当成任务内容传给判定函数——
    # `auto_router.py route 更新 README 的安装说明` 实际判定的是「route 更新
    # README 的安装说明」，多 6 个字符让 15 字（<=18 阈值，应 FAST_PATH）变成
    # 21 字，落到「默认走向完整流程」规则，把省 Token 的极速模式误升成完整 SDLC。
    # 实测：函数直调判 FAST_PATH，CLI 判 FULL_SDLC。
    # 本段用「同一条输入两条路径必须同档」把它钉死。
    try:
        import auto_router as _ar
        _pairs = [
            ("改个错别字", "FAST_PATH"),
            ("更新 README 的安装说明", "FAST_PATH"),
            ("加一行日志", "FAST_PATH"),
            ("修复登录页的样式问题", "FAST_PATH"),
            ("重构支付模块", "FULL_SDLC"),
            ("设计新的鉴权架构", "FULL_SDLC"),
        ]
        _mismatch, _unexpected = [], []
        for _q, _want in _pairs:
            _tier, _ = _ar.classify_task_tier(_q)
            if _tier != _want:
                _unexpected.append("%s→%s(期望%s)" % (_q, _tier, _want))
        check("路由档位判定符合预期（%d 例）" % len(_pairs), not _unexpected,
              "; ".join(_unexpected[:3]) if _unexpected else "")

        # [15] 在完整隔离的脚本副本里执行 CLI，逐行比较 SQL 记录。
        # 使用只读连接复验，不能让连接助手在断言之前建表或补写记录。
        import sqlite3
        import contextlib
        with tempfile.TemporaryDirectory(prefix="registry-route-") as _tmp:
            _base = pathlib.Path(_tmp)
            _home, _scripts = _base / "home", _base / "scripts"
            _home.mkdir()
            _scripts.mkdir()
            for _module in (pathlib.Path(ROOT) / "scripts").glob("*.py"):
                if _module.name.startswith("_test_") or _module.is_symlink():
                    continue
                shutil.copyfile(_module, _scripts / _module.name)
            (_base / "config").mkdir()
            (_base / "config" / "config.yaml").write_text(
                "is_configured: true\ndatabase:\n  enabled: false\n", encoding="utf-8")
            (_base / ".evolution").mkdir()
            _db = _base / "route.db"
            _env = {k: v for k, v in os.environ.items() if not k.startswith("AUTO_SKILLS_")}
            _env.update(HOME=str(_home), USERPROFILE=str(_home), PYTHONIOENCODING="utf-8",
                        AUTO_SKILLS_DB_ISOLATE=str(_db), AUTO_SKILLS_SYNC_DISABLE="1",
                        AUTO_SKILLS_JOURNAL_DIR=str(_base / "journal"),
                        AUTO_SKILLS_REGISTRY_DIR=str(_base / "registry"),
                        AUTO_SKILLS_STATS_DIR=str(_base / "stats"))
            check("三条路由夹具与审计预期一致", tuple(q for q, _ in _pairs[:3]) == ROUTE_FIXTURE_QUERIES)
            for _q, _want in _pairs[:3]:
                _r = subprocess.run([sys.executable, "-B", str(_scripts / "auto_router.py"), "route", _q],
                                    cwd=_base, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    env=_env, stdin=subprocess.DEVNULL, timeout=60)
                _plan = json.loads(_r.stdout)
                if _r.returncode or _plan.get("task_tier") != _want or _plan.get("query") != _q:
                    _mismatch.append(_q)
            check("CLI route 与函数直调同档且 query 完整", not _mismatch, repr(_mismatch))
            check("仅在临时目录创建了路由库", _db.is_file() and not (_base / ".evolution/auto_skills.db").exists())
            with contextlib.closing(sqlite3.connect(_db.as_uri() + "?mode=ro", uri=True)) as _conn:
                for _table, _col in (("router_audit_logs", "query_text"), ("tool_execution_traces", "user_query")):
                    _seen = tuple(row[0] for row in _conn.execute(f"SELECT {_col} FROM {_table} ORDER BY rowid"))
                    _rows = _conn.execute(f"SELECT * FROM {_table} ORDER BY rowid").fetchall()
                    check("route 只写入本轮 %s 摘要" % _table,
                          _seen == ("",) * len(ROUTE_FIXTURE_QUERIES)
                          and all(q not in str(_rows) for q in ROUTE_FIXTURE_QUERIES)
                          and str(_base) not in str(_rows),
                          "预期 %d 条，得到 %d 条" % (len(ROUTE_FIXTURE_QUERIES), len(_seen)))
                _tiers = _conn.execute("SELECT task_tier FROM router_audit_logs ORDER BY id").fetchall()
                check("摘要保留各次路由的档位", _tiers == [(tier,) for _, tier in _pairs[:3]])
    except Exception as e:
        check("路由与隔离库写入验证", False, str(e)[:150])

    print("\n[11] frontmatter 符合官方 Agent Skills 规范")
    # 依据 https://agentskills.io/specification
    # name: <=64 字符，小写字母/数字/连字符，不以连字符首尾；description: <=1024 字符
    # 非标准字段必须收进 metadata（或以 x- 前缀作为显式扩展）
    try:
        import yaml as _yaml
    except ImportError:
        _yaml = None
    _STD_FM = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    _bad_yaml, _bad_name, _mismatch, _long_desc, _nonstd = [], [], [], [], []
    for _p in sorted(glob.glob(os.path.join(ROOT, "tools", "*", "SKILL.md"))):
        _skill = os.path.basename(os.path.dirname(_p))
        _txt = open(_p, encoding="utf-8-sig").read()
        _m = re.match(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---", _txt, re.DOTALL)
        if not _m:
            _bad_yaml.append(_skill)
            continue
        if _yaml is None:
            continue
        try:
            _d = _yaml.safe_load(_m.group(1)) or {}
        except Exception:
            _bad_yaml.append(_skill)
            continue
        _nm = str(_d.get("name", ""))
        _ds = str(_d.get("description", ""))
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", _nm) or len(_nm) > 64:
            _bad_name.append(_skill)
        if _nm != _skill:
            _mismatch.append(_skill)
        if len(_ds) > 1024:
            _long_desc.append(_skill)
        _ns = [k for k in _d.keys() if k not in _STD_FM and not str(k).startswith("x-")]
        if _ns:
            _nonstd.append("%s(%s)" % (_skill, ",".join(_ns)))
    if _yaml is None:
        # 缺 pyyaml 时上面的循环全部走 `continue`：这 5 条会用空列表全部通过 ——
        # 把「没检查」当「通过」。改为逐条记未执行（agy 第 41 轮 F10 / codex F019）。
        for _fm_nm in ("frontmatter 可被 YAML 解析",
                       "name 符合官方格式（小写/数字/连字符，<=64）",
                       "name 与目录名一致",
                       "description <=1024 字符",
                       "无游离非标准键（须进 metadata 或 x- 前缀）"):
            skip(_fm_nm, "本机缺 pyyaml，无法解析 frontmatter")
    else:
        check("frontmatter 可被 YAML 解析", not _bad_yaml,
              ("失败: %s" % _bad_yaml) if _bad_yaml else "全部可解析")
        check("name 符合官方格式（小写/数字/连字符，<=64）", not _bad_name,
              ("违规: %s" % _bad_name) if _bad_name else "")
        check("name 与目录名一致", not _mismatch,
              ("不一致: %s" % _mismatch) if _mismatch else "")
        check("description <=1024 字符", not _long_desc,
              ("超限: %s" % _long_desc) if _long_desc else "")
        check("无游离非标准键（须进 metadata 或 x- 前缀）", not _nonstd,
              ("发现: %s" % _nonstd) if _nonstd else "")

    # ---- 12. description 触发质量（长度下限 + 弱表述 + 词表自检）----
    # [3c] 只问「有没有触发条件」；这一段问「写得够不够」，以及「词表本身还在不在」。
    print("\n[12] description 触发质量与词表自检")
    _too_short = [k for k, v in tools.items() if len(v.get("description", "")) < MIN_DESC_LEN]
    check("description 长度 >= %d 字符" % MIN_DESC_LEN, not _too_short,
          ("过短: %s" % ", ".join(
              "%s(%d)" % (k, len(tools[k].get("description", ""))) for k in _too_short))
          if _too_short else "")

    _weak_only = [k for k, v in tools.items()
                  if WEAK_RE.search(v.get("description", ""))
                  and not TRIGGER_RE.search(v.get("description", ""))]
    check("无「只有弱表述、没有触发条件」的 description", not _weak_only,
          ("弱表述: %s" % ", ".join(_weak_only)) if _weak_only else "")

    _miss_trig = [s for s in TRIGGER_SAMPLES if not TRIGGER_RE.search(s)]
    check("触发词表覆盖全部已知写法（%d 条样本）" % len(TRIGGER_SAMPLES), not _miss_trig,
          ("词表已漏: %s" % _miss_trig) if _miss_trig else "%d/%d 命中"
          % (len(TRIGGER_SAMPLES), len(TRIGGER_SAMPLES)))

    _miss_weak = [s for s in WEAK_SAMPLES if not WEAK_RE.search(s)]
    check("弱表述词表覆盖全部已知写法（%d 条样本）" % len(WEAK_SAMPLES), not _miss_weak,
          ("词表已漏: %s" % _miss_weak) if _miss_weak else "%d/%d 命中"
          % (len(WEAK_SAMPLES), len(WEAK_SAMPLES)))

    # [13] 矩阵 category 与 registry 一致
    # 单一真相源：矩阵第三列曾自成一套标签（manage / pre-flight / clarify），
    # 与 registry 的 category 分叉 7 处 —— 同一个技能的职责在两个文件里说法
    # 不同，读的人不知道信哪个。这条断言把两者钉死在一起。
    try:
        _root = pathlib.Path(ROOT)
        _reg = json.loads((_root / "tools" / "registry.json").read_text(encoding="utf-8"))["tools"]
        _cm = (_root / "references" / "capability-map.md").read_text(encoding="utf-8")
        _rows = re.findall(r"^\|\s*\d+\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`", _cm, re.M)
        _bad = []
        for _name, _cat in _rows:
            _real = _reg.get(_name, {}).get("category")
            if _real and _real != _cat:
                _bad.append("%s(矩阵=%s registry=%s)" % (_name, _cat, _real))
        check("矩阵成员逐名匹配声明清单", sorted(n for n, _ in _rows) == sorted(m[0] for m in _catalog.MEMBERS))
        check("矩阵 category 与 registry 一致（%d 行 / %d 技能）" % (len(_rows), len(_reg)),
              bool(_rows) and not _bad,
              ("分叉: %s" % _bad[:3]) if _bad else "全部一致")
    except Exception as _e:
        check("矩阵 category 与 registry 一致", False, "异常: %s" % _e)

    # [14] 新技能骨架必须含完成判据
    # 每个步骤都要以一个完成判据结束 —— 模糊的边界会招致 premature completion
    # （前置步骤还没真正完成就收工）。骨架是唯一能保证"未来每个新技能都有
    # 判据"的位置，所以这条断言挂在 template/ 上，而不是逐个技能去要求。
    try:
        _tpl = (pathlib.Path(ROOT) / "template" / "SKILL.template.md").read_text(encoding="utf-8")
        _has_crit = "## 完成判据" in _tpl
        check("新技能骨架含「完成判据」章节", _has_crit,
              "已含该章节" if _has_crit
              else "缺失：template/SKILL.template.md 里没有 ## 完成判据 —— 新技能会默认没有终点判据")
        _neg = re.search(r"明确禁止的事项|禁止做的事项", _tpl)
        check("新技能骨架不用纯禁止式表述", not _neg,
              "骨架里出现纯禁止式提示（%s）—— 靠禁止引导会把被禁行为拖进上下文"
              % (_neg.group(0) if _neg else "") if _neg else "未出现纯禁止式提示")
    except Exception as _e:
        check("新技能骨架含「完成判据」章节", False, "异常: %s" % _e)

    # [15] 技能库不得携带特定机器的路径与私有标识
    # 通用技能库会被分发到别人的机器上：作者本机的盘符路径、私有域名、内网 IP
    # 对使用者是噪声，对原作者是泄露。黑名单分两层（2026-10-25 起）：
    #  - 公开库源码只放对任何人都成立的通用形状（sendkey 形状、中性占位路径），
    #    真实标识一律不进公开库——守卫源码自己带真值就是泄露（本项目实测踩过，
    #     真实 IP/凭据片段曾以转义形式写在本守卫里并被推上公开远端）；
    #  - 作者的真实标识放私有层 .evolution/secrets/leak_blacklist.txt，
    #    每行一个字面量（# 开头为注释），守卫加载后按不区分大小写字面量匹配；
    #    没有私有层的机器（公开库使用者）自动只剩通用模式，守卫照样可用。
    _LEAK_PAT = re.compile(
        r"D:[/\\](?:YourVault|MyVault)\b"
        r"|SCT[0-9A-Za-z]{10,}",
        re.I)
    _blacklist_file = pathlib.Path(ROOT) / ".evolution" / "secrets" / "leak_blacklist.txt"
    if _blacklist_file.exists():
        _extra = [ln.strip() for ln in
                  _blacklist_file.read_text(encoding="utf-8-sig").splitlines()
                  if ln.strip() and not ln.strip().startswith("#")]
        if _extra:
            _LEAK_PAT = re.compile(
                _LEAK_PAT.pattern + "|" + "|".join(re.escape(x) for x in _extra),
                re.I)
    try:
        _leaks = []
        for _p in sorted((pathlib.Path(ROOT) / "scripts").glob("*.py")):
            # 跳过守卫自身：私有黑名单里的词可能出现在本守卫的模式字面量附近，
            # 扫自己会恒红。这不是放宽——「守卫的守卫」由 _test_doc_tree_guards 保证。
            if _p.name == "_test_registry.py":
                continue
            for _i, _line in enumerate(_p.read_text(encoding="utf-8-sig").split("\n"), 1):
                _m = _LEAK_PAT.search(_line)
                if _m:
                    _leaks.append("%s:%d" % (_p.name, _i))
        check("脚本里无特定机器路径 / 私有标识", not _leaks,
              "全部干净" if not _leaks
              else "命中 %d 处（通用技能库不该带作者本机路径或私有域名）: %s"
                   % (len(_leaks), _leaks[:3]))
    except Exception as _e:
        check("脚本里无特定机器路径 / 私有标识", False, "异常: %s" % _e)

    # [16] shell 脚本行尾必须是 LF（2026-12-15 新增）
    # 实测：7 个 bash 入口脚本在工作树里是 CRLF、快照逐字节跟随，在 Linux/WSL 上
    # `bash -n` 直接报 "line 33: syntax error: unexpected end of file"。
    # 成因不是 git（index/HEAD 都是 LF），而是工作树被非 git 手段写成 CRLF 后，
    # core.autocrlf=true 让 git status 看不见（text 规范化后内容相同）。
    # 所以这条守卫只看字节：CRLF 一旦出现，脚本在 unix 侧就不可执行。
    try:
        _shell_n = 0
        _shell_bad = []

        def _is_shell_file(_p):
            if _p.suffix.lower() in (".sh", ".bash"):
                return True
            try:
                with _p.open("rb") as _fh:
                    _head = _fh.read(64)
            except OSError:
                return False
            return _head.startswith(b"#!") and (b"bash" in _head or b"/sh" in _head)

        _shell_roots = [(pathlib.Path(ROOT) / "tools", "repo")]
        _snap_root = pathlib.Path(ROOT) / ".dist" / "snapshot"
        if _snap_root.is_dir():
            _shell_roots.append((_snap_root, "snapshot"))
        for _base, _tag in _shell_roots:
            for _p in sorted(_base.rglob("*")):
                if not _p.is_file() or "__pycache__" in _p.parts:
                    continue
                if not _is_shell_file(_p):
                    continue
                _shell_n += 1
                _raw = _p.read_bytes()
                _crlf = _raw.count(b"\r\n")
                _lf = _raw.count(b"\n") - _crlf
                if _crlf or not _lf:
                    _shell_bad.append("%s:%s(CRLF=%d,LF=%d)"
                                      % (_tag, _p.relative_to(_base).as_posix(), _crlf, _lf))
        check("shell 脚本行尾为 LF（%d 个，仓库+快照）" % _shell_n,
              _shell_n >= 8 and not _shell_bad,
              "全部 LF" if not _shell_bad
              else "CRLF 会让脚本在 Linux/WSL 上 syntax error: %s" % _shell_bad[:3])
    except Exception as _e:
        check("shell 脚本行尾为 LF", False, "异常: %s" % _e)


    # ── 配置契约：每个配置键必须有消费者（2026-10-02 新增） ──
    # 本项目反复栽在「配置项存在、写了却不生效」上（累计 20+ 例：
    # notifications.enabled、kb_api_token、kb_source_url_or_path、
    # 8 个通知渠道 webhook、custom_skills_dir、traits_cache_file …）。
    # 每次都要靠人肉发现，代价高。这条把它变成机器可检的不变式。
    #
    # 关键是**双向匹配**：消费者可能写 get_value("a.b.c")（完整点号路径），
    # 也可能写 cfg["leaf"]（裸键名）。只匹配一种会漏判 —— 本轮实测踩过：
    # 只匹配裸键名时，db_sync 的 get_value("database.retention_days")
    # 被误判为「无人读」，差点删掉一个真在用的键。
    _DEFINER = "scripts/config_manager.py"   # 只定义默认值，不算消费者
    _SKIP_PARTS = (".dist", ".git", "__pycache__", ".evolution")

    def _leaf_keys(node, prefix=""):
        out = []
        if isinstance(node, dict):
            for k, v in node.items():
                out.extend(_leaf_keys(v, "%s.%s" % (prefix, k) if prefix else str(k)))
        else:
            out.append(prefix)
        return out

    def _consumers(full, sources):
        leaf = full.split(".")[-1]
        pats = [re.compile(r'["\']' + re.escape(full) + r'["\']'),
                re.compile(r'["\']' + re.escape(leaf) + r'["\']')]
        return [n for n, t in sources.items() if any(p.search(t) for p in pats)]

    def _load_sources():
        """收集「可能消费配置」的源码。

        排除两类，各有硬理由：
        - `config_manager.py`：它只**定义**默认值，不是消费者；
        - `_test_*.py`：测试文件不算消费者 —— 一个键若只在测试里被提及，
          实际就是死的；而且本判据自己的探针字符串写在测试文件里，
          不排除会导致**自指**（判据把自己当成消费者，恒绿）。
          这两条都是实测踩出来的：只排除 config_manager 时，
          「凭空造的键」变异检查就假绿了。
        """
        out = {}
        for _p in (pathlib.Path(ROOT) / "scripts").glob("*.py"):
            if _p.is_symlink() or any(x in _p.relative_to(ROOT).parts for x in _SKIP_PARTS):
                continue
            rel = _p.relative_to(ROOT).as_posix()
            if rel == _DEFINER or _p.name.startswith("_test_"):
                continue
            try:
                out[rel] = _p.read_text(encoding="utf-8")
            except Exception:
                pass
        return out

    _ex = pathlib.Path(ROOT) / "config" / "config.example.yaml"
    if not _ex.exists():
        check("配置契约：能读到 config.example.yaml（否则本条不具判别力）",
              False, str(_ex))
    else:
        _keys = _leaf_keys(yaml.safe_load(_ex.read_text(encoding="utf-8")) or {})
        _src = _load_sources()
        _dead = [k for k in _keys if not _consumers(k, _src)]
        check("配置契约：每个配置键都有消费者（没有「配了不生效」的键）",
              not _dead, "无消费者的键: %s" % (_dead or "无"))
        # 变异：判据必须既不恒红也不恒绿
        check("变异：已知有消费者的键能被找到（判据不恒红）",
              bool(_consumers("database.host", _src)), "database.host")
        check("变异：凭空造的键被判为无消费者（判据不恒绿）",
              not _consumers("__no_such_key_probe_xyz__", _src),
              "__no_such_key_probe_xyz__")
        print("      （共扫 %d 个配置键）" % len(_keys))

    return report()


def report():
    print("\n" + "=" * 72)
    executed = len(PASS) + len(FAIL)
    declared = executed + len(SKIPS)
    if FAIL:
        print("  验收：%d/%d 通过  —— 有 %d 项失败" % (len(PASS), declared, len(FAIL)))
        for name, detail in FAIL:
            print("    FAIL: %s  %s" % (name, detail))
        print("=" * 72)
        return 1
    # A1：一条判据都没跑（total==0）绝不能算通过——那只会出现在入口崩溃、
    # 全量被 na()/skip() 吞掉、或收集逻辑失效时，退出 0 等于"什么都没测却说全绿"。
    if executed == 0 and not SKIPS:
        print("  验收：0 条判据被执行 —— 零账本不算通过（检查入口/收集逻辑）")
        print("=" * 72)
        return 1
    if NA:
        print("  （另有 %d 项判据在此环境不适用，已逐个标注 [N/A]）" % len(NA))
    if SKIPS:
        # A4：分母必须含未执行的判据，"5/5 通过 —— 有 3 项缺失"会被读成全绿。
        print("  验收：%d/%d 通过  —— 有 %d 项前置条件缺失、判据未执行"
              % (len(PASS), declared, len(SKIPS)))
        for name, detail in SKIPS:
            print("    SKIP: %s  %s" % (name, detail))
        print("  （跳过不计入通过；确认本机确实无法满足可加 --allow-skip 放行）")
        print("=" * 72)
        if "--allow-skip" in sys.argv:
            print("  [WARN] --allow-skip：跳过项按放行处理（%d 项仍未执行）" % len(SKIPS))
            return 0
        return 3
    print("  验收：%d/%d 通过%s" % (len(PASS), declared,
          ("（%d 项 N/A）" % len(NA)) if NA else ""))
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
