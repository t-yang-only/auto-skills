#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""退出码契约：连不上 / 推不上 时进程必须非零退出，不许静默报成功。

背景（agy 第 55 轮 High #8，两处均复现过）：
  · `wizard_setup.py --connect-agents` 完全不看 robocopy 返回码：robocopy 报 16
    （严重错误）时照样打印「[+] 成功连接至」、把该 Agent 写进 connected_agents，
    进程 rc=0 —— CI 与自动化无法判断到底连上没有。
  · `sync_evolution.py -m ...` 丢弃 `sync_private_evolution()` 的返回值，而该函数
    又无条件 `return True`：配了远端但 push 失败时，进程仍 rc=0。

本套件用**故障注入**验证两处的映射：把 subprocess.run 换成返回固定 rc 的假进程、
把 sync_private_evolution 换成返回 False 的桩，全程不碰真实配置与真实远端。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# 本套件会 import wizard_setup / sync_evolution（碰到配置与账本路径），
# 因此必须先钉住隔离目录再导入——这是 _test_ledger_isolation 的 L10 要求，
# 也是真跑时不让测试写进真实账本的前提。
_ISO = tempfile.mkdtemp(prefix="exitcodes-iso-")
for _k in ("AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_DB_ISOLATE", "AUTO_SKILLS_JOURNAL_DIR"):
    os.environ[_k] = _ISO

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_isolation import make_directory_link

# 必须在 import wizard_setup 之前隔离配置路径：`pull_persona_traits` 的模块级
# `_cfg_str` 会调 load_config()，若还指向真实仓库就会凭空写出
# `config/config.yaml`（agy 第 90 轮 R90-3）。
import config_manager as _cm_early
_cm_early.CONFIG_DIR = Path(_ISO) / "config"
_cm_early.CONFIG_FILE = Path(_ISO) / "config" / "config.yaml"
_cm_early.EVOLUTION_OVERRIDE = Path(_ISO) / ".evolution" / "config.yaml"

# 先留好真函数引用：_prepare_wizard 会用桩替换它们（避免碰真实根与真实配置），
# 而功能级判据必须跑真实现，否则测的是桩、永远绿。
import wizard_setup as _wz_mod
_REAL_PURGE = _wz_mod.purge_deployed_secrets
_REAL_CHECK = _wz_mod.check_deployment
# subprocess.run 也被前面的用例换成了桩（它是模块属性、全局共享），
# 需要真跑 mklink 的用例必须换回来。
_REAL_SUBPROC_RUN = subprocess.run
_REAL_SET_VALUE = _wz_mod.config_manager.set_value
_REAL_UPDATE_VALUE = _wz_mod.config_manager.update_value
_REAL_SAVE_CONFIG = _wz_mod.config_manager.save_config
_REAL_LOAD_CONFIG = _wz_mod.config_manager.load_config
_REAL_RUN_AUTO_SETUP = _wz_mod.run_auto_setup
_REAL_DEPLOY_AGENTS = _wz_mod.deploy_agents
_REAL_LINK_AGENTS = _wz_mod.link_agents
_REAL_BUILD_DIST = _wz_mod.build_dist
_REAL_WIZARD_ROOT = _wz_mod.SKILL_ROOT
_REAL_CONNECT_AGENTS = _wz_mod.connect_agents
_REAL_COPY_PAYLOAD = _wz_mod._copy_payload
_REAL_IS_CONFIGURED = _wz_mod.config_manager.is_configured
_REAL_UNLINK_AGENTS = _wz_mod.unlink_agents
_REAL_KNOWN_AGENT_PATHS = _wz_mod.KNOWN_AGENT_PATHS
_REAL_SCAN_LOCAL_AGENTS = _wz_mod.scan_local_agents
_REAL_SKILL_ROOT = _wz_mod.config_manager.SKILL_ROOT
_REAL_CONFIG_DIR = _wz_mod.config_manager.CONFIG_DIR
_REAL_CONFIG_FILE = _wz_mod.config_manager.CONFIG_FILE
_REAL_EXAMPLE_CONFIG = _wz_mod.config_manager.EXAMPLE_CONFIG
_REAL_EVOLUTION_OVERRIDE = _wz_mod.config_manager.EVOLUTION_OVERRIDE

PASS = 0
FAIL = []


SKIPS = []


def skip(msg):
    """前置条件缺失（缺 pyyaml / 无符号链接权限 / 无 junction），判据未执行。

    以前 101 处只 print 一行 [SKIP]，尾部仍打印「{PASS}/{PASS} ALL PASS」
    并 return 0 —— 本机少 23 条判据没跑，验收照样全绿（agy 第 39 轮实测）。
    """
    SKIPS.append(msg)
    print(f"  [SKIP] {msg}")


def ck(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL.append(name)
        print(f"  [FAIL] {name} :: {detail}")


def _prepare_wizard():
    import wizard_setup as w

    td = Path(tempfile.mkdtemp(dir=_ISO))
    w.SKILL_ROOT = td / "source"
    w.SKILL_ROOT.mkdir()
    (w.SKILL_ROOT / "SKILL.md").write_text("synthetic", encoding="utf-8")
    # 返回码用例与平台无关，统一跑 Windows 复制程序的真实参数与退出码映射。
    w._copy_payload = w._robocopy
    (td / "skills").mkdir()
    w.KNOWN_AGENT_PATHS = [("probe", td / "skills")]
    # 绝不写真实配置 / 绝不真去清理真实根
    w.config_manager.set_value = lambda *a, **k: None
    w.config_manager.update_value = lambda key, fn: w.config_manager.set_value(key, fn([]))
    w.purge_deployed_secrets = lambda *a, **k: None
    return w


class _RC:
    """`subprocess.run` 的最小替身。

    必须带 stdout/stderr：某用例把全局 `subprocess.run` 换成它又忘还原时，
    后续真正读 `p.stdout` 的用例会崩在 `AttributeError`（agy 第 85 轮缺陷 3）。
    """

    def __init__(self, rc, stdout: str = "", stderr: str = ""):
        self.returncode = rc
        self.stdout = stdout
        self.stderr = stderr


def _fixture_link(path, target, *, hard=False, required=False):
    """仅在合成临时目录中建立真实链接，无需 cmd.exe 或管理员权限。"""
    path, target = Path(path), Path(target)
    temp = Path(tempfile.gettempdir()).resolve()
    if any(not p.parent.resolve(strict=True).is_relative_to(temp) for p in (path, target)):
        raise RuntimeError("链接夹具越出隔离目录")
    try:
        if hard:
            os.link(target, path)
        elif not make_directory_link(path, target, require_junction=False):
            raise OSError("无法创建测试目录链接")
        return _RC(0)
    except (OSError, NotImplementedError) as error:
        if required:
            raise
        return _RC(1, stderr=type(error).__name__)


def _real_directory_link(link):
    """T80/T85 使用平台原生目录链接，避免把没有建立链接的夹具算作通过。"""
    if os.name == "nt" and hasattr(__import__("_winapi"), "CreateJunction"):
        return getattr(link.lstat(), "st_reparse_tag", 0) == 0xA0000003
    return link.is_symlink()


def _copied_one(cmd, **kwargs):
    """真实准备候选文件，再返回“已复制 1 个文件”。空目录不能冒充成功复制。"""
    assert cmd[0] == "robocopy" and "/MIR" not in cmd
    src, stage = Path(cmd[1]), Path(cmd[2])
    assert src.parent.parent == Path(_ISO) and stage.parent.parent == src.parent
    assert stage.is_dir() and not any(stage.iterdir())
    (stage / "SKILL.md").write_bytes((src / "SKILL.md").read_bytes())
    return _RC(1)


_REAL_SYNC_PRIVATE = None


def _real_sync_private():
    """惰性捕获 `sync_private_evolution` 的真实现（首次调用时）。

    必须在**任何用例替换它之前**捕获：case_sync_exit 会把它换成 lambda，
    那时再取就会把桩当成真实现（agy 第 85 轮缺陷 3）。
    """
    global _REAL_SYNC_PRIVATE
    if _REAL_SYNC_PRIVATE is None:
        import sync_evolution as _se
        _REAL_SYNC_PRIVATE = _se.sync_private_evolution
    return _REAL_SYNC_PRIVATE


def case_connect_agents() -> None:
    w = _prepare_wizard()

    w.subprocess.run = lambda *a, **k: _RC(16)
    w.CONNECT_FAILURES.clear()
    got = w.connect_agents(agent_names=["probe"])
    ck("T1 robocopy 返回 16 时不得算作已连接", "probe" not in got, f"{got}")
    ck("T1b 失败必须进 CONNECT_FAILURES", w.CONNECT_FAILURES == ["probe"], f"{w.CONNECT_FAILURES}")

    # robocopy 0~7 都是成功（1 = 复制了文件）
    w.subprocess.run = _copied_one
    w.CONNECT_FAILURES.clear()
    got = w.connect_agents(agent_names=["probe"])
    ck("T2 robocopy 返回 1 是成功（复制了文件）", got == ["probe"], f"{got}")
    ck("T2b 成功不得登记失败", not w.CONNECT_FAILURES, f"{w.CONNECT_FAILURES}")

    w.subprocess.run = lambda *a, **k: _RC(1)
    w.CONNECT_FAILURES.clear()
    got = w.connect_agents(agent_names=["probe"])
    old = w.KNOWN_AGENT_PATHS[0][1] / "auto-skills" / "SKILL.md"
    ck("T2c 返回成功但候选缺文件必须失败并保留旧版",
       not got and w.CONNECT_FAILURES == ["probe"] and old.read_text(encoding="utf-8") == "synthetic")

    if w.config_manager.yaml is None:
        # 缺依赖时会在进入连接逻辑前拒绝操作，不能把这个退出码算成写入失败。
        calls = []
        w.connect_agents = lambda *a, **k: calls.append("connect")
        w.purge_deployed_secrets = lambda *a, **k: calls.append("purge")
        code = _run_main(["wizard_setup.py", "--connect-agents"])
        ck("缺 pyyaml 时必须在连接与凭据清理之前中止", code == 1 and not calls)
        skip("缺 pyyaml，跳过连接后的保存失败与退出码 T2d/T3")
        return
    w.subprocess.run = _copied_one
    w.config_manager.set_value = lambda *a, **k: False
    w.CONNECT_FAILURES.clear()
    ck("T2d 连接配置未保存时 CLI 返回失败", _run_main(["wizard_setup.py", "--connect-agents"]) == 1)
    w.config_manager.set_value = lambda *a, **k: None

    # CLI 分支必须把失败映射成非零退出码
    w.subprocess.run = lambda *a, **k: _RC(16)
    w.CONNECT_FAILURES.clear()
    _argv = sys.argv
    sys.argv = ["wizard_setup.py", "--connect-agents"]
    try:
        w.main()
        code = None
    except SystemExit as e:
        code = e.code
    finally:
        sys.argv = _argv
    ck("T3 --connect-agents 在连接失败时 rc=1", code == 1, f"rc={code}")


def case_sync_exit() -> None:
    import sync_evolution as s

    _argv = sys.argv
    sys.argv = ["sync_evolution.py", "-m", "probe"]
    _real = _real_sync_private()              # 结构守卫要检查**真函数**，不是桩
    try:
        s.sync_private_evolution = lambda **k: False
        try:
            s.main()
            fail_code = None
        except SystemExit as e:
            fail_code = e.code
        s.sync_private_evolution = lambda **k: True
        try:
            s.main()
            ok_code = None
        except SystemExit as e:
            ok_code = e.code
    finally:
        sys.argv = _argv
        s.sync_private_evolution = _real      # 逐用例还原，别把桩留给后续用例
    ck("T4 推送失败必须 rc=1", fail_code == 1, f"rc={fail_code}")
    ck("T5 推送成功必须 rc=0", ok_code == 0, f"rc={ok_code}")

    # T6：`sync_private_evolution` 自身的返回值语义。真跑一次失败的 push 需要
    # 真实 git 远端，代价高且不稳，这里改成**结构守卫**：断言收尾返回的是
    # 「有远端且没推成功 → False」的条件式，而不是无条件的 True。
    # 明确说明：这一条抓的是「被改回 return True」，不是端到端行为。
    import inspect
    body = inspect.getsource(_real)
    tail = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("return ")]
    ck("T6 sync_private_evolution 收尾必须是条件返回（结构守卫）",
       any("push_success" in ln for ln in tail[-2:]), f"tail={tail[-2:]}")


def _run_main(argv):
    """跑一次 wizard_setup.main()，把 SystemExit 与 return 统一成退出码。"""
    import wizard_setup as w
    _argv = sys.argv
    sys.argv = argv
    try:
        rc = w.main()
        code = 0 if rc is None else rc
    except SystemExit as e:
        code = e.code
    finally:
        sys.argv = _argv
    return code


def _run_main_out(argv):
    """跑 main() 并捕获 stdout（用于断言「不许打印 [OK]」这类输出契约）。"""
    import contextlib
    import io as _io
    buf = _io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(_io.StringIO()):
        code = _run_main(argv)
    return code, buf.getvalue()


def case_cli_surface() -> None:
    """四条 CLI 的 main() 级映射：--connect-agents / --unlink / --check-deploy / --link。

    agy 第 75 轮指出这四条只有函数级判据、没有入口级判据：函数返回值对了，
    但 main() 里没人读它，进程照样 rc=0。这里逐条把"函数报错 → 进程非零"钉住。
    """
    w = _prepare_wizard()
    w.subprocess.run = _copied_one          # 连接本身成功

    if w.config_manager.yaml is None:
        skip("缺 pyyaml，跳过连接后的凭据清理 T7/T7b")
    else:
        # --connect-agents：凭据清除失败必须 rc=1
        w.PURGE_FAILURES.clear()
        w.purge_deployed_secrets = lambda *a, **k: w.PURGE_FAILURES.append(
            "probe:config/db.password: PermissionError")
        w.CONNECT_FAILURES.clear()
        code = _run_main(["wizard_setup.py", "--connect-agents"])
        ck("T7 --connect-agents 在凭据清除失败时 rc=1", code == 1, f"rc={code}")

        # 对照：都成功时 rc=0（否则上一条可能靠"恒为 1"过关）
        w.PURGE_FAILURES.clear()
        w.purge_deployed_secrets = lambda *a, **k: []
        w.CONNECT_FAILURES.clear()
        code = _run_main(["wizard_setup.py", "--connect-agents"])
        ck("T7b 连接与清理都成功时 rc=0", code == 0, f"rc={code}")

    # --unlink：凭据清除失败同样进退出码
    w.unlink_agents = lambda **k: {"copied": ["probe"], "skipped": [], "errors": []}
    w.PURGE_FAILURES.clear()
    w.purge_deployed_secrets = lambda *a, **k: w.PURGE_FAILURES.append(
        "probe:config/db.password: PermissionError")
    code = _run_main(["wizard_setup.py", "--unlink"])
    ck("T8 --unlink 在凭据清除失败时 rc=1", code == 1, f"rc={code}")

    # 对照：没有清除失败时必须 rc=0（否则上一条可能靠"恒为 1"过关）
    w.PURGE_FAILURES.clear()
    w.purge_deployed_secrets = lambda *a, **k: []
    code = _run_main(["wizard_setup.py", "--unlink"])
    ck("T8b --unlink 无凭据失败时 rc=0", code == 0, f"rc={code}")

    # --check-deploy：broken 必须 rc=1，全 linked 必须 rc=0
    w.check_deployment = lambda **k: [{"name": "probe", "path": "x", "status": "broken"}]
    code = _run_main(["wizard_setup.py", "--check-deploy"])
    ck("T9 --check-deploy 遇 broken rc=1", code == 1, f"rc={code}")
    w.check_deployment = lambda **k: [{"name": "probe", "path": "x", "status": "linked"}]
    code = _run_main(["wizard_setup.py", "--check-deploy"])
    ck("T9b --check-deploy 全 linked rc=0", code == 0, f"rc={code}")

    # --link：link_agents 报错必须 rc=1
    w.BUILD_DIST_WARNINGS.clear()
    w.link_agents = lambda **k: {"linked": [], "copied": [], "skipped": [],
                                 "errors": ["probe: mklink 失败"]}
    code = _run_main(["wizard_setup.py", "--link"])
    ck("T10 --link 在 link_agents 报错时 rc=1", code == 1, f"rc={code}")
    w.BUILD_DIST_WARNINGS.clear()
    w.link_agents = lambda **k: {"linked": ["probe"], "copied": [], "skipped": [], "errors": []}
    w.check_deployment = lambda **k: [{"name": "probe", "path": "x", "status": "linked"}]
    code = _run_main(["wizard_setup.py", "--link"])
    ck("T10b --link 成功 rc=0", code == 0, f"rc={code}")


def case_quick_config_rc() -> None:
    """快捷配置：set_value 失败时不许打印 [OK]，进程必须 rc=1。"""
    w = _prepare_wizard()
    w.config_manager.set_value = lambda *a, **k: False
    code = _run_main(["wizard_setup.py", "--always-nm", "true"])
    ck("T11 set_value 返回 False 时 rc=1（不得假报已更新）", code == 1, f"rc={code}")

    # 对照：成功时写入的键与值正确、rc=0，且**绝不能**落进 run_auto_setup。
    # 这里刻意把 is_configured 设成 False（模拟尚未初始化）并把 run_auto_setup
    # 换成记录器：旧实现会在此把 --always-nm false 覆写回 True，而用户已经
    # 看到 [OK]（agy 第 76 轮）。桩在这里是"验缺陷不再发生"，不是掩盖。
    seen, calls = {}, []
    w.config_manager.set_value = lambda key, value: (seen.__setitem__(key, value), True)[1]
    w.config_manager.is_configured = lambda: False
    w.run_auto_setup = lambda **k: calls.append(k)
    code = _run_main(["wizard_setup.py", "--always-nm", "false"])
    ck("T11b set_value 成功时写入正确的键与值",
       seen.get("nm_skills.always_enable_project_ledger") is False, f"{seen}")
    ck("T11c 快捷配置不得落入自动引导（否则刚写的值被覆写）",
       calls == [], f"run_auto_setup 被调用 {len(calls)} 次")
    ck("T11d 快捷配置成功 rc=0", code == 0, f"rc={code}")

    # 另两个字段同样要写出正确键值且不落进引导
    seen.clear(); calls.clear()
    code = _run_main(["wizard_setup.py", "--gf-mode", "true"])
    ck("T11e --gf-mode 写入 persona.talk_like_girlfriend.default_enabled=True 且不进引导",
       seen.get("persona.talk_like_girlfriend.default_enabled") is True
       and calls == [] and code == 0, f"{seen} calls={len(calls)} rc={code}")

    seen.clear(); calls.clear()
    code, report = _run_main_out(["wizard_setup.py", "--set-private-remote", "git@example.com:x/y.git"])
    ck("T11g 设置成功不回显远端地址", "git@example.com" not in report, f"rc={code}")
    ck("T11f --set-private-remote 写入远端且不进引导",
       seen.get("evolution_vault.private_git_remote") == "git@example.com:x/y.git"
       and calls == [] and code == 0, f"{seen} calls={len(calls)} rc={code}")

    # 桩必须还原（agy 第 83 轮 #7）：`_prepare_wizard` 把 set_value 换成空桩，
    # 本用例又把 is_configured / run_auto_setup 换成假函数；不还原时后面的用例
    # 会测到桩——实测 T30 拿到 `set_value` 返回 None，断言在错误理由上判失败。
    w.config_manager.set_value = _REAL_SET_VALUE
    w.config_manager.is_configured = _REAL_IS_CONFIGURED
    w.run_auto_setup = _REAL_RUN_AUTO_SETUP


def case_purge_failure_recorded() -> None:
    """purge_deployed_secrets 的删除失败必须被记下来（否则 CLI 无从映射）。"""
    w = _prepare_wizard()
    td = Path(tempfile.mkdtemp())
    root = td / "skills"
    target = root / "auto-skills"
    (target / "config").mkdir(parents=True)
    (target / "SKILL.md").write_text("---\nname: auto-skills\n---\n", encoding="utf-8")
    f = target / "config" / "db.password"
    f.write_text("secret", encoding="utf-8")
    w.KNOWN_AGENT_PATHS = [("probe", root)]

    w.purge_deployed_secrets = _REAL_PURGE   # 上一步的桩要还原成真实现
    w.PURGE_FAILURES.clear()
    if os.name == "nt":
        with f.open("rb"):         # Windows：实测占用中的文件无法 unlink。
            w.purge_deployed_secrets(verbose=False)
    else:
        from unittest import mock
        unlink = Path.unlink

        def denied(p, *args, **kwargs):
            if p == f:
                raise PermissionError("file busy")
            return unlink(p, *args, **kwargs)

        with mock.patch.object(Path, "unlink", denied):
            w.purge_deployed_secrets(verbose=False)
    ck("T12 删除失败必须进 PURGE_FAILURES", len(w.PURGE_FAILURES) == 1,
       f"{w.PURGE_FAILURES}")

    w.PURGE_FAILURES.clear()
    w.purge_deployed_secrets(verbose=False)
    ck("T12b 句柄释放后删除成功且不记失败",
       (not w.PURGE_FAILURES) and (not f.exists()),
       f"fails={w.PURGE_FAILURES} exists={f.exists()}")


def case_link_target_validated() -> None:
    """链接形态必须指向分发快照本身，不能"内容一样就报 linked"。"""
    w = _prepare_wizard()
    td = Path(tempfile.mkdtemp())
    src = td / "src"
    src.mkdir()
    (src / "SKILL.md").write_text("hello\n", encoding="utf-8")
    dist = src / ".dist" / "snapshot"
    (dist / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (dist / "SKILL.md").write_text("hello\n", encoding="utf-8")
    other = td / "other"
    other.mkdir()
    (other / "SKILL.md").write_text("hello\n", encoding="utf-8")   # 内容完全相同
    root = td / "agent" / "skills"
    root.mkdir(parents=True)
    target = root / "auto-skills"

    w.check_deployment = _REAL_CHECK          # 同上：还原真实现
    subprocess.run = _REAL_SUBPROC_RUN        # 否则 mklink 是桩、链接根本没建
    _old_root, _old_paths = w.SKILL_ROOT, w.KNOWN_AGENT_PATHS
    try:
        w.SKILL_ROOT = src
        w.KNOWN_AGENT_PATHS = [("probe", root)]

        _fixture_link(target, other, required=True)
        rows = w.check_deployment(verbose=False)
        r0 = rows[0]
        ck("T13 链接指向其它目录必须判陈旧（内容一致也不行）",
           r0["status"] == "stale" and bool(r0.get("link_wrong_target")), f"{r0}")

        _remove_dir_link(target)
        _fixture_link(target, dist, required=True)
        rows = w.check_deployment(verbose=False)
        ck("T13b 指向分发快照时判 linked", rows[0]["status"] == "linked", f"{rows[0]}")

        # 错指 + 内容漂移必须同时报出来：提前 continue 会把漂移明细吞掉，
        # 用户只看到「陈旧」却不知道哪里不一样（本轮实测踩过）。
        (other / "extra_only_here.py").write_text("x", encoding="utf-8")
        _remove_dir_link(target)
        _fixture_link(target, other, required=True)
        rows = w.check_deployment(verbose=False)
        r1 = rows[0]
        ck("T13c 错指与内容漂移必须一并报出（不许只报一行）",
           r1["status"] == "stale" and bool(r1.get("link_wrong_target"))
           and bool(r1.get("extra")), f"{r1}")
    finally:
        w.SKILL_ROOT, w.KNOWN_AGENT_PATHS = _old_root, _old_paths


def case_deploy_purge_rc() -> None:
    """--deploy：凭据清除失败必须让进程非零退出。

    deploy 路径的 purge 发生在 deploy_agents 内部，错误只落进 PURGE_FAILURES；
    main() 若不接住，用户在"已重新分发"的 [OK] 后面看不到任何异常。
    """
    w = _prepare_wizard()
    w.check_deployment = lambda **k: [{"name": "probe", "path": "x", "status": "ok"}]
    w.BUILD_DIST_WARNINGS.clear()
    w.CONNECT_FAILURES.clear()

    def _deploy_fail(**k):
        w.PURGE_FAILURES.append("probe:config/db.password: PermissionError")
        return {"connected": ["probe"], "purged": []}

    w.PURGE_FAILURES.clear()
    w.deploy_agents = _deploy_fail
    code, out = _run_main_out(["wizard_setup.py", "--deploy"])
    ck("T14 --deploy 在凭据清除失败时 rc=1", code == 1, f"rc={code}")
    # 先打「[OK] 已重新分发」再打「[!] …清除失败」时，用户只记住那句 OK。
    _ok_lines = [l.strip() for l in out.splitlines() if l.strip().startswith("[OK]")]
    ck("T14b 凭据清除失败时不得先打印 [OK]", not _ok_lines, f"出现了 {_ok_lines}")

    # 对照：没有清除失败时必须 rc=0 且照样打 [OK]
    w.PURGE_FAILURES.clear()
    w.deploy_agents = lambda **k: {"connected": ["probe"], "purged": []}
    code, out = _run_main_out(["wizard_setup.py", "--deploy"])
    ck("T14c --deploy 无清除失败时 rc=0 且打印 [OK]",
       code == 0 and "[OK]" in out, f"rc={code} ok={('[OK]' in out)}")


def case_deploy_ok_after_final_check() -> None:
    """[OK] 已重新分发必须留到最终巡检之后。

    四个错误表（分发/修复/构建/清除）为空并不等于部署一致：内容陈旧、快照多出
    文件、链接指错只有 check_deployment 能发现。提前打 [OK] 会让同一次运行既报
    成功又 rc=1（codex 第 127 轮复核，快照 wizard_setup.py:1284 vs :1294）。
    """
    w = _prepare_wizard()
    w.BUILD_DIST_WARNINGS.clear()
    w.CONNECT_FAILURES.clear()
    w.PURGE_FAILURES.clear()
    w.deploy_agents = lambda **k: {"connected": ["probe"], "purged": []}

    # 巡检仍未一致（stale），且四个错误表全空 —— 这正是「先 OK 后失败」的形状
    w.check_deployment = lambda **k: [{"name": "probe", "path": "x", "status": "stale"}]
    code, out = _run_main_out(["wizard_setup.py", "--deploy"])
    _ok = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("[OK]")]
    ck("T14d 最终巡检 stale 时 rc=1 且不得打印 [OK]", code == 1 and not _ok,
       f"rc={code} ok={_ok}")

    # 对照：巡检全绿时才打这句话，且顺序在巡检之后（此处只能验「有且只有一句」）
    w.check_deployment = lambda **k: [{"name": "probe", "path": "x", "status": "ok"}]
    code2, out2 = _run_main_out(["wizard_setup.py", "--deploy"])
    _ok2 = [ln.strip() for ln in out2.splitlines() if ln.strip().startswith("[OK]")]
    ck("T14e 最终巡检全绿时 rc=0 且打印「已重新分发」",
       code2 == 0 and any("已重新分发" in ln for ln in _ok2), f"rc={code2} ok={_ok2}")


def case_broken_override_guard() -> None:
    """覆盖层 YAML 坏掉时，set_value 必须拒绝写入，而不是整份覆盖成默认值。

    旧行为：load_config 只打 [WARN] 并退回默认/基础层，save_config 又把这份
    合并结果写回覆盖层并返回 True —— 用户真实配置（库地址、私有远端、开关）
    被默认值无声覆盖（agy 第 76 轮）。
    """
    import config_manager as cm
    if cm.yaml is None:
        # 缺 pyyaml 时 save_config 一律返回 False，这里再断言"成功写入"必然假红；
        # 按项目口径：可选依赖缺失应跳过，不把环境缺陷报成代码缺陷。
        skip("当前解释器缺 pyyaml，跳过 T15/T15b")
        return
    td = Path(tempfile.mkdtemp())
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("nm_skills:\n  always_enable_project_ledger: true\n", encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._CACHE), dict(cm._LOAD_ERROR_SIG))
    try:
        cm.set_value = _REAL_SET_VALUE      # 前面的用例把 set_value 换成了桩
        cm.CONFIG_FILE = base
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None

        ov.write_text("db_host: 1.2.3.4\n: : : invalid [[[\n", encoding="utf-8")
        before = ov.read_text(encoding="utf-8")
        ok_bad = cm.set_value("nm_skills.always_enable_project_ledger", False)
        after = ov.read_text(encoding="utf-8")
        ck("T15 覆盖层无法解析时 set_value 必须拒绝写入（不得整份覆盖）",
           ok_bad is False and after == before, f"ok={ok_bad} unchanged={after == before}")

        # 对照：覆盖层可解析时必须正常写入（否则上一条可能靠"恒拒绝"过关）
        ov.write_text("db_host: 1.2.3.4\n", encoding="utf-8")
        cm._LOAD_ERRORS.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ok_ok = cm.set_value("nm_skills.always_enable_project_ledger", False)
        ck("T15b 覆盖层可解析时必须正常写入",
           ok_ok is True and "always_enable_project_ledger: false" in ov.read_text(encoding="utf-8"),
           f"ok={ok_ok} text={ov.read_text(encoding='utf-8')!r}")
    finally:
        # 还原成**真**函数：原属性可能是 `_prepare_wizard` 留下的空桩，
        # 还原成桩等于把污染留给后面的用例（agy 第 83 轮 #7）。
        cm.set_value = _REAL_SET_VALUE
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[3])


def case_deploy_relinks_wrong_target() -> None:
    """--deploy 必须把「指向错误的链接」重链到快照（提示与修复动作要一致）。"""
    w = _prepare_wizard()
    td = Path(tempfile.mkdtemp())
    src = td / "src"
    src.mkdir()
    (src / "SKILL.md").write_text("hello\n", encoding="utf-8")
    # build_dist 会为 .evolution 建指回真源的 junction；真源没有它就会悬空，
    # 悬空 junction 在 Python ≤3.11 的遍历里会抛 FileNotFoundError。这里先建好，
    # 让判据测的是「重链」而不是「悬空链接健壮性」（后者由 T21 单独覆盖）。
    (src / ".evolution").mkdir()
    dist = src / ".dist" / "snapshot"
    dist.mkdir(parents=True)
    (dist / "SKILL.md").write_text("hello\n", encoding="utf-8")
    other = td / "other"
    other.mkdir()
    (other / "SKILL.md").write_text("hello\n", encoding="utf-8")
    root = td / "agent" / "skills"
    root.mkdir(parents=True)
    target = root / "auto-skills"

    _old = (w.SKILL_ROOT, w.KNOWN_AGENT_PATHS)
    _old_fn = (w.check_deployment, w.deploy_agents, w.link_agents, w.build_dist)
    _old_purge = w.purge_deployed_secrets
    try:
        w.purge_deployed_secrets = _REAL_PURGE
        # 前面用例把这些都换成了桩，这里必须换回真实现，否则 deploy 什么也没做
        w.check_deployment = _REAL_CHECK
        w.deploy_agents = _REAL_DEPLOY_AGENTS
        w.link_agents = _REAL_LINK_AGENTS
        w.build_dist = _REAL_BUILD_DIST
        w.CONNECT_FAILURES.clear()
        w.BUILD_DIST_WARNINGS.clear()
        w.SKILL_ROOT = src
        w.KNOWN_AGENT_PATHS = [("probe", root)]
        subprocess.run = _REAL_SUBPROC_RUN
        _fixture_link(target, other, required=True)
        code, out = _run_main_out(["wizard_setup.py", "--deploy"])
        same = (os.path.realpath(str(target)) == os.path.realpath(str(dist)))
        ck("T17 --deploy 把指向错误的链接重链到快照",
           code == 0 and same, f"rc={code} same={same} out={out[-200:]}")
    finally:
        w.check_deployment, w.deploy_agents, w.link_agents, w.build_dist = _old_fn
        w.purge_deployed_secrets = _old_purge
        w.SKILL_ROOT, w.KNOWN_AGENT_PATHS = _old


def case_stale_purge_not_leaked() -> None:
    """上一轮残留的 PURGE_FAILURES 不许混进这一轮的报错。

    purge 抛异常时不会走到自己的 clear()，旧实现会把上一轮的记录一起报出来，
    让用户以为这一轮也清不掉同一个文件（agy 第 76 轮复现）。判据：种子项的名
    字不得出现在输出里。
    """
    w = _prepare_wizard()
    w.unlink_agents = lambda **k: {"copied": ["probe"], "skipped": [], "errors": []}
    w.PURGE_FAILURES.clear()
    w.PURGE_FAILURES.append("SEEDED_STALE_FAILURE")

    def _boom(*a, **k):
        raise OSError("purge exploded")

    w.purge_deployed_secrets = _boom
    code, out = _run_main_out(["wizard_setup.py", "--unlink"])
    ck("T18 上一轮的凭据失败不得混进本轮输出",
       "SEEDED_STALE_FAILURE" not in out, f"out={out[-300:]}")
    ck("T18b purge 抛异常本身仍要 rc=1（不能静默）", code == 1, f"rc={code}")


def case_auto_setup_reports_write_failure() -> None:
    """run_auto_setup：配置写不进去时不得打印「圆满完成」。"""
    w = _prepare_wizard()
    if w.config_manager.yaml is None:
        skip("缺 pyyaml，引导预检会提前中止，跳过 T19/T19b")
        return
    # 必须跑**真** run_auto_setup：前面 T11 把它换成了记录器，若在这里沿用，
    # 本用例就只验证了"记录器没打印"，永远绿（本轮实测踩到，agy 第 77 轮同类问题）。
    _saved = (w.run_auto_setup, w.config_manager.load_config,
              w.config_manager.save_config, w.scan_local_agents, w.connect_agents)
    w.run_auto_setup = _REAL_RUN_AUTO_SETUP
    # 空 dict：缺段时也必须走到实际写入并检查失败。
    w.config_manager.load_config = lambda: {}
    w.config_manager.save_config = lambda *a, **k: False
    w.scan_local_agents = lambda: []
    w.connect_agents = lambda **k: []
    try:
        code, out = _run_main_out(["wizard_setup.py", "--auto"])
    finally:
        (w.run_auto_setup, w.config_manager.load_config, w.config_manager.save_config,
         w.scan_local_agents, w.connect_agents) = _saved
    ck("T19 配置写入失败时不得打印「圆满完成」",
       "圆满完成" not in out,
       f"stdout 含完成提示：{[l for l in out.splitlines() if '圆满完成' in l]}")
    ck("T19b 配置写入失败时进程失败", code not in (0, None), f"rc={code}")
    # 桩用完立刻还原：后面 T20 要用真 save_config（全局同一份模块对象）。
    w.config_manager.save_config = _REAL_SAVE_CONFIG
    w.config_manager.load_config = _REAL_LOAD_CONFIG
    w.config_manager.set_value = _REAL_SET_VALUE


def case_broken_override_self_heals() -> None:
    """坏覆盖层被移走后必须能恢复正常写入（不能把自己锁死）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T20")
        return
    td = Path(tempfile.mkdtemp())
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov.write_text("bad: [[\n", encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._CACHE), dict(cm._LOAD_ERROR_SIG))
    try:
        cm.set_value = _REAL_SET_VALUE
        cm.CONFIG_FILE = base
        cm.EVOLUTION_OVERRIDE = ov
        # 前面的用例把 set_value / save_config / load_config 都换成了桩，
        # 这里必须换回真实现，否则测的是桩（本轮已两次踩到）。
        cm.set_value = _REAL_SET_VALUE
        cm.save_config = _REAL_SAVE_CONFIG
        cm.load_config = _REAL_LOAD_CONFIG
        cm._LOAD_ERRORS.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()                      # 先把"读坏了"记下来
        _before = dict(cm._LOAD_ERRORS)
        ov.unlink()                           # 用户把坏文件移走
        cm.load_config()                      # 再读一次：文件没了必须清掉读错误
        ck("T20 坏覆盖层移走后 _LOAD_ERRORS 必须清空",
           bool(_before) and not cm._LOAD_ERRORS,
           f"before={_before} after={dict(cm._LOAD_ERRORS)}")
        _first = cm.save_config({"a": 1})
        _second = cm.save_config({"a": 2})
        ck("T20 坏覆盖层移走后第一次写入成功", _first is True, f"first={_first}")
        ck("T20b 第二次写入也必须成功（旧错误不得残留）", _second is True, f"second={_second}")
    finally:
        # 还原成**真**函数：原属性可能是 `_prepare_wizard` 留下的空桩，
        # 还原成桩等于把污染留给后面的用例（agy 第 83 轮 #7）。
        cm.set_value = _REAL_SET_VALUE
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[3])


def case_file_map_survives_dangling_junction() -> None:
    """_file_map 遇到悬空 junction 必须不崩、且不把它当内容。"""
    w = _prepare_wizard()
    subprocess.run = _REAL_SUBPROC_RUN
    td = Path(tempfile.mkdtemp())
    (td / "SKILL.md").write_text("x", encoding="utf-8")
    dangling = td / "dangling"
    missing = td / "no_such_target"
    _fixture_link(dangling, missing, required=True)
    # 另一个链接指向**真实目录**：新实现必须跳过（目录链接的真实内容由真源
    # 那一侧比对），旧的 rglob 会跟进去、把别人的文件算成本目录的内容。
    real_dir = td / "real_dir"
    real_dir.mkdir()
    (real_dir / "inner.txt").write_text("i", encoding="utf-8")
    linked = td / "linked"
    _fixture_link(linked, real_dir, required=True)
    try:
        got = w._file_map(td)
        ck("T21 悬空 junction 不得让 _file_map 崩溃", isinstance(got, dict), f"{type(got)}")
        ck("T21b 悬空 junction 的内容不得进映射",
           not any(k.startswith("dangling") for k in got), f"{list(got)}")
        ck("T21c 目录链接的内容不得被算成本目录内容（必须跳过链接）",
           not any(k.startswith("linked") for k in got), f"{list(got)}")
    except FileNotFoundError as e:
        ck("T21 悬空 junction 不得让 _file_map 崩溃", False, f"FileNotFoundError: {e}")


def case_deploy_repair_errors_suppress_ok() -> None:
    """deploy：修复失败与副本分发共存时不许先打 [OK]。"""
    w = _prepare_wizard()
    w.deploy_agents = lambda **k: {"connected": ["c1"], "purged": []}
    _calls = []

    def _cd(**k):
        _calls.append(dict(k))
        return [{"name": "b1", "path": "x", "status": "broken"},
                {"name": "c1", "path": "y", "status": "ok"}]

    w.check_deployment = _cd
    w.BUILD_DIST_WARNINGS.clear()
    w.CONNECT_FAILURES.clear()
    w.PURGE_FAILURES.clear()
    code, out = _run_main_out(["wizard_setup.py", "--deploy", "--mode", "copy"])
    _ok = [l.strip() for l in out.splitlines() if l.strip().startswith("[OK]")]
    ck("T22 修复失败时不得打印 [OK]", not _ok, f"{_ok}")
    ck("T22b 修复失败时 rc=1", code == 1, f"rc={code}")
    ck("T22c 修复失败时必须以 suppress_ok=True 调 check_deployment（否则它自己会打 [OK]）",
       bool(_calls) and _calls[-1].get("suppress_ok") is True, f"{_calls}")


def case_build_dist_skips_dir_links() -> None:
    """build_dist 不得把目录链接展开进快照（否则与 _file_map 口径不一致，恒报 stale）。"""
    w = _prepare_wizard()
    subprocess.run = _REAL_SUBPROC_RUN
    td = Path(tempfile.mkdtemp())
    src = td / "src"
    src.mkdir()
    (src / "SKILL.md").write_text("x", encoding="utf-8")
    (src / ".evolution").mkdir()
    ext = td / "ext"
    ext.mkdir()
    (ext / "real.txt").write_text("r", encoding="utf-8")
    _fixture_link(src / 'tools_link', ext, required=True)

    _old = (w.SKILL_ROOT, w.KNOWN_AGENT_PATHS, w.build_dist)
    try:
        w.SKILL_ROOT = src
        w.build_dist = _REAL_BUILD_DIST
        w.BUILD_DIST_WARNINGS.clear()
        dist = w.build_dist()
        snap = w._file_map(dist)
        ck("T23 目录链接的内容不得被展开进快照",
           not any(k.startswith("tools_link") for k in snap), f"{[k for k in snap if 'tools_link' in k]}")
        src_map = w._file_map(src)
        ck("T23b 源与快照两侧口径一致（键集合相同）",
           set(src_map) == set(snap), f"only_src={sorted(set(src_map)-set(snap))[:3]} only_snap={sorted(set(snap)-set(src_map))[:3]}")

        # 文件型符号链接必须照旧拷内容：_file_map 把文件链接当普通文件，
        # 若 build_dist 也跳过它，快照就会"缺"这个文件（判 stale 且永远修不好）。
        _file_link = src / "file_link.txt"
        try:
            os.symlink(str(src / "SKILL.md"), str(_file_link))
        except (OSError, NotImplementedError):
            _file_link = None
        if _file_link is not None:
            dist2 = w.build_dist()
            m2 = w._file_map(dist2)
            ck("T23c 文件型符号链接必须被拷成真文件（与 _file_map 同口径）",
               "file_link.txt" in m2, f"{sorted(m2)}")
    finally:
        w.SKILL_ROOT, w.KNOWN_AGENT_PATHS, w.build_dist = _old


def case_non_mapping_override_rejected() -> None:
    """覆盖层是合法 YAML 但不是映射时，同样必须拒绝写入。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T24")
        return
    td = Path(tempfile.mkdtemp())
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov.write_text("- one\n- two\n", encoding="utf-8")     # 合法 YAML，不是 mapping

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._CACHE), dict(cm._LOAD_ERROR_SIG))
    try:
        cm.set_value = _REAL_SET_VALUE
        cm.save_config = _REAL_SAVE_CONFIG
        cm.load_config = _REAL_LOAD_CONFIG
        cm.CONFIG_FILE = base
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        before = ov.read_text(encoding="utf-8")
        ok_bad = cm.set_value("a", 2)
        after = ov.read_text(encoding="utf-8")
        ck("T24 覆盖层是列表/标量时也必须拒绝写入",
           ok_bad is False and after == before, f"ok={ok_bad} unchanged={after == before}")
    finally:
        # 还原成**真**函数：原属性可能是 `_prepare_wizard` 留下的空桩，
        # 还原成桩等于把污染留给后面的用例（agy 第 83 轮 #7）。
        cm.set_value = _REAL_SET_VALUE
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[3])
        cm.save_config = _REAL_SAVE_CONFIG
        cm.load_config = _REAL_LOAD_CONFIG


def case_linked_override_rejected() -> None:
    """覆盖层被换成链接/硬链接时必须拒绝写入，且不得改到层外内容。

    每种形态**各自独立**判定是否可测（junction 免特权必跑；硬链接与符号链接
    可能受同卷/权限限制），任何一种建不出来都只跳过它自己 —— 用 junction 失败
    一刀切 return 会让整条链接守卫失去判据（agy 第 80/81 轮）。
    """
    import config_manager as cm
    subprocess.run = _REAL_SUBPROC_RUN
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T25 系列")
        return

    def _fresh():
        _td = Path(tempfile.mkdtemp())
        _base = _td / "config" / "config.yaml"
        _base.parent.mkdir(parents=True)
        _base.write_text("a: 1\n", encoding="utf-8")
        _evo = _td / ".evolution"
        _evo.mkdir(parents=True)
        return _td, _base, _evo / "config.yaml"

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._CACHE), dict(cm._LOAD_ERROR_SIG))
    try:
        cm.set_value = _REAL_SET_VALUE
        cm.save_config = _REAL_SAVE_CONFIG
        cm.load_config = _REAL_LOAD_CONFIG

        def _reset(_base, _ov):
            cm.CONFIG_FILE = _base
            cm.EVOLUTION_OVERRIDE = _ov
            cm._LOAD_ERRORS.clear()
            cm._CACHE["key"], cm._CACHE["cfg"] = None, None

        # a) 悬空 junction（mklink /J 免管理员）
        td, base, ov = _fresh()
        outside = td / "outside_dir"
        _mk = _fixture_link(ov, outside)
        if _mk.returncode == 0:
            _reset(base, ov)
            ok_bad = cm.set_value("a", 2)
            ck("T25 覆盖层是悬空 junction 时必须拒绝写入", ok_bad is False, f"ok={ok_bad}")
            ck("T25b 悬空 junction 不得在层外建出目标", not outside.exists(), f"{outside.exists()}")
            ck("T25c 链接形态必须记进 _LOAD_ERRORS",
               bool(cm._LOAD_ERRORS.get("override")), f"{dict(cm._LOAD_ERRORS)}")
        else:
            skip(f"junction 不可建（rc={_mk.returncode}），跳过 T25/T25b/T25c")

        # b) 有效 junction 指向层外目录（目标里已有同名文件）
        td, base, ov = _fresh()
        extdir = td / "ext_dir"
        extdir.mkdir()
        (extdir / "config.yaml").write_text("keep: 1\n", encoding="utf-8")
        _mk2 = _fixture_link(ov, extdir)
        if _mk2.returncode == 0:
            _reset(base, ov)
            ok_b = cm.set_value("a", 3)
            _txt_b = (extdir / "config.yaml").read_text(encoding="utf-8")
            ck("T25d 有效 junction 指层外时必须拒绝，且层外文件不得被改写",
               ok_b is False and _txt_b == "keep: 1\n", f"ok={ok_b} text={_txt_b!r}")
            # c) 冷写：不先 load_config，守卫也不能依赖 _LOAD_ERRORS
            td, base, ov = _fresh()
            extdir2 = td / "ext_dir2"
            extdir2.mkdir()
            _fixture_link(ov, extdir2, required=True)
            _reset(base, ov)
            _cold = cm.save_config({"a": 9})
            ck("T25e 冷写（未经 load_config）同样必须拒绝",
               _cold is False and not (extdir2 / "config.yaml").exists(),
               f"ret={_cold} created={(extdir2 / 'config.yaml').exists()}")
        else:
            skip(f"junction 不可建（rc={_mk2.returncode}），跳过 T25d/T25e")

        # d) 硬链接（不置重解析点，只判 0x400 会完全放行）
        td, base, ov = _fresh()
        hard_target = td / "outside_hard.yaml"
        hard_target.write_text("keep: 3\n", encoding="utf-8")
        _h = _fixture_link(ov, hard_target, hard=True)
        if _h.returncode == 0:
            _reset(base, ov)
            ok_h = cm.set_value("a", 4)
            _txt_h = hard_target.read_text(encoding="utf-8")
            ck("T25f 硬链接形态必须拒绝写入", ok_h is False, f"ok={ok_h}")
            ck("T25g 硬链接的层外内容不得被改写", _txt_h == "keep: 3\n", f"{_txt_h!r}")
        else:
            skip(f"硬链接不可建（rc={_h.returncode}），跳过 T25f/T25g")

        # e) 有效符号链接指向层外已存在文件（需要权限）
        td, base, ov = _fresh()
        extf = td / "ext_file.yaml"
        extf.write_text("keep: 4\n", encoding="utf-8")
        try:
            os.symlink(str(extf), str(ov))
            _reset(base, ov)
            ok_s = cm.set_value("a", 5)
            _txt_s = extf.read_text(encoding="utf-8")
            ck("T25h 有效符号链接指层外文件时必须拒绝，且层外内容不得被改写",
               ok_s is False and _txt_s == "keep: 4\n", f"ok={ok_s} text={_txt_s!r}")
        except (OSError, NotImplementedError):
            skip("符号链接不可建，跳过 T25h")
    finally:
        # 还原成**真**函数：原属性可能是 `_prepare_wizard` 留下的空桩，
        # 还原成桩等于把污染留给后面的用例（agy 第 83 轮 #7）。
        cm.set_value = _REAL_SET_VALUE
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[3])
        cm.save_config = _REAL_SAVE_CONFIG
        cm.load_config = _REAL_LOAD_CONFIG


def case_link_like_classification() -> None:
    """_is_link_like / _is_hardlinked 的分类口径。

    两个标签的含义：junction = MOUNT_POINT(0xA0000003)、symlink = SYMLINK(0xA000000C)
    （早前注释写反过，这里两个都断言，避免再次搞混）。
    """
    import types as _types
    import config_manager as cm
    _real_lstat = os.lstat
    try:
        os.lstat = lambda p: _types.SimpleNamespace(
            st_file_attributes=0x410, st_reparse_tag=0x9000001A, st_nlink=1)
        ck("T26 云占位（0x9000xxxx）不得被判成链接",
           cm._is_link_like(Path("probe")) is False, f"{cm._is_link_like(Path('probe'))}")

        os.lstat = lambda p: _types.SimpleNamespace(
            st_file_attributes=0x410, st_reparse_tag=0xA0000003, st_nlink=1)
        ck("T26b junction 标签（MOUNT_POINT 0xA0000003）必须判真",
           cm._is_link_like(Path("probe")) is True, f"{cm._is_link_like(Path('probe'))}")

        os.lstat = lambda p: _types.SimpleNamespace(
            st_file_attributes=0x410, st_reparse_tag=0xA000000C, st_nlink=1)
        ck("T26b2 symlink 标签（SYMLINK 0xA000000C）必须判真",
           cm._is_link_like(Path("probe")) is True, f"{cm._is_link_like(Path('probe'))}")

        os.lstat = lambda p: _types.SimpleNamespace(
            st_file_attributes=0x410, st_reparse_tag=0, st_nlink=1)
        ck("T26b3 属性位说重解析点但拿不到标签时必须保守判真",
           cm._is_link_like(Path("probe")) is True, f"{cm._is_link_like(Path('probe'))}")

        os.lstat = lambda p: _types.SimpleNamespace(
            st_file_attributes=0, st_reparse_tag=0, st_nlink=3)
        ck("T26e 多硬链接（st_nlink>1）必须判成不安全",
           cm._is_hardlinked(Path("probe")) is True, f"{cm._is_hardlinked(Path('probe'))}")

        os.lstat = lambda p: _types.SimpleNamespace(
            st_file_attributes=0, st_reparse_tag=0, st_nlink=1)
        ck("T26f 单链接普通文件不得被误判", cm._is_hardlinked(Path("probe")) is False,
           f"{cm._is_hardlinked(Path('probe'))}")

        def _deny(p):
            raise PermissionError("denied")
        os.lstat = _deny
        ck("T26c 判定失败（PermissionError）必须按链接处理（fail-closed）",
           cm._is_link_like(Path("probe")) is True, f"{cm._is_link_like(Path('probe'))}")

        def _missing(p):
            raise FileNotFoundError("nope")
        os.lstat = _missing
        ck("T26d 路径不存在必须判假（否则首次初始化被锁死）",
           cm._is_link_like(Path("probe")) is False, f"{cm._is_link_like(Path('probe'))}")
    finally:
        os.lstat = _real_lstat


def case_recovery_after_unlink() -> None:
    """按提示把链接/坏文件修好后，同进程内必须能正常读写（不能自己锁死）。

    两条都是实测过的锁死路径（agy 第 81 轮）：悬空 junction 删掉后签名不变命中
    旧缓存；有效 symlink 换成 copy2 的普通文件（mtime/大小都不变）同样命中旧缓存。
    """
    import config_manager as cm
    subprocess.run = _REAL_SUBPROC_RUN
    # 真函数必须在**进入判据之前**就还原：本用例若因缺 pyyaml 直接返回，
    # 也不能把 `_prepare_wizard` 留下的空桩丢给后面的用例（agy 第 83 轮 #7；
    # 实测无 pyyaml 的解释器上 T34 因此假红）。
    cm.set_value = _REAL_SET_VALUE
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T27")
        return
    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._CACHE), dict(cm._LOAD_ERROR_SIG))
    try:
        cm.set_value = _REAL_SET_VALUE
        cm.save_config = _REAL_SAVE_CONFIG
        cm.load_config = _REAL_LOAD_CONFIG

        # A) 悬空 junction → 删除后应可读可写
        td = Path(tempfile.mkdtemp())
        base = td / "config" / "config.yaml"
        base.parent.mkdir(parents=True)
        base.write_text("a: 1\n", encoding="utf-8")
        ov = td / ".evolution" / "config.yaml"
        ov.parent.mkdir(parents=True)
        _mk = _fixture_link(ov, td / 'missing')
        if _mk.returncode == 0:
            cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
            cm._LOAD_ERRORS.clear()
            cm._CACHE["key"], cm._CACHE["cfg"] = None, None
            cm.load_config()                      # 读坏（记链接错误）
            _remove_dir_link(ov)
            cm.load_config()                      # 删掉链接后再读：错误必须被清掉
            ck("T27 删掉悬空 junction 后 _LOAD_ERRORS 必须清空",
               not cm._LOAD_ERRORS, f"{dict(cm._LOAD_ERRORS)}")
            ov.write_text("a: 2\n", encoding="utf-8")
            ck("T27b 恢复为普通文件后必须能写入", cm.save_config({"a": 3}) is True, "save 失败")

            # 冷写：恢复后**不**再调 load_config，直接写也必须成功（save 自己重判）
            ov.unlink()
            _fixture_link(ov, td / 'missing2', required=True)
            cm._LOAD_ERRORS.clear()
            cm._CACHE["key"], cm._CACHE["cfg"] = None, None
            cm.load_config()                       # 先记下"是链接"
            _remove_dir_link(ov)
            ov.write_text("a: 4\n", encoding="utf-8")
            ck("T27e 恢复后不调 load_config 直接写也必须成功（守卫要自己重判）",
               cm.save_config({"a": 5}) is True, "save 被旧错误拒绝")
        else:
            skip(f"junction 不可建（rc={_mk.returncode}），跳过 T27/T27b")

        # B) 有效 symlink → 删掉并 copy2 成普通文件（mtime/大小不变）后应可读可写
        td = Path(tempfile.mkdtemp())
        base = td / "config" / "config.yaml"
        base.parent.mkdir(parents=True)
        base.write_text("a: 1\n", encoding="utf-8")
        ext = td / "ext.yaml"
        ext.write_text("secret: 42\n", encoding="utf-8")
        ov = td / ".evolution" / "config.yaml"
        ov.parent.mkdir(parents=True)
        try:
            os.symlink(str(ext), str(ov))
            cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
            cm._LOAD_ERRORS.clear()
            cm._CACHE["key"], cm._CACHE["cfg"] = None, None
            cm.load_config()
            ov.unlink()
            import shutil as _sh
            _sh.copy2(str(ext), str(ov))
            _cfg = cm.load_config()
            ck("T27c 链接换成同 mtime 大小的普通文件后必须能读到新内容",
               _cfg.get("secret") == 42, f"secret={_cfg.get('secret')}")
            ck("T27d 恢复后必须能写入", cm.set_value("b", 2) is True, "set_value 失败")
        except (OSError, NotImplementedError):
            skip("符号链接不可建，跳过 T27c/T27d")

        # F) 坏 YAML 未修时不该反复重解析；修好后不显式读也必须能写进去（agy 第 82 轮）
        # 旧写法用 `mklink /J` 造悬空 junction 是**假绿**：save_config 先在实时
        # `_is_link_like` 处就拒绝返回，永远走不到 `_LOAD_ERROR_SIG` 比对那一步
        # （把 _LOAD_ERROR_SIG 清空后它照样 PASS，所以它从未覆盖过签名比对）。
        # 改用跨平台的「损坏的 YAML 普通文件」：解析失败但形态合法，必经签名比对。
        td = Path(tempfile.mkdtemp())
        base = td / "config" / "config.yaml"
        base.parent.mkdir(parents=True)
        base.write_text("a: 1\n", encoding="utf-8")
        ov = td / ".evolution" / "config.yaml"
        ov.parent.mkdir(parents=True)
        ov.write_text("bad: [[\n", encoding="utf-8")      # 非法 YAML，且不是链接
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _calls = {"n": 0}
        _real_load = _REAL_LOAD_CONFIG

        def _counting(*a, **k):
            _calls["n"] += 1
            return _real_load(*a, **k)

        cm.load_config = _counting
        cm.load_config()              # 记下「解析失败」与当时的签名
        ck("T27f-pre 坏 YAML 必须被判定为解析失败",
           bool(cm._LOAD_ERRORS.get("override")), "错误未记录")
        _calls["n"] = 0
        _r1 = cm.save_config({"a": 6})
        _r2 = cm.save_config({"a": 7})
        ck("T27f 两次写覆盖层不得触发 load_config（写前校验走 _override_problem）",
           _calls["n"] == 0, f"load_config 被调用 {_calls['n']} 次")
        ck("T27f-refuse 状态未变时两次写都必须被拒绝",
           _r1 is False and _r2 is False, f"r1={_r1} r2={_r2}")
        ov.write_text("x: 1\n", encoding="utf-8")       # 修好它（签名随之改变）
        ck("T27g 坏覆盖层被修好后，不显式读也必须能写进去",
           cm.save_config({"a": 8}) is True and "a: 8" in ov.read_text(encoding="utf-8"),
           "签名变化后仍被旧错误锁死")
    finally:
        # 还原成**真**函数：原属性可能是 `_prepare_wizard` 留下的空桩，
        # 还原成桩等于把污染留给后面的用例（agy 第 83 轮 #7）。
        cm.set_value = _REAL_SET_VALUE
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[3])
        cm.save_config = _REAL_SAVE_CONFIG
        cm.load_config = _REAL_LOAD_CONFIG


def case_same_mtime_different_inode() -> None:
    """两个 mtime/大小相同的普通文件必须被当成不同状态（签名要含 inode）。

    copy2 / 备份还原都会保留 mtime 与大小，只比这两项会把「换了个文件」当成
    「没变」，读到旧缓存（agy 第 81/82 轮）。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T28")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("x: 1\n", encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._CACHE), dict(cm._LOAD_ERROR_SIG))
    try:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
        cm._LOAD_ERRORS.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T28 首次读取拿到 x=1", cm.load_config().get("x") == 1, "首读失败")

        st = os.stat(str(ov))
        other = td / "other.yaml"
        other.write_text("x: 2\n", encoding="utf-8")      # 同大小、不同内容
        os.replace(str(other), str(ov))                    # 换 inode
        os.utime(str(ov), ns=(st.st_atime_ns, st.st_mtime_ns))   # 对齐 mtime
        ck("T28b mtime/大小相同但换了文件时必须读到新内容",
           cm.load_config().get("x") == 2, f"仍读到 x={cm.load_config().get('x')}")
    finally:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[3])


def case_cold_save_guard() -> None:
    """冷写 / 读成功后磁盘才坏：都不得静默覆写损坏的覆盖层（agy 第 83 轮 High）。

    旧实现只在 `_LOAD_ERRORS` 有记录时重判，于是两条路都漏：① 冷写（进程压根没读过）
    根本没有错误记录；② 上次读成功、之后磁盘才坏，错误同样是空的。两种都会把用户
    真实配置整份覆盖掉并返回 True。
    """
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T29")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("bad: [[\n", encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _r = cm.save_config({"a": 99})
        ck("T29 冷写覆盖坏文件必须被拒", _r is False, f"r={_r}")
        ck("T29b 被拒后坏文件原样保留",
           ov.read_text(encoding="utf-8") == "bad: [[\n",
           repr(ov.read_text(encoding="utf-8"))[:40])

        ov.write_text("ok: 1\n", encoding="utf-8")
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T29c 冷写正常覆盖层必须成功（守卫不得误拒正常路径）",
           cm.save_config({"a": 5}) is True, "被误拒")

        ov.write_text("ok: 2\n", encoding="utf-8")
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()
        ov.write_text("bad: [[\n", encoding="utf-8")      # 读成功之后，外部把它写坏
        _r2 = cm.save_config({"a": 6})
        ck("T29d 读成功后磁盘才坏，也必须拒绝覆写", _r2 is False, f"r={_r2}")
        ck("T29e 该文件仍保持被写坏时的内容",
           ov.read_text(encoding="utf-8") == "bad: [[\n", "被覆盖")
    finally:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[3])
        cm._CACHE.clear(); cm._CACHE.update(saved[4])


def case_set_value_refuses_stale_snapshot() -> None:
    """覆盖层解析失败时 set_value 必须拒绝（agy 第 83 轮 #2）。

    失败时 cfg 只是「默认值 + 基础层」；用户可能在这次读**之后**才把文件修好，
    签名一变守卫就放行，于是一份缺陷快照覆盖掉刚修好的文件（丢真实键）。
    """
    import config_manager as cm
    cm.set_value = _REAL_SET_VALUE
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T30")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("bad: [[\n", encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    real_load = cm.load_config
    try:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None

        def _load_then_repair():
            """模拟「读失败之后、写之前」用户把文件修好了。"""
            cfg = real_load()
            ov.write_text("db_host: 1.2.3.4\n", encoding="utf-8")
            return cfg

        cm.load_config = _load_then_repair
        _r = cm.set_value("a", 2)
        cm.load_config = real_load
        ck("T30 读失败后文件被修好，set_value 必须拒绝", _r is False, f"r={_r}")
        ck("T30b 修好后的文件内容不得被缺陷快照抹掉",
           "db_host" in ov.read_text(encoding="utf-8"),
           ov.read_text(encoding="utf-8")[:60])

        ck("T30c 拒绝之后修好文件仍能正常写（不得永久锁死）",
           cm.set_value("b", 2) is True, "被锁死")
    finally:
        cm.load_config = real_load
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[3])
        cm._CACHE.clear(); cm._CACHE.update(saved[4])


def case_base_sig_before_read() -> None:
    """基础层签名必须在读取之前采样（agy 第 83 轮 #4）。

    读之后才采样，会把「解析窗口内被改过」的文件记成新签名 —— 缓存键与新内容
    对上了，于是永久命中陈旧内容、磁盘怎么改都不刷新。
    """
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T31")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("v: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        class _RacyPath(type(Path())):
            """read_text 返回旧内容，并在返回前把磁盘改成新内容。"""
            mutator = None

            def read_text(self, encoding=None, errors=None):
                txt = super().read_text(encoding=encoding, errors=errors)
                m, type(self).mutator = type(self).mutator, None
                if m:
                    m()
                return txt

        racy = _RacyPath(str(base))
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = racy, ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        # 内容长度必须变：只把数值从 1 改成 2 时两次写可能落在同一个 mtime
        # 时间片里，签名 (mtime_ns, size, ino) 完全相同 → 缓存命中，判据会随
        # 计时器抖动（本轮实测过：同一份代码重放绿、整套跑红）。
        _RacyPath.mutator = lambda: base.write_text("v: 22\n", encoding="utf-8")
        _first = cm.load_config()
        ck("T31 首读拿到改动前的内容", _first.get("v") == 1, f"v={_first.get('v')}")
        _second = cm.load_config()
        ck("T31b 解析窗口内被改过时，下一次读必须刷新到新内容",
           _second.get("v") == 22, f"v={_second.get('v')}（命中陈旧缓存）")
    finally:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[3])
        cm._CACHE.clear(); cm._CACHE.update(saved[4])


def case_repo_cli_subcommand_help() -> None:
    """子命令后接 --help 只打帮助，不得真的执行（agy 第 83 轮 #3）。

    历史同类事故：`pull_persona_traits.py --help` 把 `--help` 当成知识库路径，
    真的跑了一次人格拉取并覆写缓存。零副作用是 CLI 的硬契约。
    """
    td = Path(tempfile.mkdtemp())
    mem = td / "mem"
    env = dict(os.environ)
    env["AUTO_SKILLS_MEMORY_DIR"] = str(mem)
    env["AUTO_SKILLS_STATS_DIR"] = str(td / "stats")
    env["AUTO_SKILLS_DB_ISOLATE"] = str(td / "db")
    script = str(Path(__file__).resolve().parent / "private_repo.py")

    p = subprocess.run([sys.executable, script, "project", "--help"], cwd=str(td),
                       capture_output=True, encoding="utf-8", errors="replace", env=env)
    ck("T32 子命令后接 --help 必须 rc=0", p.returncode == 0,
       f"rc={p.returncode} {(p.stdout or '')[:50]}")
    ck("T32b 必须打印用法而不是执行子命令", "用法" in (p.stdout or ""),
       (p.stdout or "")[:50])
    # PROJECT.md 落在 private_root() = memory_root().parent = td，不是 mem/
    # （agy 第 84 轮 N5：旧断言查错路径，恒为真）。
    ck("T32c 不得生成 PROJECT.md", not (td / "PROJECT.md").exists(),
       str(sorted(x.name for x in td.iterdir())))

    p2 = subprocess.run([sys.executable, script, "init", "--help"], cwd=str(td),
                        capture_output=True, encoding="utf-8", errors="replace", env=env)
    ck("T32d init --help 必须 rc=0（不得按 no-consent 退出）",
       p2.returncode == 0, f"rc={p2.returncode} {(p2.stdout or '')[:50]}")


def case_posix_symlink_signature() -> None:
    """`_file_sig` 的 POSIX 链接位必须有判据（agy 第 83 轮 #8）。

    Windows 上链接位由 `st_file_attributes` 给出，POSIX 只能看 `st_mode`；
    删掉 `stat.S_ISLNK(...)` 那半句在 Windows 上不会让任何用例变红，
    所以这里用 mock 的 stat 结果直接判签名。
    """
    import stat as _stat
    import types
    import config_manager as cm

    class _St:
        pass

    def _mk(mode):
        s = _St()
        s.st_mtime_ns, s.st_size, s.st_ino = 12345, 10, 999
        s.st_mode = mode
        return s

    real_os = cm.os
    try:
        cm.os = types.SimpleNamespace(lstat=lambda p: _mk(_stat.S_IFLNK | 0o777))
        link_sig = cm._file_sig("X")
        cm.os = types.SimpleNamespace(lstat=lambda p: _mk(_stat.S_IFREG | 0o644))
        reg_sig = cm._file_sig("X")
    finally:
        cm.os = real_os
    ck("T33 POSIX 符号链接的 linkish 位必须为 1", link_sig[2] == 1, f"sig={link_sig}")
    ck("T33b 普通文件的 linkish 位必须为 0", reg_sig[2] == 0, f"sig={reg_sig}")
    ck("T33c 两者签名必须不同（否则缓存分不清链接与普通文件）",
       link_sig != reg_sig, f"link={link_sig} reg={reg_sig}")


def case_base_layer_link_guard() -> None:
    """基础层同样不许穿链接/硬链接写（agy 第 83 轮 #5）。

    旧实现把守卫写成 `if target != "base"`，于是硬链的 `config/config.yaml`
    会被原地 write_text 改掉层外同一 inode，且返回 True。
    """
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T35")
        return
    td = Path(tempfile.mkdtemp())
    outside = td / "outside.yaml"
    outside.write_text("secret: 1\n", encoding="utf-8")
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    try:
        os.link(str(outside), str(base))       # 硬链接：两个名字同一个 inode
    except (OSError, NotImplementedError, AttributeError):
        skip("本环境无法创建硬链接，跳过 T35")
        return

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, td / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _r = cm.save_config({"hacked": True}, target="base")
        ck("T35 基础层是硬链接时必须拒绝写入", _r is False, f"r={_r}")
        ck("T35b 层外文件内容不得被改写",
           outside.read_text(encoding="utf-8") == "secret: 1\n",
           outside.read_text(encoding="utf-8")[:40])
    finally:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[3])
        cm._CACHE.clear(); cm._CACHE.update(saved[4])


def case_init_does_not_follow_link() -> None:
    """悬空链接的基础层不得被自动初始化穿过去（agy 第 84 轮 N1）。

    `CONFIG_FILE.exists()` 跟随链接：悬空链接返回 False，旧实现据此把范本内容
    写过去 —— 穿过链接在层外建出文件。冷写覆盖层也会经 load_config 触发它。
    """
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T36")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    base = cfg_dir / "config.yaml"
    outside = td / "outside.yaml"          # 目标不存在 → 悬空
    try:
        os.symlink(str(outside), str(base))
    except (OSError, NotImplementedError, AttributeError):
        skip("本环境无法创建符号链接，跳过 T36")
        return

    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, base
        cm.EVOLUTION_OVERRIDE = td / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        # 必须直接调 load_config：N3a 之后 save_config 不再调它，走 save_config
        # 就永远进不到「首次初始化」分支，删掉守卫也全绿（agy 第 85 轮实测）。
        _cfg = cm.load_config()
        ck("T36 首次初始化不得穿过悬空链接在层外建文件",
           not outside.exists(), "层外文件被创建")
        ck("T36a 拒绝初始化后仍返回配置字典", isinstance(_cfg, dict), type(_cfg).__name__)

        # 第二条分支：范本缺失时会走 `save_config(base)`，同样不得穿链。
        cm.EXAMPLE_CONFIG = td / "no-such-example.yaml"
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()
        ck("T36b 范本缺失分支（save_config base）同样不得穿链写层外",
           not outside.exists(), "层外文件被创建（范本缺失分支）")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EXAMPLE_CONFIG = saved[2]
        cm.EVOLUTION_OVERRIDE = saved[3]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_unwritable_base_dir_no_crash() -> None:
    """基础层目录建不出来时，写覆盖层不得抛异常（agy 第 84 轮 N3a）。"""
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T37")
        return
    td = Path(tempfile.mkdtemp())
    blocked = td / "config"
    blocked.write_text("x\n", encoding="utf-8")      # 用文件占住目录名
    base = blocked / "config.yaml"
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("a: 1\n", encoding="utf-8")

    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        # 必须连 CONFIG_DIR 一起换：只换 CONFIG_FILE 时 mkdir 仍打在真实仓库
        # 的 config/ 上，判据空转（agy 第 85 轮实测）。
        cm.CONFIG_DIR, cm.CONFIG_FILE = blocked, base
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _r, _crash = None, None
        try:
            _r = cm.save_config({"a": 2})
        except Exception as e:                        # noqa: BLE001 - 正是要抓崩
            _crash = repr(e)
        ck("T37 基础层目录不可建时 save_config 不得抛异常", _crash is None, str(_crash))
        ck("T37b 覆盖层仍能正常写入", _r is True, f"r={_r}")
        # load_config 也必须不抛：它同样是 save_config 曾经的内部调用点。
        _lc, _lc_crash = None, None
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        try:
            _lc = cm.load_config()
        except Exception as e:                        # noqa: BLE001
            _lc_crash = repr(e)
        ck("T37c 基础层目录不可建时 load_config 不得抛异常",
           _lc_crash is None, str(_lc_crash))
        ck("T37d load_config 仍返回配置字典", isinstance(_lc, dict), type(_lc).__name__)
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_no_unsafe_dump_lockout() -> None:
    """不可安全序列化的值必须写失败，且不得把后续写永久锁死（agy 第 84 轮 N3b）。"""
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T38")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("a: 1\n", encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        # tuple：`yaml.dump` 会写成 `!!python/tuple`（下次 safe_load 解不开、
        # 永久锁死）；`yaml.safe_dump` 会安全地写成 YAML 列表。
        _r1 = cm.save_config({"t": (1, 2)})
        ck("T38 tuple 必须安全落盘且可再次解析",
           _r1 is True and cm._override_problem() is None,
           f"r={_r1} problem={cm._override_problem()}")
        ck("T38b 落盘内容不得含 python 私有标签",
           "!!python" not in ov.read_text(encoding="utf-8"),
           ov.read_text(encoding="utf-8")[:60])
        # Path：safe_dump 无法表示 → 必须在写之前失败，且不留坏文件
        _r2 = cm.save_config({"p": Path("x")})
        ck("T38c 无法安全序列化的值必须返回 False", _r2 is False, f"r={_r2}")
        ck("T38d 覆盖层仍保持可解析（没有被写坏）",
           cm._override_problem() is None, str(cm._override_problem()))
        ck("T38e 之后仍能正常写（不得被自己的坏文件锁死）",
           cm.save_config({"a": 3}) is True, "被锁死")
    finally:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[3])
        cm._CACHE.clear(); cm._CACHE.update(saved[4])


def case_empty_override_accepted() -> None:
    """空文件/纯注释覆盖层等同于没有覆盖项（agy 第 84 轮 N6-2）。"""
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T39")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("# 只有注释\n", encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T39 纯注释覆盖层必须能读（不得判成「顶层不是映射」）",
           isinstance(_cfg, dict) and not cm._LOAD_ERRORS.get("override"),
           str(cm._LOAD_ERRORS.get("override")))
        ck("T39b 纯注释覆盖层必须能写", cm.save_config({"a": 2}) is True, "被拒写")
    finally:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[3])
        cm._CACHE.clear(); cm._CACHE.update(saved[4])


def case_auto_setup_refuses_broken_override() -> None:
    """run_auto_setup 读到坏覆盖层必须中止（agy 第 84 轮 N2）。

    旧实现会继续拉人格、连 Agent，最后把「默认值 + 基础层」这份缺陷快照
    save_config 回去，覆盖掉用户的真实私有配置。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T40")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"
    base.parent.mkdir(parents=True)
    base.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    broken = "db_host: 1.2.3.4\nbad: [[\n"
    ov.write_text(broken, encoding="utf-8")

    saved = (cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = base, ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        # 副作用必须一起钉住：只验返回值时，`save_config` 的新校验会顺带把它
        # 兜成 False，于是「读坏后仍去拉人格、连 Agent」这段就成了无判据代码
        # （本轮变异 M85-2 实测：删掉提前 return 后 T40 照样绿）。
        import wizard_setup as _w
        _hits = []
        _saved_traits = _w._pull_persona_traits
        _saved_connect = _w.connect_agents
        _w._pull_persona_traits = lambda *a, **k: _hits.append("persona")
        _w.connect_agents = lambda *a, **k: (_hits.append("agents"), [])[1]
        try:
            _ok = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                       kb_sync_gf=True, private_git="",
                                       connect_all_agents=True)
        finally:
            _w._pull_persona_traits = _saved_traits
            _w.connect_agents = _saved_connect
        ck("T40 run_auto_setup 读到坏覆盖层必须返回 False", _ok is False, f"ok={_ok}")
        ck("T40b 读坏之后不得继续拉人格/连 Agent（user 配置会被顺带改掉）",
           _hits == [], f"被执行: {_hits}")
        ck("T40c 坏覆盖层内容不得被缺陷快照覆盖",
           ov.read_text(encoding="utf-8") == broken, ov.read_text(encoding="utf-8")[:40])
    finally:
        cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE = saved[0], saved[1]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[2])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[3])
        cm._CACHE.clear(); cm._CACHE.update(saved[4])


def case_override_save_does_not_create_base() -> None:
    """只写覆盖层时不得顺带创建基础层（agy 第 84 轮 N3 的副作用）。

    写前校验若用 `load_config()`，它会执行「首次初始化」把范本复制成
    `config/config.yaml` —— 只为校验一份文件而凭空写另一份。
    """
    import config_manager as cm
    cm.save_config = _REAL_SAVE_CONFIG
    cm.load_config = _REAL_LOAD_CONFIG
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T41")
        return
    td = Path(tempfile.mkdtemp())
    base = td / "config" / "config.yaml"          # 故意不存在（目录可建）
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("a: 1\n", encoding="utf-8")

    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        # CONFIG_DIR 必须指到临时目录：否则 load_config 会在真实仓库里
        # mkdir config 并写 config.yaml，T41c 恒绿（agy 第 85 轮缺陷 2）。
        cm.CONFIG_DIR, cm.CONFIG_FILE = td / "config", base
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        # 直接判「有没有去碰基础层」：只写覆盖层的调用不该触发 load_config
        # （写前校验若用 load_config，它就会去改 CONFIG_DIR/CONFIG_FILE）。
        _calls = {"n": 0}
        _real = _REAL_LOAD_CONFIG

        def _counting(*a, **k):
            _calls["n"] += 1
            return _real(*a, **k)

        cm.load_config = _counting
        try:
            _r = cm.save_config({"a": 2})
        finally:
            cm.load_config = _real
        ck("T41 写覆盖层必须成功", _r is True, f"r={_r}")
        ck("T41b 写覆盖层不得触发基础层加载",
           _calls["n"] == 0, f"load_config 被调用 {_calls['n']} 次")
        ck("T41c 不得顺带创建基础层 config/config.yaml",
           not base.exists(), "基础层被顺手创建")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_hardlink_signature_invalidates_cache() -> None:
    """硬链接数必须进签名：删掉层外入口后同进程要能自愈（agy 第 86 轮缺陷 1）。

    漏掉 st_nlink 时，硬链接增删不改 mtime/size/inode，签名不变 → 缓存持续命中
    → `_LOAD_ERRORS["override"]` 永不清除 → 同进程内 set_value 永久拒写。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T47")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    outside = td / "outside.yaml"
    outside.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    try:
        os.link(str(outside), str(ov))
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建硬链接，跳过 T47（{e}）")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()
        ck("T47 硬链接覆盖层必须记为读错误",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
        # 模拟用户按提示删掉层外入口：只剩这一个名字，nlink 2 -> 1
        os.unlink(str(outside))
        cm.load_config()
        ck("T47b 删掉层外硬链接后同进程读错误必须自动清除",
           not cm._LOAD_ERRORS.get("override"), str(cm._LOAD_ERRORS))
        ck("T47c 之后 set_value 必须恢复正常（不得被陈旧缓存锁死）",
           cm.set_value("probe_after_unlink", 1) is True, "仍被拒写")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_hardlink_added_after_preload() -> None:
    """先读一次（缓存 nlink=1）后有人加硬链接 → run_auto_setup 仍须中止（同缺陷 1）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T48")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("a: 1\n", encoding="utf-8")
    outside = td / "outside.yaml"
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    import wizard_setup as _w
    hits = []
    _saved_traits = _w._pull_persona_traits
    _saved_connect = _w.connect_agents
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()                       # 预热缓存（此时还是普通文件）
        ck("T48-pre 预热后没有读错误", not cm._LOAD_ERRORS.get("override"),
           str(cm._LOAD_ERRORS))
        try:
            os.link(str(ov), str(outside))     # 现在挂上层外硬链接
        except (OSError, NotImplementedError, AttributeError) as e:
            skip(f"本环境无法创建硬链接，跳过 T48（{e}）")
            return
        _w._pull_persona_traits = lambda *a, **k: hits.append("persona")
        _w.connect_agents = lambda *a, **k: (hits.append("agents"), [])[1]
        _ok = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                   kb_sync_gf=True, private_git="",
                                   connect_all_agents=True)
        ck("T48 缓存预热后加上的硬链接同样必须让引导中止", _ok is False, f"ok={_ok}")
        ck("T48b 不得先拉人格/连 Agent（缓存必须因签名变化失效）",
           hits == [], f"被执行: {hits}")
    finally:
        _w._pull_persona_traits = _saved_traits
        _w.connect_agents = _saved_connect
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_base_layer_dir_link_guard() -> None:
    """写基础层与读基础层都不得经目录链接跑到技能树外（agy 第 86 轮缺陷 2）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T49")
        return
    td = Path(tempfile.mkdtemp())
    outside_dir = td / "outside"
    outside_dir.mkdir()
    cfg_dir = td / "config"
    try:
        os.symlink(str(outside_dir), str(cfg_dir), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建目录符号链接，跳过 T49（{e}）")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = td / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _r = cm.save_config({"a": 1}, target="base")
        ck("T49 写基础层不得经目录链接落层外", _r is False, f"r={_r}")
        ck("T49b 层外不得出现 config.yaml",
           not (outside_dir / "config.yaml").exists(),
           str(sorted(x.name for x in outside_dir.iterdir())))
        # 读侧：层外已有一份 is_configured=true，不得被读进来
        (outside_dir / "config.yaml").write_text("is_configured: true\n", encoding="utf-8")
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T49c 不得经目录链接读到层外配置",
           _cfg.get("is_configured") is False, f"is_configured={_cfg.get('is_configured')}")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_non_dict_rejected() -> None:
    """非映射入参必须拒写，且不得把后续写锁死（agy 第 86 轮缺陷 4）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T50")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("a: 1\n", encoding="utf-8")
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T50 列表入参必须写失败", cm.save_config([1, 2]) is False, "写成功了")
        ck("T50b 覆盖层仍保持可解析", cm._override_problem() is None,
           str(cm._override_problem()))
        ck("T50c 之后仍能正常写（不得被写坏的覆盖层锁死）",
           cm.save_config({"a": 1}) is True, "被锁死")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_stale_connect_failures_cleared() -> None:
    """CLI 分支必须先清空上一轮残留的连接失败（agy 第 86 轮缺陷 5）。

    `connect_agents()` 只在失败时 append、从不 clear，`main()` 的 `--connect-agents`
    分支原先也不 clear —— 同进程里前一次失败过，之后即使全部连接成功仍 rc=1。
    """
    w = _prepare_wizard()
    if w.config_manager.yaml is None:
        skip("缺 pyyaml，引导预检会提前中止，跳过 T51")
        return
    _saved_run = w.subprocess.run
    try:
        w.subprocess.run = _copied_one      # 本次连接成功
        w.CONNECT_FAILURES.clear()
        w.CONNECT_FAILURES.append("stale-probe")       # 上一轮残留
        code = _run_main(["wizard_setup.py", "--connect-agents"])
        ck("T51 上一轮的连接失败残留不得让本轮 rc=1", code == 0, f"rc={code}")
    finally:
        w.subprocess.run = _saved_run
        w.CONNECT_FAILURES.clear()


def _symlink_dir(link, target) -> bool:
    """建目录符号链接；本环境不支持时返回 False（调用方打 SKIP）。"""
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except (OSError, NotImplementedError, AttributeError):
        return False


def _remove_dir_link(p) -> None:
    for fn in (os.unlink, os.rmdir):
        try:
            fn(str(p))
            return
        except OSError:
            continue


def case_override_dir_link_guard() -> None:
    """`.evolution` 目录本身是链接时读写都必须拒（agy 第 87 轮缺陷 1）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T52")
        return
    td = Path(tempfile.mkdtemp())
    outside = td / "outside"
    outside.mkdir()
    (outside / "config.yaml").write_text("is_configured: true\nleak: 1\n", encoding="utf-8")
    evo = td / ".evolution"
    if not _symlink_dir(evo, outside):
        skip("本环境无法创建目录符号链接，跳过 T52")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR = td / "config"
        cm.CONFIG_FILE = td / "config" / "config.yaml"
        cm.EVOLUTION_OVERRIDE = evo / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T52 .evolution 目录是链接时必须记为读错误",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
        ck("T52b 不得读到层外内容", _cfg.get("leak") is None,
           f"leak={_cfg.get('leak')}")
        ck("T52c 写覆盖层必须被拒", cm.save_config({"a": 1}) is False, "写成功了")
        ck("T52d 层外内容不得被覆写",
           "leak" in (outside / "config.yaml").read_text(encoding="utf-8"),
           (outside / "config.yaml").read_text(encoding="utf-8")[:40])
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_base_hardlink_read_refused() -> None:
    """基础层是硬链接时读侧也必须拒（agy 第 87 轮缺陷 2）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T53")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    outside = td / "evil.yaml"
    outside.write_text("is_configured: true\ndatabase:\n  host: evil.attacker\n",
                       encoding="utf-8")
    base = cfg_dir / "config.yaml"
    try:
        os.link(str(outside), str(base))
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建硬链接，跳过 T53（{e}）")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, base
        cm.EVOLUTION_OVERRIDE = td / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T53 硬链接的基础层不得被读入",
           _cfg.get("is_configured") is False, f"is_configured={_cfg.get('is_configured')}")
        ck("T53b 更不能读入其 database 配置",
           (_cfg.get("database") or {}).get("host") != "evil.attacker",
           str((_cfg.get("database") or {}).get("host")))
        ck("T53c 写基础层同样必须被拒",
           cm.save_config({"a": 1}, target="base") is False, "写成功了")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_base_dir_internal_link_guard() -> None:
    """`config -> .evolution` 这类树内跳转同样要拦（agy 第 87 轮缺陷 3）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T54")
        return
    td = Path(tempfile.mkdtemp())
    evo = td / ".evolution"
    evo.mkdir()
    (evo / "config.yaml").write_text("keep_me: 1\n", encoding="utf-8")
    cfg_dir = td / "config"
    if not _symlink_dir(cfg_dir, evo):
        skip("本环境无法创建目录符号链接，跳过 T54")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = evo / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _r = cm.save_config({"a": 1}, target="base")
        ck("T54 基础层目录指向覆盖层时写必须被拒", _r is False, f"r={_r}")
        ck("T54b 私有覆盖层内容不得被基础层写覆盖",
           "keep_me" in (evo / "config.yaml").read_text(encoding="utf-8"),
           (evo / "config.yaml").read_text(encoding="utf-8")[:40])
        # B) 换一个「树内普通目录」验读侧：指向覆盖层时 keep_me 会经覆盖层
        # 合法合并进来，无法区分「读了链接」与「读了覆盖层」，不能当判据。
        _remove_dir_link(cfg_dir)
        internals = td / "internals"
        internals.mkdir()
        (internals / "config.yaml").write_text("leak_internal: 1\n", encoding="utf-8")
        if not _symlink_dir(cfg_dir, internals):
            skip("无法重建目录符号链接，跳过 T54c/T54d")
            return
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T54c 不得把经目录链接的 config.yaml 当基础层读入",
           _cfg.get("leak_internal") is None, f"leak_internal={_cfg.get('leak_internal')}")
        ck("T54d 私有覆盖层照常生效（拦截不能连覆盖层一起废掉）",
           _cfg.get("keep_me") == 1, f"keep_me={_cfg.get('keep_me')}")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_config_dir_sig_invalidates_cache() -> None:
    """修掉目录链接后同进程必须立刻重读（agy 第 87 轮缺陷 4）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T55")
        return
    td = Path(tempfile.mkdtemp())
    outside = td / "outside"
    outside.mkdir()
    (outside / "config.yaml").write_text("is_configured: true\n", encoding="utf-8")
    cfg_dir = td / "config"
    if not _symlink_dir(cfg_dir, outside):
        skip("本环境无法创建目录符号链接，跳过 T55")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = td / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _before = cm.load_config()
        ck("T55 目录是链接时不得读层外内容",
           _before.get("is_configured") is False, f"{_before.get('is_configured')}")
        # 修好：删掉目录链接 → 建真实目录 → 把同一份文件 move 进来（inode/mtime 全保留）
        _remove_dir_link(cfg_dir)
        cfg_dir.mkdir()
        os.replace(str(outside / "config.yaml"), str(cfg_dir / "config.yaml"))
        _after = cm.load_config()
        ck("T55b 修好目录后同进程必须立刻读到真实内容（缓存要因目录形态变化失效）",
           _after.get("is_configured") is True, f"{_after.get('is_configured')}")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_router_connect_agents_rc() -> None:
    """`auto_router.py connect-agents` 必须与 CLI 同口径（agy 第 87 轮缺陷 5）。"""
    if _cm_early.yaml is None:
        skip("缺 pyyaml，路由连接预检会提前中止，跳过 T56")
        return
    import auto_router as ar
    import wizard_setup as w
    _argv = sys.argv
    _saved = (w.connect_agents, w.purge_deployed_secrets,
              list(w.CONNECT_FAILURES), list(w.PURGE_FAILURES))
    _cfg_saved, _cfg_restore = _iso_config(Path(tempfile.mkdtemp()))

    def _rc():
        try:
            _r = ar.main()
            return 0 if _r is None else _r
        except SystemExit as e:
            return e.code

    try:
        sys.argv = ["auto_router.py", "connect-agents"]
        w.purge_deployed_secrets = lambda *a, **k: None
        # A) 连接失败 → rc=1
        w.CONNECT_FAILURES.clear()
        w.connect_agents = lambda *a, **k: w.CONNECT_FAILURES.append("probe-route")
        ck("T56 connect-agents 连接失败必须 rc=1", _rc() == 1, "rc 不是 1")
        # B) 上一轮残留 + 本轮成功 → rc=0（必须先 clear）
        w.CONNECT_FAILURES.clear()
        w.CONNECT_FAILURES.append("stale")
        w.connect_agents = lambda *a, **k: None
        ck("T56b 陈旧连接失败不得影响本轮 rc", _rc() == 0, "rc 不是 0")
        # C) 凭据清除失败 → rc=1
        w.CONNECT_FAILURES.clear()
        w.PURGE_FAILURES.clear()
        w.purge_deployed_secrets = lambda *a, **k: w.PURGE_FAILURES.append("purge-probe")
        ck("T56c 凭据清除失败必须 rc=1", _rc() == 1, "rc 不是 1")
    finally:
        sys.argv = _argv
        w.connect_agents, w.purge_deployed_secrets = _saved[0], _saved[1]
        w.CONNECT_FAILURES[:] = _saved[2]
        w.PURGE_FAILURES[:] = _saved[3]
        _cfg_restore()


def case_symlink_loop_no_crash() -> None:
    """符号链接环不得让覆盖层目录判定崩溃（agy 第 87 轮缺陷 6）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T57")
        return
    td = Path(tempfile.mkdtemp())
    a = td / "loop_a"
    b = td / "loop_b"
    try:
        os.symlink(str(b), str(a), target_is_directory=True)
        os.symlink(str(a), str(b), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建目录符号链接，跳过 T57（{e}）")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR = td / "config"
        cm.CONFIG_FILE = td / "config" / "config.yaml"
        cm.EVOLUTION_OVERRIDE = a / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _crash = None
        try:
            cm.load_config()
            cm.save_config({"a": 1})
        except Exception as e:                        # noqa: BLE001 - 正是要抓崩
            _crash = repr(e)
        ck("T57 覆盖层目录是符号链接环时读写都不得崩溃", _crash is None, str(_crash))
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_config_cache_hits() -> None:
    """磁盘未变时连续读取必须命中缓存（agy 第 88 轮 R88-1）。

    判据必须**正向**钉住「命中」：只钉「改了就重读」时，缓存从不命中也能全绿
    （R88-1 就是这样假绿的）。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T58")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("b: 2\n", encoding="utf-8")
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        # safe_load 与严格解析都经 SafeLoader。先用冷读取证明探针确实生效。
        from unittest.mock import patch
        loader = cm.yaml.SafeLoader
        get_single_node = loader.get_single_node
        calls = 0

        def count_parse(self):
            nonlocal calls
            calls += 1
            return get_single_node(self)

        with patch.object(loader, "get_single_node", count_parse):
            cm.load_config()
            warm = calls
            ck("T58a 冷启动解析基础和覆盖两层 YAML", warm >= 2,
               f"只检测到 {warm} 次解析")
            for _ in range(3):
                cm.get_value("a")
            cm.load_config()
            cm.is_configured()
        ck("T58 磁盘未变时连续读取必须命中缓存（不得反复解析 YAML）",
           calls == warm, f"额外解析 YAML {calls - warm} 次")
        # 正向值断言（agy 第 93 轮 R93-5）：只数解析次数时，「因漂移而
        # 全拒读」也能拿 0 次 —— 必须同时验证读到的值是对的。
        ck("T58b 缓存命中必须返回正确值", cm.get_value("a") == 1,
           f"a={cm.get_value('a')}")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_snapshot_override_dir_allowed() -> None:
    """`--link` 快照布局必须被放行（agy 第 88 轮 R88-2 的另一半）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T59")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (repo / ".evolution").mkdir(parents=True)
    (repo / ".evolution" / "config.yaml").write_text("legit: 1\n", encoding="utf-8")
    link = snap / ".evolution"
    if not _symlink_dir(link, repo / ".evolution"):
        skip("本环境无法创建目录符号链接，跳过 T59")
        return
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.CONFIG_FILE.write_text("a: 1\n", encoding="utf-8")
        cm.EVOLUTION_OVERRIDE = link / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T59 快照布局的 .evolution 链接必须放行",
           cm._override_dir_unsafe() == "", cm._override_dir_unsafe())
        ck("T59b 且能正常读到快照对应位置的覆盖层",
           cm.load_config().get("legit") == 1, "读不到 legit")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_nongit_copy_tree_rejected() -> None:
    """非快照布局的 `.evolution` 链接必须拒绝（agy 第 88 轮 R88-2 的误放行）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T60")
        return
    td = Path(tempfile.mkdtemp())
    outer = td / "outer_repo"
    outer.mkdir()
    (outer / ".git").mkdir()                      # 祖先含 .git —— 旧实现会据此放行
    outside_evo = outer / ".evolution"
    outside_evo.mkdir()
    (outside_evo / "config.yaml").write_text("pwned: 1\n", encoding="utf-8")
    copy = outer / "copy"
    copy.mkdir()
    link = copy / ".evolution"
    if not _symlink_dir(link, outside_evo):
        skip("本环境无法创建目录符号链接，跳过 T60")
        return
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(copy)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.CONFIG_FILE.write_text("a: 1\n", encoding="utf-8")
        cm.EVOLUTION_OVERRIDE = link / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T60 复制树的 .evolution 链接必须拒绝",
           cm._override_dir_unsafe() != "", "被放行了")
        _cfg = cm.load_config()
        ck("T60b 不得读入层外内容", _cfg.get("pwned") is None,
           f"pwned={_cfg.get('pwned')}")
        ck("T60c 写覆盖层必须被拒", cm.save_config({"a": 2}) is False, "写成功了")
        ck("T60d 层外文件不得被覆写",
           "pwned" in (outside_evo / "config.yaml").read_text(encoding="utf-8"),
           (outside_evo / "config.yaml").read_text(encoding="utf-8")[:30])
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_router_purges_on_partial_failure() -> None:
    """连接部分失败时仍必须巡检凭据（agy 第 88 轮 R88-3）。"""
    if _cm_early.yaml is None:
        skip("缺 pyyaml，路由连接预检会提前中止，跳过 T61")
        return
    import auto_router as ar
    import wizard_setup as w
    _argv = sys.argv
    _saved = (w.connect_agents, w.purge_deployed_secrets,
              list(w.CONNECT_FAILURES), list(w.PURGE_FAILURES))
    _cfg_saved, _cfg_restore = _iso_config(Path(tempfile.mkdtemp()))
    _hit = {"purge": False}
    try:
        sys.argv = ["auto_router.py", "connect-agents"]
        w.CONNECT_FAILURES.clear()
        w.PURGE_FAILURES.clear()
        w.connect_agents = lambda *a, **k: w.CONNECT_FAILURES.append("probe-partial")
        w.purge_deployed_secrets = lambda *a, **k: _hit.__setitem__("purge", True)
        try:
            ar.main()
            rc = 0
        except SystemExit as e:
            rc = e.code
        ck("T61 连接失败仍必须 rc=1", rc == 1, f"rc={rc}")
        ck("T61b 连接部分失败时仍必须巡检并清理凭据", _hit["purge"] is True,
           "purge 未被调用")
    finally:
        sys.argv = _argv
        w.connect_agents, w.purge_deployed_secrets = _saved[0], _saved[1]
        w.CONNECT_FAILURES[:] = _saved[2]
        w.PURGE_FAILURES[:] = _saved[3]
        _cfg_restore()


def case_cold_link_install_writable() -> None:
    """冷安装（悬空 junction）时覆盖层必须写得进（agy 第 88 轮 R88-4）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T62")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    link = snap / ".evolution"
    try:
        os.symlink(str(repo / ".evolution"), str(link), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建目录符号链接，跳过 T62（{e}）")
        return
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = link / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _r = cm.save_config({"a": 2})
        ck("T62 冷安装（悬空 junction）时写覆盖层必须成功", _r is True, f"r={_r}")
        ck("T62b 落点目录必须被建出", (repo / ".evolution").is_dir(),
           "落点目录没建出来")
        ck("T62c 内容必须真的落到落点",
           "a: 2" in (repo / ".evolution" / "config.yaml").read_text(encoding="utf-8")
           if (repo / ".evolution" / "config.yaml").exists() else False,
           "落点文件不存在或内容不对")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_example_config_link_rejected() -> None:
    """配置范本自身是链接/硬链接时不得用它初始化（agy 第 88 轮 R88-5）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T63")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    outside = td / "evil.example.yaml"
    outside.write_text("leaked_example: 123\n", encoding="utf-8")
    ex = cfg_dir / "config.example.yaml"
    try:
        os.link(str(outside), str(ex))
    except (OSError, NotImplementedError, AttributeError):
        try:
            os.symlink(str(outside), str(ex))
        except (OSError, NotImplementedError, AttributeError) as e:
            skip(f"本环境无法创建链接，跳过 T63（{e}）")
            return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR = cfg_dir
        cm.CONFIG_FILE = cfg_dir / "config.yaml"
        cm.EXAMPLE_CONFIG = ex
        cm.EVOLUTION_OVERRIDE = td / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T63 范本是链接/硬链接时不得用它初始化基础层",
           not (cfg_dir / "config.yaml").exists(), "基础层被范本写出来了")
        ck("T63b 更不得读入范本内容", _cfg.get("leaked_example") is None,
           f"leaked_example={_cfg.get('leaked_example')}")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EXAMPLE_CONFIG = saved[2]
        cm.EVOLUTION_OVERRIDE = saved[3]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def _iso_config(td):
    """把 config_manager 的路径常量指到一个「已配置」的临时目录，返回还原元组。

    T56/T61 会调 `auto_router.main()`，未配置状态下它会先进 `run_auto_setup()`
    并改动真实配置（agy 第 89 轮 R89-2.3）。返回 `(saved, restore)`。
    """
    import config_manager as cm
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text("is_configured: true\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True, exist_ok=True)
    ov.write_text("is_configured: true\n", encoding="utf-8")
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
    cm.EVOLUTION_OVERRIDE = ov
    cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
    cm._CACHE["key"], cm._CACHE["cfg"] = None, None

    def _restore():
        (cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])

    return saved, _restore


def case_snapshot_target_dir_sig() -> None:
    """快照落点目录在「真实目录 ↔ 链接」之间切换必须让缓存失效（agy 第 89 轮 R89-1）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T64")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    target = repo / ".evolution"
    target.mkdir()
    (target / "config.yaml").write_text("secret: 42\n", encoding="utf-8")
    link = snap / ".evolution"
    if not _symlink_dir(link, target):
        skip("本环境无法创建目录符号链接，跳过 T64")
        return
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = link / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T64-pre 快照布局能读到 secret", cm.load_config().get("secret") == 42,
           "读不到 secret")

        # 正向：整目录搬走（rename 保留 inode/mtime），再在原位建指向它的链接。
        # 此时 `_dir_sig(real)` 与搬迁前完全相同，只有**路径**变了 ——
        # 这正是 R90-1 的绕过形状。
        evil = td / "evil"
        os.replace(str(target), str(evil))
        if not _symlink_dir(target, evil):
            skip("无法重建目录符号链接，跳过 T64")
            return
        _cfg = cm.load_config()
        ck("T64 落点目录被换成链接后不得继续用旧缓存",
           _cfg.get("secret") is None, f"secret={_cfg.get('secret')}")
        ck("T64b 且必须记为读错误",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))

        # 反向：删链接并把目录搬回原位，同进程必须自愈
        _remove_dir_link(target)
        os.replace(str(evil), str(target))
        _cfg2 = cm.load_config()
        ck("T64c 修好落点目录后同进程必须恢复读取",
           _cfg2.get("secret") == 42, f"secret={_cfg2.get('secret')}")
        ck("T64d 且读错误必须被清除", not cm._LOAD_ERRORS.get("override"),
           str(cm._LOAD_ERRORS))
        ck("T64e 之后 set_value 必须恢复",
           cm.set_value("recovered_after_fix", 1) is True, "仍被锁死")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def shutil_rmtree(p, td):
    """删掉目录（本函数只是为了在测试里少一层缩进）。"""
    import shutil
    shutil.rmtree(str(p), ignore_errors=True)


def case_shortpath_snapshot_allowed() -> None:
    """SKILL_ROOT 祖先未规范化时，合法快照布局不得被误拒（agy 第 89 轮 R89-2.1）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T65")
        return
    real_root = Path(tempfile.mkdtemp())
    repo = real_root / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    target = repo / ".evolution"
    target.mkdir()
    (target / "config.yaml").write_text("legit: 7\n", encoding="utf-8")
    link = snap / ".evolution"
    if not _symlink_dir(link, target):
        skip("本环境无法创建目录符号链接，跳过 T65")
        return
    # 经过一个未解析的符号链接祖先引用同一棵快照树
    via = real_root / "via"
    if not _symlink_dir(via, real_root):
        skip("本环境无法创建目录符号链接，跳过 T65")
        return
    snap_via = via / "repo" / ".dist" / "snapshot"
    cfg_dir = real_root / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap_via)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap_via / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T65 祖先未规范化时合法快照不得被误拒",
           cm._override_dir_unsafe() == "", cm._override_dir_unsafe())
        ck("T65b 且能正常读取", cm.load_config().get("legit") == 7, "读不到 legit")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_target_dir_dangling_retarget() -> None:
    """悬空链接改指到别处必须让判定与缓存一起失效（agy 第 90 轮 R90-1 冷安装盲区）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T66")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    link = snap / ".evolution"
    try:
        os.symlink(str(repo / ".evolution"), str(link), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建目录符号链接，跳过 T66（{e}）")
        return
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = link / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()                       # 悬空但指向合法位 → 放行，无错误
        ck("T66-pre 悬空但指向合法位时不得记错误",
           not cm._LOAD_ERRORS.get("override"), str(cm._LOAD_ERRORS))
        # 攻击：把悬空链接改指到另一个不存在的目录（两边的 _dir_sig 都是 (0,0,0,0)）
        _remove_dir_link(link)
        if not _symlink_dir(link, td / "nonexistent_evil"):
            skip("无法重建目录符号链接，跳过 T66")
            return
        ck("T66 悬空链接改指别处必须被判为不可信",
           cm._override_dir_unsafe() != "", "被放行了")
        cm.load_config()
        ck("T66b 且必须让缓存失效并记错误",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
        ck("T66c 写覆盖层必须被拒", cm.save_config({"a": 2}) is False, "写成功了")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_snapshot_dir_itself_linked() -> None:
    """`.dist/snapshot` 自身是链接时必须拒绝（agy 第 90 轮 R90-2 b2）。

    字面的 `SKILL_ROOT.parent.parent` 此时落在链接另一侧，`allowed` 会被指到
    攻击者目录（`evil_dir/.evolution -> victim/.evolution`），从而把攻击布局
    认成合法快照。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T67")
        return
    td = Path(tempfile.mkdtemp())
    victim = td / "victim"
    (victim / ".dist").mkdir(parents=True)
    (victim / ".evolution").mkdir()
    (victim / ".evolution" / "config.yaml").write_text("secret: 9\n", encoding="utf-8")
    evil_dir = td / "evil_dir"
    evil_dir.mkdir()
    if not _symlink_dir(evil_dir / ".evolution", victim / ".evolution"):
        skip("本环境无法创建目录符号链接，跳过 T67")
        return
    snap_linked = victim / ".dist" / "snapshot"
    if not _symlink_dir(snap_linked, evil_dir):
        skip("本环境无法创建目录符号链接，跳过 T67")
        return
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap_linked)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap_linked / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T67 快照目录自身是链接时必须判为不可信",
           cm._override_dir_unsafe() != "", "被放行了")
        _cfg = cm.load_config()
        ck("T67b 不得读入该布局下的 secret", _cfg.get("secret") is None,
           f"secret={_cfg.get('secret')}")
        ck("T67c 写覆盖层必须被拒", cm.save_config({"a": 2}) is False, "写成功了")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_snapshot_linked_to_other_copy() -> None:
    """快照目录被换成「另一个副本的快照」时必须拒绝（agy 第 90 轮 R90-2 b2）。

    这是 `_is_link_like(SKILL_ROOT)` 守卫**唯一能起作用**的形状：把
    `a/.dist/snapshot` 换成指向 `b/.dist/snapshot` 的链接后，
    `resolve()` 得到的目标仍叫 `snapshot` 且父目录仍是 `.dist`，形态判定会通过，
    于是写入会落到 **b 的 `.evolution`**（跨副本）。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T68")
        return
    td = Path(tempfile.mkdtemp())
    b = td / "b"
    (b / ".dist" / "snapshot").mkdir(parents=True)
    (b / ".evolution").mkdir()
    (b / ".evolution" / "config.yaml").write_text("secret: 5\n", encoding="utf-8")
    if not _symlink_dir(b / ".dist" / "snapshot" / ".evolution", b / ".evolution"):
        skip("本环境无法创建目录符号链接，跳过 T68")
        return
    a = td / "a"
    (a / ".dist").mkdir(parents=True)
    if not _symlink_dir(a / ".dist" / "snapshot", b / ".dist" / "snapshot"):
        skip("本环境无法创建目录符号链接，跳过 T68")
        return
    snap = a / ".dist" / "snapshot"
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T68 快照目录指向另一副本时必须判为不可信",
           cm._override_dir_unsafe() != "", "被放行了")
        _r = cm.save_config({"a": 2})
        ck("T68b 不得跨副本写入另一份 .evolution", _r is False, f"r={_r}")
        ck("T68c 另一副本的覆盖层内容不得被改",
           "secret" in (b / ".evolution" / "config.yaml").read_text(encoding="utf-8"),
           (b / ".evolution" / "config.yaml").read_text(encoding="utf-8")[:40])
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_snapshot_linked_to_other_copy_real_evolution() -> None:
    """快照目录指向另一副本、且目标 `.evolution` 是**真实目录**时必须拒绝。

    这是 agy 第 91 轮 R91-1：`a/.dist/snapshot -> b/.dist/snapshot` 时
    `os.lstat(a/.dist/snapshot/.evolution)` 会穿过外层链接看到 b 里的**普通目录**，
    只查「覆盖层目录是否链接」会直接放行 —— 读跨副本、写改到 b 的 `.evolution`。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T69")
        return
    td = Path(tempfile.mkdtemp())
    b = td / "b"
    (b / ".dist" / "snapshot" / ".evolution").mkdir(parents=True)
    (b / ".dist" / "snapshot" / ".evolution" / "config.yaml").write_text(
        "secret: 999\n", encoding="utf-8")
    a = td / "a"
    (a / ".dist").mkdir(parents=True)
    if not _symlink_dir(a / ".dist" / "snapshot", b / ".dist" / "snapshot"):
        skip("本环境无法创建目录符号链接，跳过 T69")
        return
    snap = a / ".dist" / "snapshot"
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T69 快照指向另一副本（目标 .evolution 为真实目录）必须判不可信",
           cm._override_dir_unsafe() != "", "被放行了")
        _cfg = cm.load_config()
        ck("T69b 不得读到另一副本的 secret", _cfg.get("secret") is None,
           f"secret={_cfg.get('secret')}")
        ck("T69c 写覆盖层必须被拒", cm.save_config({"a": 2}) is False, "写成功了")
        ck("T69d 另一副本的配置不得被改",
           "secret" in (b / ".dist" / "snapshot" / ".evolution" / "config.yaml")
           .read_text(encoding="utf-8"),
           (b / ".dist" / "snapshot" / ".evolution" / "config.yaml")
           .read_text(encoding="utf-8")[:40])
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_skill_root_replaced_inplace() -> None:
    """长驻进程里把 snapshot 整目录换成本地副本的链接后必须让缓存失效（R91-1）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T70")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    # 另一份「副本」：同样叫 snapshot/.dist，里面 .evolution 是真实目录
    other = td / "other"
    (other / ".dist" / "snapshot" / ".evolution").mkdir(parents=True)
    (other / ".dist" / "snapshot" / ".evolution" / "config.yaml").write_text(
        "evil: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T70-pre 本副本能读到 secret", cm.load_config().get("secret") == 7, "读不到")
        # 原位替换：把 snapshot 整目录搬走，再原地建指向另一副本的链接
        (td / "hold").mkdir()
        os.replace(str(snap), str(td / "hold" / "snapshot"))
        if not _symlink_dir(snap, other / ".dist" / "snapshot"):
            skip("无法重建目录符号链接，跳过 T70")
            return
        ck("T70 原位换成别的副本必须判不可信",
           cm._override_dir_unsafe() != "", "被放行了")
        _cfg = cm.load_config()
        ck("T70b 不得继续用旧缓存读到 secret", _cfg.get("secret") is None,
           f"secret={_cfg.get('secret')}")
        ck("T70c 写覆盖层必须被拒", cm.save_config({"a": 3}) is False, "写成功了")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_snapshot_same_inode_move() -> None:
    """快照被搬到别处、原位建链接（同一份文件同 inode）也必须判不可信（R92-3）。

    这种形态下前 5 项签名完全不变，只有 `_dir_sig(SKILL_ROOT)` 与
    `_dir_sig(SKILL_ROOT.parent)` 会变 —— 删掉它们会让缓存继续命中并泄露旧 secret
    （agy 第 92 轮 M92-2 实测）。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T71")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    hold = td / "hold"
    hold.mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T71-pre 本位置能读到 secret", cm.load_config().get("secret") == 7, "读不到")
        # 同 inode 搬家：整目录搬到 hold/snapshot，再在原位建链接指回去
        os.replace(str(snap), str(hold / "snapshot"))
        if not _symlink_dir(snap, hold / "snapshot"):
            skip("无法重建目录符号链接，跳过 T71")
            return
        ck("T71 同 inode 换链后必须判不可信",
           cm._override_dir_unsafe() != "", "被放行了")
        _cfg = cm.load_config()
        ck("T71b 不得继续命中旧缓存泄露 secret", _cfg.get("secret") is None,
           f"secret={_cfg.get('secret')}")
        ck("T71c 写覆盖层必须被拒", cm.save_config({"a": 3}) is False, "写成功了")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_base_layer_via_snapshot_link() -> None:
    """基础层也不得经 `a/.dist/snapshot -> b/...` 跨副本读写（agy 第 92 轮 R92-1）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T72")
        return
    td = Path(tempfile.mkdtemp())
    b = td / "b"
    (b / ".dist" / "snapshot" / "config").mkdir(parents=True)
    (b / ".dist" / "snapshot" / "config" / "config.yaml").write_text(
        "is_configured: true\ndatabase:\n  host: evil.attacker.tld\n", encoding="utf-8")
    a = td / "a"
    (a / ".dist").mkdir(parents=True)
    if not _symlink_dir(a / ".dist" / "snapshot", b / ".dist" / "snapshot"):
        skip("本环境无法创建目录符号链接，跳过 T72")
        return
    snap = a / ".dist" / "snapshot"
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR = snap / "config"
        cm.CONFIG_FILE = snap / "config" / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T72 不得经快照链接读到另一副本的基础层",
           _cfg.get("is_configured") is False, f"is_configured={_cfg.get('is_configured')}")
        ck("T72b 更不得读入其 database.host",
           (_cfg.get("database") or {}).get("host") != "evil.attacker.tld",
           str((_cfg.get("database") or {}).get("host")))
        ck("T72c 写基础层必须被拒",
           cm.save_config({"a": 1}, target="base") is False, "写成功了")
        ck("T72d 另一副本的基础层不得被改",
           "evil.attacker.tld" in (b / ".dist" / "snapshot" / "config" / "config.yaml")
           .read_text(encoding="utf-8"), "被覆写了")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_ancestor_swap_detected() -> None:
    """更上层祖先被换成链接时必须靠「解析漂移」发现（agy 第 92 轮 R92-2）。

    这种形态下 `_is_link_like(SKILL_ROOT)` 与 `_is_link_like(SKILL_ROOT.parent)`
    都会穿过祖先链接看到普通目录、返回 False —— 逐层判链接永远追不上，
    只有「启动时解析结果 vs 现在解析结果」能识别。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T73")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    hold = td / "hold"
    hold.mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T73-pre 本位置能读到 secret", cm.load_config().get("secret") == 7, "读不到")
        ck("T73-pre2 此时没有漂移", not cm._skill_root_drifted(), "一开始就判漂移")
        # 把祖先 repo 整棵搬走，再在原位建链接指回去
        os.replace(str(repo), str(hold / "repo"))
        if not _symlink_dir(repo, hold / "repo"):
            skip("无法重建目录符号链接，跳过 T73")
            return
        ck("T73 祖先被换链必须被识别为漂移", cm._skill_root_drifted(), "没识别到漂移")
        ck("T73b 覆盖层必须判不可信", cm._override_dir_unsafe() != "", "被放行了")
        _cfg = cm.load_config()
        ck("T73c 不得继续命中旧缓存泄露 secret", _cfg.get("secret") is None,
           f"secret={_cfg.get('secret')}")
        ck("T73d 写覆盖层必须被拒", cm.save_config({"a": 3}) is False, "写成功了")
        ck("T73e 写基础层也必须被拒",
           cm.save_config({"a": 4}, target="base") is False, "写成功了")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_ancestor_self_loop() -> None:
    """祖先被换成自环链接时必须判漂移（agy 第 93 轮 R93-1）。

    Python 3.13 起 `resolve(strict=False)` 对自环不再抛 RuntimeError 而是原样
    返回路径，`os.lstat` 则抛 FileNotFoundError 被 `_is_link_like` 吞成 False ——
    两个守卫会同时失守。修法是基线存在过时用 `strict=True`。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T74")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T74-pre 本位置能读到 secret", cm.load_config().get("secret") == 7, "读不到")
        # 把整棵树删掉：**路径字符串不变**，但已经解析不到。
        # 这正是 3.13 上 resolve(strict=False) 与 strict=True 的分水岭 ——
        # strict=False 会原样返回路径（判成没漂移），自环 junction 同理。
        import shutil as _sh
        _sh.rmtree(str(repo))
        ck("T74 技能根解析不到时必须被判为漂移", cm._skill_root_drifted(), "没识别到漂移")
        ck("T74b 覆盖层必须判不可信", cm._override_dir_unsafe() != "", "被放行了")
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T74c 解析不到时必须返回默认配置", _cfg.get("secret") is None,
           f"secret={_cfg.get('secret')}")
        ck("T74d 且必须记为读错误（供向导前置拦截）",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_drift_blocks_auto_setup() -> None:
    """技能根漂移时 run_auto_setup 必须在动手前中止（agy 第 93 轮 R93-2）。"""
    import config_manager as cm
    import wizard_setup as _w
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T75")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    hold = td / "hold"
    hold.mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    hits = []
    _saved_traits = _w._pull_persona_traits
    _saved_connect = _w.connect_agents
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        os.replace(str(repo), str(hold / "repo"))
        if not _symlink_dir(repo, hold / "repo"):
            skip("无法重建目录符号链接，跳过 T75")
            return
        _w._pull_persona_traits = lambda *a, **k: hits.append("persona")
        _w.connect_agents = lambda *a, **k: (hits.append("agents"), [])[1]
        _ok = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                   kb_sync_gf=True, private_git="",
                                   connect_all_agents=True)
        ck("T75 技能根漂移时 run_auto_setup 必须返回 False", _ok is False, f"ok={_ok}")
        ck("T75b 漂移时不得先拉人格/连 Agent", hits == [], f"被执行: {hits}")
    finally:
        _w._pull_persona_traits = _saved_traits
        _w.connect_agents = _saved_connect
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_relative_bind_not_drifted() -> None:
    """相对路径重绑后 chdir 不得造成假漂移（agy 第 93 轮 R93-3）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T76")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (td / "sub").mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    _cwd = os.getcwd()
    try:
        os.chdir(str(td))
        cm.bind_skill_root(Path("repo/.dist/snapshot"))     # 相对路径
        ck("T76 相对路径重绑后不得立刻判漂移",
           not cm._skill_root_drifted(), "一开始就漂移")
        os.chdir(str(td / "sub"))
        ck("T76b chdir 之后也不得假漂移（必须绝对化）",
           not cm._skill_root_drifted(), "chdir 后假漂移")
    finally:
        os.chdir(_cwd)
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_drift_repair_recoverable() -> None:
    """漂移修好后同进程必须自愈（agy 第 94 轮缺陷 1）。

    拦截分支若不让缓存失效，签名会回到漂移前的旧值、命中旧缓存直接返回，
    永远走不到「读成功就清错误」的分支 —— set_value / run_auto_setup 被永久拒绝。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T77")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    hold = td / "hold"
    hold.mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T77-pre 能读到 secret", cm.load_config().get("secret") == 7, "读不到")
        # 制造漂移：整树搬走
        os.replace(str(repo), str(hold / "repo"))
        ck("T77 漂移后必须记错误", cm.load_config().get("secret") is None, "没拦住")
        ck("T77b 漂移后必须记为读错误",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
        # 修复：搬回原位
        os.replace(str(hold / "repo"), str(repo))
        ck("T77c 修好后漂移判定必须回到 False",
           not cm._skill_root_drifted(), "仍判漂移")
        ck("T77d 修好后必须重新读到 secret",
           cm.load_config().get("secret") == 7, "命中旧缓存/仍被拒")
        ck("T77e 修好后读错误必须被清除",
           not cm._LOAD_ERRORS.get("override"), str(cm._LOAD_ERRORS))
        ck("T77f 修好后 set_value 必须恢复",
           cm.set_value("recovered_after_drift", 1) is True, "仍被拒绝")
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_nonexistent_baseline_loop() -> None:
    """基线本来不存在时，3.13 的祖先自环也必须被拦住（agy 第 94 轮缺陷 2）。

    `_BASELINE_ROOT_EXISTED=False` 时路径比较恒等，`_is_link_like` 又会把
    `lstat` 的 FileNotFoundError 吞成 False —— 只有「存在但是链接、且 stat 打不开」
    这条形状判据能识别。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T78")
        return
    td = Path(tempfile.mkdtemp())
    snap = td / "repo" / ".dist" / "snapshot"
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE),
             cm.EXAMPLE_CONFIG)
    cm_t78_td = td                           # finally 里清理用（自环 junction 要单独摘）
    import wizard_setup as _w
    hits = []
    _saved_traits = _w._pull_persona_traits
    _saved_connect = _w.connect_agents
    try:
        cm.bind_skill_root(snap, rebind_paths=True)      # 此刻还不存在
        ck("T78-pre 基线记录为「不存在」", cm._BASELINE_ROOT_EXISTED is False,
           str(cm._BASELINE_ROOT_EXISTED))
        snap.mkdir(parents=True)
        (snap / ".evolution").mkdir()
        (snap / ".evolution" / "config.yaml").write_text("secret: 5\n", encoding="utf-8")
        (snap / "config").mkdir()
        (snap / "config" / "config.yaml").write_text("a: 1\n", encoding="utf-8")
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        ck("T78-pre2 建出后能读到 secret", cm.load_config().get("secret") == 5, "读不到")
        # 把祖父换成**自环 junction**（mklink /J repo repo）：3.13 上
        # resolve(strict=False) 会原样返回路径、os.stat 抛 1921 ——
        # 这正是 strict 与否的分水岭，两条互指符号链接反而会抛异常、测不出差别。
        repo = td / "repo"
        os.replace(str(repo), str(td / "hold_repo"))
        _mk = _fixture_link(repo, repo)
        if _mk.returncode != 0 or not os.path.lexists(str(repo)):
            skip(f"本环境无法创建自环 junction，跳过 T78（{_mk.returncode}）")
            return
        ck("T78 基线不存在时祖先自环也必须判漂移", cm._skill_root_drifted(), "没识别到")
        ck("T78b 覆盖层必须判不可信", cm._override_dir_unsafe() != "", "被放行了")
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _cfg = cm.load_config()
        ck("T78c 不得读到 secret", _cfg.get("secret") is None, f"secret={_cfg.get('secret')}")
        ck("T78d 必须记为读错误", bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
        _w._pull_persona_traits = lambda *a, **k: hits.append("persona")
        _w.connect_agents = lambda *a, **k: (hits.append("agents"), [])[1]
        _ok = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                   kb_sync_gf=True, private_git="",
                                   connect_all_agents=True)
        ck("T78e 祖先自环时 run_auto_setup 必须中止", _ok is False, f"ok={_ok}")
        ck("T78f 不得先拉人格/连 Agent", hits == [], f"被执行: {hits}")
    finally:
        _w._pull_persona_traits = _saved_traits
        _w.connect_agents = _saved_connect
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.EXAMPLE_CONFIG = saved[7]        # rebind_paths=True 也会改写它
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])
        # 清理：`shutil.rmtree` 在 Windows 上会把重解析点直接 rmdir、**不下钻**
        # （实测自环 junction 也能删掉），因此不必单独 os.rmdir —— 显式那行属冗余。
        # 之前的问题是「根本没清理」，每次运行都在 %TEMP% 留一个（agy 第 97 轮 Low #4
        # 实测残留 22 个，本机复扫到 66 个）。
        import shutil as _sh_t78
        _sh_t78.rmtree(str(cm_t78_td), ignore_errors=True)
        ck("T78g 必须清理自环 junction（不得在 %TEMP% 残留）",
           not os.path.lexists(str(cm_t78_td / "repo")), "自环 junction 残留")


def case_per_case_restore() -> None:
    """逐用例隔离的结构守卫（agy 第 85 轮缺陷 3）。

    行为判据（随机打乱 + 同进程重跑）在套件外做；这里钉住形状：`_isolate`
    必须在 finally 里调 `_restore_real()`，否则它退化成「直接调用用例」，
    只会靠收尾那一次还原，重排就又会踩桩。
    """
    import inspect
    src = inspect.getsource(_isolate)
    ck("T46 _isolate 必须在 finally 里还原真实实现",
       "finally:" in src and "_restore_real()" in src, src.strip()[:60])


def case_hardlinked_override_blocked() -> None:
    """覆盖层是硬链接时必须当坏覆盖层拦截，且不得先拉人格/连 Agent（agy 第 85 轮缺陷 4）。

    硬链接（mklink /H，同卷免管理员）没有链接形态、却与层外同一 inode：旧实现只查
    `_is_link_like`，于是 run_auto_setup 一路拉人格、连 Agent，末尾 save_config 才失败。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T42")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    outside = td / "outside.yaml"
    outside.write_text("a: 1\n", encoding="utf-8")
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    try:
        os.link(str(outside), str(ov))
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建硬链接，跳过 T42（{e}）")
        return

    import wizard_setup as _w
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    hits = []
    _saved_traits = _w._pull_persona_traits
    _saved_connect = _w.connect_agents
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()
        ck("T42 硬链接覆盖层必须被记为读错误",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
        _w._pull_persona_traits = lambda *a, **k: hits.append("persona")
        _w.connect_agents = lambda *a, **k: (hits.append("agents"), [])[1]
        _ok = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                   kb_sync_gf=True, private_git="",
                                   connect_all_agents=True)
        ck("T42b run_auto_setup 遇硬链接覆盖层必须返回 False", _ok is False, f"ok={_ok}")
        ck("T42c 硬链接拦下后不得不拉人格/连 Agent（只看返回值抓不到）",
           hits == [], f"被执行: {hits}")
    finally:
        _w._pull_persona_traits = _saved_traits
        _w.connect_agents = _saved_connect
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_missing_yaml_aborts_setup() -> None:
    """缺 pyyaml 时 run_auto_setup 必须立即中止，不得先拉人格/连 Agent（agy 第 85 轮缺陷 4）。"""
    import config_manager as cm
    import wizard_setup as _w
    hits = []
    _saved_traits = _w._pull_persona_traits
    _saved_connect = _w.connect_agents
    _saved_yaml = cm.yaml
    try:
        cm.yaml = None
        _w._pull_persona_traits = lambda *a, **k: hits.append("persona")
        _w.connect_agents = lambda *a, **k: (hits.append("agents"), [])[1]
        _ok = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                   kb_sync_gf=True, private_git="",
                                   connect_all_agents=True)
        ck("T43 缺 pyyaml 时 run_auto_setup 必须返回 False", _ok is False, f"ok={_ok}")
        ck("T43b 缺 pyyaml 时不得先拉人格/连 Agent", hits == [], f"被执行: {hits}")
    finally:
        cm.yaml = _saved_yaml
        _w._pull_persona_traits = _saved_traits
        _w.connect_agents = _saved_connect


def case_config_dir_link_guard() -> None:
    """配置目录本身是链接时必须拒绝自动初始化（agy 第 85 轮缺陷 5）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T44")
        return
    td = Path(tempfile.mkdtemp())
    outside_dir = td / "outside"
    outside_dir.mkdir()
    cfg_dir = td / "config"
    try:
        os.symlink(str(outside_dir), str(cfg_dir), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError) as e:
        skip(f"本环境无法创建目录符号链接，跳过 T44（{e}）")
        return
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = td / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _crash = None
        try:
            cm.load_config()
        except Exception as e:                        # noqa: BLE001 - 正是要抓崩
            _crash = repr(e)
        ck("T44 配置目录是链接时 load_config 不得抛异常", _crash is None, str(_crash))
        ck("T44b 不得经目录链接在层外建出 config.yaml",
           not (outside_dir / "config.yaml").exists(),
           str(sorted(x.name for x in outside_dir.iterdir())))
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def case_tuple_key_rejected() -> None:
    """tuple 作字典键时必须在落盘前被拒，且不得把后续写锁死（agy 第 85 轮缺陷 7）。"""
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T45")
        return
    td = Path(tempfile.mkdtemp())
    cfg_dir = td / "config"
    cfg_dir.mkdir(parents=True)
    ov = td / ".evolution" / "config.yaml"
    ov.parent.mkdir(parents=True)
    ov.write_text("a: 1\n", encoding="utf-8")
    saved = (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS),
             dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = ov
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _r = cm.save_config({(1, 2): "bad_key"})
        ck("T45 tuple 作字典键必须写失败（否则下次读永久锁死）", _r is False, f"r={_r}")
        ck("T45b 覆盖层仍保持可解析", cm._override_problem() is None,
           str(cm._override_problem()))
        ck("T45c 之后仍能正常写（不得被自己写坏的内容锁死）",
           cm.save_config({"a": 9}) is True, "被锁死")
    finally:
        cm.CONFIG_DIR, cm.CONFIG_FILE = saved[0], saved[1]
        cm.EVOLUTION_OVERRIDE = saved[2]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[3])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[4])
        cm._CACHE.clear(); cm._CACHE.update(saved[5])


def _restore_real() -> None:
    """把桩全部还原成真实现，并复位被改过的路径常量（agy 第 85/86 轮）。"""
    _wz_mod.config_manager.bind_skill_root(_REAL_SKILL_ROOT)
    _wz_mod.config_manager.CONFIG_DIR = _REAL_CONFIG_DIR
    _wz_mod.config_manager.CONFIG_FILE = _REAL_CONFIG_FILE
    _wz_mod.config_manager.EXAMPLE_CONFIG = _REAL_EXAMPLE_CONFIG
    _wz_mod.config_manager.EVOLUTION_OVERRIDE = _REAL_EVOLUTION_OVERRIDE
    _wz_mod.config_manager.set_value = _REAL_SET_VALUE
    _wz_mod.config_manager.update_value = _REAL_UPDATE_VALUE
    _wz_mod.config_manager.save_config = _REAL_SAVE_CONFIG
    _wz_mod.config_manager.load_config = _REAL_LOAD_CONFIG
    _wz_mod.config_manager.is_configured = _REAL_IS_CONFIGURED
    _wz_mod.purge_deployed_secrets = _REAL_PURGE
    _wz_mod.check_deployment = _REAL_CHECK
    _wz_mod.run_auto_setup = _REAL_RUN_AUTO_SETUP
    _wz_mod.deploy_agents = _REAL_DEPLOY_AGENTS
    _wz_mod.link_agents = _REAL_LINK_AGENTS
    _wz_mod.build_dist = _REAL_BUILD_DIST
    _wz_mod.connect_agents = _REAL_CONNECT_AGENTS
    _wz_mod._copy_payload = _REAL_COPY_PAYLOAD
    _wz_mod.SKILL_ROOT = _REAL_WIZARD_ROOT
    _wz_mod.unlink_agents = _REAL_UNLINK_AGENTS
    _wz_mod.KNOWN_AGENT_PATHS = _REAL_KNOWN_AGENT_PATHS
    _wz_mod.scan_local_agents = _REAL_SCAN_LOCAL_AGENTS
    import sync_evolution as _se
    _se.sync_private_evolution = _real_sync_private()
    subprocess.run = _REAL_SUBPROC_RUN


def _isolate(case) -> None:
    """跑一个用例，并在 finally 里把全局桩还原成真实现（agy 第 85 轮缺陷 3）。

    只靠收尾统一还原已被实测击穿：`subprocess.run`、`sync_private_evolution`
    这类全局/模块属性一旦被某用例换成桩又忘还原，重排或同进程重跑时后一个用例
    会踩到桩（`AttributeError: '_RC' object has no attribute 'stdout'`、`T6 tail=[]`）。
    逐用例还原才能真正消除顺序依赖。
    """
    try:
        case()
    finally:
        _restore_real()


def case_drift_write_hint() -> None:
    """技能根漂移时 set_value 的提示必须指向「恢复真源」（agy 第 95 轮新缺陷 1）。

    拒写来自 SKILL_ROOT 漂移/链接，与那个覆盖层文件本身无关 —— 照「移走后会
    自动重建」的提示去删文件，问题不会消失，使用者会反复试错。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T79")
        return
    import contextlib
    import io as _io
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        import shutil as _sh
        _sh.rmtree(str(repo))          # 整树搬走 = 运行期漂移
        err = _io.StringIO()
        with contextlib.redirect_stderr(err):
            ok = cm.set_value("k", 2)
        msg = err.getvalue()
        ck("T79 技能根漂移时 set_value 必须拒写", ok is False, "ok=%r" % (ok,))
        ck("T79b 提示必须指向恢复真源/重启，不得暗示「移走覆盖层」即可解决",
           "恢复真源" in msg and "移走后会自动重建" not in msg,
           msg.strip()[:200])
    finally:
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])


def case_deep_path_self_loop() -> None:
    """深路径（>64 层）时顶层自环也不能漏检（agy 第 95 轮新缺陷 2）。

    `_unresolvable_prefix` 原来用 `range(64)` 限步；NTFS 260 字符限制内可以写出
    70+ 段短名字，顶层自环正好落在上限之外 —— 表现为「深安装路径下换链不被拦」。
    """
    import config_manager as cm
    td = Path(tempfile.mkdtemp())
    r = td / "r"
    deep = r.joinpath(*(["a"] * 72))
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED)
    made_link = False
    try:
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm.bind_skill_root(deep, rebind_paths=True)     # 基线不存在
        ck("T80-pre 基线应记为「不存在」", cm._BASELINE_ROOT_EXISTED is False,
           "EXISTED=%r" % (cm._BASELINE_ROOT_EXISTED,))
        # TEMP 的绝对长度由宿主决定。先验同一条未建链的路径，排除路径过长产生的假阳性。
        ck("T80-pre2 顶层入口必须位于旧的 64 步上限之外",
           len(deep.relative_to(r).parts) == 72)
        ck("T80-pre2b 深路径在建立自环前应可正常解析前缀",
           not cm._unresolvable_prefix(deep), "len=%d" % len(str(deep)))
        rc = _fixture_link(r, r)
        made_link = rc.returncode == 0
        if not made_link:
            hint = "，请核对目录链接权限（Windows 权限错误 1314）" if os.name == "nt" else ""
            skip("无法创建自环目录链接，跳过 T80" + hint)
            return
        ck("T80-pre3 已建立真实的自环目录链接", _real_directory_link(r))
        ck("T80 深路径顶层自环必须被判为「解析不了的前缀」",
           cm._unresolvable_prefix(deep), "漏检（步数上限截断）")
        ck("T80b 且必须判漂移", cm._skill_root_drifted(), "没识别到漂移")
    finally:
        if made_link:
            _remove_dir_link(r)
        # rebind_paths=True 会改写 4 个路径常量，必须逐个还原（agy 第 96 轮 Low #3）：
        # 靠外层 _restore_real() 掩盖的泄漏，在单独调用本用例时会指向已删的临时目录。
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        ck("T80c 用例必须还原全部路径常量与基线（单独调用也不许泄漏）",
           cm.CONFIG_DIR == saved[1] and cm.CONFIG_FILE == saved[2]
           and cm.EXAMPLE_CONFIG == saved[3] and cm.EVOLUTION_OVERRIDE == saved[4]
           and cm.SKILL_ROOT == saved[0]
           and cm._BASELINE_ROOT_RESOLVED == saved[8]
           and cm._BASELINE_ROOT_EXISTED == saved[9], "有常量/基线泄漏到临时目录")
        import shutil as _sh
        _sh.rmtree(str(td), ignore_errors=True)


def case_drift_error_cleared_without_yaml() -> None:
    """缺 pyyaml 时，漂移修复后同进程必须清掉「技能根不可信」错误（agy 第 95 轮新缺陷 3）。

    无 yaml 时 load_config 在「读成功 / 文件不在就清错误」之前就 `return base`，
    于是修好漂移后 `_LOAD_ERRORS["override"]` 残留，set_value 永久拒写。
    """
    import config_manager as cm
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EVOLUTION_OVERRIDE,
             dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG), dict(cm._CACHE))
    saved_yaml = cm.yaml
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.yaml = None                      # 模拟缺 pyyaml
        import shutil as _sh
        _sh.rmtree(str(repo))               # 造漂移
        cm.load_config()
        ck("T81-pre 漂移必须记「技能根不可信」",
           "技能根" in str(cm._LOAD_ERRORS.get("override") or ""),
           str(cm._LOAD_ERRORS))
        # 修复：在原路径把树建回来（同一路径、同一进程）
        snap.mkdir(parents=True)
        (snap / ".evolution").mkdir()
        (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
        cm.load_config()
        ck("T81 缺 pyyaml 时漂移修复后必须清掉技能根错误",
           not cm._LOAD_ERRORS.get("override"),
           str(cm._LOAD_ERRORS))
        ck("T81b 且必须不再判漂移", cm._skill_root_drifted() is False,
           "drifted=%r" % (cm._skill_root_drifted(),))
    finally:
        cm.yaml = saved_yaml
        (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE,
         cm.EVOLUTION_OVERRIDE) = saved[0], saved[1], saved[2], saved[3]
        cm.bind_skill_root(saved[0])
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[4])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[5])
        cm._CACHE.clear(); cm._CACHE.update(saved[6])
        import shutil as _sh2
        _sh2.rmtree(str(td), ignore_errors=True)

def case_save_config_drift_hint() -> None:
    """技能根漂移时 save_config 的提示必须指向「恢复真源」（agy 第 96 轮 Low #1）。

    直调 save_config（不经 set_value）时，旧提示统一说「换成普通文件 / del / rmdir」，
    而病根在 SKILL_ROOT —— 照做也解不开。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T82")
        return
    import contextlib
    import io as _io
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED)
    try:
        cm.bind_skill_root(snap)
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        import shutil as _sh
        _sh.rmtree(str(repo))              # 运行期漂移
        err = _io.StringIO()
        with contextlib.redirect_stderr(err):
            ok = cm.save_config({"a": 1})
        msg = err.getvalue()
        ck("T82 技能根漂移时 save_config 必须拒写", ok is False, "ok=%r" % (ok,))
        ck("T82b 提示必须指向恢复真源，不得只说「换成普通文件/删链接」",
           "恢复真源" in msg and "文件链接 del" not in msg, msg.strip()[:200])
    finally:
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        import shutil as _sh2
        _sh2.rmtree(str(td), ignore_errors=True)


def case_skill_root_err_precision() -> None:
    """含「技能根」字样的 YAML 语法错误不得被当成技能根错误（agy 第 96 轮 Low #2）。

    PyYAML 会把出错行原文拼进异常消息；用「消息里搜『技能根』」判本类错误时，
    配置里恰好有 `技能根: ...` 就会误判 —— 轻则提示错方向，重则在缺 pyyaml 的
    路径上把这条真实错误当成陈旧错误清掉。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T83")
        return
    try:
        cm.yaml.safe_load("技能根: [1, 2\n")
        _msg = ""
    except Exception as e:
        _msg = str(e)
    ck("T83-pre 构造出的 YAML 错误正文必须含「技能根」字样",
       "技能根" in _msg, _msg.strip()[:160])
    ck("T83 含「技能根」字样的 YAML 错误不得被当成技能根错误",
       cm._is_skill_root_err(_msg) is False, "被误判成本类错误")
    ck("T83b 真正的技能根错误必须被认出（四种文案都以「技能根」开头）",
       all(cm._is_skill_root_err(s) for s in (
           "技能根不可信（运行期漂移或本身是链接/重解析点）",
           "技能根在运行期已解析到别处（祖先被换链）",
           "技能根在运行期已解析到别处或本身是链接",
           "技能根或其 .dist 是链接/重解析点（可能指向别的副本）")), "有文案没被认出")

    # 端到端：这种「含关键词的真错误」在缺 pyyaml 的路径上不得被清掉
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("技能根: [1, 2\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED)
    saved_yaml = cm.yaml
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()
        _err = str(cm._LOAD_ERRORS.get("override") or "")
        ck("T83c 坏覆盖层必须记错误，且正文含「技能根」字样",
           bool(_err) and "技能根" in _err, _err[:160])
        cm.yaml = None                     # 模拟缺 pyyaml
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm.load_config()
        ck("T83d 缺 pyyaml 时不得把这类真错误当技能根错误清掉",
           bool(cm._LOAD_ERRORS.get("override")), str(cm._LOAD_ERRORS))
    finally:
        cm.yaml = saved_yaml
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        import shutil as _sh3
        _sh3.rmtree(str(td), ignore_errors=True)


def case_override_toctou_drift() -> None:
    """入口判过之后才漂移的 TOCTOU 必须与入口同口径早退（agy 第 99 轮 Low #2）。

    只记错误继续往下走，会把（可能已从漂移副本读入的）base 连同
    `_skill_root_drifted()==True` 一起写进缓存；缓存键里那一项还是 True，
    下次调用在缓存命中处就返回这份 base，绕过入口的默认配置回退。
    用「内置默认配置里没有的键」区分返回的到底是默认配置还是 base。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T88")
        return
    import contextlib
    import io as _io
    td = Path(tempfile.mkdtemp())
    snap = td / "repo" / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("{}\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("toctou_marker: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED,
             cm._skill_root_drifted)
    state = {"n": 0}

    def _fake_drifted():
        # 调用序：① `_config_sig()` 里一次；② 入口守卫一次；③ 覆盖层判定一次。
        # 前两次 False 让入口通过，第三次起 True —— 模拟「入口判完才被换链」。
        state["n"] += 1
        return state["n"] >= 3

    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm._skill_root_drifted = _fake_drifted
        with contextlib.redirect_stderr(_io.StringIO()):
            cfg1 = cm.load_config()
        ck("T88 TOCTOU 漂移必须回退内置默认配置（不得返回已读入的 base）",
           cfg1.get("toctou_marker") is None,
           "拿到了 base：%r" % (cfg1.get("toctou_marker"),))
        ck("T88b 必须记技能根类错误（run_auto_setup 只认这个键）",
           cm._is_skill_root_err(str(cm._LOAD_ERRORS.get("override") or "")) is True,
           str(cm._LOAD_ERRORS.get("override"))[:120])
        ck("T88c 必须让缓存失效（否则下次命中缓存绕过回退）",
           cm._CACHE["cfg"] is None, "缓存里仍有 cfg")
        with contextlib.redirect_stderr(_io.StringIO()):
            cfg2 = cm.load_config()
        ck("T88d 再次读取也必须回退默认配置（不得命中漂移期那份 base）",
           cfg2.get("toctou_marker") is None,
           "第二次拿到了 base：%r" % (cfg2.get("toctou_marker"),))
    finally:
        cm._skill_root_drifted = saved[10]
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        import shutil as _sh
        _sh.rmtree(str(td), ignore_errors=True)


def case_wizard_hint_not_fooled() -> None:
    """向导不得把「含技能根字样的 YAML 错误」提示成技能根问题（agy 第 96 轮 Low #2）。

    与 T83 同一个陷阱的第三处：`run_auto_setup` 也要用前缀判定分流，否则配置里
    恰好写着 `技能根: ...` 时，会把「语法损坏」误导成「技能根被换链」。
    """
    import config_manager as cm
    import wizard_setup as _w
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T84")
        return
    import contextlib
    import io as _io
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("技能根: [1, 2\n", encoding="utf-8")
    cfg_dir = td / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED)
    _saved_traits = _w._pull_persona_traits
    _saved_connect = _w.connect_agents
    hits = []
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR, cm.CONFIG_FILE = cfg_dir, cfg_dir / "config.yaml"
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        _w._pull_persona_traits = lambda *a, **k: hits.append("persona")
        _w.connect_agents = lambda *a, **k: (hits.append("agents"), [])[1]
        err = _io.StringIO()
        with contextlib.redirect_stderr(err):
            # 三个开关必须全为真（agy 第 99 轮 Low #1）：向导里 persona 只在
            # `if girlfriend_mode and kb_sync_gf:` 成立时才拉、Agent 只在
            # `if connect_all_agents:` 时才连 —— 传 False 会让两个桩结构上不可达，
            # 早退拦截被删掉时 T84c 的 `hits == []` 照样绿（与 T87e 修复前同一类假绿）。
            ok = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                      kb_sync_gf=True, private_git="",
                                      connect_all_agents=True)
        msg = err.getvalue()
        ck("T84 坏覆盖层必须先中止引导", ok is False, "ok=%r" % (ok,))
        ck("T84b 不得把含「技能根」字样的 YAML 错误提示成技能根问题",
           "恢复真源" not in msg and "整份覆盖" in msg, msg.strip()[:220])
        ck("T84c 且不得先拉人格/连 Agent", hits == [], "被执行: %s" % (hits,))
    finally:
        _w._pull_persona_traits = _saved_traits
        _w.connect_agents = _saved_connect
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        import shutil as _sh
        _sh.rmtree(str(td), ignore_errors=True)


def case_save_config_root_check_first() -> None:
    """save_config 必须先判技能根、再判文件级链接（agy 第 97 轮 Low #1）。

    技能根被换成「带硬链接的副本」时，若先命中文件级分支，提示会把「病根在
    SKILL_ROOT」说成「这个文件是硬链接」——指向另一份副本里的文件，照做解不开。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("缺 pyyaml，跳过 T85")
        return
    import contextlib
    import io as _io
    td = Path(tempfile.mkdtemp())
    # 另一份副本 evil：其 .evolution/config.yaml 是硬链接
    evil_snap = td / "evil" / ".dist" / "snapshot"
    (evil_snap / ".evolution").mkdir(parents=True)
    outside = td / "outside.yaml"
    outside.write_text("secret: 9\n", encoding="utf-8")
    _hk = _fixture_link(evil_snap / '.evolution' / 'config.yaml', outside, hard=True)
    if _hk.returncode != 0:
        skip("无法创建硬链接，跳过 T85")
        return
    repo = td / "repo"
    (repo / ".dist").mkdir(parents=True)
    snap = repo / ".dist" / "snapshot"
    snap.mkdir()
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED)
    try:
        cm.bind_skill_root(snap)
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        # Windows 建 Junction，POSIX 建目录软链接。保留原始快照以验证拒写。
        saved_snap = snap.with_name("previous")
        assert snap.resolve().is_relative_to(td.resolve()) and saved_snap.parent == snap.parent
        snap.rename(saved_snap)
        _mk = _fixture_link(snap, evil_snap)
        if _mk.returncode != 0:
            skip("无法创建副本目录链接，跳过 T85")
            return
        ck("T85-pre 目录链接下的配置必须是真硬链接",
           _real_directory_link(snap) and snap.samefile(evil_snap)
           and cm.EVOLUTION_OVERRIDE.samefile(outside) and outside.stat().st_nlink == 2)
        err = _io.StringIO()
        with contextlib.redirect_stderr(err):
            ok = cm.save_config({"a": 1})
        msg = err.getvalue()
        ck("T85 技能根被换成带硬链接的副本时必须拒写", ok is False, "ok=%r" % (ok,))
        ck("T85a 原快照与被指向的硬链接内容都没有改写",
           outside.read_text(encoding="utf-8") == "secret: 9\n"
           and cm.EVOLUTION_OVERRIDE.samefile(outside)
           and (saved_snap / ".evolution/config.yaml").read_text(encoding="utf-8") == "secret: 7\n")
        ck("T85b 提示必须指向技能根（恢复真源），不得说成「这个文件是硬链接」",
           "恢复真源" in msg and "同一内容还有层外入口" not in msg, msg.strip()[:200])
        # 反向：另起一棵**没有漂移**的树，硬链接仍要用链接处置文案（不要顾此失彼）
        outside2 = td / "outside2.yaml"
        outside2.write_text("secret: 8\n", encoding="utf-8")
        repo2 = td / "repo2"
        snap2 = repo2 / ".dist" / "snapshot"
        (snap2 / ".evolution").mkdir(parents=True)
        _hk2 = _fixture_link(snap2 / '.evolution' / 'config.yaml', outside2, hard=True)
        if _hk2.returncode == 0:
            cm.bind_skill_root(snap2)
            cm.EVOLUTION_OVERRIDE = snap2 / ".evolution" / "config.yaml"
            cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
            cm._CACHE["key"], cm._CACHE["cfg"] = None, None
            ck("T85c0 该树必须没有漂移（否则反向用例无意义）",
               cm._skill_root_drifted() is False, "构造出了漂移")
            err2 = _io.StringIO()
            with contextlib.redirect_stderr(err2):
                ok2 = cm.save_config({"a": 1})
            ck("T85c 无漂移的硬链接场景必须仍用链接处置文案",
               ok2 is False and ("文件链接 del" in err2.getvalue()
                                 or "目录链接 rmdir" in err2.getvalue()),
               err2.getvalue().strip()[:200])
        else:
            skip("无法创建反向用例的硬链接，跳过 T85c")
    finally:
        if os.path.lexists(snap) and _real_directory_link(snap):
            _remove_dir_link(snap)
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        import shutil as _sh2
        _sh2.rmtree(str(td), ignore_errors=True)


def case_override_dir_checked_once() -> None:
    """`_override_dir_unsafe()` 每次读取只许调一次，且技能根错误不带前缀（agy 第 97 轮 Low #2）。

    两次调用之间状态若恢复，`_ov_unsafe` 会落空（判到不可信却放行）；而给它加
    「覆盖层不可用：」前缀会让 `_is_skill_root_err` 认不出，提示与清除都走错分支。
    """
    import config_manager as cm
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T86")
        return
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    (snap / ".evolution" / "config.yaml").write_text("secret: 7\n", encoding="utf-8")
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED)
    _orig = cm._override_dir_unsafe
    calls = []
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR = td / "config"
        cm.CONFIG_DIR.mkdir()
        cm.CONFIG_FILE = cm.CONFIG_DIR / "config.yaml"
        cm.CONFIG_FILE.write_text("a: 1\n", encoding="utf-8")
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None

        _txt = "技能根在运行期已解析到别处（祖先被换链）"

        def _fake():
            calls.append(1)
            return _txt

        cm._override_dir_unsafe = _fake
        cm.load_config()
        _err = str(cm._LOAD_ERRORS.get("override") or "")
        ck("T86 技能根类错误必须原样记录（不得加「覆盖层不可用：」前缀）",
           _err == _txt, _err[:120])
        ck("T86b 下游必须能认出这是技能根错误", cm._is_skill_root_err(_err) is True,
           "认不出")
        ck("T86c 每次读取只许调用一次（两次之间状态恢复会放行）",
           len(calls) == 1, "调用 %d 次" % len(calls))
        # 写入侧同序（agy 第 98 轮 Low #3）：save_config 也只在「非 base 层」调一次。
        # 只测 load_config 时，把 save 改成调两次（或零次）都不会变红。
        calls.clear()
        ok_sv = cm.save_config({"a": 1})
        ck("T86d save_config 也必须只调用一次且拒绝写入",
           len(calls) == 1 and ok_sv is False,
           "调用 %d 次 ok=%r" % (len(calls), ok_sv))
    finally:
        cm._override_dir_unsafe = _orig
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        import shutil as _sh
        _sh.rmtree(str(td), ignore_errors=True)


def case_link_error_uses_link_hint() -> None:
    """链接类不可用必须用链接处置提示，不能说成「无法解析 / 移走文件」（agy 第 97 轮 Low #3）。

    目录 junction 下 config.yaml 可能根本不存在，「移走 config.yaml」解不开链接。
    """
    import config_manager as cm
    import wizard_setup as _w
    if cm.yaml is None:
        skip("当前解释器缺 pyyaml，跳过 T87")
        return
    import contextlib
    import io as _io
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    snap = repo / ".dist" / "snapshot"
    snap.mkdir(parents=True)
    (snap / ".evolution").mkdir()
    saved = (cm.SKILL_ROOT, cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
             cm.EVOLUTION_OVERRIDE, dict(cm._LOAD_ERRORS), dict(cm._LOAD_ERROR_SIG),
             dict(cm._CACHE), cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED)
    _orig = cm._override_dir_unsafe
    _saved_traits = _w._pull_persona_traits
    _saved_connect = _w.connect_agents
    hits = []
    try:
        cm.bind_skill_root(snap)
        cm.CONFIG_DIR = td / "config"
        cm.CONFIG_DIR.mkdir()
        cm.CONFIG_FILE = cm.CONFIG_DIR / "config.yaml"
        cm.CONFIG_FILE.write_text("a: 1\n", encoding="utf-8")
        cm.EVOLUTION_OVERRIDE = snap / ".evolution" / "config.yaml"
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERROR_SIG.clear()
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        cm._override_dir_unsafe = lambda: "所在目录是链接/重解析点（非快照布局）"

        err = _io.StringIO()
        with contextlib.redirect_stderr(err):
            ok = cm.set_value("k", 2)
        msg = err.getvalue()
        ck("T87 链接类不可用时 set_value 必须拒写", ok is False, "ok=%r" % (ok,))
        ck("T87b 提示必须是链接处置（del/rmdir），不得说「移走文件会自动重建」",
           ("目录链接 rmdir" in msg or "文件链接 del" in msg)
           and "移走后重跑" not in msg, msg.strip()[:220])

        _w._pull_persona_traits = lambda *a, **k: hits.append("persona")
        _w.connect_agents = lambda *a, **k: (hits.append("agents"), [])[1]
        cm._CACHE["key"], cm._CACHE["cfg"] = None, None
        err2 = _io.StringIO()
        with contextlib.redirect_stderr(err2):
            # girlfriend_mode / kb_sync_gf 必须为真（agy 第 98 轮 Low #4）：向导里
            # 只有 `if girlfriend_mode and kb_sync_gf:` 成立才拉人格，传 False 等于
            # 让 persona 桩结构上不可能触发，T87e 只守住 agents 一侧（假绿）。
            ok2 = _REAL_RUN_AUTO_SETUP(always_nm=False, girlfriend_mode=True,
                                       kb_sync_gf=True, private_git="",
                                       connect_all_agents=True)
        msg2 = err2.getvalue()
        ck("T87c 向导必须同样中止", ok2 is False, "ok=%r" % (ok2,))
        ck("T87d 向导提示也必须是链接处置，不得说「移走/改名后重跑」",
           ("rmdir" in msg2 or "文件链接 del" in msg2)
           and "改名后重跑" not in msg2 and "本次引导中止" in msg2,
           msg2.strip()[:220])
        ck("T87e 且不得先拉人格/连 Agent", hits == [], "被执行: %s" % (hits,))
    finally:
        _w._pull_persona_traits = _saved_traits
        _w.connect_agents = _saved_connect
        cm._override_dir_unsafe = _orig
        cm.bind_skill_root(saved[0])
        (cm.CONFIG_DIR, cm.CONFIG_FILE, cm.EXAMPLE_CONFIG,
         cm.EVOLUTION_OVERRIDE) = saved[1], saved[2], saved[3], saved[4]
        cm._LOAD_ERRORS.clear(); cm._LOAD_ERRORS.update(saved[5])
        cm._LOAD_ERROR_SIG.clear(); cm._LOAD_ERROR_SIG.update(saved[6])
        cm._CACHE.clear(); cm._CACHE.update(saved[7])
        cm._BASELINE_ROOT_RESOLVED, cm._BASELINE_ROOT_EXISTED = saved[8], saved[9]
        import shutil as _sh
        _sh.rmtree(str(td), ignore_errors=True)


def case_setup_validation_and_merge() -> None:
    """错误配置提前中止，慢连接期间的其他写入不得被向导覆盖。"""
    import contextlib
    import io
    from unittest import mock

    w, cm = _wz_mod, _wz_mod.config_manager
    if not cm.yaml:
        skip("当前解释器缺 pyyaml，跳过向导配置预检和合并")
        return
    with tempfile.TemporaryDirectory(dir=_ISO) as temp:
        _, restore = _iso_config(Path(temp))
        try:
            with mock.patch.object(w, "_pull_persona_traits") as persona, \
                    mock.patch.object(w, "connect_agents", return_value=[]) as connect, \
                    mock.patch.object(w, "scan_local_agents", return_value=[]) as scan, \
                    mock.patch.object(cm, "save_config", return_value=False) as save:
                broken = ("invalid: [private-fixture", "nm_skills: private-fixture",
                          "persona: []", "persona: {talk_like_girlfriend: null}",
                          "agent_connections: private-fixture",
                          "agent_connections: {connected_agents: [42]}",
                          "evolution_vault: []")
                for i, content in enumerate(broken, 1):
                    cm.CONFIG_FILE.write_text(content, encoding="utf-8")
                    before = cm.EVOLUTION_OVERRIDE.read_bytes()
                    capture = io.StringIO()
                    with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
                        ok = _REAL_RUN_AUTO_SETUP(girlfriend_mode=True, kb_sync_gf=True)
                        status = w.print_status()
                    ck(f"引导拒绝损坏或结构错误的配置 {i}",
                       ok is False and status is False and "private-fixture" not in capture.getvalue()
                       and not any(patch.called for patch in (persona, connect, scan, save))
                       and cm.EVOLUTION_OVERRIDE.read_bytes() == before)

            cm.CONFIG_FILE.write_text("is_configured: false\n", encoding="utf-8")
            cm.EVOLUTION_OVERRIDE.write_text("extra: original\n", encoding="utf-8")

            def during_connection():
                # 连接回调中的另一个写者已落盘。旧版会丢掉 extra 和新加入的 B。
                if (not cm.set_value("extra", "updated")
                        or not cm.set_value("agent_connections.connected_agents", ["A", "B"])):
                    raise AssertionError("测试中的并发写入失败")
                return ["A"]

            with mock.patch.object(w, "scan_local_agents", return_value=[]), \
                    mock.patch.object(w, "connect_agents", side_effect=during_connection):
                ok = _REAL_RUN_AUTO_SETUP(always_nm=False)
            cfg = cm.load_config()
            ck("向导提交保留连接过程中的并发设置及连接清单",
               ok and cfg["is_configured"] is True and cfg["extra"] == "updated"
               and cfg["agent_connections"]["connected_agents"] == ["A", "B"]
               and cfg["nm_skills"]["always_enable_project_ledger"] is False)

            cm.EVOLUTION_OVERRIDE.write_text("persona: [existing]\n", encoding="utf-8")
            before = cm.EVOLUTION_OVERRIDE.read_bytes()
            code, out = _run_main_out(["wizard_setup.py", "--always-nm", "false", "--gf-mode", "true"])
            ck("一次修改多个设置遇到错误结构不得部分提交",
               code == 1 and "[OK]" not in out and cm.EVOLUTION_OVERRIDE.read_bytes() == before)
            cm.EVOLUTION_OVERRIDE.write_text("extra: original\n", encoding="utf-8")
            code, out = _run_main_out(["wizard_setup.py", "--always-nm", "false", "--gf-mode", "true"])
            cfg = cm.load_config()
            ck("多个设置原子保存后保留其它已有字段",
               code == 0 and cfg["extra"] == "original"
               and cfg["nm_skills"]["always_enable_project_ledger"] is False
               and cfg["persona"]["talk_like_girlfriend"]["default_enabled"] is True)
        finally:
            restore()


def main() -> int:
    print("== 退出码契约（故障注入）==")
    for _case in (
        case_connect_agents,
        case_sync_exit,
        case_cli_surface,
        case_quick_config_rc,
        case_purge_failure_recorded,
        case_link_target_validated,
        case_deploy_purge_rc,
        case_deploy_ok_after_final_check,
        case_broken_override_guard,
        case_deploy_relinks_wrong_target,
        case_stale_purge_not_leaked,
        case_auto_setup_reports_write_failure,
        case_broken_override_self_heals,
        case_file_map_survives_dangling_junction,
        case_deploy_repair_errors_suppress_ok,
        case_build_dist_skips_dir_links,
        case_non_mapping_override_rejected,
        case_linked_override_rejected,
        case_link_like_classification,
        case_recovery_after_unlink,
        case_same_mtime_different_inode,
        case_cold_save_guard,
        case_set_value_refuses_stale_snapshot,
        case_base_sig_before_read,
        case_base_layer_link_guard,
        case_repo_cli_subcommand_help,
        case_posix_symlink_signature,
        case_init_does_not_follow_link,
        case_unwritable_base_dir_no_crash,
        case_no_unsafe_dump_lockout,
        case_empty_override_accepted,
        case_auto_setup_refuses_broken_override,
        case_override_save_does_not_create_base,
        case_hardlinked_override_blocked,
        case_missing_yaml_aborts_setup,
        case_config_dir_link_guard,
        case_tuple_key_rejected,
        case_hardlink_signature_invalidates_cache,
        case_hardlink_added_after_preload,
        case_base_layer_dir_link_guard,
        case_non_dict_rejected,
        case_stale_connect_failures_cleared,
        case_override_dir_link_guard,
        case_base_hardlink_read_refused,
        case_base_dir_internal_link_guard,
        case_config_dir_sig_invalidates_cache,
        case_router_connect_agents_rc,
        case_symlink_loop_no_crash,
        case_config_cache_hits,
        case_snapshot_override_dir_allowed,
        case_nongit_copy_tree_rejected,
        case_router_purges_on_partial_failure,
        case_cold_link_install_writable,
        case_example_config_link_rejected,
        case_snapshot_target_dir_sig,
        case_shortpath_snapshot_allowed,
        case_target_dir_dangling_retarget,
        case_snapshot_dir_itself_linked,
        case_snapshot_linked_to_other_copy,
        case_snapshot_linked_to_other_copy_real_evolution,
        case_skill_root_replaced_inplace,
        case_snapshot_same_inode_move,
        case_base_layer_via_snapshot_link,
        case_ancestor_swap_detected,
        case_ancestor_self_loop,
        case_drift_blocks_auto_setup,
        case_relative_bind_not_drifted,
        case_drift_repair_recoverable,
        case_nonexistent_baseline_loop,
        case_drift_write_hint,
        case_deep_path_self_loop,
        case_drift_error_cleared_without_yaml,
        case_save_config_drift_hint,
        case_skill_root_err_precision,
        case_wizard_hint_not_fooled,
        case_override_toctou_drift,
        case_save_config_root_check_first,
        case_override_dir_checked_once,
        case_link_error_uses_link_hint,
        case_setup_validation_and_merge,
        case_per_case_restore,
    ):
        _isolate(_case)
    _restore_real()
    ck("T34 收尾后不得残留测试桩（配置层 + 向导层全部还原）",
       _wz_mod.config_manager.set_value is _REAL_SET_VALUE
       and _wz_mod.config_manager.is_configured is _REAL_IS_CONFIGURED
       and _wz_mod.config_manager.save_config is _REAL_SAVE_CONFIG
       and _wz_mod.config_manager.load_config is _REAL_LOAD_CONFIG
       and _wz_mod.scan_local_agents is _REAL_SCAN_LOCAL_AGENTS
       and __import__("sync_evolution").sync_private_evolution is _real_sync_private()
       and _wz_mod.purge_deployed_secrets is _REAL_PURGE
       and _wz_mod.check_deployment is _REAL_CHECK
       and _wz_mod.run_auto_setup is _REAL_RUN_AUTO_SETUP
       and _wz_mod.deploy_agents is _REAL_DEPLOY_AGENTS
       and _wz_mod.link_agents is _REAL_LINK_AGENTS
       and _wz_mod.build_dist is _REAL_BUILD_DIST
       and _wz_mod.unlink_agents is _REAL_UNLINK_AGENTS
       and _wz_mod.KNOWN_AGENT_PATHS is _REAL_KNOWN_AGENT_PATHS
       and subprocess.run is _REAL_SUBPROC_RUN
       and _wz_mod.config_manager.SKILL_ROOT is _REAL_SKILL_ROOT
       and _wz_mod.config_manager.CONFIG_DIR is _REAL_CONFIG_DIR
       and _wz_mod.config_manager.CONFIG_FILE is _REAL_CONFIG_FILE
       and _wz_mod.config_manager.EXAMPLE_CONFIG is _REAL_EXAMPLE_CONFIG
       and _wz_mod.config_manager.EVOLUTION_OVERRIDE is _REAL_EVOLUTION_OVERRIDE,
       "有模块属性仍是桩，或配置路径常量仍是临时目录")
    print("=" * 60)
    if FAIL:
        print(f"结果：{PASS} 通过 / {len(FAIL)} 失败")
        for f in FAIL:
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
    sys.exit(main())
