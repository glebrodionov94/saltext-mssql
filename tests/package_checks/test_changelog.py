"""Offline regression tests for the Towncrier release gate."""

import runpy
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(ROOT / "tools/check_changelog.py"))
MIGRATE = TOOL["migrate"]
CHECK = TOOL["check"]


class ChangelogTests(unittest.TestCase):
    """Check release notes independently of the SQL and Salt runtimes."""

    @unittest.skipUnless(find_spec("towncrier"), "requires the changelog extra")
    def test_project_draft(self):
        """Check every current note against real Towncrier without consuming it."""
        notes = list((ROOT / "changelog").rglob("*.md"))
        before = {path: path.read_bytes() for path in notes}
        draft = TOOL["render"]()
        self.assertEqual(before, {path: path.read_bytes() for path in notes})
        self.assertEqual(CHECK(ROOT / "changelog", draft), len(notes))

    def test_migration(self):
        """Legacy paths move once, preserving root notes and exact bytes."""
        expected = {
            "added/1.feature.md": "1.added.md",
            "added/12.md": "12.added.md",
            "fixed/+protocol-path.md": "+protocol-path.fixed.md",
        }
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            for source in expected:
                (folder / source).parent.mkdir(exist_ok=True)
                (folder / source).write_bytes(source.encode() + b"\r\n")
            existing = folder / "6.added.md"
            existing.write_bytes(b"existing")
            self.assertEqual(MIGRATE(folder), expected)
            self.assertEqual(MIGRATE(folder), {})
            self.assertEqual(existing.read_bytes(), b"existing")
            for source, target in expected.items():
                self.assertFalse((folder / source).exists())
                self.assertEqual((folder / target).read_bytes(), source.encode() + b"\r\n")

    def test_conflict_prevents_partial_migration(self):
        """A later conflict must not move any earlier fragment."""
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "added").mkdir()
            (folder / "added/7.md").write_bytes(b"first")
            (folder / "added/8.md").write_bytes(b"second")
            (folder / "8.added.md").write_bytes(b"new")
            with self.assertRaisesRegex(ValueError, "8.added.md"):
                MIGRATE(folder)
            self.assertTrue((folder / "added/7.md").exists())
            self.assertEqual((folder / "8.added.md").read_bytes(), b"new")

    def test_issue_link_must_belong_to_the_note(self):
        """A different issue or a link on another bullet is not sufficient."""
        link = "[#6](https://github.com/glebrodionov94/saltext-mssql/issues/6)"
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "6.added.md").write_bytes(b"First note.")
            for wrong in ("", link.replace("6", "60"), f"\n- Other note. {link}"):
                with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "6.added.md"):
                    CHECK(folder, f"- First note. {wrong}")
            self.assertEqual(CHECK(folder, f"- First note. {link}"), 1)

    def test_unlinked_note_cannot_disappear(self):
        """An unlinked note requires its own full bullet."""
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "+agent.added.md").write_bytes(b"Agent note.")
            with self.assertRaisesRegex(ValueError, "agent.added.md"):
                CHECK(folder, "- Missing Agent note.")

    def test_bad_path_cannot_hide_behind_an_identical_note(self):
        """Reject nested notes and unknown or missing categories."""
        for name in ("added/+agent.md", "+agent.feature.md", "+agent.md"):
            with self.subTest(name=name), TemporaryDirectory() as temp:
                folder = Path(temp)
                (folder / name).parent.mkdir(exist_ok=True)
                (folder / name).write_bytes(b"Same note.")
                with self.assertRaisesRegex(ValueError, "Invalid fragment"):
                    CHECK(folder, "- Same note.")

    def test_migration_refuses_unknown_issue_name(self):
        """Do not invent an issue number from an unexpected suffix."""
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "added").mkdir()
            (folder / "added/8.feature.md").write_bytes(b"legacy")
            with self.assertRaisesRegex(ValueError, "Invalid fragment"):
                MIGRATE(folder)
