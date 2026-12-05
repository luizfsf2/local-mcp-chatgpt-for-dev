"""Profile discovery and launch arguments; no credentials or live CLI needed."""
import tempfile
import unittest
from pathlib import Path

from herdr_bridge.core import BridgeError
from herdr_bridge.profiles import discover_profiles, profile_command


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for name in (".claude", ".claude-hv", ".claude-personal", ".codex", ".codex-hv", "other"):
            (self.home / name).mkdir()
        (self.home / ".claude.json").write_text("not read")
        (self.home / ".codex-backup").write_text("not read")
        (self.home / "other" / ".claude-nested").mkdir()

    def test_claude_directories_only_default_first(self):
        self.assertEqual([p.name for p in discover_profiles("claude", self.home)],
                         [".claude", ".claude-hv", ".claude-personal"])

    def test_codex_directories_only(self):
        self.assertEqual([p.name for p in discover_profiles("codex", self.home)],
                         [".codex", ".codex-hv"])

    def test_empty_and_unknown(self):
        self.assertEqual(discover_profiles("codex", self.home / "other"), [])
        with self.assertRaises(BridgeError):
            discover_profiles("shell", self.home)

    def test_default(self):
        self.assertEqual(profile_command("claude", None), ["claude"])
        self.assertEqual(profile_command("codex", None), ["codex"])

    def test_posix(self):
        for agent, var in (("claude", "CLAUDE_CONFIG_DIR"), ("codex", "CODEX_HOME")):
            folder = self.home / ("." + agent + "-hv")
            self.assertEqual(profile_command(agent, folder, windows=False),
                             ["env", f"{var}={folder.resolve()}", agent])

    def test_windows_quotes_and_environment(self):
        folder = self.home / ".codex-o'brien"
        folder.mkdir()
        for agent, var in (("claude", "CLAUDE_CONFIG_DIR"), ("codex", "CODEX_HOME")):
            cmd = profile_command(agent, folder, windows=True)
            self.assertEqual(cmd[:4], ["powershell.exe", "-NoLogo", "-NoProfile", "-Command"])
            literal = str(folder.resolve()).replace("'", "''")
            self.assertEqual(cmd[4], f"$env:{var} = '{literal}'; & {agent}; exit $LASTEXITCODE")

    def test_missing_profile_rejected(self):
        with self.assertRaises(BridgeError):
            profile_command("claude", self.home / "missing")
