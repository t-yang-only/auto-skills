"""Count drift, ambiguous anchors and no-write behavior on temporary documentation."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import sync_skill_counts as counts


class DocumentCounts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="skill-doc-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.readme, self.skill = root / "README.md", root / "SKILL.md"
        self.registry = root / "tools" / "registry.json"
        self.registry.parent.mkdir()
        for name in ("x", "y"):
            (self.registry.parent / name).mkdir()
            (self.registry.parent / name / "SKILL.md").write_text("fixture", encoding="utf-8")
        self.registry.write_text(json.dumps({"tools_count": 2, "tools": {"x": {}, "y": {}}}), encoding="utf-8")
        self.readme.write_bytes(b"2 directories\r\nother 6\r\n")
        self.skill.write_bytes("总共 3 个成员\n".encode("utf-8"))
        patches = mock.patch.multiple(counts, ROOT=root, REGISTRY=self.registry,
                                      member_count=lambda: 3,
                                      RULES=[("SKILL.md", "总共 ", " 个成员"),
                                             ("README.md", "", " directories", "tools")])
        patches.start()
        self.addCleanup(patches.stop)

    def run_cli(self, *args):
        with mock.patch("sys.argv", ["sync_skill_counts.py", *args]), contextlib.redirect_stdout(io.StringIO()):
            return counts.main()

    def test_correct_and_dry_run(self):
        self.assertEqual(counts.actual_count(), 3)
        self.assertEqual(counts.dir_count(), 2)
        self.assertEqual(self.run_cli("--check"), 0)
        self.readme.write_bytes(b"1 directories\r\nother 6\r\n")
        for flag in ("--dry-run", "--check"):
            self.assertEqual(self.run_cli(flag), 1)
            self.assertEqual(self.readme.read_bytes(), b"1 directories\r\nother 6\r\n")
        with mock.patch.object(counts, "_replace", wraps=counts._replace) as replace:
            self.assertEqual(self.run_cli(), 0)
            self.assertEqual(self.run_cli(), 0)
            replace.assert_called_once_with(self.readme, b"2 directories\r\nother 6\r\n")

    def test_missing_or_duplicate_blocks_other_changes(self):
        for invalid in (b"2 dirs\n", b"2 directories\n2 directories\n"):
            self.readme.write_bytes(invalid)
            self.skill.write_text("总共 1234 个成员\n", encoding="utf-8")
            original = self.skill.read_bytes()
            self.assertEqual(self.run_cli(), 1)
            self.assertEqual(self.skill.read_bytes(), original)
            self.assertEqual(self.readme.read_bytes(), invalid)

    def test_invalid_registry_or_basis(self):
        counts.RULES.append(("SKILL.md", "总共 ", " 个成员", "tool"))
        with self.assertRaises(ValueError):
            counts.sync()
        counts.RULES.pop()
        self.registry.write_text('{"tools_count":3,"tools":{}}', encoding="utf-8")
        self.assertEqual(self.run_cli(), 1)

    def test_second_document_failure_restores_the_first(self):
        self.readme.write_bytes(b"7 directories\r\n")
        self.skill.write_bytes("总共 7 个成员\n".encode())
        before = {file: file.read_bytes() for file in (self.readme, self.skill)}
        replace = counts._replace

        def refuse_second(path, content):
            if path == self.readme:
                raise OSError("fixture refusal")
            return replace(path, content)

        with mock.patch.object(counts, "_replace", side_effect=refuse_second):
            self.assertEqual(self.run_cli(), 1)
        self.assertEqual({file: file.read_bytes() for file in before}, before)

    def test_concurrent_edit_of_later_file_is_never_replaced(self):
        self.readme.write_bytes(b"9 directories\r\n")
        self.skill.write_bytes("总共 9 个成员\n".encode())
        original = self.skill.read_bytes()
        replace = counts._replace

        def edit_after_first(path, content):
            result = replace(path, content)
            if path == self.skill:
                self.readme.write_bytes(b"9 directories\r\nhuman edit\r\n")
            return result

        with mock.patch.object(counts, "_replace", side_effect=edit_after_first):
            self.assertEqual(self.run_cli(), 1)
        self.assertEqual(self.readme.read_bytes(), b"9 directories\r\nhuman edit\r\n")
        self.assertEqual(self.skill.read_bytes(), original)

    def test_human_edit_of_already_written_document_wins_on_rollback(self):
        self.readme.write_bytes(b"4 directories\n")
        self.skill.write_bytes("总共 4 个成员\n".encode())
        replace = counts._replace

        def edit_before_failure(path, content):
            if path == self.readme:
                self.skill.write_bytes(b"hand-edited during the update\n")
                raise OSError("fixture refusal")
            return replace(path, content)

        with mock.patch.object(counts, "_replace", side_effect=edit_before_failure):
            self.assertEqual(self.run_cli(), 1)
        self.assertEqual(self.skill.read_bytes(), b"hand-edited during the update\n")

    def test_changed_directories_or_wrong_type_do_not_update_document_counts(self):
        self.readme.write_bytes(b"1 directories\r\n")
        folder = self.registry.parent
        with self.subTest(case="same-count-renamed"):
            (folder / "x").rename(folder / "z")
            self.assertEqual(self.run_cli(), 1)
            (folder / "z").rename(folder / "x")
        (folder / "new").mkdir()
        self.assertEqual(self.run_cli(), 1)
        (folder / "new").rmdir()
        info = {"tools_count": 2, "tools": {"x": {"has_skill_md": True}, "y": {}}}
        self.registry.write_text(json.dumps(info), encoding="utf8")
        (folder / "x" / "SKILL.md").unlink()
        self.assertEqual(self.run_cli(), 1)
        self.assertEqual(self.readme.read_bytes(), b"1 directories\r\n")

    def test_ambiguous_registry_metadata_is_never_used_as_a_source(self):
        for value in ("NaN", "1e999", "Infinity", "-Infinity"):
            self.registry.write_text('{"tools_count":2,"tools":{"x":{},"y":{}},"other":' + value + "}",
                                     encoding="utf8")
            self.assertEqual(self.run_cli("--check"), 1)
        self.registry.write_text('{"tools_count":2,"tools":{"x":{},"y":{}}}', encoding="utf8")
        os.link(self.registry, self.registry.parent.parent / "outside.json")
        self.assertEqual(self.run_cli("--check"), 1)

    def test_reject_duplicate_registry_keys(self):
        self.registry.write_text('{"tools_count":2,"tools":{"x":{},"x":{},"y":{}}}', encoding="utf-8")
        self.assertEqual(self.run_cli(), 1)

    def test_interrupted_replace_does_not_truncate_original(self):
        self.readme.write_bytes(b"9 directories\n")
        before = sorted(self.readme.parent.iterdir())
        with mock.patch.object(os, "replace", side_effect=PermissionError):
            self.assertEqual(self.run_cli(), 1)
        self.assertEqual(self.readme.read_bytes(), b"9 directories\n")
        self.assertEqual(sorted(self.readme.parent.iterdir()), before)


if __name__ == "__main__":
    unittest.main()
