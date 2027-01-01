"""跨模块回归：仅在临时目录里验证配置和运行时契约。"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import config_manager as cm
import runtime_io


class RegistryFormat(unittest.TestCase):
    def test_reject_duplicate_keys_invalid_shape_and_nonfinite_values(self):
        invalid = ('{"tools":{},"tools":{}}', '{"tools":{"demo":{},"d\\u0065mo":{}}}',
                   '{"tools":{"demo":{"keywords":"first","keywords":"second"}}}',
                   '{"tools":null}', '{"tools":[]}', '[]', '{"tools":', b"\xffbroken",
                   '[' * 3000 + ']' * 3000)
        for index, data in enumerate(invalid):
            with self.subTest(case=index), self.assertRaises(ValueError):
                runtime_io.strict_tool_registry(data)
        for number in ("NaN", "Infinity", "-Infinity", "1e999", "-1e999"):
            with self.subTest(number=number), self.assertRaises(ValueError):
                runtime_io.strict_tool_registry('{"tools":{"demo":{"value":' + number + '}}}')

    def test_reusable_decoder_recovers_after_bad_rows(self):
        decoder = runtime_io.StrictJSONDecoder()
        good = {"sample": ["配置", 0.25, None]}
        text = json.dumps(good, ensure_ascii=False)
        for bad in ('{"one":1,"\\u006fne":2}', '{"outer":{"a":1,"a":2}}', 'NaN', '1e999', '[] []'):
            for decode in (decoder.decode, runtime_io.strict_json_load):
                with self.assertRaises(ValueError):
                    decode(bad)
                self.assertEqual(decode(text), good)
        for codec in ("utf-8", "utf-8-sig", "utf-16", "utf-32"):
            self.assertEqual(runtime_io.strict_json_load(text.encode(codec)), good)

    def test_legacy_metadata_and_keyword_values_remain_intact(self):
        old = {"tools": {"one": {"keywords": "读台账"}, "two": {"keywords": ["词", "词"]},
                         "old": None}, "extra": -0.25}
        text = json.dumps(old, ensure_ascii=False)
        for raw in (text, "\ufeff" + text, text.encode("utf-8-sig")):
            self.assertEqual(runtime_io.strict_tool_registry(raw), old)
        self.assertEqual(runtime_io.strict_tool_registry(b"{}"), {})


class ProcessStatus(unittest.TestCase):
    def test_real_holder_and_reaped_child(self):
        pid = os.getpid()
        self.assertIs(runtime_io.process_alive(pid), True)
        self.assertIs(runtime_io.process_alive(str(pid)), True)
        child = subprocess.run([sys.executable, "-B", "-c", "import os; print(os.getpid())"],
                               check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertIs(runtime_io.process_alive(int(child.stdout)), False)

    def test_invalid_pid_cannot_be_mistaken_for_a_released_lock(self):
        for pid in (0, -1, 2**32, None, True, False, 2.4, "", " 1", "+1", "-1", "1.0", "1_2", "１２３",
                    "9" * 5000):
            with self.subTest(pid_type=type(pid).__name__):
                self.assertIsNone(runtime_io.process_alive(pid))

    def test_probe_errors_are_not_confirmed_exits(self):
        if os.name != "nt":
            for error, expected in ((PermissionError(), True), (ProcessLookupError(), False), (OSError(), None)):
                with patch.object(os, "kill", side_effect=error) as probe:
                    self.assertIs(runtime_io.process_alive(os.getpid()), expected)
                    probe.assert_called_once_with(os.getpid(), 0)
            return
        import ctypes
        from ctypes import wintypes
        kernel = Mock()
        with patch.object(os, "kill") as kill, patch.object(ctypes, "WinDLL", return_value=kernel):
            kernel.OpenProcess.return_value = None
            for error, expected in ((5, None), (87, False), (6, None)):
                with patch.object(ctypes, "get_last_error", return_value=error):
                    self.assertIs(runtime_io.process_alive(os.getpid()), expected)
            self.assertIs(kernel.OpenProcess.restype, wintypes.HANDLE)
            self.assertEqual(kernel.CloseHandle.argtypes, (wintypes.HANDLE,))
            kernel.CloseHandle.assert_not_called()
            kernel.OpenProcess.return_value = 1234
            kernel.GetExitCodeProcess.side_effect = OSError("probe")
            self.assertIsNone(runtime_io.process_alive(os.getpid()))
            kernel.CloseHandle.assert_called_once_with(1234)
            kill.assert_not_called()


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


class AtomicConfig(unittest.TestCase):
    """配置测试只使用临时目录，写进程各自绑定独立的临时技能根。"""

    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        root = Path(self.contexts.enter_context(tempfile.TemporaryDirectory()))
        self.root = root
        self.base = root / "config" / "config.yaml"
        self.target = root / ".evolution" / "config.yaml"
        self.contexts.enter_context(patch.multiple(cm, CONFIG_DIR=self.base.parent,
                                        CONFIG_FILE=self.base,
                                        EXAMPLE_CONFIG=self.base.with_name("config.example.yaml"),
                                        EVOLUTION_OVERRIDE=self.target,
                                        _CACHE={"key": None, "cfg": None},
                                        _LOAD_ERRORS={}, _LOAD_ERROR_SIG={}))

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_preserve_missing_base_writes_only_selected_private_branches(self):
        self.target.parent.mkdir()
        self.base.parent.mkdir()
        sample = self.base.with_name("config.example.yaml")
        sample.write_text("persona:\n  talk_like_girlfriend:\n    default_enabled: true\n"
                          "private_sync:\n  auto_push: false\nagent_connections:\n  template_value: enabled\n",
                          encoding="utf-8")
        self.target.write_text('saved: &hosts\n  connected_agents: [old]\n  sibling: "off"\n'
                               '  optional: null\nagent_connections: *hosts\nother: *hosts\n'
                               'original: "on"\nflag: off\nnested:\n  keep: null\n', encoding="utf-8")
        with cm.preserve_missing_base(), patch.object(cm, "_prepare_base", side_effect=AssertionError("created")):
            def add_client(previous):
                previous.append("new")
                return previous
            with cm.preserve_missing_base():
                self.assertTrue(cm.update_value("agent_connections.connected_agents", add_client))
            self.assertTrue(cm.update_values({"nested.sample": "on", "nested.second": None}))
            self.assertFalse(self.base.exists())
            self.assertEqual(list(self.base.parent.iterdir()), [sample])
            private = cm._read_override_mapping()
            self.assertEqual(set(private), {"saved", "agent_connections", "other", "original", "flag", "nested"})
            self.assertIs(private["saved"], private["other"])
            self.assertEqual(private["saved"]["connected_agents"], ["old"])
            self.assertEqual(private["agent_connections"],
                             {"connected_agents": ["old", "new"], "sibling": "off", "optional": None})
            self.assertEqual(private["original"], "on")
            self.assertIs(private["flag"], False)
            self.assertEqual(private["nested"], {"sample": "on", "keep": None, "second": None})
            self.assertIsNone(cm.get_value("persona.talk_like_girlfriend.default_enabled"))
        # 同一解释器内紧接着正常加载，必须按范本初始化，不能命中只读的默认快照。
        cfg = cm.load_config()
        self.assertEqual(self.base.read_text(encoding="utf-8"), sample.read_text(encoding="utf-8"))
        self.assertTrue(cfg["persona"]["talk_like_girlfriend"]["default_enabled"])
        self.assertFalse(cfg["private_sync"]["auto_push"])
        self.assertEqual(cfg["agent_connections"]["template_value"], "enabled")
        self.assertEqual(cfg["agent_connections"]["connected_agents"], ["old", "new"])

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_deferred_base_context_is_local_and_resets_on_exception(self):
        from concurrent.futures import ThreadPoolExecutor
        with self.assertRaisesRegex(RuntimeError, "done"), cm.preserve_missing_base():
            self.assertFalse(cm.is_read_only())
            self.assertTrue(cm.update_value("agent_connections.connected_agents", lambda old: old + ["one"]))
            self.assertEqual(cm._read_override_mapping(), {"agent_connections": {"connected_agents": ["one"]}})
            with cm.read_only_config(), cm.preserve_missing_base():
                self.assertFalse(cm.set_value("unexpected", 1))
            cm.load_config()
            self.assertFalse(self.base.parent.exists())
            raise RuntimeError("done")
        cm.load_config()
        self.assertTrue(self.base.is_file())
        self.base.unlink()
        with ThreadPoolExecutor(max_workers=1) as workers:
            workers.submit(lambda: None).result(timeout=5)
            with cm.preserve_missing_base():
                cm.load_config()
                self.assertFalse(self.base.exists())
                workers.submit(cm.load_config).result(timeout=10)
                self.assertTrue(self.base.is_file())

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_deferred_base_keeps_broken_and_changed_files(self):
        self.target.parent.mkdir()
        self.base.parent.mkdir()
        sample = self.base.with_name("config.example.yaml")
        self.target.write_text("local: keep\n", encoding="utf-8")
        for damaged in (sample, self.base, self.target):
            broken = "broken: 1\nbroken: 2\n"
            damaged.write_text(broken, encoding="utf-8")
            before = self.target.read_bytes()
            with self.subTest(layer=damaged.name), cm.preserve_missing_base(), redirect_stderr(io.StringIO()):
                self.assertFalse(cm.set_value("new", "not saved"))
                self.assertEqual(self.target.read_bytes(), before)
                self.assertEqual(damaged.read_text(encoding="utf-8"), broken)
            damaged.unlink()

        self.target.write_text("local: keep\n", encoding="utf-8")
        def external_edit(previous):
            self.target.write_text("other_process: changed\n", encoding="utf-8")
            return previous

        with cm.preserve_missing_base(), redirect_stderr(io.StringIO()):
            self.assertFalse(cm.update_value("local", external_edit))
            self.assertEqual(cm._read_override_mapping(), {"other_process": "changed"})
            self.assertFalse(self.base.exists())
            self.assertTrue(cm.set_value("local", "restored"))
            self.assertEqual(cm._read_override_mapping(), {"other_process": "changed", "local": "restored"})

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_preserve_missing_base_does_not_change_existing_layer_behavior(self):
        self.base.parent.mkdir()
        self.base.write_text("explicit_setting: sample\n", encoding="utf-8")
        before = self.base.read_bytes()
        with cm.preserve_missing_base():
            self.assertTrue(cm.set_value("nested.local", True))
        private = cm._read_override_mapping()
        self.assertEqual(private["explicit_setting"], "sample")
        self.assertTrue(private["nested"]["local"])
        self.assertEqual(self.base.read_bytes(), before)

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_existing_config_edits_only_detach_changed_alias_branches(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        for layer in (self.base, self.target):
            with self.subTest(layer=layer.parent.name):
                self.base.write_bytes(b"base_value: present\n")
                self.target.write_bytes(b"private_value: present\n")
                layer.write_bytes(b"services:\n  first: &shared\n    options: {enabled: true, label: 'on'}\n"
                                  b"    scopes: [local]\n  second: *shared\n  third: *shared\n  last: *shared\n")
                original = self.base.read_bytes()

                def extend(scopes):
                    scopes.append("extra")
                    return scopes

                self.assertTrue(cm.update_value("services.first.scopes", extend))
                self.assertTrue(cm.update_values({"services.first.options.enabled": False,
                                                  "services.second.options.label": "off"}))
                services = cm._read_override_mapping()["services"]
                self.assertEqual(services["first"], {"options": {"enabled": False, "label": "on"},
                                                      "scopes": ["local", "extra"]})
                self.assertEqual(services["second"], {"options": {"enabled": True, "label": "off"},
                                                       "scopes": ["local"]})
                self.assertEqual(services["third"], {"options": {"enabled": True, "label": "on"},
                                                      "scopes": ["local"]})
                self.assertIs(services["third"], services["last"])
                self.assertEqual(self.base.read_bytes(), original)

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_shared_service_overrides_keep_distinct_inherited_defaults(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        self.base.write_bytes(b"services:\n  a: {name: first}\n  b: {name: second}\n")
        self.target.write_bytes(b"services:\n  a: &shared {enabled: true}\n  b: *shared\n")
        self.assertTrue(cm.set_value("extra", 1))
        self.assertEqual(cm._read_override_mapping()["services"], {
            "a": {"name": "first", "enabled": True}, "b": {"name": "second", "enabled": True}})

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_explicitly_saved_settings_avoid_rewriting_unchanged_yaml(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        self.base.write_bytes(b"inherited: true\n")
        original = b"# keep this local comment\nsaved: [false, 'on', null]\nblank: null\n"
        self.target.write_bytes(original)
        before = cm._file_sig(self.target)
        with patch.object(cm, "_atomic_config_write", side_effect=AssertionError("unexpected write")):
            self.assertTrue(cm.update_values({"saved": [False, "on", None], "blank": None}))
            self.assertTrue(cm.update_value("saved", lambda previous: list(previous)))
        self.assertEqual(self.target.read_bytes(), original)
        self.assertEqual(cm._file_sig(self.target), before)
        # False == 0，但二者在 YAML 中类型不同。继承值也要允许显式固定。
        self.assertTrue(cm.set_value("saved", [0, "on", None]))
        self.assertIs(type(cm._read_override_mapping()["saved"][0]), int)
        self.target.write_bytes(original)
        self.assertTrue(cm.set_value("inherited", True))
        self.assertIs(cm._read_override_mapping()["inherited"], True)

    def _edit_preserving_signature(self, path, replacement):
        before, st = cm._file_sig(path), path.stat()
        self.assertEqual(len(replacement), st.st_size)
        path.write_bytes(replacement)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(cm._file_sig(path), before)

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_warm_write_reloads_same_signature_edits_and_preserves_bad_files(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        for layer in (self.base, self.target):
            for changed in (b"service: 2\n", b"service: [\n"):
                with self.subTest(layer=layer.parent.name, malformed=b"[" in changed):
                    self.base.write_bytes(b"public: true\n")
                    self.target.write_bytes(b"local: true\n")
                    layer.write_bytes(b"service: 1\n")
                    cm.invalidate_config_cache()
                    self.assertEqual(cm.get_value("service"), 1)
                    self._edit_preserving_signature(layer, changed)
                    before = self.target.read_bytes()
                    modifier = Mock(return_value=True)
                    with redirect_stderr(io.StringIO()):
                        ok = cm.update_value("another", modifier)
                    if b"[" in changed:
                        self.assertFalse(ok)
                        modifier.assert_not_called()
                        self.assertEqual(layer.read_bytes(), changed)
                        self.assertEqual(self.target.read_bytes(), before)
                    else:
                        self.assertTrue(ok)
                        modifier.assert_called_once_with(None)
                        self.assertEqual(cm._read_override_mapping()["service"], 2)

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_external_edit_during_callback_or_atomic_replace_prevents_overwrite(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        write = cm._atomic_config_write
        for layer in (self.base, self.target):
            for when in ("modifier", "replace", "unchanged"):
                with self.subTest(layer=layer.parent.name, when=when):
                    self.base.write_bytes(b"base_value: 1\n")
                    self.target.write_bytes(b"local_value: 1\n")
                    original = self.target.read_bytes()
                    name = "base_value" if layer == self.base else "local_value"
                    replacement = (name + ": 2\n").encode("ascii")

                    def edit(previous):
                        if when != "replace":
                            self._edit_preserving_signature(layer, replacement)
                        return previous if when == "unchanged" else 3

                    def replace(*args, **kwargs):
                        if when == "replace":
                            self._edit_preserving_signature(layer, replacement)
                        return write(*args, **kwargs)

                    with patch.object(cm, "_atomic_config_write", side_effect=replace), \
                            redirect_stderr(io.StringIO()) as err:
                        self.assertFalse(cm.update_value("local_value", edit))
                    self.assertIn("更新期间配置发生变化", err.getvalue())
                    self.assertEqual(layer.read_bytes(), replacement)
                    if layer == self.base:
                        self.assertEqual(self.target.read_bytes(), original)
                    self.assertEqual(cm.get_value(name), 2)
                    self.assertFalse(list(self.target.parent.glob("*.tmp")))

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_warm_cache_cannot_hide_unreadable_layers_from_an_update(self):
        from contextlib import nullcontext

        self.base.parent.mkdir()
        self.target.parent.mkdir()
        read = cm._read_config_text
        for denied, deferred in ((self.base, True), (self.base.with_name("config.example.yaml"), True),
                                 (self.target, True), (self.base, False), (self.target, False)):
            denied.write_text("local: valid\n", encoding="utf-8")

            def stop(path, *args, **kwargs):
                if path == denied:
                    raise PermissionError("sensitive-marker")
                return read(path, *args, **kwargs)

            context = cm.preserve_missing_base() if deferred else nullcontext()
            with self.subTest(file=denied.parent.name, deferred=deferred), context:
                cm.load_config()
                originals = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
                with patch.object(cm, "_read_config_text", side_effect=stop), redirect_stderr(io.StringIO()) as err:
                    self.assertFalse(cm.set_value("agent_connections.connected_agents", ["not-saved"]))
                self.assertNotIn("sensitive-marker", err.getvalue())
                self.assertEqual(originals, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
                with cm.read_only_config():
                    cm.load_config()
                    self.assertFalse(cm._LOAD_ERRORS)
            denied.unlink()

    def test_quiet_read_does_not_redirect_other_threads_or_hide_a_later_warning(self):
        from concurrent.futures import ThreadPoolExecutor

        def foreground():
            with cm.read_only_config():
                cm.load_config()

        with patch.object(cm, "yaml", None), redirect_stderr(io.StringIO()) as err, \
                redirect_stdout(io.StringIO()) as out, cm.read_only_config(quiet=True):
            self.assertEqual(cm.read_value_status("notifications", {}), ({}, "MISSING_PYYAML"))
            with cm.read_only_config():
                cm.load_config()
            self.assertEqual(err.getvalue(), "")
            with ThreadPoolExecutor(max_workers=1) as workers:
                workers.submit(foreground).result(timeout=15)
            self.assertIn("pyyaml", err.getvalue().lower())
            self.assertEqual(out.getvalue(), "")
        self.assertFalse(cm.is_read_only())
        self.assertFalse(self.base.exists())

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_atomic_quiet_getter_does_not_authorize_a_fallback_layer(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        self.base.write_text("notifications:\n  enabled: true\n", encoding="utf-8")
        for key, broken, code in (("override", self.target, "INVALID_OVERRIDE"),
                                  ("base", self.base, "INVALID_BASE")):
            broken.write_text("invalid: [sensitive-marker\n", encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(key=key), redirect_stderr(err), redirect_stdout(out):
                self.assertEqual(cm.read_value_status("notifications", {}), ({}, code))
                self.assertIn(key, cm._LOAD_ERRORS)
                self.assertEqual(err.getvalue(), "")
                self.assertEqual(out.getvalue(), "")
                # 相同磁盘签名下，前台仍能看到静默读取跳过的诊断。
                with cm.read_only_config():
                    cm.load_config()
                self.assertIn("[WARN]", err.getvalue())
                self.assertNotIn("sensitive-marker", err.getvalue())
            broken.write_text("notifications:\n  enabled: false\n", encoding="utf-8")
            self.assertEqual(cm.read_value_status("notifications.enabled"), (False, None))
        self.assertFalse(cm._LOAD_ERRORS)
        self.assertFalse(list(self.root.rglob("*.guard")))

    def test_copy_rejects_foreign_database_before_any_storage_probe(self):
        driver = Mock(SKILL_ROOT=self.root)
        invalid = (self.root.parent / "other.sqlite", "../foreign.sqlite", r"..\outside.sqlite",
                   r"Q:local.sqlite", r"\root-relative.sqlite", r"\\example.invalid\share\foreign.sqlite",
                   "//example.invalid/share/foreign.sqlite", r"\\?\Q:\legacy.sqlite", "local.db:other")
        with patch.object(cm, "SKILL_ROOT", self.root), patch.dict(sys.modules, {"db_sync": driver}):
            with patch.object(Path, "lstat", side_effect=AssertionError("unexpected external stat")) as probe:
                for value in invalid:
                    self.assertFalse(cm.copy_database_safe({"type": "sqlite", "sqlite_path": str(value)}))
                self.assertFalse(cm.copy_database_safe({"type": "mysql"}))
                self.assertFalse(cm.copy_database_safe("invalid"))
                self.assertTrue(cm.copy_database_safe({}))
                self.assertTrue(cm.copy_database_safe({"enabled": "false", "type": "mysql"}))
                probe.assert_not_called()
                driver._sqlite_path.assert_not_called()
            local = self.root / "local.sqlite"
            driver._sqlite_path.return_value = local
            self.assertTrue(cm.copy_database_safe({"type": "sqlite", "sqlite_path": "local.sqlite"}))
            self.assertTrue(cm.copy_database_safe({"type": "sqlite", "sqlite_path": str(local)}))
            driver._sqlite_path.return_value = self.root.parent / "other.sqlite"
            self.assertFalse(cm.copy_database_safe({"type": "sqlite", "sqlite_path": "local.sqlite"}))
            driver._sqlite_path.side_effect = OSError("invalid companion file")
            self.assertFalse(cm.copy_database_safe({"type": "sqlite", "sqlite_path": "local.sqlite"}))

    def test_deployment_probe_is_read_only_and_rejects_unknown_source(self):
        wizard = Mock()
        with patch.dict(sys.modules, {"wizard_setup": wizard}), \
                patch.object(cm, "load_config", side_effect=AssertionError("unexpected config read")):
            for issue, expected in ((None, (False, None)),
                                    ("INVALID_SNAPSHOT", (True, "INVALID_SNAPSHOT")),
                                    ("unknown", (True, "SOURCE_UNAVAILABLE"))):
                wizard.deployment_source_issue.return_value = issue
                self.assertEqual(cm.deployment_write_scope(), expected)
        with patch.dict(sys.modules, {"wizard_setup": None}):
            self.assertEqual(cm.deployment_write_scope(), (True, "SOURCE_UNAVAILABLE"))
        self.assertEqual(list(self.root.iterdir()), [])

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_concurrent_updates_preserve_other_writers(self):
        from concurrent.futures import ThreadPoolExecutor
        self.target.parent.mkdir()
        self.target.write_text("marker: original\n", encoding="utf-8")
        code = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import config_manager as cm
cm.bind_skill_root(Path.cwd(), rebind_paths=True)
w = sys.argv[2]
Path(f"{w}.ready").touch()
deadline = time.monotonic() + 20
while len(list(Path.cwd().glob("*.ready"))) < 3:
    if time.monotonic() >= deadline:
        raise TimeoutError("配置并发测试等待超时")
    time.sleep(0.01)
for i in range(6):
    if not cm.set_value(f"changes.worker{w}_{i}", i):
        raise OSError("保存未成功")
    if not cm.update_value("agent_connections.connected_agents",
                           lambda old: [*(old or []), f"host-{w}-{i}"]):
        raise OSError("增量合并未成功")
if not cm.update_values({f"setup.host{w}.enabled": True, f"setup.host{w}.index": int(w)}):
    raise OSError("批量更新未成功")
"""
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(subprocess.run, [
                sys.executable, "-B", "-X", "utf8", "-c", code, str(ROOT / "scripts"), str(w)],
                cwd=self.root, capture_output=True, timeout=60) for w in range(3)]
            for job in jobs:
                proc = job.result()
                self.assertEqual(proc.returncode, 0, proc.stderr[-280:])
        saved = cm.yaml.safe_load(self.target.read_text(encoding="utf-8"))
        self.assertEqual(saved["marker"], "original")
        self.assertEqual(saved["changes"], {f"worker{w}_{i}": i for w in range(3) for i in range(6)})
        self.assertEqual(cm.get_value("changes.worker2_5"), 5)
        self.assertCountEqual(saved["agent_connections"]["connected_agents"],
                              [f"host-{w}-{i}" for w in range(3) for i in range(6)])
        self.assertEqual(saved["setup"], {f"host{w}": {"enabled": True, "index": w} for w in range(3)})
        self.assertNotIn("changes", self.base.read_text(encoding="utf-8"))

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_batch_is_a_single_commit_and_preserves_concurrent_settings(self):
        self.assertTrue(cm.set_value("keep", "older"))
        snapshot = cm.load_config()
        self.assertTrue(cm.set_value("keep", "edited-during-setup"))
        self.assertEqual(snapshot["keep"], "older")
        changes = {"is_configured": True,
                   "nm_skills.always_enable_project_ledger": False,
                   "persona.talk_like_girlfriend.default_enabled": False}
        with patch.object(runtime_io, "_open_guard", wraps=runtime_io._open_guard) as opening, \
                patch.object(os, "replace", wraps=os.replace) as replace:
            self.assertTrue(cm.update_values(changes))
            self.assertEqual(opening.call_count, 1)
            self.assertEqual(replace.call_count, 1)
        self.assertEqual(cm.get_value("keep"), "edited-during-setup")
        self.assertTrue(cm.is_configured())
        for key, value in changes.items():
            self.assertEqual(cm.get_value(key), value)
        committed = self.target.read_bytes()
        for invalid in ({}, {"ok": 1, "": 2}, {"path..key": 1}, {3: "x"},
                        {"key": 1, "key.sub": 2}, {"key.sub": 2, "key": 1},
                        {"ok": 1, "keep.child": "invalid"}, {"ok": 1, "bad": object()}):
            with self.subTest(keys=list(invalid)), redirect_stderr(io.StringIO()):
                self.assertFalse(cm.update_values(invalid))
                self.assertEqual(self.target.read_bytes(), committed)
                self.assertIsNone(cm.get_value("ok"))
        with cm.read_only_config():
            self.assertFalse(cm.update_values({"is_configured": False}))
        self.assertEqual(self.target.read_bytes(), committed)

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_modifier_is_called_once_only_for_writable_configuration(self):
        modifier = Mock(return_value=["A"])
        with cm.read_only_config():
            self.assertFalse(cm.update_value("custom_key", modifier))
        modifier.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(cm.update_value("custom_key", modifier))
        modifier.assert_called_once_with(None)
        before = self.target.read_bytes()

        def fail(value):
            value.append("B")
            raise RuntimeError("private-marker")

        with redirect_stderr(io.StringIO()) as err:
            self.assertFalse(cm.update_value("custom_key", fail))
        self.assertNotIn("private-marker", err.getvalue())
        self.assertEqual(cm.get_value("custom_key"), ["A"])
        self.assertEqual(self.target.read_bytes(), before)
        self.target.write_text("broken: [[", encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            self.assertFalse(cm.update_value("custom_key", modifier))
        modifier.assert_called_once_with(None)

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_failed_replace_preserves_previous_state_and_cleans_tempfile(self):
        self.assertTrue(cm.save_config({"test": "原始值"}))
        before = self.target.read_bytes()
        files = set(self.target.parent.iterdir())
        err = io.StringIO()
        with patch.object(os, "replace", side_effect=OSError("private detail")), redirect_stderr(err):
            self.assertFalse(cm.save_config({"test": "new"}))
        self.assertNotIn("private detail", err.getvalue())
        self.assertIn("OSError", err.getvalue())
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(set(self.target.parent.iterdir()), files)
        self.assertTrue(cm.set_value("test", "recovered"))
        self.assertEqual(cm.get_value("test"), "recovered")

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_invalid_configuration_hides_yaml_and_blocks_updates(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        self.base.write_text("base_private_marker: [bad\n", encoding="utf-8")
        self.target.write_text("override_private_marker: [bad\n", encoding="utf-8")
        before = self.target.read_bytes()
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertFalse(cm.set_value("k", 42))
            self.assertFalse(cm.save_config({"k": 42}))
        self.assertEqual(self.target.read_bytes(), before)
        self.assertNotIn("private_marker", err.getvalue())
        self.assertIn("第 2 行", err.getvalue())
        self.assertNotIn("private_marker", cm.error_hint(cm._LOAD_ERRORS["override"]))
        self.assertIn("技能根", cm.error_hint("技能根在运行期已解析到别处（祖先被换链）"))
        self.assertIn("覆盖层不可用", cm.error_hint("覆盖层不可用：路径本身是链接/重解析点"))

    def test_transient_read_denial_is_retried_but_permanent_denial_surfaces(self):
        self.contexts.enter_context(patch.object(cm, "os", Mock(name="platform")))
        cm.os.name = "nt"
        with patch.object(Path, "read_text", side_effect=[PermissionError(), "ready"]) as read:
            self.assertEqual(cm._read_config_text(self.target), "ready")
            self.assertEqual(read.call_count, 2)
        with patch.object(Path, "read_text", side_effect=PermissionError()) as denied:
            with self.assertRaises(PermissionError):
                cm._read_config_text(self.target)
            self.assertEqual(denied.call_count, 4)

    def test_preview_cache_does_not_repeat_warnings_or_block_normal_setup(self):
        with patch.object(cm, "yaml", None), cm.read_only_config(), redirect_stderr(io.StringIO()) as err:
            first = cm.load_config()
            first["is_configured"] = True
            self.assertFalse(cm.is_configured())
        self.assertEqual(err.getvalue().count("缺少 pyyaml"), 1)
        self.assertEqual(list(self.root.iterdir()), [])
        if cm.yaml:
            self.target.parent.mkdir()
            self.target.write_text("broken: [[", encoding="utf-8")
            with cm.read_only_config(), redirect_stderr(io.StringIO()) as err:
                cm.load_config()
                cm.load_config()
                self.assertEqual(err.getvalue().count("解析私有覆盖层"), 1)
                self.assertFalse(self.base.parent.exists())
                self.target.write_text("is_configured: true\n", encoding="utf-8")
                self.assertTrue(cm.is_configured())
                self.assertNotIn("override", cm._LOAD_ERRORS)
            cm.load_config()
            self.assertTrue(self.base.exists())

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_setup_status_is_read_only_and_protects_both_layers(self):
        self.assertEqual(cm.setup_status(), (False, None))
        self.assertEqual(list(self.root.iterdir()), [])
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        self.base.write_text("private-broken-example: [test", encoding="utf-8")
        self.target.write_text("is_configured: true\nuntouched: value\n", encoding="utf-8")
        before = self.target.read_bytes()
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cm.setup_status(), (False, "INVALID_BASE"))
            self.assertFalse(cm.set_value("key", True))
        self.assertNotIn("private-broken-example", err.getvalue())
        self.assertEqual(self.target.read_bytes(), before)
        self.base.write_text("is_configured: false\n", encoding="utf-8")
        self.assertEqual(cm.setup_status(), (True, None))
        self.assertNotIn("base", cm._LOAD_ERRORS)
        self.target.write_text("not: [valid", encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cm.setup_status(), (False, "INVALID_OVERRIDE"))
        self.target.write_text("nested: keep-me\n", encoding="utf-8")
        self.assertEqual(cm.setup_status(), (False, None))
        with redirect_stderr(io.StringIO()):
            self.assertFalse(cm.set_value("nested.child", True))
        self.assertEqual(cm.get_value("nested"), "keep-me")
        self.assertTrue(cm.set_value("nested", {}))
        self.assertTrue(cm.set_value("nested.child", True))

    def test_setup_status_distinguishes_diagnostics_without_raw_errors(self):
        for error, code in (("技能根不可信", "UNTRUSTED_ROOT"),
                            ("覆盖层不可用：链接", "UNSAFE_OVERRIDE"),
                            ("bad syntax", "INVALID_OVERRIDE")):
            with self.subTest(code=code), patch.object(cm, "yaml", Mock()), \
                    patch.object(cm, "is_configured", return_value=True), \
                    patch.object(cm, "_LOAD_ERRORS", {"override": error}):
                self.assertEqual(cm.setup_status(), (False, code))
        with patch.object(cm, "yaml", None):
            self.assertEqual(cm.setup_status(), (False, "MISSING_PYYAML"))
        with patch.object(cm, "yaml", Mock()), patch.object(
                cm, "is_configured", side_effect=OSError("private-marker")), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cm.setup_status(), (False, "CONFIG_UNAVAILABLE"))
            self.assertNotIn("private-marker", err.getvalue())

    def test_missing_yaml_cannot_initialize_or_overwrite_files(self):
        with patch.object(cm, "yaml", None), redirect_stderr(io.StringIO()) as err:
            self.assertFalse(cm.load_config()["is_configured"])
            self.assertFalse(cm.set_value("sample", 42))
            self.assertFalse(cm.save_config({"sample": 42}))
        self.assertIn("pyyaml", err.getvalue())
        self.assertEqual(list(self.root.iterdir()), [])

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_duplicate_yaml_keys_never_enable_database_or_overwrite_existing_config(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        valid = "is_configured: true\ndatabase:\n  enabled: true\n"
        cases = (
            "database: {enabled: false}\ndatabase: {enabled: true}\n",
            "database:\n  enabled: false\n  enabled: true\n",
            "database: {<<: {enabled: false, enabled: true}}\n",
            "defaults: &base {enabled: false}\ndatabase: {<<: *base, <<: {enabled: true}}\n",
            "extras: [{private-marker: 1, private-marker: 2}]\n",
        )
        for layer, path, expected in (("base", self.base, "INVALID_BASE"),
                                      ("override", self.target, "INVALID_OVERRIDE")):
            for content in cases:
                with self.subTest(layer=layer, case=content[:13]), redirect_stderr(io.StringIO()) as err:
                    self.base.write_text(valid, encoding="utf-8")
                    self.target.write_text(valid, encoding="utf-8")
                    path.write_text(content, encoding="utf-8")
                    prior = (self.base.read_bytes(), self.target.read_bytes())
                    self.assertEqual(cm.setup_status(), (False, expected))
                    self.assertFalse(cm.get_value("database.enabled", False))
                    self.assertFalse(cm.set_value("sample", True))
                    self.assertFalse(cm.save_config({"sample": True}, target=layer))
                    self.assertEqual((self.base.read_bytes(), self.target.read_bytes()), prior)
                    self.assertIn("重复键", err.getvalue())
                    self.assertNotIn("private-marker", err.getvalue())
        self.target.write_text("", encoding="utf-8")
        self.assertEqual(cm.setup_status(), (True, None))
        self.assertTrue(cm.get_value("database.enabled"))

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_yaml_merges_keep_inheritance_and_explicit_overrides_through_save(self):
        self.base.parent.mkdir()
        self.target.parent.mkdir()
        base = ("defaults: &first {enabled: true, host: example.invalid}\n"
                "extras: &second {host: second.invalid, port: 8080}\n"
                "database:\n  <<: [*first, *second]\n  enabled: false\n"
                "one: &one {<<: *first, host: expected.invalid}\ntwo: {<<: *one}\n")
        self.base.write_text(base, encoding="utf-8")
        self.target.write_text("# blank override\n", encoding="utf-8")
        expected = cm.yaml.safe_load(base)
        self.assertEqual(runtime_io.strict_yaml_load(base, cm.yaml), expected)
        self.assertIsNone(runtime_io.strict_yaml_load(" \n", cm.yaml))
        self.assertEqual(cm.get_value("database"), {"enabled": False, "host": "example.invalid", "port": 8080})
        self.assertEqual(cm.get_value("two.host"), "expected.invalid")
        self.assertTrue(cm.set_value("sample", "ok"))
        cm.invalidate_config_cache()
        self.assertEqual(cm.get_value("database"), expected["database"])
        self.assertEqual(cm.get_value("sample"), "ok")
        self.assertEqual(self.base.read_text(encoding="utf-8"), base)
        # 仅收紧本项目的读取方式，不修改 PyYAML 的全局加载器。
        self.assertEqual(cm.yaml.safe_load("x: 1\nx: 2\n"), {"x": 2})

    @unittest.skipUnless(cm.yaml, "需要 PyYAML")
    def test_rejected_template_does_not_become_a_live_configuration(self):
        self.base.parent.mkdir()
        sample = cm.EXAMPLE_CONFIG
        invalid = "database:\n  enabled: false\n  enabled: true\n"
        sample.write_text(invalid, encoding="utf-8")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cm.setup_status(), (False, "INVALID_BASE"))
            self.assertFalse(cm.set_value("feature", "on"))
        self.assertIn("重复键", err.getvalue())
        self.assertFalse(self.base.exists())
        self.assertFalse(self.target.exists())
        self.assertEqual(sample.read_text(encoding="utf-8"), invalid)
        sample.write_text("database: {enabled: false}\n", encoding="utf-8")
        self.assertEqual(cm.setup_status(), (False, None))
        self.assertFalse(self.base.exists())
        self.assertTrue(cm.set_value("feature", "on"))
        self.assertEqual(self.base.read_bytes(), sample.read_bytes())

    def test_registry_duplicates_are_not_treated_as_enabled(self):
        self.target.parent.mkdir()
        for content in ("registry:\n  enabled: true\n  enabled: false\n",
                        "registry:\n  enabled: true\nregistry:\n  enabled: false\n"):
            self.target.write_text(content, encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertIs(cm.registry_enabled_override(self.target), False)
                with patch.object(cm, "yaml", None):
                    self.assertIs(cm.registry_enabled_override(self.target), False)

    def test_quoted_boolean_and_inline_comment_match_without_dependency(self):
        self.target.parent.mkdir()
        for value, expected in (('"false"', False), ("'off'", False), ("yes # 启用", True),
                                ('"true" # 启用', True)):
            self.target.write_text(f"registry:\n  enabled: {value}\n", encoding="utf-8")
            with self.subTest(value=value), redirect_stderr(io.StringIO()):
                self.assertIs(cm.registry_enabled_override(self.target), expected)
                with patch.object(cm, "yaml", None):
                    self.assertIs(cm.registry_enabled_override(self.target), expected)


class RuntimeLogs(unittest.TestCase):
    def test_failed_serialization_creates_no_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new" / "rows.jsonl"
            self.assertFalse(runtime_io.append_jsonl(path, {"item": object()}))
            self.assertFalse(path.parent.exists())
            self.assertTrue(runtime_io.append_jsonl(path, {"item": "日志"}))
            self.assertEqual(path.read_bytes(), '{"item": "日志"}\n'.encode("utf-8"))

    def test_append_separates_legacy_last_row_without_rewriting_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            for tail in (b"", b"{}", b"{}\n", b"{}\r\n", b"{}\r", b'{"truncated":', b"\xff"):
                with self.subTest(tail=tail):
                    path.write_bytes(tail)
                    self.assertTrue(runtime_io.append_jsonl(path, {"event": "ok"}))
                    expected = b"\n" if tail and not tail.endswith(b"\n") else b""
                    self.assertEqual(path.read_bytes(), tail + expected + b'{"event": "ok"}\n')

    def test_ledger_rejects_hardlinked_data_before_read_or_write(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.jsonl"
            source.write_bytes(b'{"fixture":true}\n')
            linked = Path(folder) / "events.jsonl"
            try:
                os.link(source, linked)
            except OSError:
                self.skipTest("当前文件系统不支持硬链接")
            with self.assertRaises(OSError):
                with open(linked, "rb", opener=runtime_io.checked_jsonl_opener):
                    self.fail("不得读取有额外硬链接的账本")
            self.assertFalse(runtime_io.append_jsonl(linked, {"event": "skip"}))
            self.assertEqual(source.read_bytes(), b'{"fixture":true}\n')
            self.assertFalse((Path(folder) / ".events.jsonl.autoskills.guard").exists())

    def test_ledger_rejects_existing_and_dangling_symlink_data(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "outside.jsonl"
            link = Path(folder) / "events.jsonl"
            try:
                link.symlink_to(source)
            except OSError:
                self.skipTest("当前文件系统不支持文件符号链接")
            self.assertFalse(runtime_io.append_jsonl(link, {"event": "skip"}))
            self.assertFalse(source.exists())
            source.write_bytes(b'original\n')
            self.assertFalse(runtime_io.append_jsonl(link, {"event": "skip"}))
            self.assertEqual(source.read_bytes(), b'original\n')
            with self.assertRaises(OSError):
                with open(link, "rb", opener=runtime_io.checked_jsonl_opener):
                    self.fail("不得读取符号链接账本")

    def test_ledger_replaced_at_open_rejects_write_and_releases_descriptor(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            other = Path(folder) / "replacement.jsonl"
            path.write_bytes(b'first\n')
            other.write_bytes(b'second\n')
            real_open, opened = os.open, []

            def swap(name, flags, *args, **kwargs):
                replace = Path(name) == path
                if replace:
                    other.replace(path)
                fd = real_open(name, flags, *args, **kwargs)
                if replace:
                    opened.append(fd)
                return fd

            with patch.object(runtime_io.os, "open", side_effect=swap):
                self.assertFalse(runtime_io.append_jsonl(path, {"event": "skip"}))
            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError):
                os.fstat(opened[0])
            self.assertEqual(path.read_bytes(), b'second\n')
            with self.assertRaises(OSError):
                with open(path, "wb", opener=runtime_io.checked_jsonl_opener):
                    self.fail("不能在确认文件身份之前截断账本")
            self.assertEqual(path.read_bytes(), b'second\n')
            self.assertTrue(runtime_io.append_jsonl(path, {"event": "kept"}))
            self.assertEqual(path.read_bytes(), b'second\n{"event": "kept"}\n')

    def test_checked_read_distinguishes_missing_from_concurrent_removal(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with self.assertRaises(FileNotFoundError):
                with open(path, "rb", opener=runtime_io.checked_jsonl_opener):
                    self.fail("没有账本时读取不得建文件")
            self.assertFalse(path.exists())
            path.touch()
            real_open = os.open

            def disappeared(name, flags, *args, **kwargs):
                path.unlink()
                return real_open(name, flags, *args, **kwargs)

            with patch.object(runtime_io.os, "open", side_effect=disappeared), \
                    self.assertRaises(OSError) as raised:
                with open(path, "rb", opener=runtime_io.checked_jsonl_opener):
                    self.fail("确认存在的账本在打开前被替换，不可再读取")
            self.assertNotIsInstance(raised.exception, FileNotFoundError)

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



class IsolatedDiagnostics(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.source = self.root / "source"
        self.source.mkdir()
        self.vault = self.source / ".evolution"
        self.iso = self.root / "isolated/local.sqlite"
        self.state = self.iso.parent / "state"
        self.name = "db_sync_errors.log"
        self.stack.enter_context(patch.object(runtime_io, "_RUNTIME_ROOT", self.source))
        self.stack.enter_context(patch.dict(os.environ, AUTO_SKILLS_DB_ISOLATE=str(self.iso)))

    def refused(self, directory=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            runtime_io.log_db_error("hidden-site", ValueError("hidden-message"), directory)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("[WARN]", err.getvalue())
        for text in ("hidden-site", "hidden-message", str(self.root)):
            self.assertNotIn(text, err.getvalue())

    def link(self, key, target):
        from _test_isolation import make_directory_link, remove_directory_link
        if not make_directory_link(key, target):
            self.skipTest("当前文件系统不支持目录链接")
        self.stack.callback(remove_directory_link, key)

    def test_state_validation_is_read_only_and_loggers_follow_isolation(self):
        self.assertEqual(runtime_io.checked_isolation_state(self.iso), self.state)
        self.assertFalse(self.iso.parent.exists())
        import auto_router
        import nm_register
        auto_router._db_note("sample", ValueError("auto"))
        nm_register._db_note("sample", ValueError("coord"))
        log = (self.state / self.name).read_text(encoding="utf-8")
        self.assertIn(" [auto_router:sample] ValueError: auto\n", log)
        self.assertIn(" [nm_register:sample] ValueError: coord\n", log)
        self.assertFalse(self.iso.exists())
        self.assertFalse(self.vault.exists())

    def test_failed_isolation_never_falls_back_to_source(self):
        for item in ("true", "relative/file", str(self.root / "../other"), str(self.root), str(self.state)):
            with self.subTest(item=Path(item).name):
                os.environ["AUTO_SKILLS_DB_ISOLATE"] = item
                with self.assertRaises((ValueError, OSError)):
                    runtime_io.checked_isolation_state(Path(item))
                self.refused()
        self.iso.parent.mkdir()
        self.state.write_bytes(b"preserve")
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(self.iso)
        self.refused()
        self.assertEqual(self.state.read_bytes(), b"preserve")
        self.assertFalse(self.vault.exists())

    def test_isolated_parent_and_state_cannot_redirect_errors(self):
        external = self.root / "outside"
        external.mkdir()
        self.link(self.iso.parent, external)
        with self.assertRaises(OSError):
            runtime_io.checked_isolation_state(self.iso)
        self.refused()
        self.refused(lambda: self.state)
        local = self.root / "new"
        local.mkdir()
        self.link(local / "state", external)
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(local / "file.sqlite")
        self.refused()
        self.refused(lambda: local / "state")
        self.assertEqual(list(external.iterdir()), [])
        self.assertFalse(self.vault.exists())

    def test_only_verified_snapshot_writes_to_shared_log(self):
        os.environ.pop("AUTO_SKILLS_DB_ISOLATE")
        self.vault.mkdir()
        snapshot = self.source / ".dist/snapshot"
        snapshot.mkdir(parents=True)
        with patch.object(runtime_io, "_RUNTIME_ROOT", snapshot):
            self.refused()
            self.assertFalse((snapshot / ".evolution").exists())
            self.link(snapshot / ".evolution", self.vault)
            self.refused()
            self.assertEqual(list(self.vault.iterdir()), [])
            (self.source / "SKILL.md").write_text("# Test\n", encoding="utf-8")
            runtime_io.log_db_error("test", RuntimeError("safe"))
        log = self.vault / self.name
        self.assertTrue(log.read_text(encoding="utf-8").endswith(" [test] RuntimeError: safe\n"))
        before = log.read_bytes()
        fake = self.root / "unverified"
        fake.mkdir()
        self.link(fake / ".evolution", self.vault)
        with patch.object(runtime_io, "_RUNTIME_ROOT", fake):
            self.refused()
        self.assertEqual(log.read_bytes(), before)

    def test_hard_linked_database_or_log_is_left_untouched(self):
        self.state.mkdir(parents=True)
        victim = self.root / "other"
        victim.write_bytes(b"keep")
        for path in (self.iso, self.state / self.name):
            try:
                os.link(victim, path)
            except OSError:
                self.skipTest("文件系统不支持硬链接")
            self.refused()
            self.assertEqual(victim.read_bytes(), b"keep")
            path.unlink()
        self.assertFalse(self.vault.exists())

    def test_linked_log_does_not_append_or_create_a_target(self):
        self.state.mkdir(parents=True)
        victim = self.root / "other"
        try:
            (self.state / self.name).symlink_to(victim)
        except (OSError, NotImplementedError):
            self.skipTest("文件系统不支持文件符号链接")
        self.refused()
        self.assertFalse(victim.exists())
        victim.write_bytes(b"keep")
        self.refused()
        self.assertEqual(victim.read_bytes(), b"keep")

    def test_ordinary_error_append_is_serialized_and_directory_failure_is_secondary(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as workers:
            list(workers.map(lambda i: runtime_io.log_db_error("test", ValueError(str(i))), range(30)))
        rows = (self.state / self.name).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 30)
        self.assertEqual({row.split(" [test] ValueError: ")[1] for row in rows}, {str(i) for i in range(30)})
        refused = Mock(side_effect=OSError("hidden-site"))
        self.refused(refused)
        refused.assert_called_once_with()
        with patch.object(sys, "stderr", None):
            runtime_io.log_db_error("test", ValueError("example"), refused)


class UsageRoots(unittest.TestCase):
    def setUp(self):
        import skill_usage
        self.usage = skill_usage
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(os.environ))
        for key in ("AUTO_SKILLS_STATS_DIR", "AUTO_SKILLS_DB_ISOLATE", "AUTO_SKILLS_JOURNAL_DIR",
                    "AUTO_SKILLS_REGISTRY_DIR"):
            os.environ.pop(key, None)
        self.vault = self.root / "source/.evolution"
        self.vault.mkdir(parents=True)
        self.stack.enter_context(patch.object(self.usage, "EVOLUTION_DIR", self.vault))

    def link(self, link, target):
        from _test_isolation import make_directory_link, remove_directory_link
        if not make_directory_link(link, target):
            self.skipTest("当前文件系统不支持目录链接")
        self.stack.callback(remove_directory_link, link)

    def refused(self):
        self.assertFalse(self.usage.record_invocation(["sample"]))
        rep = self.usage.report()
        self.assertTrue(rep["read_error"])
        self.assertEqual(rep["total_routes"], 0)
        self.assertEqual(rep["total_skill_calls"], 0)

    def test_fresh_root_does_not_import_sync_or_wizard(self):
        fresh = self.root / "fresh/.evolution"
        with patch.object(self.usage, "EVOLUTION_DIR", fresh), \
                patch.dict(sys.modules, {"wizard_setup": None, "private_sync_policy": None}):
            report = self.usage.report()
            self.assertEqual(report["total_routes"], 0)
            self.assertNotIn("read_error", report)
            self.assertFalse(fresh.parent.exists())
            self.assertTrue(self.usage.record_invocation(["fixture"]))
            self.assertEqual(self.usage.report()["total_routes"], 1)

    def test_stats_child_directory_link_cannot_redirect_to_the_user_ledger(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.link(self.vault / "stats", outside)
        self.refused()
        self.assertEqual(list(outside.iterdir()), [])
        # 显式指定目录仍然有效，不受损坏的默认目录干扰。
        os.environ["AUTO_SKILLS_STATS_DIR"] = str(outside)
        self.assertTrue(self.usage.record_invocation(["sample"]))
        self.assertEqual(self.usage.report()["total_routes"], 1)

    def test_only_verified_shared_snapshot_can_use_linked_vault(self):
        (self.vault.parent / "SKILL.md").write_text("# source\n", encoding="utf-8")
        snapshot = self.vault.parent / ".dist/snapshot"
        snapshot.mkdir(parents=True)
        forged = self.root / "unverified/.evolution"
        forged.parent.mkdir()
        self.link(forged, self.vault)
        with patch.object(self.usage, "EVOLUTION_DIR", forged):
            self.refused()
        shared = snapshot / ".evolution"
        with patch.object(self.usage, "EVOLUTION_DIR", shared):
            self.refused()
            self.assertFalse(shared.exists())
            self.assertEqual(list(self.vault.iterdir()), [])
            self.link(shared, self.vault)
            self.assertTrue(self.usage.record_invocation(["sample"]))
            self.assertEqual(self.usage.report()["total_routes"], 1)
        self.assertEqual(self.usage.report()["total_routes"], 1)

    def test_invalid_database_parent_is_not_a_statistics_location(self):
        external = self.root / "foreign"
        external.mkdir()
        redir = self.root / "database-parent"
        self.link(redir, external)
        os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(redir / "isolated.sqlite")
        self.refused()
        self.assertEqual(list(external.iterdir()), [])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_read_write_refuse_linked_stats_file(self):
        path = self.usage.stats_file()
        path.parent.mkdir()
        external = self.root / "external.jsonl"
        external.write_bytes(b'{"skills":["external"]}\n')
        try:
            os.link(external, path)
        except OSError:
            self.skipTest("当前文件系统不支持硬链接")
        self.refused()
        self.assertEqual(external.read_bytes(), b'{"skills":["external"]}\n')


class ExclusivePublication(unittest.TestCase):
    def test_actual_platform_never_replaces_an_existing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            first, second, target = [Path(folder) / name for name in ("候选1", "候选2", "正式 文档")]
            first.write_bytes(b"complete")
            second.write_bytes(b"later")
            runtime_io.publish_new_file(first, target)
            self.assertFalse(first.exists())
            self.assertEqual(target.read_bytes(), b"complete")
            self.assertEqual(target.stat().st_nlink, 1)
            with self.assertRaises(FileExistsError):
                runtime_io.publish_new_file(second, target)
            self.assertEqual(second.read_bytes(), b"later")
            self.assertEqual(target.read_bytes(), b"complete")

    def test_unavailable_native_rename_falls_back_to_exclusive_link(self):
        import ctypes
        import errno

        with tempfile.TemporaryDirectory() as folder:
            src, dst = Path(folder) / "one", Path(folder) / "two"
            for number in (None, errno.ENOSYS, errno.EINVAL):
                src.write_bytes(b"complete")
                move = None if number is None else Mock(return_value=-1)
                with self.subTest(number=number), patch.object(os, "name", "posix"), \
                        patch.object(sys, "platform", "linux"), \
                        patch.object(runtime_io, "_exclusive_rename", return_value=move), \
                        patch.object(ctypes, "get_errno", return_value=number):
                    runtime_io.publish_new_file(src, dst)
                    with self.assertRaises(FileExistsError):
                        collision = str(src)
                        with open(collision, "xb") as stream:
                            stream.write(b"later")
                        runtime_io.publish_new_file(collision, dst)
                self.assertEqual(src.read_bytes(), b"later")
                self.assertEqual(dst.read_bytes(), b"complete")
                self.assertEqual(dst.stat().st_nlink, 1)
                src.unlink()
                dst.unlink()

    def test_native_collision_or_permission_denial_never_attempts_a_second_publication(self):
        import ctypes
        import errno

        for platform, flags in (("linux", (-100, b"from", -100, b"to", 1)),
                                ("darwin", (b"from", b"to", 4))):
            for value, failure in ((errno.EEXIST, FileExistsError), (errno.EACCES, PermissionError)):
                call = Mock(return_value=-1)
                with self.subTest(platform=platform, value=value), patch.object(os, "name", "posix"), \
                        patch.object(sys, "platform", platform), patch.object(os, "link") as link, \
                        patch.object(ctypes, "get_errno", return_value=value), \
                        patch.object(runtime_io, "_exclusive_rename", return_value=call):
                    with self.assertRaises(failure):
                        runtime_io.publish_new_file("from", "to")
                    call.assert_called_once_with(*flags)
                    link.assert_not_called()
                    with self.assertRaises(ValueError):
                        runtime_io.publish_new_file("from\0part", "to")
                    self.assertEqual(call.call_count, 1)


class ConcurrentAppends(unittest.TestCase):
    """实际开独立解释器，检查锁的生命周期和追加记录的完整性。"""

    def child(self, path, body, *args):
        return [sys.executable, "-B", "-c",
                "import os, sys, time\nfrom pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from runtime_io import file_lock, append_jsonl\n"
                "path = Path(sys.argv[2])\n" + body,
                str(ROOT / "scripts"), str(path), *map(str, args)]

    def test_three_writers_keep_every_record(self):
        from concurrent.futures import ThreadPoolExecutor

        code = """
worker = int(sys.argv[3])
path.with_suffix(f".{worker}.ready").touch()
deadline = time.monotonic() + 20
while len(list(path.parent.glob("*.ready"))) < 3:
    if time.monotonic() >= deadline:
        raise TimeoutError("并发写测试等待超时")
    time.sleep(0.01)
for i in range(96):
    if not append_jsonl(path, {"worker": worker, "i": i, "text": "短行" if i%2 else "测试"*1500}):
        raise OSError("写入失败")
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with ThreadPoolExecutor(max_workers=3) as pool:
                tasks = [pool.submit(subprocess.run, self.child(path, code, worker),
                                     capture_output=True, timeout=60) for worker in range(3)]
                for task in tasks:
                    proc = task.result()
                    self.assertEqual(proc.returncode, 0, proc.stderr[-240:])
            rows = [json.loads(line) for line in path.read_bytes().splitlines()]
            self.assertEqual(len(rows), 3 * 96)
            self.assertEqual({(r["worker"], r["i"]) for r in rows},
                             {(w, i) for w in range(3) for i in range(96)})
            self.assertTrue(all(r["text"] == ("短行" if r["i"] % 2 else "测试" * 1500) for r in rows))

    def test_first_writer_reentry_after_parent_appears(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "新目录" / "state" / "db_health.json"
            resolve = os.path.realpath

            def racing_parent(name, *args, **kwargs):
                # Windows may retain an extended prefix while another client
                # is creating the last path components.
                if Path(name) == path.parent and not path.parent.exists():
                    path.parent.mkdir(parents=True)
                    return str(path.parent) + ".unresolved"
                return resolve(name, *args, **kwargs)

            with patch.object(os.path, "realpath", side_effect=racing_parent), \
                    patch.object(runtime_io, "_open_guard", wraps=runtime_io._open_guard) as opened:
                with runtime_io.file_lock(path, timeout=0):
                    with runtime_io.file_lock(path, timeout=0):
                        with runtime_io.file_lock(path, timeout=0, existing_only=True) as held:
                            self.assertTrue(held)
                opened.assert_called_once()

    def test_same_guard_under_two_path_spellings_keeps_its_access_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "db_health.json"
            second = Path(tmp) / "another" / path.name
            with runtime_io.file_lock(path, timeout=0):
                with runtime_io.file_lock(second, timeout=0):
                    self.assertTrue((second.parent / ".db_health.json.autoskills.guard").exists())
                with patch.object(os.path, "realpath", return_value=str(path.parent) + ".alias"):
                    with runtime_io.file_lock(path, timeout=0):
                        pass
            with runtime_io.file_lock(path, existing_only=True, timeout=0):
                with patch.object(os.path, "realpath", return_value=str(path.parent) + ".alias"):
                    with self.assertRaisesRegex(OSError, "升级"):
                        with runtime_io.file_lock(path, timeout=0):
                            self.fail("alias cannot upgrade an existing reader")
            if os.name == "nt":
                extended = Path("\\\\?\\" + str(path))
                with runtime_io.file_lock(path, timeout=0):
                    with runtime_io.file_lock(extended, timeout=0, existing_only=True) as held:
                        self.assertTrue(held)

    def test_reentry_timeout_replace_and_crash(self):
        from concurrent.futures import ThreadPoolExecutor
        probe = """
try:
    with file_lock(path, timeout=0.05):
        print("available")
except TimeoutError:
    print("busy")
"""

        def contender(data):
            with runtime_io.file_lock(data, timeout=0.05):
                return "available"

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "events.jsonl"
            guard = path.with_name(".events.jsonl.autoskills.guard")
            with self.assertRaisesRegex(RuntimeError, "intentional"):
                with runtime_io.file_lock(path, timeout=0):
                    self.assertTrue(guard.is_file())
                    with runtime_io.file_lock(str(path), timeout=0):
                        self.assertTrue(runtime_io.append_jsonl(path, {"n": 1}))
                    other = path.with_suffix(".next")
                    other.write_text('{"n":2}\n', encoding="utf-8")
                    os.replace(other, path)
                    reached = subprocess.run(self.child(path, probe), capture_output=True, timeout=10)
                    self.assertEqual(reached.stdout.strip(), b"busy", reached.stderr[-240:])
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        with self.assertRaises(TimeoutError):
                            pool.submit(contender, path).result(timeout=5)
                        self.assertEqual(pool.submit(contender, other).result(timeout=5), "available")
                    self.assertTrue(guard.is_file())
                    raise RuntimeError("intentional")
            died = subprocess.run(self.child(path, "with file_lock(path, timeout=2):\n    os._exit(9)"),
                                  capture_output=True, timeout=10)
            self.assertEqual(died.returncode, 9, died.stderr[-240:])
            with runtime_io.file_lock(path, timeout=2):
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"n": 2})
            self.assertEqual(guard.stat().st_size, 0)

    def test_existing_only_never_initializes_a_guard_or_its_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in (root / "missing/index.db", root / "index.db"):
                with patch.object(Path, "mkdir", side_effect=AssertionError("unexpected mkdir")), \
                        patch.object(os, "open", side_effect=AssertionError("unexpected open")), \
                        runtime_io.file_lock(path, timeout=0, existing_only=True) as held:
                    self.assertIs(held, False)
            self.assertEqual(list(root.iterdir()), [])

    def test_read_only_guard_reentry_and_upgrade_refusal(self):
        import stat
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.db"
            guard = path.with_name(".index.db.autoskills.guard")
            with runtime_io.file_lock(path) as writer:
                self.assertIsNone(writer)
                with runtime_io.file_lock(str(path), timeout=0, existing_only=True) as nested:
                    self.assertIs(nested, True)
            guard.chmod(stat.S_IREAD)
            try:
                original = guard.stat()
                with patch.object(Path, "mkdir", side_effect=AssertionError("unexpected mkdir")), \
                        patch.object(os, "open", wraps=os.open) as opening, \
                        runtime_io.file_lock(path, existing_only=True) as held:
                    self.assertIs(held, True)
                    with runtime_io.file_lock(str(path), timeout=0, existing_only=True) as nested:
                        self.assertIs(nested, True)
                    with self.assertRaisesRegex(OSError, "升级"):
                        with runtime_io.file_lock(path, timeout=0):
                            self.fail("不能在读锁内升级写锁")
                    self.assertFalse(runtime_io.append_jsonl(path, {"test": True}))
                    opening.assert_called_once()
                    mask = os.O_WRONLY | os.O_RDWR | os.O_TRUNC | os.O_CREAT
                    self.assertEqual(opening.call_args.args[1] & mask, 0)
                self.assertEqual(guard.stat().st_mtime_ns, original.st_mtime_ns)
                self.assertEqual(guard.stat().st_size, 0)
                self.assertFalse(path.exists())
            finally:
                guard.chmod(stat.S_IREAD | stat.S_IWRITE)
            with runtime_io.file_lock(path, timeout=0):
                self.assertTrue(guard.exists())

    def test_read_only_guard_replacement_does_not_look_like_a_cold_install(self):
        real_open = os.open
        for replace in (True, False):
            with self.subTest(replace=replace), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "index.db"
                guard = path.with_name(".index.db.autoskills.guard")
                guard.touch()
                other = Path(tmp) / "other"
                other.write_bytes(b"intact")

                def swap(name, flags):
                    if replace:
                        os.replace(other, guard)
                    else:
                        guard.unlink()
                    return real_open(name, flags)

                with patch.object(os, "open", side_effect=swap), self.assertRaises(OSError):
                    with runtime_io.file_lock(path, existing_only=True):
                        self.fail("等待期间被替换的守卫不得按缺失或已取得处理")
                self.assertEqual((guard if replace else other).read_bytes(), b"intact")
                self.assertFalse(path.exists())

    def test_independent_readers_wait_for_writers_and_exclude_writers(self):
        from concurrent.futures import ThreadPoolExecutor
        import time

        probe = """
try:
    with file_lock(path, timeout=0.05, existing_only=sys.argv[3] == "read") as held:
        print(held)
except TimeoutError:
    print("busy")
"""
        waiter = """
try:
    with file_lock(path, timeout=0.05, existing_only=True):
        raise AssertionError("expected contention")
except TimeoutError:
    path.with_suffix(".ready").touch()
with file_lock(path, timeout=8, existing_only=True) as held:
    print(held)
"""
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=1) as pool:
            path = Path(tmp) / "index.db"
            with runtime_io.file_lock(path):
                pending = pool.submit(subprocess.run, self.child(path, waiter), capture_output=True, timeout=20)
                deadline = time.monotonic() + 10
                ready = path.with_suffix(".ready")
                while not ready.exists() and not pending.done() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ready.is_file())
            done = pending.result(timeout=15)
            self.assertEqual(done.stdout.strip(), b"True", done.stderr[-240:])
            with runtime_io.file_lock(path, existing_only=True) as held:
                self.assertIs(held, True)
                for operation in ("read", "write"):
                    done = subprocess.run(self.child(path, probe, operation), capture_output=True, timeout=10)
                    self.assertEqual(done.returncode, 0, done.stderr[-240:])
                    if operation == "write":
                        self.assertEqual(done.stdout.strip(), b"busy")
                    elif os.name == "nt":
                        # Windows 的运行库可以串行处理只读锁。
                        self.assertIn(done.stdout.strip(), (b"True", b"busy"))
                    else:
                        self.assertEqual(done.stdout.strip(), b"True")

                def contend():
                    with runtime_io.file_lock(path, timeout=0.03):
                        return True

                self.assertIsInstance(pool.submit(contend).exception(timeout=5), TimeoutError)
            with runtime_io.file_lock(path, timeout=0):
                self.assertFalse(path.exists())

    def test_guard_rejects_hard_links_without_modifying_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            guard = path.with_name(".events.jsonl.autoskills.guard")
            other = Path(tmp) / "other"
            other.touch()
            try:
                os.link(other, guard)
            except OSError:
                self.skipTest("当前文件系统不允许创建硬链接")
            for existing_only in (True, False):
                with self.assertRaises(OSError):
                    with runtime_io.file_lock(path, existing_only=existing_only):
                        self.fail("硬链接不能用作文件守卫")
            self.assertFalse(path.exists())
            self.assertTrue(guard.samefile(other))

    def test_dangling_guard_never_creates_a_link_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            guard = path.with_name(".events.jsonl.autoskills.guard")
            target = Path(tmp) / "not-a-guard"
            try:
                guard.symlink_to(target)
            except OSError:
                self.skipTest("当前环境不允许创建符号链接")
            with self.assertRaises(OSError):
                with runtime_io.file_lock(path, existing_only=True):
                    self.fail("悬空链接不能视作缺失守卫")
            self.assertFalse(runtime_io.append_jsonl(path, {"record": True}))
            self.assertFalse(path.exists())
            self.assertFalse(target.exists())
            self.assertTrue(guard.is_symlink())

    def test_invalid_timeout_and_non_encodable_text_cannot_create_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "events.jsonl"
            for seconds in (-1, float("inf"), float("nan")):
                with self.subTest(timeout=seconds), self.assertRaises(ValueError):
                    with runtime_io.file_lock(path, timeout=seconds):
                        self.fail("无效超时不该拿到锁")
            self.assertFalse(runtime_io.append_jsonl(path, {"bad": "\ud800"}))
            for value in (float("nan"), float("inf"), -float("inf")):
                self.assertFalse(runtime_io.append_jsonl(path, {"nested": [value]}))
            self.assertFalse(path.parent.exists())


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


class ReadOnlyDelegates(unittest.TestCase):
    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        self.root = Path(self.contexts.enter_context(tempfile.TemporaryDirectory()))
        self.db_path = self.root / "隔离 #.sqlite"
        self.contexts.enter_context(patch.dict(os.environ, AUTO_SKILLS_DB_ISOLATE=str(self.db_path),
                                     AUTO_SKILLS_SYNC_DISABLE="1"))

    def test_tool_list_uses_existing_or_in_memory_registry(self):
        import tool_onboarder as tools
        public, custom = self.root / "tools", self.root / ".evolution/custom_skills"
        metadata = public / "demo" / "SKILL.md"
        metadata.parent.mkdir(parents=True)
        metadata.write_text("---\nname: demo\ndescription: example\nx-category: verify\n---\n",
                            encoding="utf-8")
        pub_index, priv_index = public / "registry.json", custom / "registry.json"
        self.contexts.enter_context(patch.multiple(tools, SKILL_ROOT=self.root, PUBLIC_TOOLS_DIR=public,
                                         CUSTOM_SKILLS_DIR=custom, PUBLIC_REGISTRY_FILE=pub_index,
                                         CUSTOM_REGISTRY_FILE=priv_index))
        with patch.object(tools, "scan_and_refresh_all") as refresh:
            for i in range(2):
                with patch.object(sys, "argv", ["tool_onboarder.py", "--list"]), \
                        redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as raised:
                    tools.main()
                self.assertEqual(raised.exception.code, 0)
                report = json.loads(out.getvalue())
                self.assertEqual(report["custom_private_skills"], {})
                self.assertFalse(custom.exists())
                if i == 0:
                    self.assertFalse(pub_index.exists())
                    self.assertEqual(report["public_tools"]["demo"]["category"], "verify")
                    pub_index.write_text('{"tools":{"kept":{"name":"registered"}}}', encoding="utf-8")
                else:
                    self.assertEqual(report["public_tools"], {"kept": {"name": "registered"}})
            refresh.assert_not_called()
        pub_index.write_text("private-marker", encoding="utf-8")
        with patch.object(sys, "argv", ["tool_onboarder.py", "--list"]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                self.assertRaises(SystemExit) as raised:
            tools.main()
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn("private-marker", err.getvalue())
        self.assertEqual(pub_index.read_text(encoding="utf-8"), "private-marker")

    def test_dry_run_never_falls_through_to_default_scan(self):
        import tool_onboarder as tools
        for opts in (["--dry-run"], ["--dry-run", "--scan"]):
            with self.subTest(opts=opts), patch.object(sys, "argv", ["tool_onboarder.py", *opts]), \
                    patch.object(tools, "scan_and_refresh_all") as scan, redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as raised:
                tools.main()
            self.assertEqual(raised.exception.code, 2)
            scan.assert_not_called()

    def test_experience_uses_read_only_sqlite_and_both_query_dialects(self):
        import sqlite3
        from contextlib import closing
        import experience_mining as experience
        with closing(sqlite3.connect(self.db_path)) as seed:
            seed.executescript("""
CREATE TABLE tool_execution_traces (
    id INTEGER, trace_id TEXT, task_id TEXT, user_query TEXT, stage TEXT, skill_name TEXT,
    tool_name TEXT, output_summary TEXT, status TEXT, lessons_learned TEXT, created_at TEXT, duration_ms INT);
INSERT INTO tool_execution_traces VALUES
    (1, 't1', '', '早期数据', 'before', 'demo', 'old-tool', '', 'SUCCESS', '', '2001-01-01', 20),
    (2, 't2', '', '工单测试', 'check', 'demo', 'new-tool', '', 'SUCCESS', '', CURRENT_TIMESTAMP, 40);
""")
        db = Mock()
        db.is_db_enabled.return_value = True
        db._probe_sqlite_path.return_value = self.db_path
        opened = []

        def connect(*, read_only):
            self.assertTrue(read_only)
            conn = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True)
            opened.append(conn)
            return conn

        before = self.db_path.read_bytes()
        db._get_db_connection_raw.side_effect = connect
        with patch.object(experience, "db_sync", db), redirect_stdout(io.StringIO()) as out:
            rows = experience.search_experience_by_query("工单")
            self.assertEqual([r["trace_id"] for r in rows], ["t2"])
            experience.print_top_tools_stats()
        self.assertIn("new-tool", out.getvalue())
        self.assertNotIn("old-tool", out.getvalue())
        self.assertEqual(self.db_path.read_bytes(), before)
        self.assertEqual(len(opened), 2)
        for conn in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        db.get_db_connection.assert_not_called()
        db._probe_sqlite_path.return_value = None
        conn = Mock()
        cur = conn.cursor.return_value
        cur.fetchall.return_value = []
        db._get_db_connection_raw = Mock(return_value=conn)
        with patch.object(experience, "db_sync", db), redirect_stdout(io.StringIO()):
            experience.print_top_tools_stats(days=14)
        db._get_db_connection_raw.assert_called_once_with(read_only=True)
        sql, params = cur.execute.call_args.args
        self.assertIn("DATE_SUB(NOW(), INTERVAL %s DAY)", sql)
        self.assertEqual(params, (14,))
        cur.close.assert_called_once()
        conn.close.assert_called_once()

    def test_experience_missing_or_failed_database_has_no_write_fallback(self):
        import experience_mining as experience
        db = Mock()
        db._probe_sqlite_path.return_value = self.db_path
        db.is_db_enabled.return_value = True
        with patch.object(experience, "db_sync", db), redirect_stderr(io.StringIO()):
            self.assertEqual(experience.search_experience_by_query("missing"), [])
        db._get_db_connection_raw.assert_not_called()
        self.assertFalse(self.db_path.exists())
        db._probe_sqlite_path.return_value = None
        conn = db._get_db_connection_raw.return_value
        conn.cursor.return_value.execute.side_effect = OSError("private-marker")
        with patch.object(experience, "db_sync", db), \
                patch.object(sys, "argv", ["experience_mining.py", "--top-tools"]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(experience.main(), 1)
        self.assertIn("OSError", err.getvalue())
        self.assertNotIn("private-marker", out.getvalue() + err.getvalue())
        conn.close.assert_called_once()
        conn.cursor.return_value.close.assert_called_once()
        db.get_db_connection.assert_not_called()


class RouterCLI(unittest.TestCase):
    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.contexts.enter_context(patch.dict(os.environ, AUTO_SKILLS_STATS_DIR=tmp.name,
                                     AUTO_SKILLS_DB_ISOLATE=str(Path(tmp.name) / "test.sqlite"),
                                     AUTO_SKILLS_SYNC_DISABLE="1", AUTO_SKILLS_NOTICE_DISABLE="1"))
        self.contexts.enter_context(patch.object(cm, "is_configured", return_value=True))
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

    def test_literal_route_tail_cannot_dispatch_subcommands_or_change_options(self):
        cases = (
            (["--dry-run", "--", "--deploy"], "--deploy", "auto"),
            (["--dry-run", "--", "--help"], "--help", "auto"),
            (["--dry-run", "--", "--version"], "--version", "auto"),
            (["--dry-run", "--", "--list"], "--list", "auto"),
            (["--dry-run", "--", "route", "-m", "fast"], "route -m fast", "auto"),
            (["--dry-run", "--", "--", "--"], "-- --", "auto"),
            (["route", "-m", "fast", "--dry-run", "--", "--mode=full"], "--mode=full", "fast"),
            (["--dry-run", "route", "说明", "--", "--", "-x"], "说明 -- -x", "auto"),
            (["--", "--list"], "--list", "auto"),
            (["--", "setup", "--deploy"], "setup --deploy", "auto"),
            (["--", "claim", "--task-id", "sample"], "claim --task-id sample", "auto"),
            (["route", "--mode", "full", "--", "--dry-run"], "--dry-run", "full"),
        )
        for args, query, mode in cases:
            dry = "--dry-run" in args[:args.index("--")]
            with self.subTest(args=args), patch.object(sys, "argv", ["router", *args]), \
                    patch.object(self.router, "_ensure_setup", return_value=None) as setup, \
                    patch.object(self.router, "_subcommand", side_effect=AssertionError("subcommand")), \
                    patch.object(self.router, "cmd_list", side_effect=AssertionError("listing")), \
                    patch.object(self.router, "_dispatch_route", return_value=0) as run, \
                    patch.object(self.router, "_preview_route", return_value=0) as preview, \
                    self.assertRaises(SystemExit) as stopped:
                self.router.main()
            self.assertEqual(stopped.exception.code, 0)
            self.assertTrue(self.router._json_output(args))
            (preview if dry else run).assert_called_once_with(query, mode)
            (run if dry else preview).assert_not_called()
            self.assertEqual(setup.call_count, int(not dry))

    def test_delegate_receives_original_separator_and_tail(self):
        calls = []
        args = ["--json", "--", "--help", "--dry-run"]
        usage = Mock()
        usage.main.side_effect = lambda: calls.append(sys.argv[1:]) or 3
        with patch.dict(sys.modules, {"skill_usage": usage}), patch.object(sys, "argv", ["router", "usage", *args]):
            self.assertEqual(self.router.main(), 3)
        self.assertEqual(calls, [args])

    def test_delegate_failure_only_exposes_a_type_and_module_on_stderr(self):
        for fail_import in (False, True):
            target = Mock()
            failure = OSError("sensitive-marker")
            target.main.side_effect = failure
            with self.subTest(fail_import=fail_import), \
                    patch.object(self.router, "_sibling", return_value=target,
                                 side_effect=failure if fail_import else None), \
                    patch.object(sys, "argv", ["router", "usage", "--json"]), \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as stopped:
                self.router.main()
            self.assertEqual(stopped.exception.code, 1)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("skill_usage", err.getvalue())
            self.assertIn("OSError", err.getvalue())
            self.assertNotIn("sensitive-marker", err.getvalue())

    def test_trace_failure_keeps_structured_exit_without_echoing_details(self):
        db = Mock()
        failure = PermissionError("private-marker")
        db.record_tool_trace_db.side_effect = failure
        with patch.object(self.router, "_sibling", return_value=db), \
                patch.object(self.router, "_db_note") as diagnostic, \
                patch.object(cm, "setup_status", return_value=(True, None)), \
                patch.object(sys, "argv", ["router", "trace", "sample", "--query", "private-marker"]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.router.main(), 3)
        self.assertNotIn("private-marker", out.getvalue() + err.getvalue())
        report = json.loads(out.getvalue())
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "PermissionError")
        self.assertEqual(report["error_code"], "TRACE_FAILED")
        self.assertIn("db --status", report["recovery_hint"])
        diagnostic.assert_called_once_with("cmd_trace", failure)

    def test_coordination_only_falls_back_before_dispatch_and_for_missing_entry(self):
        from types import SimpleNamespace
        legacy = Mock()
        legacy.main.return_value = 4
        primary = Mock()
        old = {"tools.nm_skills.scripts": SimpleNamespace(nm_register=legacy)}
        for package, name in (("", "nm_register"), ("scripts", "scripts.nm_register")):
            missing = ModuleNotFoundError("private-marker", name=name)
            with patch.dict(sys.modules, old), patch.object(self.router, "__package__", package), \
                    patch.object(self.router, "_sibling", side_effect=missing):
                self.assertEqual(self.router._subcommand("claim"), 4)
        self.assertEqual(legacy.main.call_count, 2)
        legacy.reset_mock()
        for during_import, error in ((True, ModuleNotFoundError("private-marker", name="other_module")),
                                     (False, ImportError("private-marker")), (False, RuntimeError("private-marker"))):
            primary.reset_mock()
            primary.main.side_effect = error
            with self.subTest(phase=during_import, failure=type(error).__name__), \
                    patch.dict(sys.modules, old), patch.object(self.router, "_sibling", return_value=primary,
                                                              side_effect=error if during_import else None), \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as stopped:
                self.router._subcommand("claim")
            self.assertEqual(stopped.exception.code, 1)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("nm_register", err.getvalue())
            self.assertIn(type(error).__name__, err.getvalue())
            self.assertNotIn("private-marker", err.getvalue())
            self.assertEqual(primary.main.call_count, 0 if during_import else 1)
            legacy.main.assert_not_called()

    def test_both_connect_aliases_validate_config_before_deploy_or_cleanup(self):
        for command in ("agent-sync", "connect-agents"):
            wizard = Mock(CONNECT_FAILURES=[], PURGE_FAILURES=[])
            wizard._preflight_setup.return_value = None
            with self.subTest(command=command), patch.object(self.router, "_sibling", return_value=wizard), \
                    patch.object(cm, "setup_status", return_value=(True, None)), \
                    patch.object(self.router, "_deployment_source_issue", return_value=None), \
                    patch.object(sys, "argv", ["router", command]), self.assertRaises(SystemExit) as stopped:
                self.router.main()
            self.assertEqual(stopped.exception.code, 1)
            wizard._use_source_config.assert_called_once()
            wizard._preflight_setup.assert_called_once_with()
            wizard.connect_agents.assert_not_called()
            wizard.purge_deployed_secrets.assert_not_called()

    def test_agent_connection_error_and_summary_are_safe(self):
        for unexpected in (False, True):
            wizard = Mock(CONNECT_FAILURES=[], PURGE_FAILURES=[])
            wizard.connect_agents.side_effect = (RuntimeError("private-marker") if unexpected
                                                 else lambda: wizard.CONNECT_FAILURES.append("private-marker"))
            wizard.purge_deployed_secrets.side_effect = lambda: wizard.PURGE_FAILURES.append("private-marker")
            with self.subTest(unexpected=unexpected), patch.object(self.router, "_sibling", return_value=wizard), \
                    patch.object(cm, "setup_status", return_value=(True, None)), \
                    patch.object(self.router, "_deployment_source_issue", return_value=None), \
                    patch.object(sys, "argv", ["router", "agent-sync"]), \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as stopped:
                self.router.main()
            self.assertEqual(stopped.exception.code, 1)
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn("private-marker", err.getvalue())
            if unexpected:
                self.assertIn("RuntimeError", err.getvalue())
            else:
                wizard.purge_deployed_secrets.assert_called_once()
                self.assertIn("1 项连接或旧副本清理问题", err.getvalue())
                self.assertIn("1 处历史凭据", err.getvalue())

    def test_knowledge_error_preserves_json_channel(self):
        kb = Mock()
        kb.main.side_effect = RuntimeError("private-marker")
        with patch.object(self.router, "_sibling", return_value=kb), \
                patch.object(sys, "argv", ["router", "kb", "audit", "--json"]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.router.main(), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("RuntimeError", err.getvalue())
        self.assertNotIn("private-marker", err.getvalue())
        kb.main.assert_called_once_with(read_only=True)

    def test_knowledge_commands_are_read_only(self):
        for alias in ("kb", "knowledge"):
            for command in ("list", "status", "files", "search", "review", "audit", "vector-status",
                            "--help", None):
                kb = Mock()
                kb.main.return_value = 0
                argv = ["router", alias] + ([command] if command else [])
                if command == "search":
                    argv += ["fixture", "--limit", "2"]
                expected = argv[2:] or ["--help"]
                with self.subTest(alias=alias, command=command), \
                        patch.dict(sys.modules, {"knowledge_base": kb}), \
                        patch.object(self.router, "_ensure_setup") as setup, \
                        patch.object(self.router, "_record_plan") as record, \
                        patch.object(sys, "argv", argv):
                    self.assertEqual(self.router.main(), 0)
                    kb.main.assert_called_once_with(read_only=True)
                    self.assertEqual(argv[1:], expected)
                    setup.assert_not_called()
                    record.assert_not_called()

    def test_knowledge_writes_and_unsupported_modules_are_rejected(self):
        for command in ("add", "use", "remove", "propose", "approve", "reject", "revoke", "other"):
            kb = Mock()
            with self.subTest(command=command), patch.dict(sys.modules, {"knowledge_base": kb}), \
                    patch.object(sys, "argv", ["router", "kb", command, "example"]), \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self.router.main(), 2)
                self.assertIn("knowledge_base.py", err.getvalue())
                self.assertEqual(out.getvalue(), "")
                kb.main.assert_not_called()

        def old_main():
            self.fail("旧接口不支持只读调用，不得执行")

        for mod in (Mock(main=old_main), None):
            with self.subTest(installed=bool(mod)), patch.dict(sys.modules, {"knowledge_base": mod}), \
                    patch.object(sys, "argv", ["router", "knowledge", "status"]), \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self.router.main(), 2)
                self.assertIn("知识库", err.getvalue())
                self.assertEqual(out.getvalue(), "")

    def test_private_sync_queries_never_run_first_setup(self):
        for alias in ("sync-private", "private-sync"):
            for opts in (["--plan"], ["--status"], ["--plan", "--json"], ["--json", "--status"],
                         ["--explain", "notes/demo.md"], ["--json", "--explain", "a b/test.md"],
                         ["--explain=stats/example.jsonl", "--json"]):
                target = Mock()
                target.main.side_effect = lambda: 0 if cm.is_read_only() else 5
                argv = ["router", alias, *opts]
                with self.subTest(alias=alias, opts=opts), \
                        patch.dict(sys.modules, {"sync_evolution": target}), \
                        patch.object(self.router, "_ensure_setup") as setup, \
                        patch.object(sys, "argv", argv):
                    self.assertEqual(self.router.main(), 0)
                    self.assertEqual(argv[1:], opts)
                    target.main.assert_called_once_with()
                    setup.assert_not_called()
                    self.assertFalse(cm.is_read_only())

    def test_only_explicit_query_commands_skip_setup(self):
        self.contexts.enter_context(patch.object(cm, "setup_status", return_value=(True, None)))
        for cmd in (
            ["board"], ["log", "--limit", "2"], ["check-file", "--files", "a.md"], ["whoami"],
            ["usage", "--days", "7"], ["skill-usage", "--json"],
            ["experience", "--top-tools"], ["exp", "debug"],
            ["install-skill", "--list"], ["install-skill", "--status"], ["onboard-skill", "--dry-run", "--remove", "demo"],
            ["install-skill", "--dry-run", "demo"],
            ["journal", "--tail", "4"], ["oplog", "--stats"], ["journal", "--grep=term"],
            ["db"], ["db", "--status", "--strict"], ["database", "--doctor"], ["db", "--test"],
            ["db", "--sync-skills", "--dry-run"], ["database", "--dry-run", "--sync-skills"],
            ["setup", "--check-deploy"], ["wizard", "--status"],
            ["aoci", "status", "--json"], ["cognition", "probe"], ["aoci", "verify"],
        ):
            with self.subTest(args=cmd), patch.object(self.router, "_ensure_setup") as setup, \
                    patch.object(sys, "argv", ["router", *cmd]), \
                    patch.object(self.router, "_subcommand", side_effect=lambda _: cm.is_read_only()):
                self.assertIs(self.router.main(), True)
                setup.assert_not_called()
                self.assertFalse(cm.is_read_only())

        for cmd in (
            ["db", "--status", "--init-db"], ["database", "--flush-spool", "--doctor"],
            ["db", "--sync-skills"], ["db", "--dry-run", "--sync-skills", "--init-db"],
            ["database", "--sync-skills", "--dry-run", "--flush-spool"],
            ["journal", "--note=entry", "--stats"], ["oplog", "--note", "text"],
            ["sync-private", "--pull", "--status"], ["private-sync", "--set-remote=demo", "--plan"],
            ["sync-private", "--explain", "a.md", "--auto"], ["private-sync", "--explain", "--pull"],
            ["aoci", "init", "--root", "status"], ["aoci", "draft", "--output", "status"],
            ["claim", "--task", "status"], ["done", "--changes", "--", "--help"],
            ["install-skill", "--list", "--remove", "demo"], ["onboard-skill", "--scan"],
            ["board", "--refresh"],
        ):
            with self.subTest(args=cmd), patch.object(self.router, "_ensure_setup") as setup, \
                    patch.object(sys, "argv", ["router", *cmd]), \
                    patch.object(self.router, "_subcommand", side_effect=lambda _: cm.is_read_only()):
                self.assertIs(self.router.main(), False)
                setup.assert_not_called()

    def test_failed_wizard_preserves_json_and_prevents_recording(self):
        for outcome in (False, RuntimeError("private-marker"), ImportError("private-marker")):
            wizard = Mock()
            wizard.deployment_source_issue.return_value = None
            wizard.run_auto_setup.side_effect = [outcome]
            stubs = {name: Mock() for name in ("private_repo", "project_registry", "skill_usage")}
            with self.subTest(outcome=type(outcome).__name__), \
                    patch.dict(sys.modules, {**stubs, "wizard_setup": wizard}), \
                    patch.object(cm, "setup_status", return_value=(False, None)), \
                    patch.object(sys, "argv", ["router", "route", "query"]), \
                    patch.object(self.router, "build_smart_plan", return_value={"pipeline": []}) as build, \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised:
                self.router.main()
            self.assertEqual(raised.exception.code, 0)
            plan = json.loads(out.getvalue())
            self.assertTrue(plan["preview"])
            self.assertEqual(plan["warning_code"], "SETUP_FAILED")
            self.assertIn("setup --status", plan["recovery_hint"])
            self.assertNotIn("private-marker", out.getvalue() + err.getvalue())
            build.assert_called_once_with("query", mode="auto", dry_run=True)
            for target in stubs.values():
                self.assertEqual(target.mock_calls, [])

    def test_copy_keeps_local_records_without_setup_or_private_sync(self):
        wizard, usage, registry, notice = Mock(), Mock(), Mock(), Mock()
        wizard.deployment_source_issue.return_value = "DEPLOYED_COPY"
        modules = {"wizard_setup": wizard, "private_repo": notice,
                   "project_registry": registry, "skill_usage": usage}
        plan = {"pipeline": [], "task_tier": "FAST_PATH"}

        def local_plan(query, mode="auto", *, dry_run=False):
            self.assertTrue(cm.is_read_only())
            self.assertFalse(dry_run)
            return plan

        with patch.dict(sys.modules, modules), patch.object(cm, "setup_status", return_value=(True, None)), \
                patch.object(self.router, "_copy_route_issue", return_value=None), \
                patch.object(self.router, "build_smart_plan", side_effect=local_plan), \
                patch.object(sys, "argv", ["router", "route", "query"]), \
                redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as raised:
            self.router.main()
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(json.loads(out.getvalue()), plan)
        wizard.run_auto_setup.assert_not_called()
        notice.notice_if_unconfigured.assert_not_called()
        usage.maybe_auto_sync.assert_not_called()
        registry.hook_route.assert_called_once_with("query", plan, actor="auto_router/auto")
        self.assertFalse(cm.is_read_only())

    def test_unverified_deployment_does_not_start_wizard_or_connect_agents(self):
        for issue in ("INVALID_SNAPSHOT", "SOURCE_UNAVAILABLE"):
            wizard = Mock()
            if issue == "SOURCE_UNAVAILABLE":
                wizard.deployment_source_issue.side_effect = RuntimeError("private-marker")
            else:
                wizard.deployment_source_issue.return_value = issue
            with self.subTest(issue=issue), patch.dict(sys.modules, {"wizard_setup": wizard}), \
                    patch.object(cm, "setup_status", return_value=(True, None)), \
                    patch.object(self.router, "build_smart_plan", return_value={"pipeline": []}) as build, \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                with patch.object(sys, "argv", ["router", "route", "query"]), \
                        self.assertRaises(SystemExit) as raised:
                    self.router.main()
                self.assertEqual(raised.exception.code, 0)
                preview = json.loads(out.getvalue())
                self.assertTrue(preview["preview"])
                self.assertEqual(preview["warning_code"], issue)
                self.assertIn("wizard_setup.py", preview["recovery_hint"])
                build.assert_called_once_with("query", mode="auto", dry_run=True)
                with patch.object(sys, "argv", ["router", "connect-agents"]), \
                        self.assertRaises(SystemExit) as refused:
                    self.router.main()
                self.assertEqual(refused.exception.code, 1)
                self.assertNotIn("private-marker", out.getvalue() + err.getvalue())
                wizard.connect_agents.assert_not_called()
                wizard.run_auto_setup.assert_not_called()

    def test_invalid_config_stops_only_dependent_writes(self):
        for cmd in (["claim", "--task", "demo"], ["done"], ["renew"], ["release"], ["gc"],
                    ["setup", "--auto"], ["wizard", "--always-nm", "true"],
                    ["sync-private", "--pull"], ["private-sync", "--set-remote", ""],
                    ["onboard-skill", "--scan"], ["aoci", "init"], ["journal", "--note", "ok"]):
            with self.subTest(args=cmd), patch.object(self.router, "_ensure_setup") as setup, \
                    patch.object(cm, "setup_status", return_value=(False, "INVALID_OVERRIDE")), \
                    patch.object(sys, "argv", ["router", *cmd]), \
                    patch.object(self.router, "_subcommand", return_value=4) as dispatch:
                self.assertEqual(self.router.main(), 4)
                dispatch.assert_called_once_with(cmd[0])
                setup.assert_not_called()
        for cmd in (["db", "--init-db"], ["database", "--cleanup-traces"], ["connect-agents"],
                    ["agent-sync"], ["trace", "demo"]):
            with self.subTest(args=cmd), patch.object(self.router, "_ensure_setup") as setup, \
                    patch.object(cm, "setup_status", return_value=(False, "INVALID_OVERRIDE")), \
                    patch.object(sys, "argv", ["router", *cmd]), \
                    patch.object(self.router, "_subcommand") as dispatch, \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                rc = self.router.main()
            self.assertEqual(rc, 3 if cmd[0] == "trace" else 1)
            self.assertIn("INVALID_OVERRIDE", err.getvalue())
            self.assertIn(".evolution/config.yaml", err.getvalue())
            if cmd[0] == "trace":
                error = json.loads(out.getvalue())
                self.assertFalse(error["ok"])
                self.assertEqual(error["error_code"], "INVALID_OVERRIDE")
            else:
                self.assertEqual(out.getvalue(), "")
            dispatch.assert_not_called()
            setup.assert_not_called()

    def test_config_failure_returns_identifiable_preview_without_dispatch(self):
        for missing, code in ((True, "MISSING_PYYAML"), (False, "INVALID_OVERRIDE")):
            stubs = {m: Mock() for m in ("private_repo", "project_registry", "skill_usage", "wizard_setup")}
            with self.subTest(missing_yaml=missing), patch.dict(sys.modules, stubs), \
                    patch.object(sys, "argv", ["router", "route", "审查这段代码"]), \
                    patch.object(cm, "yaml", None if missing else Mock()), \
                    patch.object(cm, "_LOAD_ERRORS", {} if missing else {"override": "private-marker"}), \
                    patch.object(cm, "is_configured", return_value=not missing), \
                    patch.object(self.router, "build_smart_plan", return_value={"pipeline": []}) as build, \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised:
                self.router.main()
            self.assertEqual(raised.exception.code, 0)
            plan = json.loads(out.getvalue())
            self.assertTrue(plan["preview"])
            self.assertEqual(plan["warning_code"], code)
            self.assertIn(code, err.getvalue())
            self.assertNotIn("private-marker", out.getvalue() + err.getvalue())
            build.assert_called_once_with("审查这段代码", mode="auto", dry_run=True)
            for target in stubs.values():
                self.assertEqual(target.mock_calls, [])

    def test_optional_failures_keep_plan_json(self):
        self.contexts.enter_context(patch.object(cm, "setup_status", return_value=(True, None)))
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


def isolated_script_copy(folder: Path, *, omit: str | None = None):
    """只复制运行脚本和合成配置。不继承当前用户的根目录、配置或测试状态。"""
    import run_checks
    scripts = ROOT / "scripts"
    run_checks._check_directory(scripts)
    files = {Path("scripts") / path.name: run_checks._read_source(path)
             for path in scripts.glob("*.py")
             if not path.name.startswith(("_test_", ".")) and path.name != omit}
    files[Path("config/config.yaml")] = b"is_configured: true\ndatabase:\n  enabled: false\n"
    return run_checks._fixtures(folder, files, "runtime_helpers")


def run_py(args, env_extra=None, *, omit=None):
    with tempfile.TemporaryDirectory(prefix="runtime-child-") as folder:
        root, sandbox = isolated_script_copy(Path(folder), omit=omit)
        # 部分用例专门覆盖没有隔离变量时的行为。始终保留离线守卫及临时 HOME。
        env = {k: v for k, v in sandbox.items() if not k.startswith("AUTO_SKILLS_")}
        env.update(env_extra or {})
        return subprocess.run([sys.executable, "-B", "-X", "utf8", *args], cwd=root,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=300)


def run_code(code, env_extra=None):
    return run_py(["-c", code], env_extra)


class CliStreams(unittest.TestCase):
    def test_streams_are_independent_and_text_printing_never_changes_the_host(self):
        with patch.dict(os.environ, PYTHONIOENCODING="gbk:strict"):
            for output, codec in ((False, "gbk"), (True, "utf-8")):
                out = Mock()
                out.reconfigure.side_effect = OSError("unsupported")
                err = Mock()
                with redirect_stdout(out), redirect_stderr(err):
                    runtime_io.configure_cli_streams(json_output=output)
                out.reconfigure.assert_called_once_with(encoding=codec, errors="backslashreplace")
                err.reconfigure.assert_called_once_with(encoding="gbk", errors="backslashreplace")
        for codec in ("ascii", "gbk", "utf-8"):
            raw = io.BytesIO()
            with io.TextIOWrapper(raw, encoding=codec, errors="strict", newline="\n") as stream:
                original = (stream.encoding, stream.errors)
                runtime_io.print_text("任务完成 📦", file=stream)
                stream.flush()
                self.assertEqual(raw.getvalue(), "任务完成 📦\n".encode(codec, errors="backslashreplace"))
                self.assertEqual((stream.encoding, stream.errors), original)

    def test_package_import_leaves_encoding_and_module_paths_alone(self):
        code = """
import sys
def snapshot():
    return list(sys.path), [(s.encoding, s.errors) for s in (sys.stdout, sys.stderr)]
before = snapshot()
IMPORTS
assert snapshot() == before, "unexpected interpreter state change"
assert auto_router.config_manager is experience_mining.config_manager
"""
        modules = "auto_router, skill_usage, experience_mining, run_checks, tool_onboarder"
        for package in (True, False):
            prefix = "" if package else "import sys; sys.path.insert(0, 'scripts');"
            statement = ("from scripts import " if package else "import ") + modules
            done = run_code(prefix + code.replace("IMPORTS", statement), {"PYTHONIOENCODING": "ascii:strict"})
            self.assertEqual(done.returncode, 0, done.stderr[-200:])

    def test_missing_yaml_notice_is_deferred_until_the_first_plan(self):
        done = run_code("""
import io, sys
from contextlib import redirect_stderr
sys.modules["yaml"] = None
with redirect_stderr(io.StringIO()) as err:
    from scripts import auto_router
    assert not err.getvalue(), "unexpected import diagnostics"
    plan = auto_router.build_smart_plan("check paths", dry_run=True)
    assert "pyyaml" in err.getvalue().lower(), "first diagnostic lost"
    assert plan["query"] == "check paths"
""")
        self.assertEqual(done.returncode, 0, done.stderr[-200:])
        self.assertEqual(done.stdout, "")

    def test_cli_preserves_explicit_text_encoding_and_always_emits_utf8_json(self):
        with tempfile.TemporaryDirectory(prefix="输出-") as folder:
            root, env = isolated_script_copy(Path(folder))

            def invoke(module, *args):
                child = subprocess.run([sys.executable, "-B", "-m", "scripts." + module, *args],
                                       cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                       timeout=40)
                self.assertEqual(child.returncode, 0, child.stderr[-200:])
                return child

            for codec in ("ascii", "gbk", "utf-16"):
                env["PYTHONIOENCODING"] = codec + ":strict"
                report = invoke("skill_usage", "--json")
                self.assertEqual(json.loads(report.stdout.decode("utf-8"))["total_routes"], 0)
                route = invoke("auto_router", "route", "--dry-run", "核对路径")
                self.assertEqual(json.loads(route.stdout.decode("utf-8"))["query"], "核对路径")
                direct = invoke("experience_mining", "--top-tools")
                forwarded = invoke("auto_router", "experience", "--top-tools")
                self.assertEqual(direct.stderr, forwarded.stderr)
                self.assertIn("[SKIP]", direct.stderr.decode(codec))
                self.assertFalse(direct.stdout)
                self.assertFalse(forwarded.stdout)
            env.pop("PYTHONIOENCODING")
            env["PYTHONUTF8"] = "0"
            plain = invoke("experience_mining", "--top-tools")
            self.assertIn("未执行查询", plain.stderr.decode("utf-8"))
            self.assertEqual(plain.stderr, invoke("auto_router", "exp", "--top-tools").stderr)
            self.assertFalse(Path(env["AUTO_SKILLS_DB_ISOLATE"]).exists())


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
os.environ["AUTO_SKILLS_DB_ISOLATE"] = str(tmp / "isolated.db")
os.environ["AUTO_SKILLS_SYNC_DISABLE"] = "1"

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
        for code in (
            "import sys; sys.path.insert(0,'scripts'); import skill_usage; "
            "print(skill_usage.maybe_auto_sync('probe'))",
            "import scripts.skill_usage as su; print(su.maybe_auto_sync('probe'))",
        ):
            done = run_py(["-c", code], omit="sync_evolution.py")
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



class RouterPreview(unittest.TestCase):
    """对未配置安装做真正的 CLI 回归，不允许预览触发首次写盘。"""

    def test_help_does_not_load_configuration_or_catalog(self):
        # 复制单个入口即可打印帮助，四种拼写共用正式解析器和帮助内容。
        with tempfile.TemporaryDirectory() as td:
            entry = Path(td) / "auto_router.py"
            entry.write_bytes((ROOT / "scripts" / entry.name).read_bytes())
            for module in ("config_manager", "skill_catalog", "runtime_io"):
                (entry.parent / (module + ".py")).write_text(
                    "raise AssertionError('help loaded runtime modules')", encoding="utf-8")
            outputs = []
            for args in (["--help"], ["-h"], ["route", "--help"], ["route", "-h"]):
                result = subprocess.run([sys.executable, "-B", "-S", str(entry), *args],
                                        cwd=td, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr[-300:])
                self.assertIn(b"--dry-run", result.stdout)
                self.assertIn(b"--list", result.stdout)
                outputs.append(result.stdout)
            self.assertTrue(all(out == outputs[0] for out in outputs))

    def test_preview_and_list_leave_clean_install_untouched(self):
        import shutil
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shutil.copytree(ROOT / "scripts", root / "scripts",
                            ignore=shutil.ignore_patterns("__pycache__", "*.mutpyc"))
            home = root / "home"
            home.mkdir()
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home),
                       APPDATA=str(home), LOCALAPPDATA=str(home),
                       AUTO_SKILLS_STATS_DIR=str(root / "stats"),
                       AUTO_SKILLS_REGISTRY_DIR=str(root / "registry"),
                       AUTO_SKILLS_JOURNAL_DIR=str(root / "journal"),
                       AUTO_SKILLS_DB_ISOLATE=str(root / "state" / "audit.db"),
                       AUTO_SKILLS_SYNC_DISABLE="1", PYTHONDONTWRITEBYTECODE="1")
            env.pop("PYTHONPATH", None)

            def snapshot():
                return {p.relative_to(root): p.stat().st_size if p.is_file() else None
                        for p in root.rglob("*")}

            baseline = snapshot()
            for args, expected in (
                    (["--version"], "version"),
                    (["--help"], "help"),
                    (["connect-agents", "--help"], "help"),
                    (["claim", "--help"], "help"),
                    (["--list"], "list"),
                    (["route", "--dry-run", "帮我审这段代码"], "fast"),
                    (["--mode", "full", "route", "--dry-run", "重构子系统"], "full"),
                    (["--dry-run", "route", "审查这段代码"], "fast")):
                with self.subTest(args=args):
                    entry = ["-m", "scripts.auto_router"] if expected == "full" else ["scripts/auto_router.py"]
                    result = subprocess.run([sys.executable, "-B", *entry, *args],
                                            cwd=root, env=env, capture_output=True, text=True,
                                            encoding="utf-8", errors="replace", timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr[-300:])
                    self.assertNotIn("首次调用向导", result.stderr)
                    if expected == "version":
                        self.assertEqual(result.stdout.strip(), "auto-skills 3.0.0+20270101")
                    elif expected == "help":
                        self.assertIn("usage:", result.stdout.lower())
                    elif expected == "list":
                        self.assertGreaterEqual(json.loads(result.stdout)["total_bundled_members"], 50)
                    else:
                        plan = json.loads(result.stdout)
                        self.assertEqual(plan["query"], args[-1])
                        self.assertEqual(plan["task_tier"], "FAST_PATH" if expected == "fast" else "FULL_SDLC")
                    self.assertEqual(snapshot(), baseline)

    def test_preview_matches_dispatch_but_has_no_side_effects(self):
        import auto_router as ar
        stubs = {name: Mock() for name in ("private_repo", "project_registry", "skill_usage", "wizard_setup")}
        with tempfile.TemporaryDirectory() as td, \
                patch.dict(os.environ, AUTO_SKILLS_SYNC_DISABLE="1", AUTO_SKILLS_STATS_DIR=td), \
                patch.dict(sys.modules, stubs), patch.object(cm, "is_configured", return_value=False), \
                patch.object(ar, "_record_plan") as record, \
                patch.object(sys, "argv", ["router", "route", "--dry-run", "--mode", "full", "重构系统"]), \
                redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as raised:
            ar.main()
        self.assertEqual(raised.exception.code, 0)
        record.assert_not_called()
        for target in stubs.values():
            self.assertEqual(target.mock_calls, [])
        with cm.read_only_config(), patch.object(ar, "_record_plan") as record:
            dispatched = ar.build_smart_plan("重构系统", "full")
            record.assert_called_once()
        self.assertEqual(json.loads(out.getvalue()), dispatched)
        commands = dispatched["coordination"]["quick_commands"]
        for verb in ("done", "release", "renew"):
            self.assertIn("--lease <LEASE_ID>", commands[verb])
        self.assertNotIn("--lease", commands["claim"])

    def test_catalog_snapshot_is_per_request(self):
        import auto_router as ar
        with tempfile.TemporaryDirectory() as td:
            private = Path(td)
            (private / "sample-skill").mkdir()
            (private / "sample-skill" / "SKILL.md").write_text("---\nname: sample-skill\n---\n", encoding="utf-8")
            manifest = private / "registry.json"
            manifest.write_text(json.dumps({"tools": {"sample-skill": {"keywords": ["sampleonly"]}}}), encoding="utf-8")
            with patch.object(cm, "configured_path", return_value=private) as config, \
                    patch.object(ar.skill_catalog, "get_custom_private_members",
                                 wraps=ar.skill_catalog.get_custom_private_members) as reads:
                with redirect_stdout(io.StringIO()) as buf:
                    ar.cmd_list()
                self.assertEqual(config.call_count, 1)
                self.assertEqual(reads.call_count, 1)
                info = next(x for x in json.loads(buf.getvalue())["members"] if x["skill"] == "sample-skill")
                self.assertEqual(info["origin"], "private_evolution")
                self.assertTrue(info["installed"])
                config.reset_mock()
                reads.reset_mock()
                first = ar.build_smart_plan("sampleonly，然后帮我跑测试", "full", dry_run=True)
                self.assertIn("sample-skill", [x["skill"] for x in first["pipeline"]])
                self.assertEqual(config.call_count, 1)
                self.assertEqual(reads.call_count, 1)
                manifest.write_text('{"tools": {}}', encoding="utf-8")
                second = ar.build_smart_plan("sampleonly", "fast", dry_run=True)
                self.assertNotIn("sample-skill", [x["skill"] for x in second["pipeline"]])
                self.assertEqual(reads.call_count, 2)

    def test_catalog_is_read_once_and_recovers_after_repair(self):
        import auto_router as ar
        with tempfile.TemporaryDirectory() as td:
            private = Path(td)
            (private / "demo-only").mkdir()
            (private / "demo-only/SKILL.md").write_text("---\nname: demo-only\n---\n", encoding="utf-8")
            manifest = private / "registry.json"
            with patch.object(ar, "PRIVATE_EVOLUTION_TOOLS", private), \
                    patch.object(runtime_io, "strict_tool_registry", wraps=runtime_io.strict_tool_registry) as parse:
                for bad in (b'{"tools":{"demo-only":{"value":1e999}}}', b'{"tools":{', b'{"tools":null}'):
                    manifest.write_bytes(bad)
                    parse.reset_mock()
                    plan = ar.build_smart_plan("demo-only", "fast", dry_run=True)
                    self.assertEqual(plan["warning_code"], "INVALID_PRIVATE_CATALOG")
                    self.assertNotIn("demo-only", [item["skill"] for item in plan["pipeline"]])
                    parse.assert_called_once()
                manual = {"tools": {"demo-only": {"keywords": "demo-powered"}}}
                manifest.write_text(json.dumps(manual), encoding="utf-8-sig")
                parse.reset_mock()
                fixed = ar.build_smart_plan("demo-powered，然后帮我跑测试", "full", dry_run=True)
                self.assertNotIn("warning_code", fixed)
                self.assertIn("demo-only", [x["skill"] for x in fixed["pipeline"]])
                parse.assert_called_once()

    def test_dynamic_harness_rechecked_after_install_and_removal(self):
        import auto_router as ar
        sc = ar.skill_catalog
        with tempfile.TemporaryDirectory() as td, patch.object(sc, "USER_HOME", Path(td)), \
                patch.object(ar, "CANDIDATE_ROOTS", [ar.INTERNAL_TOOLS, Path(td)]), \
                patch.object(ar, "PRIVATE_EVOLUTION_TOOLS", Path(td)):
            dynamic = Path(td) / ".fakeharness" / "skills"
            dynamic.mkdir(parents=True)
            doc = dynamic / "live-sample" / "SKILL.md"
            self.assertNotIn(dynamic, sc.all_skill_roots())
            self.assertIsNone(ar.resolve_member_path("live-sample")[0])
            doc.parent.mkdir()
            doc.write_text("---\nname: live-sample\n---\n", encoding="utf-8")
            self.assertEqual(ar.resolve_member_path("live-sample"), (doc, "external_hub"))
            self.assertIn(dynamic, sc.all_skill_roots())
            self.assertIn(dynamic, ar.all_skill_roots())
            doc.unlink()
            self.assertNotIn(dynamic, ar.all_skill_roots())
            self.assertNotIn(dynamic, sc.discover_skill_roots())
            self.assertIsNone(sc.resolve_member_path("live-sample")[0])

    def test_fixed_lookup_avoids_scanning_and_fallback_is_once_per_request(self):
        import auto_router as ar
        sc = ar.skill_catalog
        with patch.object(sc, "discover_skill_roots", return_value=[]) as standalone:
            self.assertEqual(sc.resolve_member_path("retro")[1], "internal_tools")
            standalone.assert_not_called()
        with patch.object(ar, "discover_skill_roots", return_value=[]) as scan, \
                patch.object(sc, "resolve_member_path", wraps=sc.resolve_member_path) as lookups, \
                ar._catalog_scope():
            first = ar.resolve_member_path("retro")
            self.assertEqual(first[1], "internal_tools")
            self.assertEqual(ar.resolve_member_path("retro"), first)
            self.assertEqual(lookups.call_count, 1)
            scan.assert_not_called()
            for name in ("missing-one", "missing-two", "missing-one"):
                self.assertEqual(ar.resolve_member_path(name), (None, "missing"))
            scan.assert_called_once()

    def test_keyword_reader_stops_at_end_of_frontmatter(self):
        import skill_catalog as sc

        class MetadataOnly(io.StringIO):
            def read(self, *args, **kwargs):
                raise AssertionError("不应整篇读取 SKILL.md")

            def __next__(self):
                if self.tell() >= self.getvalue().index("bodytoken"):
                    raise AssertionError("不应读取正文")
                return super().__next__()

        text = ("---  \nname: cronworker\ndescription: >-\n  TimescaleDB and\n"
                "  PostgreSQL with TimescaleDB\ncategory: fixtures\n---\nbodytoken")
        with patch.object(Path, "open", return_value=MetadataOnly(text)):
            self.assertEqual(sc._desc_keywords(Path("SKILL.md")), ["timescaledb", "postgresql"])
        with tempfile.TemporaryDirectory() as td:
            doc = Path(td) / "SKILL.md"
            doc.write_text(text, encoding="utf-8-sig")
            self.assertEqual(sc._desc_keywords(doc, 1), ["timescaledb"])
            self.assertEqual(sc._desc_keywords(doc, 0), [])
            doc.write_text("description: LegacyToken\n", encoding="utf-8")
            self.assertEqual(sc._desc_keywords(doc), ["legacytoken"])
            doc.unlink()
            self.assertEqual(sc._desc_keywords(doc), [])

    def test_broken_private_item_does_not_hide_others(self):
        import auto_router as ar
        with tempfile.TemporaryDirectory() as td, \
                patch.object(cm, "configured_path", return_value=Path(td)), \
                patch.object(ar.skill_catalog, "log_db_error") as log_error:
            private = Path(td)
            registry = private / "registry.json"
            registry.write_text(json.dumps({"tools": {
                "not-an-object": None, "sample-skill": {"keywords": "sampleonly"},
                "retro": {"keywords": ["placeholder"]}, " ": {}
            }}), encoding="utf-8")
            with redirect_stderr(io.StringIO()) as err:
                p = ar.build_smart_plan("sampleonly", "fast", dry_run=True)
                self.assertEqual(p["primary_focus"], "sample-skill")
                self.assertEqual(ar.build_smart_plan("s", "fast", dry_run=True)["pipeline"], [])
                with redirect_stdout(io.StringIO()) as out:
                    ar.cmd_list()
                names = [x["skill"] for x in json.loads(out.getvalue())["members"]]
                self.assertEqual(names.count("retro"), 1)
                self.assertNotIn(" ", names)
                self.assertNotIn("not-an-object", names)
                registry.write_text("{", encoding="utf-8")
                ar.build_smart_plan("sampleonly", "fast", dry_run=True)
            self.assertIn("私有技能", err.getvalue())
            log_error.assert_not_called()

    def test_read_only_lookup_does_not_block_later_setup(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config"
            with patch.object(cm, "CONFIG_DIR", p), patch.object(cm, "CONFIG_FILE", p / "config.yaml"), \
                    patch.object(cm, "EXAMPLE_CONFIG", p / "example.yaml"), \
                    patch.object(cm, "EVOLUTION_OVERRIDE", Path(td) / ".evolution" / "config.yaml"), \
                    patch.object(cm, "_CACHE", {"key": None, "cfg": None}):
                with cm.read_only_config():
                    cm.load_config()
                    self.assertFalse(p.exists())
                cm.load_config()
                if cm.yaml is None:
                    self.assertEqual(cm.setup_status(), (False, "MISSING_PYYAML"))
                    self.assertFalse(p.exists())
                else:
                    self.assertTrue((p / "config.yaml").is_file())




def add_missing_optional_fixtures(router, directory):
    """仅在缺可选项时为派发语义测试提供声明元数据，真实缺失场景由 OptionalMembers 独立测。"""
    labels = {member[0]: member[1] for member in router.MEMBERS}
    optional = router.skill_catalog.OPTIONAL_MEMBERS
    missing = [name for name in optional if router.resolve_member_path(name)[0] is None]
    if not missing:
        return []
    extra = Path(directory) / "optional-test-metadata"
    for name in missing:
        dest = extra / name / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        desc = json.dumps("临时测试元数据 " + labels[name], ensure_ascii=False)
        dest.write_text(f"---\nname: {name}\ndescription: {desc}\n---\n", encoding="utf-8")
    router.CANDIDATE_ROOTS = router.router_candidate_roots() + [extra]
    return missing


@unittest.skipUnless(cm.yaml, "独立副本与共享快照的正式派发需要 PyYAML")
class DeployedRouter(unittest.TestCase):
    """实测宿主入口。仅使用公开范本、信任的脚本和临时目录，数据库始终是隔离 SQLite。"""

    def setUp(self):
        import run_checks
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.env = run_checks._environment(self.root)
        self.home = Path(self.env["HOME"])
        self.database = Path(self.env["AUTO_SKILLS_DB_ISOLATE"])
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "pyproject.toml").write_text("[project]\nname='fixture'\n", encoding="utf-8")
        self.files = run_checks.snapshot(ROOT)

    def install(self, root):
        for rel, data in self.files.items():
            if rel.parts[0] == "scripts" or rel.name == "config.example.yaml":
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        # 基础层可能跟随源码复制，不能把这行当成独立副本的确认。
        (root / "config/config.yaml").write_text(
            "is_configured: true\ndatabase:\n  enabled: false\n", encoding="utf-8")
        return root / "scripts/auto_router.py"

    def invoke(self, entry, *args, expected=0):
        child = subprocess.run([sys.executable, "-B", "-X", "utf8", str(entry), *args],
                               env=self.env, cwd=self.project, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=60, encoding="utf-8", errors="replace")
        self.assertEqual(child.returncode, expected, (child.stdout[-200:], child.stderr[-240:]))
        self.assertNotIn("首次调用向导", child.stderr)
        self.assertNotIn("foreign-catalog-open", child.stderr)
        return child

    def preview(self, entry, code):
        before = {p.relative_to(self.root): (p.stat().st_mtime_ns, p.stat().st_size)
                  for p in self.root.rglob("*") if p.is_file()}
        raw = self.invoke(entry, "route", "审查这段代码")
        plan = json.loads(raw.stdout)
        self.assertTrue(plan["preview"])
        self.assertEqual(plan["warning_code"], code)
        self.assertTrue(plan["recovery_hint"])
        self.assertIn(code, raw.stderr)
        self.assertFalse(self.database.exists())
        self.assertEqual(before, {p.relative_to(self.root): (p.stat().st_mtime_ns, p.stat().st_size)
                                  for p in self.root.rglob("*") if p.is_file()})

    def dispatched(self, entry):
        import sqlite3
        plan = json.loads(self.invoke(entry, "route", "审查这段代码").stdout)
        self.assertNotIn("preview", plan)
        self.assertNotIn("warning_code", plan)
        self.assertEqual(plan["primary_focus"], "code-review")
        self.assertTrue(self.database.is_file())
        connection = sqlite3.connect(str(self.database))
        try:
            for table in ("router_audit_logs", "tool_execution_traces"):
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 1)
        finally:
            connection.close()
        self.assertTrue(list(Path(self.env["AUTO_SKILLS_STATS_DIR"]).glob("skill-usage-*.jsonl")))

    def test_script_and_package_have_the_same_copy_scope(self):
        copy = self.home / ".codex/skills/auto-skills"
        self.install(copy)
        override = copy / ".evolution/config.yaml"
        cases = (
            (None, "DEPLOYED_COPY"),
            ("  enabled: false\n", None),
            ("  enabled: true\n  type: sqlite\n  sqlite_path: .evolution/local.db\n", None),
            ("  enabled: true\n  type: sqlite\n  sqlite_path: ../foreign.db\n", "UNSAFE_COPY_STORAGE"),
            ("  enabled: true\n  type: mysql\n", "UNSAFE_COPY_STORAGE"),
        )

        def snapshot():
            return {p.relative_to(copy): (p.stat().st_mtime_ns, p.stat().st_size)
                    if p.is_file() else None for p in copy.rglob("*")}

        for raw, issue in cases:
            if raw is not None:
                override.parent.mkdir(exist_ok=True)
                override.write_text("is_configured: true\ndatabase:\n" + raw, encoding="utf-8")
            before = snapshot()
            for intro in ("import sys; sys.path.insert(0, 'scripts'); import config_manager as cm",
                          "from scripts import config_manager as cm"):
                code = intro + "; import json; print(json.dumps(cm.deployment_write_scope()))"
                child = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code], cwd=copy,
                                       env=self.env, stdin=subprocess.DEVNULL, timeout=30,
                                       capture_output=True, encoding="utf-8", errors="replace")
                self.assertEqual(child.returncode, 0, child.stderr[-200:])
                self.assertEqual(json.loads(child.stdout), [True, issue])
                self.assertEqual(child.stderr, "")
            self.assertEqual(snapshot(), before)
            self.assertFalse((copy.parent / "foreign.db").exists())

    def test_copy_requires_local_confirmation_and_local_storage(self):
        copy = self.home / ".codex/skills/auto-skills"
        entry = self.install(copy)
        (copy.parent / ".auto-skills.autoskills.json").write_text("{}\n", encoding="utf-8")
        self.preview(entry, "DEPLOYED_COPY")
        for command in (("setup", "--auto"), ("setup", "--deploy"), ("agent-sync",)):
            self.invoke(entry, *command, expected=1)
        self.assertFalse((copy / ".dist").exists())
        self.assertFalse((copy / ".evolution").exists())
        override = copy / ".evolution/config.yaml"
        override.parent.mkdir()
        override.write_text("database:\n  enabled: false\n", encoding="utf-8")
        self.preview(entry, "DEPLOYED_COPY")
        for options in ("  type: mysql\n", "  type: sqlite\n  sqlite_path: ../foreign.db\n"):
            override.write_text("is_configured: true\ndatabase:\n  enabled: true\n" + options,
                                encoding="utf-8")
            self.preview(entry, "UNSAFE_COPY_STORAGE")
        override.write_text("is_configured: true\ndatabase:\n  enabled: false\n", encoding="utf-8")
        (copy / "config/config.yaml").unlink()
        self.dispatched(entry)
        self.assertFalse((copy / "config/config.yaml").exists())
        self.assertFalse((copy / ".dist").exists())
        self.assertFalse((copy.parent / "foreign.db").exists())

    def block_foreign_reads(self, folder):
        # 记录尝试，不依赖调用方是否捕获异常或过滤掉已经读取的条目。
        guard = self.root / "guard/sitecustomize.py"
        with guard.open("a", encoding="utf-8") as stream:
            stream.write("""
import os
def _no_foreign_catalog(event, args):
    if event == "open" and isinstance(args[0], str) and %r in os.path.realpath(args[0]):
        print("foreign-catalog-open", file=sys.stderr)
        raise PermissionError("unexpected catalog access")
sys.addaudithook(_no_foreign_catalog)
""" % str(folder.resolve()))

    def test_copy_preview_never_reads_inherited_external_private_catalog(self):
        copy = self.home / ".codex/skills/auto-skills"
        entry = self.install(copy)
        outside = self.root / "external-catalog"
        (outside / "only-in-private").mkdir(parents=True)
        (outside / "only-in-private/SKILL.md").write_text("private fixture", encoding="utf-8")
        (outside / "registry.json").write_text('{"tools":{"only-in-private":{"keywords":["demo-only"]}}}',
                                               encoding="utf-8")
        self.block_foreign_reads(outside)
        # 旧宿主副本没有元数据。增加本地配置不会把它变成分发真源。
        (copy / "config/config.yaml").write_text(
            "evolution_vault:\n  custom_skills_dir: " + json.dumps(str(outside)) + "\n", encoding="utf-8")
        (copy / ".evolution").mkdir()
        (copy / ".evolution/config.yaml").write_text(
            "is_configured: true\ndatabase:\n  enabled: false\n", encoding="utf-8")
        listing = json.loads(self.invoke(entry, "--list").stdout)
        self.assertIsNone(listing["private_evolution_root"])
        self.assertEqual(listing["custom_count"], 0)
        plan = json.loads(self.invoke(entry, "route", "--dry-run", "demo-only").stdout)
        self.assertNotIn("only-in-private", [x["skill"] for x in plan["pipeline"]])
        self.preview(entry, "UNSAFE_COPY_STORAGE")

    def test_ambiguous_registry_blocks_all_private_paths_during_planning(self):
        import skill_catalog
        source = self.root / "source"
        entry = self.install(source)
        private = source / ".evolution/custom_skills"
        # 即便已知的可选成员在同一目录有文档，也不能绕过整份目录的拒绝结果。
        for name in ("demo-only", *skill_catalog.OPTIONAL_MEMBERS):
            folder = private / name
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text("private fixture", encoding="utf-8")
            self.block_foreign_reads(folder)
        index = private / "registry.json"
        index.write_bytes(b'{"tools":{"demo-only":{"keywords":["private-marker"],"keywords":["only-test"]}}}')
        before = (index.read_bytes(), index.stat().st_mtime_ns)
        for argv in (("--list",), ("route", "--dry-run", "only-test"), ("route", "only-test")):
            with self.subTest(args=argv):
                done = self.invoke(entry, *argv)
                data = json.loads(done.stdout)
                self.assertEqual(data["warning_code"], "INVALID_PRIVATE_CATALOG")
                self.assertTrue(data["recovery_hint"])
                self.assertNotIn("private-marker", done.stdout + done.stderr)
                if "--list" in argv:
                    self.assertIsNone(data["private_evolution_root"])
                    self.assertEqual(data["custom_count"], 0)
                    self.assertNotIn("private_evolution", [item["origin"] for item in data["members"]])
                else:
                    self.assertNotIn("demo-only", [item["skill"] for item in data["pipeline"]])
                self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)

    def test_default_catalog_rejects_redirected_vault_and_index(self):
        from _test_isolation import make_directory_link, remove_directory_link
        source = self.root / "source"
        entry = self.install(source)
        outside = self.root / "outside"
        index = outside / "custom_skills/registry.json"
        index.parent.mkdir(parents=True)
        index.write_text('{"tools":{"only-in-private":{"keywords":["demo-only"]}}}', encoding="utf-8")
        self.block_foreign_reads(outside)
        vault = source / ".evolution"
        local = vault / "custom_skills"

        def rejected():
            listing = json.loads(self.invoke(entry, "--list").stdout)
            self.assertEqual(listing["warning_code"], "UNSAFE_PRIVATE_CATALOG")
            self.assertTrue(listing["recovery_hint"])
            self.assertIsNone(listing["private_evolution_root"])
            self.assertEqual(listing["custom_count"], 0)
            plan = json.loads(self.invoke(entry, "route", "--dry-run", "demo-only").stdout)
            self.assertEqual(plan["warning_code"], "UNSAFE_PRIVATE_CATALOG")
            self.assertNotIn("only-in-private", [x["skill"] for x in plan["pipeline"]])

        for link, target in ((vault, outside), (local, index.parent)):
            if not make_directory_link(link, target):
                self.skipTest("当前环境不能创建目录链接")
            try:
                rejected()
            finally:
                remove_directory_link(link)
            link.mkdir()
        try:
            os.link(index, local / "registry.json")
        except (OSError, NotImplementedError):
            self.skipTest("当前文件系统不能创建硬链接")
        rejected()

    def test_source_can_still_select_external_catalog(self):
        source = self.root / "source"
        entry = self.install(source)
        private = self.root / "explicit-catalog"
        doc = private / "chosen-member/SKILL.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("---\nname: chosen-member\ndescription: Use when checking the catalog.\n---\n", encoding="utf-8")
        (private / "registry.json").write_text('{"tools":{"chosen-member":{"keywords":["demo-only"]}}}',
                                               encoding="utf-8")
        (source / "config/config.yaml").write_text(
            "evolution_vault:\n  custom_skills_dir: " + json.dumps(str(private)) + "\n", encoding="utf-8")
        listing = json.loads(self.invoke(entry, "--list").stdout)
        self.assertNotIn("warning_code", listing)
        self.assertEqual(Path(listing["private_evolution_root"]), private)
        found = next(row for row in listing["members"] if row["skill"] == "chosen-member")
        self.assertTrue(found["installed"])
        self.assertTrue(Path(found["resolved_path"]).samefile(doc))
        plan = json.loads(self.invoke(entry, "route", "--dry-run", "demo-only").stdout)
        self.assertIn("chosen-member", [x["skill"] for x in plan["pipeline"]])

    def test_copy_tool_management_confirms_local_storage_and_never_syncs(self):
        copy = self.home / ".codex/skills/auto-skills"
        entry = self.install(copy)
        # 一旦误触发同步即可观察到标记。隔离演练不会执行任何实际同步命令。
        (copy / "scripts/sync_evolution.py").write_text(
            "from pathlib import Path\ndef sync_private_evolution(*a, **k):\n"
            "    Path(__file__).with_name('unwanted-sync').touch()\n", encoding="utf-8")
        source = self.root / "sample"
        source.mkdir()
        (source / "SKILL.md").write_text(
            "---\nname: sample\ndescription: Use when checking local tool registration in a copy.\n---\n# Test\n",
            encoding="utf-8")
        for opts in (("--status",), ("--add", str(source), "--dry-run")):
            status = json.loads(self.invoke(entry, "install-skill", *opts, expected=1).stdout)
            self.assertEqual(status["warning_code"], "DEPLOYED_COPY")
            self.assertIn("--check-deploy", status["recovery_hint"])
        self.invoke(entry, "install-skill", "--scan", expected=1)
        self.assertFalse((copy / ".evolution").exists())
        override = copy / ".evolution/config.yaml"
        override.parent.mkdir()
        override.write_text("is_configured: true\ndatabase:\n  enabled: false\n", encoding="utf-8")
        self.invoke(entry, "install-skill", "--add", str(source))
        index = copy / ".evolution/custom_skills/registry.json"
        self.assertIn("sample", json.loads(index.read_bytes())["tools"])
        listing = json.loads(self.invoke(entry, "--list").stdout)
        found = next(row for row in listing["members"] if row["skill"] == "sample")
        self.assertTrue(Path(found["resolved_path"]).samefile(index.parent / "sample/SKILL.md"))
        denied = self.invoke(entry, "install-skill", "--add", str(source), "--target", "public",
                             "--dry-run", expected=1)
        self.assertEqual(json.loads(denied.stdout)["warning_code"], "PUBLIC_SOURCE_REQUIRED")
        self.invoke(entry, "install-skill", "--scan")
        self.invoke(entry, "install-skill", "--remove", "sample")
        self.assertNotIn("sample", json.loads(index.read_bytes())["tools"])
        self.assertFalse((copy / "scripts/unwanted-sync").exists())
        self.assertFalse((copy / "tools").exists())

    def test_copy_private_skill_link_cannot_read_foreign_member(self):
        from _test_isolation import make_directory_link, remove_directory_link
        copy = self.home / ".codex/skills/auto-skills"
        entry = self.install(copy)
        outside = self.root / "another-private-catalog"
        outside.mkdir()
        (outside / "SKILL.md").write_text("---\ndescription: UnsharedMarker\n---\n", encoding="utf-8")
        self.block_foreign_reads(outside)
        catalog = copy / ".evolution/custom_skills"
        catalog.mkdir(parents=True)
        (catalog / "registry.json").write_text('{"tools":{"fixture-member":{}}}', encoding="utf-8")
        link = catalog / "fixture-member"
        if not make_directory_link(link, outside):
            self.skipTest("当前环境不能创建目录链接")
        self.addCleanup(remove_directory_link, link)
        listing = json.loads(self.invoke(entry, "--list").stdout)
        found = next(row for row in listing["members"] if row["skill"] == "fixture-member")
        self.assertFalse(found["installed"])
        self.assertIsNone(found["resolved_path"])
        plan = json.loads(self.invoke(entry, "route", "--dry-run", "UnsharedMarker").stdout)
        self.assertNotIn("fixture-member", [x["skill"] for x in plan["pipeline"]])

    def test_broken_and_verified_shared_snapshot(self):
        from _test_isolation import make_directory_link, remove_directory_link
        source = self.root / "source"
        private = source / ".evolution"
        private.mkdir(parents=True)
        (source / "SKILL.md").write_text("# auto-skills\n", encoding="utf-8")
        (private / "config.yaml").write_text(
            "is_configured: true\ndatabase:\n  enabled: false\n", encoding="utf-8")
        snapshot = source / ".dist/snapshot"
        entry = self.install(snapshot)
        self.preview(entry, "INVALID_SNAPSHOT")
        link = self.home / ".agents/skills/auto-skills"
        link.parent.mkdir(parents=True)
        for alias, target in ((snapshot / ".evolution", private), (link, snapshot)):
            if not make_directory_link(alias, target):
                self.skipTest("当前环境不能创建目录链接")
            self.addCleanup(remove_directory_link, alias)
        self.dispatched(link / "scripts/auto_router.py")
        self.assertFalse((snapshot / ".dist").exists())


class OptionalMembers(unittest.TestCase):
    """只含随包成员的环境可独立运行，补装可选项后下次调用即恢复正常派发。"""

    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        import auto_router as ar
        self.ar = ar
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.contexts.enter_context(patch.object(ar, "CANDIDATE_ROOTS", [ar.INTERNAL_TOOLS, self.home]))
        self.contexts.enter_context(patch.object(ar, "PRIVATE_EVOLUTION_TOOLS", self.home))
        self.contexts.enter_context(patch.object(ar, "discover_skill_roots", return_value=[]))
        self.contexts.enter_context(patch.object(ar, "_record_plan", side_effect=AssertionError("预览不能写入")))
        self.contexts.enter_context(patch.dict(os.environ, AUTO_SKILLS_SYNC_DISABLE="1",
                                     AUTO_SKILLS_STATS_DIR=str(self.home / "stats"),
                                     AUTO_SKILLS_DB_ISOLATE=str(self.home / "db.sqlite")))

    def listing(self):
        with redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(self.ar.cmd_list(), 0)
        return json.loads(buf.getvalue())

    def test_counts_and_origins_follow_installation(self):
        ar = self.ar
        initial = self.listing()
        declared = {m[0] for m in ar.MEMBERS}
        optional = set(ar.skill_catalog.OPTIONAL_MEMBERS)
        self.assertEqual(len(optional), 2)
        self.assertTrue(optional < declared)
        self.assertEqual(initial["declared_count"], len(declared))
        self.assertEqual(initial["bundled_count"], len(declared - optional))
        self.assertEqual(initial["optional_count"], len(optional))
        self.assertEqual(initial["custom_count"], 0)
        self.assertEqual(initial["installed_count"], len(declared - optional))
        self.assertEqual(set(initial["missing_optional"]), optional)
        for item in initial["members"]:
            self.assertIs(item["optional"], item["skill"] in optional)
            self.assertIs(item["installed"], not item["optional"])
            self.assertEqual(item["origin"], "missing" if item["optional"] else "internal_tools")
        for name in optional | {"private-sample"}:
            f = self.home / name / "SKILL.md"
            f.parent.mkdir()
            f.write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
        (self.home / "registry.json").write_text('{"tools": {"private-sample": {}}}', encoding="utf-8")
        final = self.listing()
        self.assertEqual(final["custom_count"], 1)
        self.assertEqual(final["declared_count"], initial["declared_count"])
        self.assertEqual(final["bundled_count"], initial["bundled_count"])
        self.assertEqual(final["installed_count"], len(declared) + 1)
        self.assertEqual(final["total_bundled_members"], len(declared) + 1)
        self.assertEqual(final["missing_optional"], [])

    def test_missing_optional_is_advisory_and_never_dispatched(self):
        ar = self.ar
        for name in ar.skill_catalog.OPTIONAL_MEMBERS:
            for mode in ("auto", "full", "fast"):
                with self.subTest(name=name, mode=mode):
                    plan = ar.build_smart_plan("/" + name, mode, dry_run=True)
                    steps = [m["skill"] for m in plan["pipeline"]]
                    self.assertNotIn(name, steps)
                    self.assertNotIn("find-skills", steps)
                    self.assertNotIn("skill-discovery", steps)
                    self.assertIn(name, plan["missing_optional"])
                    self.assertTrue(any(name in note and "--list" in note and "installed" in note
                                        for note in plan["advisory_notes"]))
                    self.assertNotEqual(plan["primary_focus"], name)
            f = self.home / name / "SKILL.md"
            f.parent.mkdir()
            f.write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
            plan = ar.build_smart_plan("/" + name, "fast", dry_run=True)
            self.assertEqual(plan["primary_focus"], name)
            self.assertEqual(plan.get("missing_optional", []), [])

    def test_skipped_steps_never_become_the_focus(self):
        ar = self.ar
        name = ar.skill_catalog.OPTIONAL_MEMBERS[0]
        for mode in ("auto", "full"):
            with self.subTest(mode=mode):
                empty = ar.build_smart_plan(
                    f"不用 using-superpowers，不用 nm-skills，/{name}", mode, dry_run=True)
                self.assertEqual(empty["pipeline"], [])
                self.assertEqual(empty["primary_focus"], "direct_reply")
                self.assertEqual(empty["pipeline_empty_reason"], "optional_member_unavailable")
                self.assertFalse(empty["pipeline_complete"])
                self.assertNotIn("仅含流程基座", empty["tier_reason"])
                remaining = ar.build_smart_plan("不用 using-superpowers，解释这行代码", mode, dry_run=True)
                steps = [item["skill"] for item in remaining["pipeline"]]
                self.assertNotIn("using-superpowers", steps)
                self.assertIn(remaining["primary_focus"], steps or ["direct_reply"])
        explicit = ar.build_smart_plan(f"先用 /{name}，再用 /code-review", "fast", dry_run=True)
        self.assertEqual(explicit["primary_focus"], "code-review")
        self.assertEqual(explicit["missing_optional"], [name])
        declined = ar.build_smart_plan(f"只用 /code-review，不用 /{name}", "fast", dry_run=True)
        self.assertEqual(declined.get("missing_optional", []), [])

    def test_other_tasks_still_dispatch_and_unrelated_queries_stay_quiet(self):
        ar = self.ar
        plan = ar.build_smart_plan("帮我美化ppt，然后审查这段代码", "full", dry_run=True)
        self.assertIn("code-review", [step["skill"] for step in plan["pipeline"]])
        self.assertEqual(len(plan["missing_optional"]), 1)
        self.assertNotIn("find-skills", [step["skill"] for step in plan["pipeline"]])
        unrelated = ar.build_smart_plan("审查这段代码", "auto", dry_run=True)
        self.assertEqual(unrelated.get("missing_optional", []), [])
        self.assertEqual(unrelated["primary_focus"], "code-review")


if __name__ == "__main__":
    unittest.main(verbosity=2)
