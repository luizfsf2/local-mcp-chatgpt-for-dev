"""Handoff tests using synthetic local state, no model, Herdr or credentials."""
import json
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
import uuid

from herdr_bridge import dedicated_handoff as handoff
from herdr_bridge.dedicated_registry import DedicatedAgent, RegistryError
from herdr_bridge.dedicated_session import SessionStore


class HumanHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.path = root / "config.json"
        self.path.write_text("{}")
        folders = [root / name for name in ("worktree", "profile", "artifacts")]
        for folder in folders:
            folder.mkdir()
        self.agent = DedicatedAgent("pilot", folders[0], "pilot/fixture",
                                    folders[1], folders[2], frozenset({"task"}), True)
        self.store = SessionStore(self.agent)
        self.thread_id = str(uuid.uuid4())
        run = str(uuid.uuid4())
        self.store.claim(run)
        self.store.remember_thread(run, self.thread_id)
        self.store.finish(run, blocked=False)
        self.lease = str(uuid.uuid4())
        fake_os = SimpleNamespace(name="nt", environ={})
        for patcher in (
            patch.object(handoff, "os", fake_os),
            patch.object(handoff, "sys", SimpleNamespace(executable=str(Path(sys.executable).resolve()))),
            patch.object(handoff, "registered_project", return_value=self.agent),
            patch.object(handoff, "assert_no_legacy_terminal"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_reservation_blocks_sdk_and_second_cli(self):
        self.assertEqual(self.store.reserve_human(self.lease), self.thread_id)
        with self.assertRaisesRegex(RegistryError, "SESSION_NOT_AVAILABLE"):
            self.store.claim(str(uuid.uuid4()))
        self.assertEqual(self.store.begin_human(self.lease), self.thread_id)
        with self.assertRaisesRegex(RegistryError, "HUMAN_LEASE_MISMATCH"):
            self.store.begin_human(self.lease)
        with self.assertRaisesRegex(RegistryError, "HUMAN_CLI_STILL_RUNNING"):
            handoff.return_to_sdk(self.agent, path=self.path)
        self.store.end_human(self.lease)
        self.assertEqual(handoff.return_to_sdk(self.agent, path=self.path),
                         {"phase": "idle", "has_thread": True})
        self.assertEqual(self.store.claim(str(uuid.uuid4())), self.thread_id)

    def test_revocation_rejects_delayed_launcher(self):
        self.store.reserve_human(self.lease)
        handoff.return_to_sdk(self.agent, path=self.path)
        with self.assertRaisesRegex(RegistryError, "HUMAN_LEASE_MISMATCH"):
            self.store.begin_human(self.lease)

    def test_return_race_rejects_cli_that_claimed_during_inventory(self):
        self.store.reserve_human(self.lease)
        with patch.object(handoff, "assert_no_legacy_terminal",
                          side_effect=lambda *args: self.store.begin_human(self.lease)):
            with self.assertRaisesRegex(RegistryError, "HUMAN_LEASE_MISMATCH"):
                handoff.return_to_sdk(self.agent, path=self.path)
        self.assertEqual(self.store.status()["phase"], "human_running")

    def test_live_terminal_blocks_return(self):
        self.store.reserve_human(self.lease)
        self.store.begin_human(self.lease)
        self.store.end_human(self.lease)
        with patch.object(handoff, "assert_no_legacy_terminal",
                          side_effect=RegistryError("PILOT_HERDR_WORKTREE_BUSY")):
            with self.assertRaisesRegex(RegistryError, "PILOT_HERDR_WORKTREE_BUSY"):
                handoff.return_to_sdk(self.agent, path=self.path)
        self.assertEqual(self.store.status()["phase"], "human_closed")

    def test_cli_uses_exact_thread_pinned_binary_profile_env(self):
        self.store.reserve_human(self.lease)
        codex = self.agent.artifacts / "codex.exe"
        env = {"CODEX_HOME": str(self.agent.profile)}
        with (patch.object(handoff, "local_preflight", return_value=(codex, env, {})),
              patch.object(handoff.subprocess, "run",
                           return_value=SimpleNamespace(returncode=0)) as run,
              patch("builtins.print")):
            self.assertEqual(handoff.human_entry([str(self.path), "pilot", self.lease]), 0)
            argv = run.call_args.args[0]
            self.assertEqual(argv, [str(codex), *handoff.override_arguments(),
                                    "resume", self.thread_id])
            self.assertEqual(run.call_args.kwargs["cwd"], self.agent.worktree)
            self.assertEqual(run.call_args.kwargs["env"], env)
            self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(self.store.status()["phase"], "human_closed")

    def test_cli_exception_does_not_release_writer(self):
        self.store.reserve_human(self.lease)
        with (patch.object(handoff, "local_preflight", return_value=("codex", {}, {})),
              patch.object(handoff.subprocess, "run", side_effect=OSError("fixture")),
              patch("builtins.print")):
            self.assertEqual(handoff.human_entry([str(self.path), "pilot", self.lease]), 1)
        self.assertEqual(self.store.status()["phase"], "human_running")

    def test_handoff_reserves_before_hc_run_and_labels_app(self):
        bridge = Mock(allow_launch=True)
        bridge._app_space.return_value = "fixture-space"
        def launched(*args, **kwargs):
            self.assertEqual(self.store.status()["phase"], "human_reserved")
            self.assertIn("herdr.space=fixture-space", args)
            self.assertNotIn("agent_bridge=yes", args)
            self.assertIn("sdk_handoff=yes", args)
            self.assertNotIn(self.thread_id, args)
            return json.dumps({"address": "t1"})
        bridge._call.side_effect = launched
        with (patch.object(handoff, "Bridge", return_value=bridge),
              patch.object(handoff, "perform",
                           return_value={"status": "PASS", "session_blocked": False})):
            result = handoff.handoff(self.agent, path=self.path)
        self.assertEqual(result["thread_id"], self.thread_id)
        self.assertEqual(result["phase"], "human_reserved")
        bridge._call.assert_called_once()

    def test_uncertain_hc_launch_retains_reservation(self):
        bridge = Mock(allow_launch=True)
        bridge._app_space.return_value = "fixture-space"
        bridge._call.side_effect = TimeoutError()
        with (patch.object(handoff, "Bridge", return_value=bridge),
              patch.object(handoff, "perform",
                           return_value={"status": "PASS", "session_blocked": False})):
            with self.assertRaisesRegex(RegistryError, "HUMAN_LAUNCH_UNCONFIRMED"):
                handoff.handoff(self.agent, path=self.path)
        self.assertEqual(self.store.status()["phase"], "human_reserved")

    def test_failed_preflight_never_launches(self):
        bridge = Mock(allow_launch=True)
        with (patch.object(handoff, "Bridge", return_value=bridge),
              patch.object(handoff, "perform",
                           return_value={"status": "FAIL", "session_blocked": False})):
            with self.assertRaisesRegex(RegistryError, "HUMAN_PREFLIGHT_FAILED"):
                handoff.handoff(self.agent, path=self.path)
        bridge._call.assert_not_called()
        self.assertEqual(self.store.status()["phase"], "idle")

    def test_boot_compiles(self):
        compile(handoff.HUMAN_BOOT, "<human-handoff>", "exec")


if __name__ == "__main__":
    unittest.main()
