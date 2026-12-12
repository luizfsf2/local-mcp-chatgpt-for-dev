import copy
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from herdr_bridge import dedicated_projects as projects
from herdr_bridge.core import Bridge, BridgeError
from herdr_bridge.dedicated_registry import RegistryError
from herdr_bridge.profiles import profile_command


class ProjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.worktree = self.root / "phase-02"
        self.profile = self.root / ".codex-existing"
        self.profile.mkdir()
        local = self.root / "local"
        local.mkdir()
        self.git = shutil.which("git")
        if not self.git:
            self.skipTest("Git required")
        self.git_run(self.repo, "init", "-b", "dev")
        self.git_run(self.repo, "config", "user.name", "Fixture")
        self.git_run(self.repo, "config", "user.email", "fixture@example.invalid")
        self.git_run(self.repo, "remote", "add", "origin",
                     "https://github.com/luizfsf2/local-mcp-chatgpt-for-dev.git")
        (self.repo / "README.md").write_text("fixture\n")
        self.git_run(self.repo, "add", "README.md")
        self.git_run(self.repo, "commit", "-m", "fixture")
        self.git_run(self.repo, "worktree", "add", "-b", "refactor/v0.5-phase-02",
                     str(self.worktree))
        self.data = {"projects": {"herdr_phase": {
            "path": str(self.worktree), "agents": ["codex"],
            "agent_commands": {"codex": profile_command("codex", self.profile)}
        }}, "allow_launch": True, "allow_send": True}
        self.path = self.root / "config.json"
        for patcher in (patch.dict(os.environ, {"LOCALAPPDATA": str(local)}),
                        patch.object(projects, "selected_profile", return_value=self.profile)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def git_run(self, cwd, *args):
        return subprocess.run([self.git, *args], cwd=cwd, capture_output=True,
                              text=True, check=True).stdout.strip()

    def adopt(self):
        return projects.adopt_project(self.data, "herdr_phase", self.profile,
                                      repository=self.repo)

    def save(self, data):
        import json
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_adopt_existing_worktree_without_git_mutation(self):
        before = copy.deepcopy(self.data)
        (self.worktree / "README.md").write_text("dirty\n")
        refs = self.git_run(self.repo, "worktree", "list", "--porcelain")
        branches = self.git_run(self.repo, "branch", "--list")
        updated = self.adopt()
        self.assertEqual(self.data, before)
        self.assertEqual(updated["projects"]["herdr_phase"]["agent_commands"],
                         before["projects"]["herdr_phase"]["agent_commands"])
        self.assertEqual(self.git_run(self.repo, "worktree", "list", "--porcelain"), refs)
        self.assertEqual(self.git_run(self.repo, "branch", "--list"), branches)
        self.assertEqual((self.worktree / "README.md").read_text(), "dirty\n")
        agent = projects.registry_view(updated).agents["herdr_phase"]
        self.assertEqual(agent.worktree, self.worktree)
        self.assertFalse(agent.enabled)
        self.assertTrue(agent.artifacts.is_dir())

    def test_adopt_main_checkout_on_dedicated_branch(self):
        self.git_run(self.repo, "switch", "-c", "refactor/pilot-main")
        self.data["projects"]["herdr_phase"]["path"] = str(self.repo)
        updated = self.adopt()
        agent = projects.registry_view(updated).agents["herdr_phase"]
        self.assertEqual(agent.worktree, self.repo)
        self.assertEqual(agent.branch, "refactor/pilot-main")
        self.assertFalse(agent.enabled)

    def test_operator_ssh_alias_accepted(self):
        url = "git@github.com-luizfsf2:luizfsf2/local-mcp-chatgpt-for-dev.git"
        self.git_run(self.repo, "remote", "set-url", "origin", url)
        updated = self.adopt()
        self.assertFalse(projects.registry_view(updated).agents["herdr_phase"].enabled)
        self.assertEqual(self.git_run(self.repo, "config", "--local", "--get",
                                     "remote.origin.url"), url)

    def test_ssh_alias_lookalikes_and_other_repositories_rejected(self):
        for url in (
            "git@github.com-luizfsf2.example.invalid:luizfsf2/local-mcp-chatgpt-for-dev.git",
            "git@github.com-luizfsf2:someone/local-mcp-chatgpt-for-dev.git",
            "git@github.com-luizfsf2:luizfsf2/other.git",
        ):
            with self.subTest(url=url):
                self.git_run(self.repo, "remote", "set-url", "origin", url)
                with self.assertRaisesRegex(RegistryError, "GIT_ORIGIN_NOT_AUTHORIZED"):
                    self.adopt()
                self.assertFalse(projects.artifacts_root("herdr_phase").exists())

    def test_main_checkout_on_primary_branch_rejected(self):
        self.data["projects"]["herdr_phase"]["path"] = str(self.repo)
        with self.assertRaisesRegex(RegistryError, "REGISTRY_BRANCH_INVALID_OR_SHARED"):
            self.adopt()
        self.assertFalse(projects.artifacts_root("herdr_phase").exists())

    def test_disabled_allows_check_not_run(self):
        updated = self.adopt()
        self.save(updated)
        self.assertTrue(projects.registered_project("herdr_phase", "check", path=self.path).enabled)
        with self.assertRaisesRegex(RegistryError, "PILOT_DISABLED"):
            projects.registered_project("herdr_phase", "run", path=self.path)
        updated["projects"]["herdr_phase"]["sdk"]["enabled"] = True
        self.save(updated)
        self.assertTrue(projects.registered_project("herdr_phase", "run", path=self.path).enabled)

    def test_remote_opt_in_is_independent_and_revocable(self):
        data = self.adopt()
        sdk = data["projects"]["herdr_phase"]["sdk"]
        self.save(data)
        self.assertEqual(projects.remote_registry(self.path), {})
        sdk["enabled"] = True
        self.save(data)
        self.assertEqual(projects.remote_registry(self.path), {})
        sdk["remote"] = True
        self.save(data)
        self.assertEqual(set(projects.remote_registry(self.path)), {"herdr_phase"})
        sdk["remote"] = False
        self.save(data)
        with self.assertRaisesRegex(RegistryError, "REMOTE_AGENT_NOT_AUTHORIZED"):
            projects.remote_project("herdr_phase", path=self.path)

    def test_existing_artifacts_not_adopted(self):
        target = projects.artifacts_root("herdr_phase")
        target.mkdir(parents=True)
        marker = target / "keep.txt"
        marker.write_text("preserve")
        with self.assertRaisesRegex(RegistryError, "PILOT_ARTIFACTS_ALREADY_EXIST"):
            self.adopt()
        self.assertEqual(marker.read_text(), "preserve")

    def test_hc_exit_diagnostic_is_sanitized(self):
        from types import SimpleNamespace
        from herdr_bridge.dedicated_trace import trace_file, read_trace
        with (patch.object(projects.shutil, "which", return_value="fixture-hc"),
              patch.object(projects.subprocess, "run", return_value=SimpleNamespace(
                  returncode=9, stderr="named pipe private-secret", stdout="")),
              trace_file(self.root, "worker")):
            with self.assertRaisesRegex(RegistryError, "HERDR_COMMAND_EXIT:IPC_ERROR"):
                projects.pilot_hc("hc", ["ls", "--all", "--json"])
        trace = read_trace(self.root)
        self.assertIn('"returncode": 9', trace)
        self.assertIn("IPC_ERROR", trace)
        self.assertNotIn("private-secret", trace)

    def test_hc_missing_and_unapproved_command(self):
        with patch.object(projects.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RegistryError, "HERDR_EXECUTABLE_NOT_FOUND"):
                projects.pilot_hc("hc", ["ls", "--all", "--json"])
        with self.assertRaisesRegex(RegistryError, "PILOT_HERDR_COMMAND_NOT_ALLOWED"):
            projects.pilot_hc("hc", ["kill", "t1"])

    def test_legacy_terminal_gate(self):
        updated = self.adopt()
        agent = projects.registry_view(updated).agents["herdr_phase"]
        self.save(updated)
        with patch.object(Bridge, "_ls", return_value=[
            {"address": "t1", "state": "live", "cwd": str(self.worktree)}]):
            with self.assertRaisesRegex(RegistryError, "PILOT_HERDR_WORKTREE_BUSY"):
                projects.assert_no_legacy_terminal(agent, self.path)
        with patch.object(Bridge, "_ls", return_value=[
            {"address": "t1", "state": "finished", "cwd": str(self.worktree)}]):
            projects.assert_no_legacy_terminal(agent, self.path)

    def test_enabled_project_blocks_legacy_launch_including_alias(self):
        updated = self.adopt()
        updated["projects"]["herdr_phase"]["sdk"]["enabled"] = True
        updated["projects"]["alias"] = {"path": str(self.worktree), "agents": ["codex"]}
        self.save(updated)
        bridge = Bridge(self.path, runner=lambda *args: self.fail("must not call hc"))
        for name in ("herdr_phase", "alias"):
            with self.assertRaisesRegex(BridgeError, "reservado ao piloto SDK"):
                bridge.start_agent(name, "codex")
