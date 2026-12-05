import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_bridge.browser import browse_directory, directory_entries


class BrowserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.child = self.root / "Repo com espaços"
        self.child.mkdir()
        (self.root / "alpha").mkdir()
        (self.root / "ignored.txt").write_text("ignored")
        self.messages = []

    def browse(self, actions, manual=None):
        choices = iter(actions)
        def choose(title, options, text=""):
            action = next(choices)
            self.assertIn(action, [v for v, _ in options] + [None])
            return action
        return browse_directory(choose, lambda *args: manual, self.messages.append, self.root)

    def test_only_sorted_directories(self):
        self.assertEqual([p.name for p in directory_entries(self.root)], ["alpha", "Repo com espaços"])

    def test_open_and_select(self):
        self.assertEqual(self.browse(["open:" + str(self.child), "select"]), self.child)

    def test_parent(self):
        self.assertEqual(self.browse(["open:" + str(self.child), "up", "select"]), self.root)

    def test_cancel(self):
        self.assertIsNone(self.browse([None]))

    def test_manual(self):
        self.assertEqual(self.browse(["manual", "select"], str(self.child)), self.child)

    def test_invalid_manual_keeps_current(self):
        self.assertEqual(self.browse(["manual", "select"], str(self.root / "missing")), self.root)
        self.assertTrue(self.messages)

    def test_drive_selection(self):
        with patch("herdr_bridge.browser.drive_roots", return_value=[self.child]):
            self.assertEqual(self.browse(["drives", str(self.child), "select"]), self.child)

    def test_inaccessible_listing(self):
        with patch("herdr_bridge.browser.directory_entries", side_effect=PermissionError("denied")):
            self.assertIsNone(self.browse(["cancel"]))
        self.assertTrue(self.messages)
