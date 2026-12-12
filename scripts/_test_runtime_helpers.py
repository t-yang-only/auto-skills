"""跨模块回归：仅在临时目录里验证配置和运行时契约。"""
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import config_manager as cm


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


if __name__ == "__main__":
    unittest.main()
