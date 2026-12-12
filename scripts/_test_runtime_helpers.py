"""跨模块回归：仅在临时目录里验证配置和运行时契约。"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import config_manager as cm
import runtime_io


class ConfigReads(unittest.TestCase):
    def test_path_from_merged_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fallback = root / "fallback"
            with patch.object(cm, "get_value", return_value="local/skills"):
                self.assertEqual(cm.configured_path("key", root, fallback), root / "local/skills")
            with patch.object(cm, "get_value", return_value=str(root)):
                self.assertEqual(cm.configured_path("key", root / "nested", fallback), root)
            with patch.object(cm, "get_value", return_value=""):
                self.assertEqual(cm.configured_path("key", root, fallback), fallback)

    def test_registry_is_override_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cm, "load_config") as merged:
            path = Path(tmp) / "config.yaml"
            self.assertIsNone(cm.registry_enabled_override(path))
            path.write_text("other:\n  enabled: true\nregistry:\n  enabled: false\n", encoding="utf-8")
            self.assertIs(cm.registry_enabled_override(path), False)
            out, err = io.StringIO(), io.StringIO()
            with patch.object(cm, "yaml", None), redirect_stdout(out), redirect_stderr(err):
                self.assertIs(cm.registry_enabled_override(path), False)
                path.write_text("other:\n  enabled: false\n", encoding="utf-8")
                self.assertIsNone(cm.registry_enabled_override(path))
            self.assertEqual(out.getvalue(), "")
            self.assertIn("pyyaml", err.getvalue())
            merged.assert_not_called()


class RuntimeLogs(unittest.TestCase):
    def test_failed_serialization_creates_no_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new" / "rows.jsonl"
            self.assertFalse(runtime_io.append_jsonl(path, {"item": object()}))
            self.assertFalse(path.parent.exists())
            self.assertTrue(runtime_io.append_jsonl(path, {"item": "日志"}))
            self.assertEqual(path.read_bytes(), '{"item": "日志"}\n'.encode("utf-8"))

    def test_db_log_destination_and_failed_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "db_sync_errors.log"
            runtime_io.log_db_error("source:trace", ValueError("invalid"), lambda: Path(tmp))
            self.assertTrue(path.read_text(encoding="utf-8").endswith(
                " [source:trace] ValueError: invalid\n"))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                runtime_io.log_db_error("trace", ValueError("private detail"), lambda: path)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("WARN", err.getvalue())
            self.assertNotIn("private detail", err.getvalue())


class DisplayMasks(unittest.TestCase):
    def test_empty_short_and_boundary(self):
        from notify_push import mask_secret
        from obsidian_bridge import mask_token
        self.assertEqual(mask_secret(""), "<未配置>")
        self.assertEqual(mask_token(""), "<未配置 / 留空>")
        for mask in (mask_secret, mask_token):
            self.assertEqual(mask("abcdefgh"), "***")
        self.assertEqual(mask_secret("abcdefghi"), "abcd...fghi")
        self.assertEqual(mask_token("abcdefghi"), "abc***ghi")


class RouterCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, AUTO_SKILLS_STATS_DIR=tmp.name,
                                     AUTO_SKILLS_DB_ISOLATE=str(Path(tmp.name) / "test.sqlite"),
                                     AUTO_SKILLS_SYNC_DISABLE="1", AUTO_SKILLS_NOTICE_DISABLE="1"))
        self.enterContext(patch.object(cm, "is_configured", return_value=True))
        import auto_router
        self.router = auto_router

    def test_forwarding_and_exit_status(self):
        for aliases, name in (
            (("setup", "wizard"), "wizard_setup"),
            (("sync-private", "private-sync", "pull-private", "private-pull"), "sync_evolution"),
            (("journal", "oplog"), "op_journal"),
            (("usage", "skill-usage"), "skill_usage"),
            (("install-skill", "onboard-skill"), "tool_onboarder"),
            (("db", "database"), "db_sync"),
            (("experience", "exp"), "experience_mining"),
            (("aoci", "cognition"), "aoci_cognition"),
        ):
            for alias in aliases:
                target = Mock()
                target.main.return_value = 3
                argv = ["router", alias, "--help"]
                with self.subTest(alias=alias), patch.dict(sys.modules, {name: target}), patch.object(sys, "argv", argv):
                    self.assertEqual(self.router.main(), 3)
                    expected = ["--pull", "--help"] if "pull" in alias else ["--help"]
                    self.assertEqual(argv[1:], expected)
                    if name == "aoci_cognition":
                        target.main.assert_called_once_with(expected)
                    else:
                        target.main.assert_called_once_with()
        target = Mock()
        target.main.side_effect = SystemExit(4)
        with patch.dict(sys.modules, {"skill_usage": target}), patch.object(sys, "argv", ["router", "usage"]):
            with self.assertRaises(SystemExit) as raised:
                self.router.main()
            self.assertEqual(raised.exception.code, 4)

    def test_optional_failures_keep_plan_json(self):
        registry, usage, notice = Mock(), Mock(), Mock()
        registry.hook_route.side_effect = OSError("sensitive detail")
        usage.maybe_auto_sync.side_effect = RuntimeError("sensitive detail")
        notice.notice_if_unconfigured.side_effect = ValueError("sensitive detail")
        modules = {"project_registry": registry, "skill_usage": usage, "private_repo": notice}
        plan = {"pipeline": [], "task_tier": "FAST_PATH"}
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules, modules), patch.object(sys, "argv", ["router", "route", "query"]), \
                patch.object(self.router, "build_smart_plan", return_value=plan), \
                redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            self.router.main()
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(json.loads(out.getvalue()), plan)
        for kind in ("OSError", "RuntimeError", "ValueError"):
            self.assertIn(kind, err.getvalue())
        self.assertNotIn("sensitive detail", err.getvalue())


ROOT = Path(__file__).resolve().parents[1]


def run_py(args, env_extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AUTO_SKILLS_")}
    env.pop("PYTHONPATH", None)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, "-B", *args], cwd=str(ROOT), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env, timeout=300)


def run_code(code, env_extra=None):
    return run_py(["-c", code], env_extra)


class ModuleEntryPoints(unittest.TestCase):
    """B2：`python -m scripts.<x>` 在 main 上可用，抽出兄弟模块后不得回退。"""

    def test_dash_m_entry_points(self):
        for mod in ("op_journal", "skill_usage", "nm_register", "notify_push", "obsidian_bridge"):
            with self.subTest(mod=mod):
                done = run_py(["-m", "scripts." + mod, "--help"])
                self.assertEqual(done.returncode, 0, done.stderr[-400:])
                self.assertNotIn("ModuleNotFoundError", done.stderr)
                self.assertIn("usage", (done.stdout + done.stderr).lower())

    def test_registry_delayed_import(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            done = run_py(["-m", "scripts.project_registry", "event", "--stage", "note",
                           "--project", ".", "--note", "fixture"],
                          {"AUTO_SKILLS_REGISTRY_DIR": tmp})
            self.assertEqual(done.returncode, 0, done.stderr[-400:])
            self.assertNotIn("ModuleNotFoundError", done.stderr)
            self.assertIn("OK", done.stdout)


class SidePathFailures(unittest.TestCase):
    """B1：内层把异常翻成 False 之后，旁路失败必须仍能在 stderr 看见。"""

    CODE = r"""
import contextlib, io, os, sys, tempfile
from pathlib import Path
root = Path.cwd()
sys.path.insert(0, str(root / "scripts"))
tmp = Path(tempfile.mkdtemp())

# (a) 登记目录是普通文件：register_event 内部 FileExistsError
regfile = tmp / "regfile"
regfile.write_text("x", encoding="utf-8")
os.environ["AUTO_SKILLS_REGISTRY_DIR"] = str(regfile)
import project_registry
project_registry.hook_route("hello", {"task_tier": "FAST_PATH"}, actor="probe")
os.environ.pop("AUTO_SKILLS_REGISTRY_DIR", None)

# (b) 提醒限频戳写不进去：notice_if_unconfigured 内部 OSError
notafile = tmp / "notafile"
notafile.write_text("x", encoding="utf-8")
os.environ["AUTO_SKILLS_NOTICE_STATE"] = str(notafile / "notice")
import private_repo
private_repo.notice_if_unconfigured(today="2099-01-01")
os.environ.pop("AUTO_SKILLS_NOTICE_STATE", None)

# (c) 同步调度抛异常：maybe_auto_sync 内部 catch
import skill_usage, sync_evolution
real_sync = sync_evolution.auto_sync_private_evolution
sync_evolution.auto_sync_private_evolution = lambda **kw: (_ for _ in ()).throw(PermissionError("probe"))
skill_usage.maybe_auto_sync("probe")
sync_evolution.auto_sync_private_evolution = real_sync

# (d) 同步进程启动失败：auto_sync_private_evolution 内部 Popen 抛异常
(tmp / "evolution").mkdir(parents=True, exist_ok=True)
sync_evolution.EVOLUTION_DIR = tmp / "evolution"
sync_evolution._probe_private_remote = lambda: ("https://example.invalid/x/y.git", "configured")
sync_evolution.subprocess.Popen = lambda *a, **k: (_ for _ in ()).throw(PermissionError("probe"))
sync_evolution.auto_sync_private_evolution(reason="probe")
"""

    def test_four_silent_paths_now_report(self):
        done = run_code(self.CODE)
        self.assertEqual(done.returncode, 0, done.stderr[-600:])
        for step in ("项目登记", "私有库提醒状态写入", "自动同步调度", "私有库同步调度"):
            with self.subTest(step=step):
                self.assertIn(step, done.stderr)

    def test_skip_is_still_silent(self):
        """正常跳过（隔离/未启用）不得刷 stderr——否则告警就失去区分力。"""
        done = run_code(
            "import sys; sys.path.insert(0, 'scripts');"
            "import sync_evolution;"
            "print(sync_evolution.auto_sync_private_evolution(reason='probe'))\n",
            {"AUTO_SKILLS_STATS_DIR": "x"},
        )
        self.assertEqual(done.returncode, 0, done.stderr[-400:])
        self.assertIn("False", done.stdout)
        self.assertEqual(done.stderr, "")  # 跳过连空白行都不许有


class CatalogState(unittest.TestCase):
    """B3：目录状态在导入期固化的回归（配置改了 reload 不生效、根替换后来源翻转）。"""

    CODE = r"""
import importlib, json, os, sys, tempfile
from pathlib import Path
root = Path.cwd()
sys.path.insert(0, str(root / "scripts"))
tmp = Path(tempfile.mkdtemp())
os.environ["AUTO_SKILLS_STATS_DIR"] = str(tmp / "stats")

sel = tmp / "selected"
(sel / "review-fixture").mkdir(parents=True)
(sel / "review-fixture" / "SKILL.md").write_text(
    "---\nname: review-fixture\ndescription: pinwheel fixture\n---\n", encoding="utf-8")
(sel / "registry.json").write_text(json.dumps(
    {"tools": {"review-fixture": {"description": "pinwheel fixture", "keywords": ["pinwheel"]}}}),
    encoding="utf-8")

import auto_router, config_manager
real = config_manager.configured_path
config_manager.configured_path = lambda key, r, d=None: (
    sel if key == "evolution_vault.custom_skills_dir" else real(key, r, d))
importlib.reload(auto_router)
print("DIR", auto_router.PRIVATE_EVOLUTION_TOOLS.name)
print("MEMBERS", len(auto_router.get_all_members()) - len(auto_router.MEMBERS))
print("DISPATCH", "review-fixture" in json.dumps(auto_router.build_smart_plan("pinwheel", "fast"),
                                                ensure_ascii=False))
config_manager.configured_path = real

alt = tmp / "altroot"
(alt / "retro").mkdir(parents=True)
(alt / "retro" / "SKILL.md").write_text("---\nname: retro\ndescription: alt\n---\n", encoding="utf-8")
auto_router.INTERNAL_TOOLS, auto_router.CANDIDATE_ROOTS = alt, [alt]
print("ORIGIN", auto_router.resolve_member_path("retro")[1])
"""

    def test_reload_follows_config_and_roots(self):
        done = run_code(self.CODE)
        self.assertEqual(done.returncode, 0, done.stderr[-600:])
        self.assertIn("DIR selected", done.stdout)
        self.assertIn("MEMBERS 1", done.stdout)
        self.assertIn("DISPATCH True", done.stdout)
        self.assertIn("ORIGIN internal_tools", done.stdout)


class PathLoadAndCache(unittest.TestCase):
    """第二轮复评抓到的三处回退（按路径加载 / 包内跳过静默 / 发现缓存随根失效）。"""

    def test_path_load_entry_points(self):
        """按文件路径加载是既有能力（main 上 8 个都可用）：兄弟导入必须自己补 sys.path。"""
        for mod in ("op_journal", "skill_usage", "nm_register", "notify_push",
                    "obsidian_bridge", "private_repo", "project_registry", "sync_evolution"):
            with self.subTest(mod=mod):
                done = run_py(["-c", (
                    "import importlib.util;"
                    "s=importlib.util.spec_from_file_location('m','scripts/%s.py');"
                    "m=importlib.util.module_from_spec(s);"
                    "s.loader.exec_module(m)" % mod)])
                self.assertEqual(done.returncode, 0, done.stderr[-400:])

    def test_package_mode_skip_is_silent(self):
        """包模式下「同步引擎没装/被隔离」是正常跳过，不得刷 stderr。"""
        done = run_py(
            ["-c", "from scripts import skill_usage; print(skill_usage.maybe_auto_sync('probe'))"],
            {"AUTO_SKILLS_STATS_DIR": "x", "AUTO_SKILLS_SYNC_DISABLE": "1"})
        self.assertEqual(done.returncode, 0, done.stderr[-400:])
        self.assertIn("False", done.stdout)
        self.assertEqual(done.stderr, "")  # 跳过连空白行都不许有

    CODE = r"""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, 'scripts')
home = Path(tempfile.mkdtemp())
for name, skill in (('.h1', 'a'), ('.h2', 'b')):
    d = home / name / 'skills' / skill
    d.mkdir(parents=True)
    (d / 'SKILL.md').write_text('x', encoding='utf-8')
import config_manager as cm, skill_catalog as sc
sc.USER_HOME = home
real = cm.configured_path


def point(at):
    cm.configured_path = lambda k, r, d=None: at if k == 'evolution_vault.custom_skills_dir' else real(k, r, d)


def keys():
    return [os.path.normcase(os.path.abspath(str(p))) for p in sc.all_skill_roots()]


# 预热缓存（固定根 .h1），再把私有根切到「会被动态发现的 .h1/skills」——两者必须不重叠
point(home / '.h1' / 'skills')
sc.discover_skill_roots()
ks = keys()
print('DUP', len(ks) - len(set(ks)))
# 切走：旧根必须**重新被发现**（不是永久缺失），新根就位，仍无重复
point(home / '.h2' / 'skills')
ks = keys()
print('UNIQUE', len(ks) - len(set(ks)))
print('H1', any('.h1' in p for p in ks))
print('H2', any('.h2' in p for p in ks))
"""

    def test_discovery_cache_follows_fixed_roots(self):
        done = run_code(self.CODE)
        self.assertEqual(done.returncode, 0, done.stderr[-600:])
        self.assertIn("DUP 0", done.stdout)
        self.assertIn("UNIQUE 0", done.stdout)
        self.assertIn("H1 True", done.stdout)
        self.assertIn("H2 True", done.stdout)


class FailureEdgesAndLiveRoots(unittest.TestCase):
    """第三轮复评抓到的边角：返回值失败、远端读不出、名字判据吞错、根不现算。"""

    CODE = r"""
import contextlib, io, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, 'scripts')
tmp = Path(tempfile.mkdtemp())
out = []

# F1：事实源 append 失败（目标被换成目录）走的是「返回 False」而不是异常
os.environ['AUTO_SKILLS_REGISTRY_DIR'] = str(tmp / 'reg')
import project_registry as pr
pr.register_event('note', project_dir='.')
ep = sorted((tmp / 'reg').rglob('events-*.jsonl'))[0]
ep.unlink(); ep.mkdir()
buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    pr.register_event('note', project_dir='.')
out.append(('F1', '[可选能力失败] 项目登记(note)' in buf.getvalue()))
os.environ.pop('AUTO_SKILLS_REGISTRY_DIR', None)  # 隔离变量会让 F2 提前 return

# F2：远端配置读不出来（state=error）不是「没配远端」
import sync_evolution as se
(tmp / 'evo').mkdir()
se.EVOLUTION_DIR = tmp / 'evo'
se._probe_private_remote = lambda: ('', 'error')
buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    se.auto_sync_private_evolution(reason='probe')
out.append(('F2', '[可选能力失败] 私有库同步调度' in buf.getvalue()))

# F3a：引擎在、内部依赖缺失（异常名里带 sync_evolution）必须报
import skill_usage as su
real = se.auto_sync_private_evolution


def missing_dep(**kw):
    raise ModuleNotFoundError("No module named 'probe_dep.sync_evolution'", name='probe_dep.sync_evolution')


se.auto_sync_private_evolution = missing_dep
buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    su.maybe_auto_sync('probe')
se.auto_sync_private_evolution = real
out.append(('F3a', '[可选能力失败] 自动同步调度' in buf.getvalue()))

# F3b：引擎文件不在（同形异常）必须静默
real_installed = su._sync_engine_installed
su._sync_engine_installed = lambda: False
se.auto_sync_private_evolution = missing_dep
buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    su.maybe_auto_sync('probe')
se.auto_sync_private_evolution = real
su._sync_engine_installed = real_installed
out.append(('F3b', '可选能力失败' not in buf.getvalue()))

# F4：改私有根但**不 reload**，根必须现算且去重、旧根重新发现
home = Path(tempfile.mkdtemp())
for n, s in (('.h1', 'a'), ('.h2', 'b')):
    d = home / n / 'skills' / s
    d.mkdir(parents=True)
    (d / 'SKILL.md').write_text('x', encoding='utf-8')
import config_manager as cm, skill_catalog as sc, auto_router as ar
sc.USER_HOME = home
real_cfg = cm.configured_path
def point(at):
    cm.configured_path = lambda k, r, d=None: at if k == 'evolution_vault.custom_skills_dir' else real_cfg(k, r, d)
point(home / '.h1' / 'skills')
ar.discover_skill_roots()
point(home / '.h2' / 'skills')
ks = [os.path.normcase(os.path.abspath(str(p))) for p in ar.all_skill_roots()]
out.append(('F4', len(ks) == len(set(ks)) and any('.h2' in p for p in ks) and any('.h1' in p for p in ks)))
# F4b/F4c：根列表与成员分类都要读新根（不是只把根列表算对）
out.append(('F4b', str(home / '.h2') in str(ar.router_private_root())))
(home / '.h2' / 'skills' / 'probe-second').mkdir(parents=True, exist_ok=True)
(home / '.h2' / 'skills' / 'probe-second' / 'SKILL.md').write_text('x', encoding='utf-8')
(home / '.h2' / 'skills' / 'registry.json').write_text(
    '{"tools": {"probe-second": {"category": "implement"}}}', encoding='utf-8')
import private_repo as _pr
_cats = _pr._members_by_category()
out.append(('F4c', 'probe-second' in _cats.get('implement', [])))
cm.configured_path = real_cfg
# F5：用户目录必须现算（换 home 后候选根跟着走）
import skill_catalog as _sc2
_sc2.USER_HOME = _sc2._USER_HOME_AT_IMPORT  # 先撤掉前面的显式覆盖
_h3 = Path(tempfile.mkdtemp())
_real_home = Path.home
Path.home = staticmethod(lambda: _h3)
try:
    _got = [str(p) for p in _sc2.candidate_roots()]
finally:
    Path.home = _real_home
out.append(('F5', any(str(_h3) in p for p in _got)))

# F6：路由层旁路告警用同一记号
buf2 = io.StringIO()
with contextlib.redirect_stderr(buf2):
    ar._warn_optional('探针阶段', OSError('x'))
_w = buf2.getvalue()
out.append(('F6', '[可选能力失败] 探针阶段' in _w and '[WARN]' not in _w))
print(' '.join('%s=%s' % (k, v) for k, v in out))
"""

    def test_real_deleted_engine_stays_silent(self):
        """真的移走 sync_evolution.py（包与顶层两种模式）都必须静默。"""
        import shutil
        import subprocess
        import sys as _sys
        tmp = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "scripts", tmp / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (tmp / "scripts" / "sync_evolution.py").unlink()
        env = {k: v for k, v in os.environ.items() if not k.startswith("AUTO_SKILLS_")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        for code in (
            "import sys; sys.path.insert(0,'scripts'); import skill_usage; "
            "print(skill_usage.maybe_auto_sync('probe'))",
            "import scripts.skill_usage as su; print(su.maybe_auto_sync('probe'))",
        ):
            done = subprocess.run([_sys.executable, "-B", "-c", code],
                                  cwd=tmp, env=env, capture_output=True,
                                  text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr[-600:])
            self.assertIn("False", done.stdout)
            self.assertEqual(done.stderr, "")  # 能力没装＝一个字节都不许有

    def test_edges_report_and_roots_stay_live(self):
        done = run_code(self.CODE)
        self.assertEqual(done.returncode, 0, done.stderr[-600:])
        for tag in ("F1=True", "F2=True", "F3a=True", "F3b=True", "F4=True", "F4b=True",
                    "F4c=True", "F5=True", "F6=True"):
            with self.subTest(tag=tag):
                self.assertIn(tag, done.stdout)


if __name__ == "__main__":
    unittest.main()
