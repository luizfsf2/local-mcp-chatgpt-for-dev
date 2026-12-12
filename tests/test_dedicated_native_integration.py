"""Real Windows integration checks for the existing pilot, no auth or turns.

CI-only synthetic home and profile. No actual account, network operations,
personal profile or model inference. Exercises the shipped SDK and launcher.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from herdr_bridge import dedicated_adapter as adapter
from herdr_bridge import dedicated_supervisor as supervisor
from herdr_bridge.dedicated_policy import child_env, cli_flags, verify_cli_flags, verify_config
from herdr_bridge.dedicated_registry import DedicatedAgent


@unittest.skipUnless(os.name == "nt" and os.environ.get("HERDR_CI_PILOT_SMOKE") == "1",
                     "explicit Windows CI integration job required")
class NativePilotIntegration(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.profile = self.home / ".codex"
        self.profile.mkdir(parents=True)
        self.cwd = self.root / "worktree"
        self.cwd.mkdir()
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir()
        # No credentials or personal home. Keep Windows system variables.
        self.env = child_env(os.environ, self.profile)
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                        LOCALAPPDATA=str(self.home), APPDATA=str(self.home))
        self.agent = DedicatedAgent("ci-smoke", self.cwd, "fixture/ci",
                                    self.profile, self.artifacts,
                                    frozenset({"task"}), True)

    def test_pinned_binary_and_effective_overrides(self):
        from openai_codex import CodexConfig
        from openai_codex.client import CodexClient
        from openai_codex.generated.v2_all import ConfigReadResponse

        # Intentionally incompatible baseline that process overrides must
        # replace without writing the existing TOML.
        config_path = self.profile / "config.toml"
        original = b'approval_policy = "on-request"\nsandbox_mode = "workspace-write"\n'
        config_path.write_bytes(original)
        _, codex = adapter.resolve_binaries()
        self.assertEqual(adapter.fixed_command(codex, ["--version"], self.cwd, self.env),
                         "codex-cli " + adapter.VERSION)
        flags = cli_flags(adapter.fixed_command(
            codex, [*adapter.override_arguments(), "features", "list"], self.cwd, self.env))
        verify_cli_flags(flags)
        config = CodexConfig(codex_bin=str(codex), cwd=str(self.cwd), env=self.env,
                             config_overrides=adapter.pilot_overrides())
        rpc = CodexClient(config)
        try:
            rpc.start()
            rpc.initialize()
            response = rpc.request("config/read",
                                   {"includeLayers": False, "cwd": str(self.cwd)},
                                   response_model=ConfigReadResponse)
            effective = adapter.dump(response)["config"]
            verify_config(effective, effective=True, cli=flags)
            self.assertEqual(effective.get("model_provider"), "openai")
        finally:
            rpc.close()
        self.assertEqual(config_path.read_bytes(), original)

    def test_pinned_cli_supports_resume_with_policy_overrides(self):
        _, codex = adapter.resolve_binaries()
        help_text = adapter.fixed_command(
            codex, [*adapter.override_arguments(), "resume", "--help"], self.cwd, self.env)
        self.assertIn("SESSION_ID", help_text.upper())
        self.assertIn("--last", help_text)
        # Help only: no login, new thread or inference.

    def test_native_launcher_with_real_worker_bootstrap(self):
        # No authorized registry entry exists: worker_entry must return 1,
        # after importing the actual production modules in a native job.
        # Run with a deliberately absent synthetic config location.
        missing = self.root / "absent-config.json"
        with patch.dict(os.environ, {"HERDR_BRIDGE_CONFIG": str(missing)}):
            self.assertEqual(supervisor.run_worker(
                self.agent, str(uuid.uuid4()), "check"), 1)
        self.assertFalse(missing.exists())

    def test_native_launcher_runs_child_and_reaps_job(self):
        # The launcher itself is unchanged; only the fixture entrypoint is
        # substituted. A distinct exit code proves execution of both worker
        # and its child (rather than an import error).
        script = ("import subprocess,sys; "
                  "r=subprocess.run([sys.executable,'-I','-c','raise SystemExit(37)'],"
                  "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,"
                  "stderr=subprocess.DEVNULL); "
                  "raise SystemExit(41 if r.returncode==37 else 42)")
        command = [sys.executable, "-I", "-B", "-c", script]
        with patch.object(supervisor, "worker_command", return_value=command):
            self.assertEqual(supervisor.run_worker(
                self.agent, str(uuid.uuid4()), "check"), 41)


if __name__ == "__main__":
    unittest.main()
