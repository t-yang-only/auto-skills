"""跨模块回归：仅在临时目录里验证配置和运行时契约。"""
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
