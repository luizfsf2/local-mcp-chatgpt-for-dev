import json
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from herdr_bridge import dedicated_pilot as pilot, dedicated_adapter as adapter
from herdr_bridge.dedicated_registry import DedicatedAgent, RegistryError
from herdr_bridge.dedicated_session import SessionStore
from herdr_bridge.dedicated_supervisor import BOOT


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        paths = [root / name for name in ("worktree", "profile", "artifacts")]
        for path in paths:
            path.mkdir()
        self.agent = DedicatedAgent("pilot", paths[0], "pilot/herdr", paths[1],
                                    paths[2], frozenset({"task"}), True)
        self.thread_id = str(uuid.uuid4())
        gate = patch.object(pilot, "assert_no_legacy_terminal")
        gate.start()
        self.addCleanup(gate.stop)

    def test_durable_claim_blocks_second_owner(self):
        store = SessionStore(self.agent)
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        self.assertIsNone(store.claim(first))
        with self.assertRaisesRegex(RegistryError, "SESSION_NOT_AVAILABLE"):
            SessionStore(self.agent).claim(second)
        with self.assertRaisesRegex(RegistryError, "SESSION_OWNER_MISMATCH"):
            store.remember_thread(second, self.thread_id)
        store.remember_thread(first, self.thread_id)
        store.finish(first, blocked=False)
        self.assertEqual(SessionStore(self.agent).claim(second), self.thread_id)

    def test_shared_profile_does_not_share_thread_state(self):
        root = self.agent.artifacts.parent
        second_worktree = root / "second-worktree"
        second_artifacts = root / "second-artifacts"
        second_worktree.mkdir()
        second_artifacts.mkdir()
        other = replace(self.agent, agent_id="second", worktree=second_worktree,
                        branch="pilot/second", artifacts=second_artifacts)
        first_store, second_store = SessionStore(self.agent), SessionStore(other)
        first_run, second_run = str(uuid.uuid4()), str(uuid.uuid4())
        other_thread = str(uuid.uuid4())
        self.assertIsNone(first_store.claim(first_run))
        self.assertIsNone(second_store.claim(second_run))
        first_store.remember_thread(first_run, self.thread_id)
        second_store.remember_thread(second_run, other_thread)
        first_store.finish(first_run, blocked=False)
        second_store.finish(second_run, blocked=False)
        self.assertEqual(first_store.claim(str(uuid.uuid4())), self.thread_id)
        self.assertEqual(second_store.claim(str(uuid.uuid4())), other_thread)

    def test_registry_identity_changes_block_resume(self):
        SessionStore(self.agent).status()
        changed = replace(self.agent, branch="pilot/other")
        with self.assertRaisesRegex(RegistryError, "SESSION_IDENTITY_CHANGED"):
            SessionStore(changed).status()

    def test_unknown_outcome_blocks(self):
        def fail(*args):
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            pilot.perform(self.agent, "run", "test", allow_inference=True, launch=fail)
        self.assertEqual(SessionStore(self.agent).status()["phase"], "blocked")
        with self.assertRaisesRegex(RegistryError, "SESSION_NOT_AVAILABLE"):
            pilot.perform(self.agent, "check", launch=fail)

    def test_no_opt_in_means_no_worker(self):
        with self.assertRaisesRegex(RegistryError, "INFERENCE_OPT_IN_REQUIRED"):
            pilot.perform(self.agent, "run", "test", launch=self.fail)

    def launch_mock(self, agent, run_id, mode):
        return pilot.worker_entry([agent.agent_id, run_id, mode])

    def test_check_never_acquires_writer(self):
        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "prepare_adapter", return_value=object()) as preflight,
              patch.object(pilot, "open_writer") as writer):
            result = pilot.perform(self.agent, "check", launch=self.launch_mock)
            self.assertEqual(result["status"], "PASS")
            preflight.assert_called_once_with(self.agent, None)
            writer.assert_not_called()
            self.assertFalse(SessionStore(self.agent).status()["has_thread"])

    def test_preflight_diagnostic_sanitizes_missing_sdk(self):
        from importlib.metadata import PackageNotFoundError
        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "prepare_adapter", side_effect=PackageNotFoundError("private-path")),
              patch.object(pilot, "open_writer") as writer):
            result = pilot.perform(self.agent, "check", launch=self.launch_mock)
            self.assertEqual(result["code"], "ADAPTER_PREFLIGHT:SDK_PACKAGE_MISSING")
            self.assertFalse(result["session_blocked"])
            writer.assert_not_called()

    def test_run_logs_trace_failure_without_raw_secret(self):
        from herdr_bridge.core import BridgeError
        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "assert_no_legacy_terminal", side_effect=BridgeError("private-secret")),
              patch.object(pilot, "prepare_adapter") as prepare):
            result = pilot.perform(self.agent, "check", launch=self.fail)
            self.assertEqual(result["code"], "HERDR_PREFLIGHT:HERDR_ERROR")
            prepare.assert_not_called()
        folder = self.agent.artifacts / "runs" / result["run_id"]
        log = pilot.read_trace(folder)
        self.assertIn("HERDR_PREFLIGHT", log)
        self.assertNotIn("SUPERVISOR", log)
        self.assertFalse((folder / "worker.jsonl").exists())
        self.assertFalse(result["session_blocked"])
        self.assertEqual(SessionStore(self.agent).status()["phase"], "idle")
        self.assertIn("HERDR_ERROR", log)
        self.assertNotIn("private-secret", log)

    def test_herdr_inventory_only_in_parent_before_worker(self):
        order = []
        def gate(agent):
            order.append("parent")
        def launch(agent, run_id, mode):
            order.append("worker")
            request = pilot.read_json(pilot.run_directory(agent, run_id) / "request.json")
            self.assertIs(request["herdr_checked"], True)
            return self.launch_mock(agent, run_id, mode)
        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "assert_no_legacy_terminal", side_effect=gate),
              patch.object(pilot, "prepare_adapter", return_value=object())):
            result = pilot.perform(self.agent, "check", launch=launch)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(order, ["parent", "worker"])

    def test_worker_rejects_missing_parent_approval(self):
        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "prepare_adapter") as prepare):
            def launch(agent, run_id, mode):
                path = pilot.run_directory(agent, run_id) / "request.json"
                request = pilot.read_json(path)
                request["herdr_checked"] = False
                path.write_text(json.dumps(request))
                return self.launch_mock(agent, run_id, mode)
            result = pilot.perform(self.agent, "check", launch=launch)
            self.assertEqual(result["code"], "HERDR_PARENT_CHECK_REQUIRED")
            prepare.assert_not_called()

    def test_diagnostic_step_preserves_known_policy_and_hides_raw_error(self):
        from herdr_bridge.dedicated_policy import GateError
        for exc, expected in (
            (ModuleNotFoundError("private-path"), "SDK_IMPORT:IMPORT_FAILED"),
            (PermissionError("private-path"), "SDK_IMPORT:PERMISSION_DENIED"),
            (TypeError("private-path"), "SDK_IMPORT:TYPEERROR"),
            (GateError("CHATGPT_ACCOUNT_REQUIRED"), "CHATGPT_ACCOUNT_REQUIRED"),
        ):
            with self.subTest(expected=expected):
                with self.assertRaises(Exception) as caught:
                    with adapter.diagnostic_step("SDK_IMPORT"):
                        raise exc
                self.assertEqual(str(caught.exception), expected)

    def test_preflight_failure_retryable_after_clean_exit(self):
        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "prepare_adapter", side_effect=RegistryError("GIT_BRANCH_MISMATCH")),
              patch.object(pilot, "open_writer") as writer):
            result = pilot.perform(self.agent, "run", "test", allow_inference=True,
                                   launch=self.launch_mock)
            self.assertEqual(result["code"], "GIT_BRANCH_MISMATCH")
            self.assertFalse(result["session_blocked"])
            writer.assert_not_called()

    def test_new_then_exact_resume_and_artifact(self):
        acquired = []

        @contextmanager
        def writer(agent, config, thread_id):
            acquired.append(thread_id)
            yield SimpleNamespace(id=self.thread_id), {}

        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "prepare_adapter", return_value=object()),
              patch.object(pilot, "open_writer", side_effect=writer),
              patch.object(pilot, "execute_turn", return_value="result")):
            for _ in range(2):
                result = pilot.perform(self.agent, "run", "test", allow_inference=True,
                                       launch=self.launch_mock)
                self.assertEqual(result["status"], "PASS")
                folder = self.agent.artifacts / "runs" / result["run_id"]
                self.assertEqual((folder / "response.txt").read_text(), "result")
                self.assertFalse((folder / "request.json").exists())
        self.assertEqual(acquired, [None, self.thread_id])
        self.assertEqual(SessionStore(self.agent).status(), {"phase": "idle", "has_thread": True})

    def test_writer_error_keeps_session_blocked(self):
        @contextmanager
        def writer(*args):
            yield SimpleNamespace(id=self.thread_id), {}

        with (patch.object(pilot, "registered", return_value=self.agent),
              patch.object(pilot, "prepare_adapter", return_value=object()),
              patch.object(pilot, "open_writer", side_effect=writer),
              patch.object(pilot, "execute_turn", side_effect=RuntimeError("private"))):
            result = pilot.perform(self.agent, "run", "test", allow_inference=True,
                                   launch=self.launch_mock)
        self.assertEqual(result["code"], "UNEXPECTED_ERROR")
        self.assertTrue(result["session_blocked"])
        self.assertTrue(SessionStore(self.agent).status()["has_thread"])

    def test_git_identity_checks_common_repository_and_branch(self):
        common = self.agent.artifacts
        source = self.agent.profile
        replies = [str(self.agent.worktree), str(common), str(common),
                   self.agent.branch, next(iter(adapter.ORIGINS))]
        with patch.object(adapter, "fixed_command", side_effect=replies):
            self.assertEqual(adapter.git_identity(self.agent, "git", {}, source), common)
        replies[2] = str(source)
        with patch.object(adapter, "fixed_command", side_effect=replies):
            with self.assertRaisesRegex(RegistryError, "GIT_REPOSITORY_MISMATCH"):
                adapter.git_identity(self.agent, "git", {}, source)

    def test_invalid_native_id(self):
        for value in (None, "../other", "last"):
            with self.assertRaises(RegistryError):
                adapter.native_id(value)

    def test_worker_bootstrap_compiles(self):
        compile(BOOT, "<pilot-worker>", "exec")


if __name__ == "__main__":
    unittest.main()
