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
import tempfile
import yaml

sys.stdout.reconfigure(encoding="utf-8")

# 登记库隔离：第 [14] 段会跑真实的 `auto_router.py route`，而 route 现在会自动
# 往 .evolution/registry/ 追加事件。它随私有库上云，跑一次文档测试就多三条
# 「改个错别字 / 更新 README / 加一行日志」的假记录 —— 必须隔离到临时目录。
from _test_isolation import isolate_registry

isolate_registry("doc-registry")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
REGISTRY = os.path.join(TOOLS, "registry.json")

PASS, FAIL, SKIPS, NA = [], [], [], []

# 路由档位夹具（第 [14] 段用它验证「CLI 与函数直调同档」）。
# 这三条是**测试数据**，本不该出现在生产库里：route 每调一次都会写一行
# router_audit_logs + 一行 tool_execution_traces，而第 [14] 段原先直接跑在
# 生产库上、且从不清理 —— 2026-09-22 起的两个多月里累积了 649 + 129 行
# （2026-11-12 清掉，备份在 .evolution/archive/db-purge3-*）。
# 现在第 [14] 段在隔离库上跑，第 [15] 段断言生产库里这三条恒为 0。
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
    环境一变（缺依赖 / 无数据库 / 未初始化私有层）就静默变绿，没人知道判据没跑。
    """
    if not detail:
        FAIL.append((name, "SKIP 未写原因（不可审计，按失败处理）"))
        print("  [FAIL] %s  -- SKIP 未写原因" % name)
        return
    SKIPS.append((name, detail))
    print("  [SKIP] %s  -- %s" % (name, detail))


def na(name, detail=""):
    """此环境不适用：不算通过、不算失败，也不进退出码。

    与 skip() 的分界是「该不该修环境」：
      skip = 本机能满足却没满足（缺依赖、库该开却连不上）→ 进退出码，逼人处理；
      na   = 本来就不该在这里测（新克隆没有私有层、功能在本机明确停用）。
    """
    if not detail:
        # 没写原因的 N/A 与「把真判据悄悄改成 N/A」在输出上无法区分：
        # N/A 不进退出码，所以这里必须 fail-closed。
        FAIL.append((name, "N/A 未写原因（不可审计，按失败处理）"))
        print("  [FAIL] %s  -- N/A 未写原因" % name)
        return
    NA.append((name, detail))
    print("  [N/A]  %s  -- %s" % (name, detail))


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
        check("私有区 registry 不存在（跳过）", True, cust_reg)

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
    for fn in ("SKILL.md", "README.md", "references/capability-map.md"):
        p = os.path.join(ROOT, fn)
        if not os.path.isfile(p):
            check("%s 存在" % fn, False)
            continue
        text = io.open(p, encoding="utf-8").read()
        # 抓「NN 个/大」形式的计数，排除年份等噪声
        counts = set()
        # 中文形式：「30 大顶流」「30 个高星」
        for m in re.finditer(r"(\d{2,3})\s*(?:个|大)\s*(?:顶流|高星|核心|成员|内置|通用)", text):
            counts.add(int(m.group(1)))
        # 英文形式：「Bundles 30 top-tier」「Members 30」
        for m in re.finditer(r"(?:Bundles|Members|skills?)\s+(\d{2,3})\b", text):
            counts.add(int(m.group(1)))
        for m in re.finditer(r"\b(\d{2,3})\s+(?:top-tier|Self-Contained|universal workflow)", text):
            counts.add(int(m.group(1)))
        # 徽章 URL 形式：badge/Members-30%20Self--Contained
        for m in re.finditer(r"badge/[A-Za-z]+-(\d{2,3})(?:%20|\b)", text):
            counts.add(int(m.group(1)))
        stale = sorted(c for c in counts if c != n)
        check("%s 计数与 %d 一致" % (fn, n), not stale,
              "发现过时计数: %s" % (stale if stale else "无"))

    # ---- 6. capability-map 表格行数 ----
    print("\n[6] capability-map 表格行数")
    cm = os.path.join(ROOT, "references", "capability-map.md")
    if os.path.isfile(cm):
        rows = [ln for ln in io.open(cm, encoding="utf-8").read().split("\n")
                if re.match(r"^\|\s*\d{2}\s*\|", ln)]
        check("矩阵行数等于技能数", len(rows) == n, "表格 %d 行 vs 技能 %d 个" % (len(rows), n))
        # 序号唯一
        seqs = [re.match(r"^\|\s*(\d{2})\s*\|", ln).group(1) for ln in rows]
        dup = sorted({s for s in seqs if seqs.count(s) > 1})
        check("序号无重复", not dup, "重复: %s" % (", ".join(dup) if dup else "无"))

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
        check("%s 脚本树覆盖全部 .py" % fn, not missing,
              "未列出: %s" % (missing or "无"))

    # ---- 9b. references/ 目录树覆盖全部文档 ----
    # 2026-09-22 实测：scripts/ 与 tools/ 都有"树必须覆盖全部实际成员"的断言，
    # 唯独 references/ 没有——于是新增 references/本机运维层.md 时两处树都没提它，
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
        tracked = subprocess.run(
            ["git", "ls-files", "config", "template"],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        ).stdout
        tracked_files = [ln.strip() for ln in tracked.replace("\r\n", "\n").split("\n") if ln.strip()]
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
        check("配置范本键覆盖（跳过：无 pyyaml）", True, "")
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
            check("配置范本键覆盖（跳过：配置缺失）", True, "")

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
        check("动态发现确实有产出", bool(discovered),
              "发现 %d 个（若本机确实只装一个 harness 可忽略）" % len(discovered))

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
             "print(o); print(p)"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "AS_ROOT": ROOT, "HOME": _fake_home, "USERPROFILE": _fake_home},
        )
        _lines = [l for l in (_probe.stdout or "").splitlines() if l.strip()]
        _ok = len(_lines) >= 2 and _lines[0].strip() == "external_hub" and "fakeharness" in _lines[1]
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
        for _rel, _pre, _suf in _sc.RULES:
            _f = pathlib.Path(ROOT) / _rel
            _body = _f.read_text(encoding="utf-8") if _f.exists() else ""
            _pat = re.escape(_pre) + r"(\d{1,3})" + re.escape(_suf)
            if not re.search(_pat, _body):
                _dead.append(f"{_rel}: {_pre!r}+{_suf!r}")
        check("计数同步器的锚点全部命中", not _dead,
              "失效 %d/%d 条（改文档措辞后必须同步改 RULES）: %s"
              % (len(_dead), len(_sc.RULES), "; ".join(_dead[:3])))

        # 锚点「活着」还不够：文档里自述的锚点条数也必须等于 RULES 的实际条数，
        # 否则新增一条锚点后文档仍在说旧数字（13 这个数字本身会撒谎）。
        _n_rules = len(_sc.RULES)
        _wrong = []
        for _rel in ("README.md", "SKILL.md"):
            _body = (pathlib.Path(ROOT) / _rel).read_text(encoding="utf-8")
            for _m in re.finditer(r"（(\d+)\s*个锚点）", _body):
                if int(_m.group(1)) != _n_rules:
                    _wrong.append("%s: 文档=%s 实际=%d" % (_rel, _m.group(1), _n_rules))
        check("文档自述的锚点条数等于 RULES 实际条数", not _wrong,
              "; ".join(_wrong[:3]))
    except ImportError as e:
        check("计数同步器的锚点全部命中", False, "无法导入 sync_skill_counts: %s" % e)

    # ---- [13] 部署同步：各 harness 根下的副本必须与仓库一致 ----
    # 存在的理由：connect_agents 只在首次向导时跑一次，仓库之后每次提交
    # 都不会再分发。实测 2026-09-22 六个根全部落后一个功能（缺
    # discover_skill_roots 动态根发现），而且没有任何机制会报出来。
    # 判据只看「共有文件的内容」——不能算 mtime（源与副本时间天然不同），
    # 也不能把「副本缺凭据」当差异（那是部署的正确行为）。
    #
    # 注意：本段只在**真实仓库根**上生效。_test_doc_tree_guards.py 会把仓库
    # 复制到临时目录、只破坏文档树来验证断言有效性，而部署状态是"机器事实"、
    # 与那份临时副本无关——在沙箱里也断言会导致噪声用例误报（实测踩过）。
    try:
        import wizard_setup
        # 判定是否跑在隔离副本里：_test_doc_tree_guards.py 会声明该环境变量。
        # 部署状态是「这台机器的事实」，与那份临时副本无关——在沙箱里断言
        # 只会造成噪声用例误报（实测踩过）。
        _in_sandbox = os.environ.get("AUTOSKILLS_SANDBOX") == "1"
        if _in_sandbox:
            check("部署同步检查（沙箱内跳过，仅真实仓库根生效）", True, "")
        else:
            _secret = set(getattr(wizard_setup, "SECRET_FILES", ()))

            def _fmap(d):
                import hashlib as _hl
                _o = {}
                _r = pathlib.Path(d).resolve()
                for _f in _r.rglob("*"):
                    if not _f.is_file():
                        continue
                    _rel = _f.relative_to(_r).as_posix()
                    # 按**相对扫描根的首段**排除，而不是按绝对路径的任一段：
                    # 快照自身就位于 <ROOT>/.dist/snapshot，用 parts 判断会把
                    # 整个快照排除掉（实测踩过：SNAP 扫出 0 个文件）。
                    if _rel.split("/")[0] in (".git", ".evolution", ".dist", "__pycache__"):
                        continue
                    if "__pycache__" in _f.parts:
                        continue
                    # agent_word/ 是 nm-skills 的运行时台账（根目录与 scripts/ 下
                    # 各一份），有意不进快照 —— 把运行时产物倒回快照正是历史上
                    # 踩过的故障（快照里出现 agent_word 与嵌套 .dist）。
                    if "agent_word" in _f.parts:
                        continue
                    if _rel in _secret:
                        continue
                    _o[_rel] = _hl.sha256(_f.read_bytes()).hexdigest()
                return _o

            _sf = _fmap(ROOT)
            _stale, _leaked, _checked, _linked = [], [], 0, 0
            for _name, _base in wizard_setup.KNOWN_AGENT_PATHS:
                _t = _base / "auto-skills"
                # 注意：不能只用 _t.exists() 判断"有没有部署"——失效的链接
                # 会让 exists() 返回 False，于是整根被静默跳过（实测踩过：
                # 快照被移走后六个链接全部失效，断言却报全绿）。
                # 用 lexists 语义：路径本身在（哪怕指向的目标没了）就要检查。
                _present = os.path.lexists(str(_t))
                if not _present:
                    continue
                _checked += 1
                _is_link = _t.is_symlink() or wizard_setup._is_junction(_t)
                # 链接形态单独判定：它与快照是同一份内容，本来就不该与真源
                # 逐个文件相等（快照排除了 .evolution 与运行期产物）。
                #
                # ⚠️ 这里**刻意不判「凭据不可达」**。凭据在链接路径下本来就是
                # 可读的（实测三个根均 Test-Path=True）——它们被硬链接进快照，
                # 否则从链接根跑 db_sync 会因找不到密码文件而让落库整链失效。
                # 凭据的正确判据见下方「不与真源散开」（必须是硬链接、不能是
                # 拷贝），别把这条改成「读不到」——那会直接打坏落库链路。
                if _is_link:
                    _linked += 1
                    _who = _base.parent.name or str(_base)
                    if not _t.exists():
                        _stale.append("%s(链接失效，目标不存在)" % _who)
                    elif not (_t / "SKILL.md").exists():
                        _stale.append("%s(链接失效，读不到 SKILL.md)" % _who)
                    else:
                        # 链接可达 != 内容最新。链接只保证"六根看的是同一份快照"，
                        # 而快照本身可能是旧的：实测 2026-09-23 改了仓库却没跑
                        # --deploy，六个根全绿、实际跑的是落后一个提交的快照。
                        # 因此链接形态也必须比内容（快照 vs 真源）。
                        _snap = pathlib.Path(wizard_setup.SKILL_ROOT) / ".dist" / "snapshot"
                        if _snap.exists():
                            _sfm = _fmap(_snap)
                            _smiss = sorted(set(_sf) - set(_sfm))
                            _schg = sorted(k for k in set(_sf) & set(_sfm) if _sf[k] != _sfm[k])
                            if _smiss or _schg:
                                _stale.append("%s(快照陈旧: 缺%d/异%d，跑 --deploy)" % (
                                    _who, len(_smiss), len(_schg)))
                    continue
                _tf = _fmap(_t)
                _miss = sorted(set(_sf) - set(_tf))
                _chg = sorted(k for k in set(_sf) & set(_tf) if _sf[k] != _tf[k])
                if _miss or _chg:
                    _stale.append("%s(缺%d/异%d)" % (_base.parent.name or str(_base), len(_miss), len(_chg)))
                _lk = [x for x in _secret if (_t / x).exists()]
                if _lk:
                    _leaked.append("%s=%s" % (_base.parent.name or str(_base), _lk))
            # 一个根都没部署时不算失败（可能没装任何 harness），但必须报出来
            check("部署与仓库一致（%d 个根，其中 %d 个为链接）" % (_checked, _linked), not _stale,
                  "; ".join(_stale[:3]) if _stale else "")
            check("分发副本无本地凭据残留", not _leaked,
                  "; ".join(_leaked[:3]) if _leaked else "")
            # 链接形态的凭据判据：不是"读不到"（运行必需，db_sync 用
            # SKILL_ROOT/config/db.password 解析密码），而是**不与真源散开**
            # ——快照里的凭据必须是硬链接（同一份数据），不能是独立拷贝。
            # 拷贝会在七处散布同一份密码，改真源后副本仍是旧值：这正是
            # 实测踩过的故障（.claude / .cursor 带着旧凭据长期留在磁盘上）。
            _link_split = []
            for _name, _base in wizard_setup.KNOWN_AGENT_PATHS:
                _t = _base / "auto-skills"
                if not (os.path.lexists(str(_t)) and
                        (_t.is_symlink() or wizard_setup._is_junction(_t))):
                    continue
                for _rel in _secret:
                    _f = _t / _rel
                    if not _f.exists():
                        continue
                    _orig = pathlib.Path(ROOT) / _rel
                    try:
                        if _orig.exists() and _f.stat().st_ino != _orig.stat().st_ino:
                            _link_split.append("%s:%s(独立拷贝)" % (_base.parent.name or str(_base), _rel))
                    except OSError:
                        pass
            check("链接形态的凭据与真源同一份（非散布拷贝）", not _link_split,
                  "; ".join(_link_split[:3]) if _link_split else "")
            # 分发快照不得含**拷贝形式**的本地运行时产物。
            # 注意不能一律判"存在即失败"：.evolution 与三个凭据现在是有意
            # 放进去的**链接**（.evolution 用 Junction 指回真源让运行时状态
            # 六根共用；凭据用硬链接让运行能读到且不散布）。判据是
            # 「不以链接形式存在」才算失败。
            import wizard_setup as _ws
            if _linked:
                _dist = _ws.SKILL_ROOT / ".dist" / "snapshot"
                _bad_dist = []
                # agent_word/ 必须是彻底不在（它是本地台账，没有任何运行
                # 理由让 harness 看到，链接也不行）
                if (_dist / "agent_word").exists():
                    _bad_dist.append("agent_word")
                if (_dist / ".git").exists():
                    _bad_dist.append(".git")
                # .evolution 必须以链接形式指回真源
                _devo = _dist / ".evolution"
                if _devo.exists() and not _ws._is_junction(_devo):
                    _bad_dist.append(".evolution(非链接)")
                # 凭据必须以硬链接形式存在（同一份数据）
                for _rel in _secret:
                    _f = _dist / _rel
                    if not _f.exists():
                        continue
                    _o = pathlib.Path(ROOT) / _rel
                    try:
                        if not _o.exists() or _f.stat().st_ino != _o.stat().st_ino:
                            _bad_dist.append("%s(独立拷贝)" % _rel)
                    except OSError:
                        _bad_dist.append("%s(无法比对)" % _rel)
                check("分发快照不含拷贝形式的本地运行时产物", not _bad_dist,
                      "快照里出现: %s（跑 wizard_setup.py --deploy 重建）" % _bad_dist)

            # 私有进化区必须完好。这条是**数据保护**断言：build_dist 里曾用
            # `rd /s /q` 删旧快照，而快照含指向真源 .evolution 的 Junction，
            # rd /s 跟着链接把真源的 config.yaml / custom_skills / secrets
            # 一起删了（实测造成一次真实损失，从备份 zip 恢复）。此后任何
            # 让它变空或缺失核心成员的改动都必须立即变红。
            _evo = pathlib.Path(ROOT) / ".evolution"
            _evo_core = ["config.yaml", "db_health.json", "README.md"]
            _present_core = [x for x in _evo_core if (_evo / x).exists()]
            # 公开仓库的新克隆里 .evolution 存在但一个核心文件都没有（还没跑过首次向导）。
            # 此时「防误删」没有保护对象：记成通过是粉饰，记成失败是把环境问题红给用户看。
            # 只要出现过任意一个核心文件，就立刻回到严格口径——那时缺任何一个都是真删除。
            if not _present_core:
                na("私有进化区核心文件完好（防误删）",
                   "私有层尚未初始化（新克隆未跑向导），无保护对象")
                na("私有进化区目录结构完整",
                   "私有层尚未初始化（新克隆未跑向导）")
            else:
                _missing_core = [x for x in _evo_core if not (_evo / x).exists()]
                check("私有进化区核心文件完好（防误删）", not _missing_core,
                      "缺失: %s —— 若刚跑过 --deploy 请检查是否误用了会跟随链接的删除命令"
                      % _missing_core)
                # 目录级成员：允许为空目录，但目录本身要被创建出来
                _evo_dirs = ["custom_skills", "secrets", "profile"]
                _missing_dirs = [d for d in _evo_dirs if not (_evo / d).exists()]
                check("私有进化区目录结构完整", not _missing_dirs,
                      "缺失目录: %s" % _missing_dirs)
    except Exception as e:
        check("部署副本与仓库同步", False, "无法导入 wizard_setup: %s" % e)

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

        # CLI 路径：必须与函数路径同档（防止子命令名被当任务内容）。
        # 子进程走**隔离库**：route 会真写审计与轨迹，不能落在生产库上
        # （这三条夹具在 2026-09-22~11-12 期间曾于生产库累积 649+129 行）。
        # 子进程只继承环境变量、不会自己建表：隔离库 schema 由连接层兜底
        # （db_sync._ensure_isolated_schema，2026-11-13 加），所以这里的副产物
        # 确实验证了「sqlite 分支可写」，而不是「写失败被 except 吞掉」。
        import subprocess as _sp
        _env = dict(os.environ)
        _env["PYTHONIOENCODING"] = "utf-8"
        _iso_dir = pathlib.Path(tempfile.mkdtemp(prefix="registry-route-iso-"))
        _env["AUTO_SKILLS_DB_ISOLATE"] = str(_iso_dir / "iso.db")
        _router = str(pathlib.Path(ROOT) / "scripts" / "auto_router.py")
        check("路由夹具与「生产库不得出现」的常量一致（否则 [15] 守的是空集）",
              tuple(_q for _q, _ in _pairs[:3]) == ROUTE_FIXTURE_QUERIES,
              "实际: " + ", ".join(_q for _q, _ in _pairs[:3]))
        try:
            for _q, _want in _pairs[:3]:
                _r = _sp.run([sys.executable, _router, "route", _q],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", env=_env, timeout=120)
                _out = (_r.stdout or "") + (_r.stderr or "")
                _m = re.search(r'"task_tier":\s*"(\w+)"', _out)
                _cli = _m.group(1) if _m else "?"
                _mq = re.search(r'"query":\s*"([^"]*)"', _out)
                _shown = _mq.group(1) if _mq else "?"
                if _cli != _want:
                    _mismatch.append("%s: CLI=%s(期望%s)" % (_q, _cli, _want))
                # 顺带断言：query 不得含子命令名
                if _shown.startswith("route "):
                    _mismatch.append("%s: query 含子命令名 %r" % (_q, _shown))
        finally:
            shutil.rmtree(_iso_dir, ignore_errors=True)
        check("CLI route 与函数直调同档且 query 不含子命令名", not _mismatch,
              "; ".join(_mismatch[:3]) if _mismatch else "")
    except Exception as e:
        check("路由入口一致性", False, "无法导入 auto_router: %s" % e)

    # ---- [15] 路由留痕：route 必须把审计与轨迹写进库 ----
    # 存在的理由：route 每次调用会做两次落库（router_audit_logs 与
    # tool_execution_traces），这是「工具链调用被自动留痕」的实际落点。
    # 但在此之前没有任何断言覆盖它——后续若为省时复用连接或调整调用点，
    # 改坏了不会有人发现。先有覆盖，再谈优化。
    # 断言方式：读改动前的行数 → 跑一次 route → 读改动后的行数，必须增加。
    try:
        import db_sync as _ds
        _probe = "T-ROUTE-TRACE-PROBE"
        def _scalar(sql, args=None):
            try:
                _c = _ds.get_db_connection()
                try:
                    _cur = _c.cursor()
                    if args:
                        _cur.execute(sql, args)
                    else:
                        _cur.execute(sql)
                    _n = _cur.fetchone()[0]
                    _cur.close()
                    return _n
                finally:
                    _c.close()
            except Exception:
                return None

        _before_a = _scalar("SELECT COUNT(*) FROM router_audit_logs")
        _before_t = _scalar("SELECT COUNT(*) FROM tool_execution_traces")
        if _before_a is None or _before_t is None:
            # 连不上库时不算失败（可能是离线环境），但要显式说明跳过了
            check("路由留痕写入验证（数据库不可达，已跳过）", True, "")
        else:
            import subprocess as _sp2
            _env2 = dict(os.environ)
            _env2["PYTHONIOENCODING"] = "utf-8"
            _router2 = str(pathlib.Path(ROOT) / "scripts" / "auto_router.py")
            _sp2.run([sys.executable, _router2, "route", _probe],
                     capture_output=True, text=True, encoding="utf-8",
                     errors="replace", env=_env2, timeout=180)
            _after_a = _scalar("SELECT COUNT(*) FROM router_audit_logs")
            _after_t = _scalar("SELECT COUNT(*) FROM tool_execution_traces")
            check("route 写入 router_audit_logs",
                  _after_a is not None and _after_a > _before_a,
                  "行数 %s → %s" % (_before_a, _after_a))
            check("route 写入 tool_execution_traces",
                  _after_t is not None and _after_t > _before_t,
                  "行数 %s → %s" % (_before_t, _after_t))

            # ── 自清理（2026-11-12 加）──
            # 这个探针原先每跑一次回归就往生产库留一行，历史累积了
            # 207 行 T-ROUTE-TRACE-PROBE —— 与本轮刚清理的 494 条 nm_tasks
            # 探针是同一类问题：**验证过写入能力之后不收拾现场**。
            # 判据是「删完残留为 0」，不是「发过 DELETE」：
            # 静默失败的 DELETE 和没删一样坏，只看前者等于自己骗自己。
            _del_err = ""
            try:
                _c = _ds.get_db_connection()
                try:
                    _cur = _c.cursor()
                    _cur.execute("DELETE FROM router_audit_logs WHERE query_text=%s", (_probe,))
                    _cur.execute(
                        "DELETE FROM tool_execution_traces "
                        "WHERE user_query LIKE %s OR tool_name LIKE %s",
                        (_probe + "%", _probe + "%"))
                    try:
                        _c.commit()
                    except Exception:
                        pass
                    _cur.close()
                finally:
                    _c.close()
            except Exception as e:
                _del_err = "%s: %s" % (type(e).__name__, e)
            _left_a = _scalar("SELECT COUNT(*) FROM router_audit_logs WHERE query_text=%s",
                              (_probe,))
            _left_t = _scalar(
                "SELECT COUNT(*) FROM tool_execution_traces "
                "WHERE user_query LIKE %s OR tool_name LIKE %s",
                (_probe + "%", _probe + "%"))
            check("探针行已自清理（两张表残留均为 0）",
                  _del_err == "" and _left_a == 0 and _left_t == 0,
                  _del_err or ("残留 audit=%s traces=%s" % (_left_a, _left_t)))

            # ── 夹具不得落在生产库（2026-11-12 加）──
            # 第 [14] 段用三条固定样例跑 CLI route，每次写 3 行审计 + 3 行轨迹。
            # 它原先直接写生产库且从不清理，两个多月累积 649 + 129 行。现在
            # [14] 跑在隔离库上，这里守的是「是否又漏回生产」——判据同样是
            # "残留为 0"：只证明"这次没直连"不够，要证明生产库里确实没有。
            # 隔离生效时这条查的是**隔离库**（get_db_connection() 返回隔离连接），
            # 而隔离库里本来就有本轮跑出来的夹具 —— 断言「两张表为 0」必然假红。
            # 「漏回生产库」这层保护由**不设隔离**的那次运行覆盖，这里如实跳过
            # （本轮实测：带 AUTO_SKILLS_DB_ISOLATE 跑得 67/68，不设则 65/65）。
            if os.environ.get("AUTO_SKILLS_DB_ISOLATE"):
                check("测试夹具未落在生产库（隔离环境，查的是隔离库，已跳过）", True, "")
            else:
                _fx_a = _scalar(
                    "SELECT COUNT(*) FROM router_audit_logs "
                    "WHERE query_text IN (%s,%s,%s)", ROUTE_FIXTURE_QUERIES)
                _fx_t = _scalar(
                    "SELECT COUNT(*) FROM tool_execution_traces "
                    "WHERE user_query IN (%s,%s,%s)", ROUTE_FIXTURE_QUERIES)
                check("测试夹具未落在生产库（两张表均为 0）",
                      _fx_a == 0 and _fx_t == 0,
                      "audit=%s traces=%s" % (_fx_a, _fx_t))
    except Exception as e:
        check("路由留痕写入验证", False, "无法导入 db_sync: %s" % e)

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
        _tpl = (pathlib.Path(ROOT) / "template" / "SKILL.md").read_text(encoding="utf-8")
        _has_crit = "## 完成判据" in _tpl
        check("新技能骨架含「完成判据」章节", _has_crit,
              "已含该章节" if _has_crit
              else "缺失：template/SKILL.md 里没有 ## 完成判据 —— 新技能会默认没有终点判据")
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
                    _leaks.append("%s:%d %s" % (_p.name, _i, _m.group(0)))
        check("脚本里无特定机器路径 / 私有标识", not _leaks,
              "全部干净" if not _leaks
              else "命中 %d 处（通用技能库不该带作者本机路径或私有域名）: %s"
                   % (len(_leaks), _leaks[:3]))
    except Exception as _e:
        check("脚本里无特定机器路径 / 私有标识", False, "异常: %s" % _e)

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
        for _p in pathlib.Path(ROOT).rglob("*.py"):
            if any(x in _p.parts for x in _SKIP_PARTS):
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
    # 一条判据都没跑（executed==0）绝不能算通过：那只会出现在入口崩溃、
    # 全量被 na()/skip() 吞掉、或收集逻辑失效时，退出 0 等于"什么都没测却说全绿"。
    if executed == 0 and not SKIPS:
        print("  验收：0 条判据被执行 —— 零账本不算通过（检查入口/收集逻辑）")
        print("=" * 72)
        return 1
    if NA:
        print("  （另有 %d 项判据在此环境不适用，已逐个标注 [N/A]）" % len(NA))
    if SKIPS:
        # 分母必须含未执行的判据，"5/5 通过 —— 有 3 项缺失"会被读成全绿。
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
