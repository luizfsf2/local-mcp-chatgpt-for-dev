import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from herdr_bridge import dedicated_provision as provision
from herdr_bridge import dedicated_pilot as pilot
from herdr_bridge.dedicated_registry import RegistryError, load_registry


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.local = self.root / "local"
        self.local.mkdir()
        self.profile = self.root / ".codex-existing"
        self.profile.mkdir()
        (self.profile / "config.toml").write_text("# untouched\n")
        self.path = self.repo / "dedicated-agents.json"
        git = shutil.which("git")
        if git is None:
            self.skipTest("Git required")
        self.git = Path(git).resolve()
        self.git_run("init", "-b", "dev")
        self.git_run("config", "user.name", "Synthetic Test")
        self.git_run("config", "user.email", "synthetic@example.invalid")
        self.git_run("remote", "add", "origin",
                     "https://github.com/luizfsf2/local-mcp-chatgpt-for-dev.git")
        (self.repo / "README.md").write_text("synthetic\n")
        self.git_run("add", "README.md")
        self.git_run("commit", "-m", "fixture")
        for patcher in (
            patch.object(provision, "require_windows"),
            patch.object(provision, "selected_profile", return_value=self.profile),
            patch.object(provision.shutil, "which", return_value=str(self.git)),
            patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def git_run(self, *args):
        return subprocess.run([str(self.git), *args], cwd=self.repo,
                              capture_output=True, text=True, check=True).stdout.strip()

    def plan(self, identifier="pilot"):
        return provision.make_plan(self.repo, "dev", identifier,
                                   self.profile, repository=self.repo)

    def create(self, plan):
        return provision.provision(plan, path=self.path, repository=self.repo)

    def test_real_git_creation_and_idempotence(self):
        plan = self.plan()
        self.assertFalse(plan.worktree.exists())
        self.assertFalse(self.path.exists())
        (self.repo / "README.md").write_text("uncommitted\n")
        agent = self.create(plan)
        self.assertFalse(agent.enabled)
        self.assertFalse(load_registry(self.path).pilot_enabled)
        self.assertEqual(self.git_run("branch", "--show-current"), "dev")
        self.assertEqual((self.repo / "README.md").read_text(), "uncommitted\n")
        self.assertEqual((agent.worktree / "README.md").read_text(), "synthetic\n")
        self.assertEqual((self.profile / "config.toml").read_text(), "# untouched\n")
        before = self.path.read_bytes()
        self.assertEqual(self.create(plan), agent)
        self.assertEqual(self.path.read_bytes(), before)

    def test_shared_profile_creates_distinct_worktrees(self):
        a = self.create(self.plan("first"))
        b = self.create(self.plan("second"))
        self.assertEqual(a.profile, b.profile)
        self.assertNotEqual(a.worktree, b.worktree)
        self.assertNotEqual(a.branch, b.branch)
        self.assertNotEqual(a.artifacts, b.artifacts)

    def test_collision_never_adopts_or_deletes_existing_directory(self):
        plan = self.plan()
        plan.worktree.mkdir(parents=True)
        marker = plan.worktree / "keep.txt"
        marker.write_text("preserve")
        with self.assertRaisesRegex(RegistryError, "PROVISION_DESTINATION_EXISTS"):
            self.create(plan)
        self.assertEqual(marker.read_text(), "preserve")
        self.assertFalse(self.path.exists())
        self.assertFalse(plan.artifacts.exists())

    def test_existing_branch_blocks_before_directories(self):
        plan = self.plan()
        self.git_run("branch", plan.branch)
        with self.assertRaisesRegex(RegistryError, "PROVISION_BRANCH_EXISTS"):
            self.create(plan)
        self.assertFalse(plan.worktree.exists())
        self.assertFalse(plan.artifacts.exists())
        self.assertFalse(self.path.exists())

    def test_plan_changed_after_confirmation(self):
        plan = self.plan()
        self.git_run("commit", "--allow-empty", "-m", "changed")
        with self.assertRaisesRegex(RegistryError, "PROVISION_PLAN_CHANGED"):
            self.create(plan)
        self.assertFalse(plan.worktree.exists())

    def test_lock_conflict_preserves_lock(self):
        plan = self.plan()
        lock = self.path.with_name(self.path.name + ".provision.lock")
        lock.write_text("other")
        with self.assertRaisesRegex(RegistryError, "PROVISION_LOCK_PRESENT"):
            self.create(plan)
        self.assertEqual(lock.read_text(), "other")

    def test_failed_validation_keeps_disabled_then_explicit_enable(self):
        self.create(self.plan())
        def failed(agent, mode):
            self.assertEqual(mode, "check")
            self.assertTrue(agent.enabled)
            return {"status": "FAIL", "code": "TEST", "session_blocked": False}
        before = self.path.read_bytes()
        with self.assertRaisesRegex(RegistryError, "PROVISION_PREFLIGHT_FAILED:TEST"):
            provision.validate_and_enable("pilot", path=self.path, check=failed)
        self.assertEqual(self.path.read_bytes(), before)
        with patch.object(pilot, "REGISTRY", self.path):
            self.assertTrue(pilot.registered("pilot", "check").enabled)
            with self.assertRaisesRegex(RegistryError, "PILOT_DISABLED"):
                pilot.registered("pilot", "run")
        def passed(agent, mode):
            self.assertEqual(mode, "check")
            return {"status": "PASS", "code": "PILOT_FINISHED", "session_blocked": False}
        provision.validate_and_enable("pilot", path=self.path, check=passed)
        self.assertTrue(load_registry(self.path).resolve("pilot", "task").enabled)

    def test_unrelated_repo_rejected(self):
        other = self.root / "other"
        other.mkdir()
        subprocess.run([str(self.git), "init", "-b", "dev"], cwd=other,
                       capture_output=True, check=True)
        with self.assertRaisesRegex(RegistryError, "GIT_REPOSITORY_MISMATCH"):
            provision.make_plan(other, "dev", "pilot", self.profile, repository=self.repo)


if __name__ == "__main__":
    unittest.main()
