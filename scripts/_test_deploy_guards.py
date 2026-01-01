#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wizard_setup 的两个新守卫的单元测试（2026-10-01 缺陷修复配套）。

覆盖：
  1. **purge 必须跳过链接形态的根** —— 否则它会经 junction 把快照的凭据
     硬链接删掉，落库链路全线失效（实测 P1）。
  2. **KNOWN_AGENT_PATHS 必须含 Gemini CLI** —— 漏一个 harness 会让
     --link / --check-deploy / purge 三处守卫同时失效（实测：纳入后立刻
     从 .gemini 清出 6 个实体凭据残留）。
  3. **check_deployment 的「含凭据」检测必须真的会报**，且
     **--check-deploy 见到 leaked 必须 exit 1**（报出来却不拦住＝没有门禁）。
     含正向对照（无凭据不能报）与链接形态豁免（凭据属快照，是设计使然）。

为什么是单元测试而不是改 harness 根的端到端测试：那需要 unlink/deploy 真实
harness 根，副作用大且不可在 CI 跑。这里用「合成根 + monkeypatch
KNOWN_AGENT_PATHS」把判据本身验穿，不触碰任何真实 harness 根。

⚠️ 一条必须记住的教训（本条目的由来）：本文件曾声称第 3 项
「端到端的负向验证已人工做过一次（副本形态放真凭据 → 守卫报 🔴 含凭据）」，
但那次人工验证把探针放在了 `<root>/skills/_guardtest/config/db.password`，
而守卫查的是 `<root>/skills/auto-skills/config/db.password` —— **路径对不上，
守卫根本没被触发**，当时得到的「全部根内容一致、无凭据残留」是无意义的。
文档里写「验证过了」而实际没验到，比不写更危险：后来人会据此跳过这一步。
现在它由自动化判据守着，且带变异检查。
"""
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

SCRIPT = pathlib.Path(__file__).resolve().parent / "wizard_setup.py"
PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           ("  —— " + str(detail)[:150]) if detail else ""))


def main():
    spec = importlib.util.spec_from_file_location("wiz", SCRIPT)
    wiz = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wiz)

    # ---- 1. 链接形态跳过 ----
    names = [n for n, _ in wiz.KNOWN_AGENT_PATHS]
    check("KNOWN_AGENT_PATHS 含 Gemini CLI", any("Gemini" in n for n in names), names)

    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        # 造一个「链接形态」的根：target 是指向别处的 junction
        real = home / "real_snapshot"
        (real / "config").mkdir(parents=True)
        (real / "config" / "db.password").write_text("secret", encoding="utf-8")
        link_root = home / "linked_harness"
        link_root.mkdir()
        target = link_root / "auto-skills"
        rc = os.system('cmd /c mklink /J "%s" "%s" >nul 2>&1' % (target, real))
        is_junction = (rc == 0 and wiz._is_junction(target))
        check("测试装置：junction 建成功（否则本条不具判别力）", is_junction,
              "rc=%s" % rc)
        if not is_junction:
            print("    跳过后续判据（非 Windows 或无 junction 权限）")
        else:
            # junction 里的凭据「看起来存在」
            check("经 junction 能看到凭据（正是会被误删的形态）",
                  (target / "config" / "db.password").exists())
            # 调 purge：必须跳过，不能删
            saved = wiz.KNOWN_AGENT_PATHS
            try:
                wiz.KNOWN_AGENT_PATHS = [("测试链接根", link_root)]
                removed = wiz.purge_deployed_secrets(verbose=False)
            finally:
                wiz.KNOWN_AGENT_PATHS = saved
            check("purge 对链接形态的根返回空（不移交任何删除）",
                  removed == [], removed)
            check("purge 后真源凭据仍在（没被顺着链接删掉）",
                  (real / "config" / "db.password").exists())

        # ---- 2. 副本形态必须被清（守卫不能变成永真）----
        copy_root = home / "copy_harness"
        (copy_root / "auto-skills" / "config").mkdir(parents=True)
        (copy_root / "auto-skills" / "config" / "db.password").write_text(
            "stale", encoding="utf-8")
        saved = wiz.KNOWN_AGENT_PATHS
        try:
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", copy_root)]
            removed = wiz.purge_deployed_secrets(verbose=False)
        finally:
            wiz.KNOWN_AGENT_PATHS = saved
        check("purge 对副本形态仍会清（守卫没被改成永真）",
              len(removed) == 1, removed)
        check("清后副本里确实没了",
              not (copy_root / "auto-skills" / "config" / "db.password").exists())

    # ---- 3. check_deployment 的「含凭据」检测必须真的会报 ----
    #
    # 这一条补的是本文件 docstring 曾声称「已人工验证过」但**实际从未有效验证**
    # 的缺口：那次人工验证把探针放在了 <root>/skills/_guardtest/config/db.password，
    # 而守卫查的是 <root>/skills/auto-skills/config/db.password —— 路径对不上，
    # 守卫根本没被触发，得到的「OK」是无意义的。
    # 「校验器自己必须被负向测试打过」这条纪律在这里就是针对这种情况。
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        saved = wiz.KNOWN_AGENT_PATHS
        try:
            # 3a. 负向：副本形态 + 真凭据 → 必须报 leaked
            leak_root = home / "leak_harness"
            (leak_root / "auto-skills" / "config").mkdir(parents=True)
            (leak_root / "auto-skills" / "config" / "db.password").write_text(
                "leaked-secret", encoding="utf-8")
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", leak_root)]
            rows = wiz.check_deployment(verbose=False)
            st = rows[0]["status"] if rows else "(无行)"
            check("副本形态含凭据 → 判为 leaked", st == "leaked", st)
            check("leaked 行里列出了具体文件",
                  "config/db.password" in (rows[0].get("leaked") or []),
                  rows[0].get("leaked") if rows else None)
            # 凭据残留优先级必须高于「内容不同步」：这个副本缺一大堆文件，
            # 若被降级成 stale，使用者就看不到「这里有真凭据」这句关键信息。
            check("leaked 优先级高于 stale（否则关键信息被淹没）",
                  st == "leaked")

            # 3b. 正向对照：同样的根但**没有**凭据 → 不能报 leaked
            #     （证明判据不是恒红；没有这一条，3a 通过也说明不了什么）
            clean_root = home / "clean_harness"
            (clean_root / "auto-skills" / "config").mkdir(parents=True)
            wiz.KNOWN_AGENT_PATHS = [("测试净副本根", clean_root)]
            rows2 = wiz.check_deployment(verbose=False)
            st2 = rows2[0]["status"] if rows2 else "(无行)"
            check("无凭据的副本不报 leaked（判据不是恒红）",
                  st2 != "leaked", st2)

            # 3c. 链接形态豁免：链接根下的凭据属于快照（设计使然），不能报 leaked
            snap = home / "snap_for_link"
            (snap / "config").mkdir(parents=True)
            (snap / "config" / "db.password").write_text("x", encoding="utf-8")
            (snap / "SKILL.md").write_text("# x", encoding="utf-8")
            linkroot = home / "link_harness"
            linkroot.mkdir()
            lt = linkroot / "auto-skills"
            rc2 = os.system('cmd /c mklink /J "%s" "%s" >nul 2>&1' % (lt, snap))
            if rc2 == 0 and wiz._is_junction(lt):
                wiz.KNOWN_AGENT_PATHS = [("测试链接根", linkroot)]
                rows3 = wiz.check_deployment(verbose=False)
                st3 = rows3[0]["status"] if rows3 else "(无行)"
                check("链接形态不报 leaked（凭据属快照是设计使然）",
                      st3 != "leaked", st3)
            else:
                print("  [SKIP] 链接豁免判据（junction 未建成）")

            # 3d. 退出码：--check-deploy 见到 leaked 必须 exit 1
            #     否则守卫会「报出来但放过去」，等于没有门禁。
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", leak_root)]
            saved_argv = sys.argv
            try:
                sys.argv = ["wizard_setup.py", "--check-deploy"]
                code = None
                try:
                    wiz.main()
                    code = 0
                except SystemExit as e:
                    code = e.code
            finally:
                sys.argv = saved_argv
            check("--check-deploy 见 leaked 退出码为 1", code == 1, "exit=%s" % code)
        finally:
            wiz.KNOWN_AGENT_PATHS = saved

    # ---- 4. 变异检查：把 leaked 计算废掉，3a 必须变红 ----
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        leak_root = home / "leak2"
        (leak_root / "auto-skills" / "config").mkdir(parents=True)
        (leak_root / "auto-skills" / "config" / "db.password").write_text(
            "s", encoding="utf-8")
        saved = wiz.KNOWN_AGENT_PATHS
        saved_secrets = wiz.SECRET_FILES
        try:
            wiz.KNOWN_AGENT_PATHS = [("测试副本根", leak_root)]
            wiz.SECRET_FILES = ()          # 变异：判据看不到任何凭据
            rows = wiz.check_deployment(verbose=False)
            st = rows[0]["status"] if rows else "(无行)"
            check("变异：清空 SECRET_FILES 后不再报 leaked（证明判据有效）",
                  st != "leaked", st)
        finally:
            wiz.SECRET_FILES = saved_secrets
            wiz.KNOWN_AGENT_PATHS = saved

    # ── 新不变式（2026-10-02）：凭据只存私有层，不得再复制进各 Agent 根 ──
    # 由来：凭据原本在 config/ 下、并被硬链接进部署快照，于是 7 个根各持一份。
    # 现改为只存 .evolution/secrets/（私有层，随私人库多端同步），各根经
    # snapshot→真源 的 junction 读取。这条守卫防的是「以后有人又把凭据拷回
    # config/ 下」——那样会退回"七处各一份、改一处不同步"的老问题。
    LEGACY = ("config/db.password", "config/gateway.token", "config/gateway.url")
    # NEWREL 用 db.password 代表「经私有层能读到凭据」：gateway.token 已于
    # 2026-11-12 删除（无代码读取）。LEGACY 仍留着它的名字，防的是旧副本复活。
    NEWREL = pathlib.Path(".evolution") / "secrets" / "db.password"

    def _scan(paths):
        with_legacy, missing_new, n = [], [], 0
        for name, p in paths:
            root = p / "auto-skills"
            if not root.exists():
                continue
            n += 1
            if any((root / r).exists() for r in LEGACY):
                with_legacy.append(name)
            if not (root / NEWREL).exists():
                missing_new.append(name)
        return n, with_legacy, missing_new

    n_scanned, with_legacy, missing_new = _scan(wiz.KNOWN_AGENT_PATHS)
    check("扫到了 Agent 根（否则本条不具判别力）", n_scanned > 0,
          "扫到 %d 个" % n_scanned)
    check("没有任何 Agent 根留存 config/ 下的旧凭据", not with_legacy, with_legacy)
    check("每个 Agent 根都能经私有层读到凭据", not missing_new, missing_new)

    # 变异：造一个「旧路径又有凭据」的假根，扫描必须发现它。
    # 没有这一步，上面两条断言在扫描函数写坏时也会全绿。
    with tempfile.TemporaryDirectory() as tmp:
        fake = pathlib.Path(tmp) / "fake"
        (fake / "auto-skills" / "config").mkdir(parents=True)
        (fake / "auto-skills" / "config" / "gateway.token").write_text(
            "x", encoding="utf-8")
        _n, _wl, _mn = _scan([("变异根", fake)])
        check("变异：旧路径出现凭据时能被发现（证明判据有效）",
              _wl == ["变异根"], _wl)
        check("变异：同时该根被判为缺少新路径凭据（两个方向都在测）",
              _mn == ["变异根"], _mn)

    # ── 私有层（.evolution）的同步边界（2026-10-02） ──
    # 私有库是多端配置同步的核心依赖，它最容易出的两类问题是**方向相反**的：
    #   ① 把「每台机器各自产生」的运行时状态也同步上去 → 多端来回冲突
    #   ② 把 secrets/ 也排除掉 → 凭据根本同步不出去（换设备就配不起来）
    # 因此必须成对断言；只测一条会把另一条放过去。
    ROOT = pathlib.Path(__file__).resolve().parent.parent
    evo = ROOT / ".evolution"
    RUNTIME = ("db_spool", "db_health.json", "db_cleanup.json",
               "db_sync_errors.log", "archive",
               "hk-channel-state.json")
    # journal/ 是唯一的例外，且是**成对**的约束（见下面的两条断言）：
    # 它必须能被同步（否则跨端查不到「什么时候拉过、装了什么技能」），
    # 又必须每台机器只写自己的 ops-<主机名>.jsonl（否则同一个文件被多端
    # 追加会在 git 里打架）。只断言「忽略」→ 历史查不到；只断言「同步」→ 多端冲突。
    SECRET_REL = ("secrets/notify_channels.json", "secrets/db.password")
    # **声明允许被同步的路径**（白名单）。实际跟踪面必须完全落在这里面。
    ALLOW = ("config.yaml", "README.md", ".gitignore",
             # PROJECT.md / TIMELINE.md 在私有库**根目录**（2026-12-05 从 memory/ 搬出来）：
             # sync.enabled 默认关时 sync_evolution 用 pathspec 排除 memory/，放里面
             # 要么同步不出去、要么被 -f 强塞后静默过期。它们是跨端可读的事实源。
             "PROJECT.md", "TIMELINE.md",
             "custom_skills/", "obsidian_sync/", "profile/", "secrets/",
             "handoffs/", "journal/",
             # memory/ 是「跨 agent 共用记忆层」：默认 sync.enabled=false 时
             # 由 .git/info/exclude 挡在提交外（本机生效、不改共享 .gitignore），
             # 用户打开同步后它才会真的进跟踪面，所以这里要预先放行。
             "memory/",
             # registry/ 与 stats/ 都是**有意跨端同步**的事实源，不是运行期状态：
             # registry/ 是「换机器/换 Agent 接手」用的项目登记库（.evolution/.gitignore
             # 里专门写明了「不排除」的理由：事件流一机一文件、单端只追加）；
             # stats/ 是内部技能调用账本（skill-usage-<主机>.jsonl，同样一机一文件）。
             # 白名单过期会让这条守卫对「合法同步面」恒红，久了就没人看它了。
             "registry/", "stats/")

    if not (evo / ".git").exists():
        print("  [SKIP] 私有库未初始化（新装默认状态）—— 私有层断言不具判别力")
    else:
        def _ignored(rel):
            r = subprocess.run(
                ["git", "-C", str(evo), "-c", "safe.directory=*",
                 "check-ignore", "-q", rel],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return r.returncode == 0

        rt_bad = [r for r in RUNTIME if not _ignored(r)]
        check("私有库排除运行期状态（否则多端同步必然互相冲突）",
              not rt_bad, rt_bad)

        sec_bad = [s for s in SECRET_REL
                   if (evo / s).exists() and _ignored(s)]
        check("私有库的 secrets/ 未被排除（凭据必须能同步出去）",
              not sec_bad, sec_bad)

        # ── journal/ 的一机一文件契约（2026-11-12 起）──
        # 操作日志（拉取 / 技能下载 / 上传 / 记忆）要跨端可查，所以不能再整目录忽略；
        # 但同一个 jsonl 被多端追加必然在 git 里冲突，因此文件名必须带主机名。
        def _ok_journal_name(n):
            return n.startswith("ops-") and n.endswith(".jsonl")

        check("私有库不忽略 journal/（否则跨端查不到操作历史）",
              not _ignored("journal/ops-probe.jsonl"), "journal/ops-probe.jsonl")
        jdir = evo / "journal"
        bad_shape = [p.name for p in jdir.glob("*")
                     if p.is_file() and not _ok_journal_name(p.name)] if jdir.exists() else []
        check("journal/ 只放一机一文件的 ops-<主机>.jsonl（防多端追加冲突）",
              not bad_shape, bad_shape)
        check("变异：非一机一文件形状被判否（判据不恒绿）",
              not _ok_journal_name("sync.log"), "sync.log")

        # 变异：_ignored 必须真的有判别力。README.md 是被跟踪的普通文件，
        # 它**不该**被判为忽略；若 _ignored 恒真，这条会红。
        check("变异：未被忽略的文件被判为「未忽略」（证明 _ignored 有判别力）",
              not _ignored("README.md"), "README.md")

        # ── 白名单判据（2026-10-02 修严）──
        # 上面那个 RUNTIME 黑名单的宿命就是漏：本轮就漏掉了
        # `hk-channel-state.json`（通道自愈状态，每次探测都改写），
        # 它被跟踪进了私有库 → 多端同步必然冲突 + 产生噪音提交。
        # 所以改为**声明式白名单**：实际跟踪面必须完全落在 ALLOW 里，
        # 多一个文件就 FAIL（fail-closed）。新增状态文件时会立刻被抓住，
        # 不需要有人记得往黑名单里加名字。
        def _allowed(rel):
            return any(rel == a or rel.startswith(a) for a in ALLOW)

        _r = subprocess.run(
            ["git", "-C", str(evo), "-c", "safe.directory=*", "ls-files"],
            capture_output=True, encoding="utf-8", errors="replace")
        tracked = [l.strip() for l in _r.stdout.splitlines() if l.strip()]
        extra = [f for f in tracked if not _allowed(f)]
        check("私有库跟踪面没有「未声明」的文件（白名单外一律失败）",
              not extra, "多出: %s" % (extra or "无"))
        check("私有库确实跟踪到了文件（否则白名单判据不具判别力）",
              len(tracked) > 0, "共 %d 个" % len(tracked))

        # 变异：造一个白名单外的路径，_allowed 必须判否
        check("变异：白名单外的文件被判为未声明（判据不恒绿）",
              not _allowed("hk-channel-state.json"),
              "hk-channel-state.json")

    # ── 公开库：凭据路径必须在 .gitignore 里（结构不变式） ──
    # 不复刻提交钩子的内容扫描（那是另一套职责），这里只钉住"这些路径
    # 结构上不可能被提交"——这条没有任何其它地方覆盖。
    gi = ROOT / ".gitignore"
    if gi.exists():
        gtxt = gi.read_text(encoding="utf-8")
        must_ignore = [".evolution", "config/db.password",
                       "config/gateway.token", "config/gateway.url"]
        miss = [m for m in must_ignore if m not in gtxt]
        check("公开库 .gitignore 覆盖全部凭据路径", not miss, miss)

    # ── 守卫：_is_junction 不能把非链接重解析点当 junction ──
    # 旧实现只判属性位 0x400：OneDrive 云端占位(0x9000xxxx) 也带这个位，于是正常目录
    # 被当成链接、部署时静默跳过（agy 第 42 轮实测 _is_junction(cloud)=True）。
    _cd = pathlib.Path(os.environ.get("TEMP") or ".") / "_guard_cloud_tmp"
    _cd.mkdir(parents=True, exist_ok=True)
    _ls_orig = os.lstat

    class _CloudStat:
        st_file_attributes = 0x410
        st_reparse_tag = 0x9000001A
        st_mode = 0o40755

    try:
        os.lstat = lambda p: _CloudStat() if str(p).endswith("_guard_cloud_tmp") else _ls_orig(p)
        _isj = wiz._is_junction(_cd)
    finally:
        os.lstat = _ls_orig
        shutil.rmtree(_cd, ignore_errors=True)
    check("_is_junction 不把 OneDrive 云端占位当 junction", _isj is False, repr(_isj))

    # ── 守卫：link_agents 遇悬空链接必须重建，不能假报 copied ──
    # exists() 跟随链接，悬空 junction 返回 False → 既不幂等跳过也不挪走，mklink 失败后
    # 回退 connect_agents 又按 lexists 跳过复制，结果却记成 copied（agy 第 42 轮实测）。
    _t0 = pathlib.Path(os.environ.get("TEMP") or ".") / "_guard_link_tmp"
    shutil.rmtree(_t0, ignore_errors=True)
    _agent = _t0 / "agent"
    _agent.mkdir(parents=True)
    _miss = _t0 / "miss"
    _miss.mkdir()
    _tgt = _agent / "auto-skills"
    _mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(_tgt), str(_miss)],
                         capture_output=True, text=True)
    if _mk.returncode == 0:
        os.rmdir(str(_miss))                    # 目标消失 → 链接悬空
        _snap = _t0 / "snap"
        _snap.mkdir()
        (_snap / "SKILL.md").write_text("# ok", encoding="utf-8")
        _sp, _sb = wiz.KNOWN_AGENT_PATHS, wiz.build_dist
        try:
            wiz.KNOWN_AGENT_PATHS = [("FakeAgent", _agent)]
            wiz.build_dist = lambda: _snap
            _res = wiz.link_agents()
        finally:
            wiz.KNOWN_AGENT_PATHS, wiz.build_dist = _sp, _sb
            subprocess.run(["cmd", "/c", "rmdir", str(_tgt)], capture_output=True)
        check("link_agents 悬空链接被重建为真链接（不假报 copied）",
              "FakeAgent" in (_res.get("linked") or []) and not (_res.get("copied") or []),
              _res)
        shutil.rmtree(_t0, ignore_errors=True)
    else:
        shutil.rmtree(_t0, ignore_errors=True)
        print("  [SKIP] 本机无法创建 junction，悬空链接判据未执行")

    print()
    total = len(PASS) + len(FAIL)
    print("RESULT: %s (%d/%d)" % ("ALL_PASS" if not FAIL else "HAS_FAIL",
                                  len(PASS), total))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
