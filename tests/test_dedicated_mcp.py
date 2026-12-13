"""Remote service tests: no live SDK, model, network, or credentials."""
from concurrent.futures import Future
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from herdr_bridge import dedicated_mcp as service, dedicated_pilot as pilot
from herdr_bridge.dedicated_registry import DedicatedAgent, RegistryError
from herdr_bridge.dedicated_session import SessionStore


class InlineExecutor:
    def submit(self, fn, *args):
        result = Future()
        try:
            result.set_result(fn(*args))
        except BaseException as exc:
            result.set_exception(exc)
        return result


class RemoteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        folders = [root / name for name in ("worktree", "profile", "artifacts")]
        for folder in folders:
            folder.mkdir()
        self.agent = DedicatedAgent("pilot", folders[0], "pilot/fixture",
                                    folders[1], folders[2], frozenset({"task"}), True)
        self.store = SessionStore(self.agent)
        self.task = str(uuid.uuid4())
        self.thread = str(uuid.uuid4())
        self.turns = []
        for patcher in (
            patch.object(service, "os", SimpleNamespace(name="nt", environ={})),
            patch.object(service, "remote_registry", return_value={"pilot": self.agent}),
            patch.object(service, "remote_project", side_effect=self.resolve),
            patch.object(service, "_executor", InlineExecutor()),
            patch.object(pilot, "remote_project", side_effect=self.resolve),
            patch.object(pilot, "registered", return_value=self.agent),
            patch.object(pilot, "assert_no_legacy_terminal"),
            patch.object(pilot, "prepare_adapter", return_value=object()),
            patch.object(pilot, "open_writer", side_effect=self.writer),
            patch.object(pilot, "execute_turn", side_effect=self.turn),
            patch.object(service, "perform", side_effect=self.perform),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def resolve(self, name):
        if name != "pilot":
            raise RegistryError("REMOTE_AGENT_NOT_AUTHORIZED")
        return self.agent

    @contextmanager
    def writer(self, agent, config, thread_id):
        self.assertIn(thread_id, (None, self.thread))
        yield SimpleNamespace(id=self.thread), {}

    def turn(self, thread, restrictions, prompt):
        self.turns.append(prompt)
        return "approved-response"

    def perform(self, agent, mode, prompt, **kwargs):
        return pilot.perform(agent, mode, prompt, **kwargs,
            launch=lambda a, r, m: pilot.worker_entry([a.agent_id, r, m]))

    def submit(self):
        return service.submit_task("pilot", self.task, "Read README")

    def test_end_to_end_and_idempotency(self):
        result = self.submit()
        self.assertEqual(result["phase"], "completed")
        self.assertTrue(result["new_task"])
        self.assertEqual(len(self.turns), 1)
        self.assertTrue(self.turns[0].startswith(service.TASK_PREFIX))
        repeated = self.submit()
        self.assertFalse(repeated["new_task"])
        self.assertEqual(len(self.turns), 1)
        with self.assertRaisesRegex(RegistryError, "TASK_ID_CONFLICT"):
            service.submit_task("pilot", self.task, "different")
        self.assertEqual(service.get_task("pilot", self.task)["phase"], "completed")
        self.assertEqual(self.store.status(), {"phase": "idle", "has_thread": True})
        self.assertEqual(service.list_artifacts("pilot", self.task)["artifacts"][0]["artifact_id"],
                         "response")
        first = service.read_artifact("pilot", self.task, "response", 0, 8)
        last = service.read_artifact("pilot", self.task, "response", first["next_offset"])
        self.assertEqual(first["response_text"] + last["response_text"], "approved-response")
        self.assertTrue(last["eof"])
        self.assertNotIn("content", first)  # Reserved by some MCP response adapters.

    def test_remote_agent_views_have_no_local_paths_or_thread(self):
        result = service.list_agents()["agents"][0]
        self.assertEqual(result["agent_id"], "pilot")
        self.assertNotIn("profile", result)
        self.assertNotIn("worktree", result)
        self.assertNotIn("thread_id", result)
        with self.assertRaisesRegex(RegistryError, "REMOTE_AGENT_NOT_AUTHORIZED"):
            service.get_agent("another")

    def test_busy_human_blocks_submit(self):
        run = str(uuid.uuid4())
        self.store.claim(run)
        self.store.remember_thread(run, self.thread)
        self.store.finish(run, blocked=False)
        self.store.reserve_human(str(uuid.uuid4()))
        with self.assertRaisesRegex(RegistryError, "SESSION_NOT_AVAILABLE"):
            self.submit()
        self.assertEqual(self.turns, [])

    def test_local_artifacts_and_paths_not_accessible(self):
        folder = pilot.run_directory(self.agent, self.task, create=True)
        (folder / "response.txt").write_text("local-only")
        with self.assertRaisesRegex(RegistryError, "TASK_UNKNOWN"):
            service.read_artifact("pilot", self.task, "response")
        with self.assertRaisesRegex(RegistryError, "ARTIFACT_UNKNOWN"):
            service.read_artifact("pilot", self.task, "../config.json")
        with self.assertRaises(RegistryError):
            service.get_task("pilot", "../")

    def test_completed_artifact_hardlink_rejected(self):
        self.submit()
        path = pilot.run_directory(self.agent, self.task) / "response.txt"
        other = path.with_name("other.txt")
        try:
            os.link(path, other)
        except OSError:
            self.skipTest("hardlinks unavailable")
        with self.assertRaisesRegex(RegistryError, "ARTIFACT_INVALID"):
            service.read_artifact("pilot", self.task, "response")

    def test_revoked_before_worker_never_infers(self):
        def reject(name):
            raise RegistryError("REMOTE_AGENT_NOT_AUTHORIZED")
        with patch.object(pilot, "remote_project", side_effect=reject):
            result = self.submit()
        self.assertEqual(result["phase"], "failed")
        self.assertEqual(result["code"], "REMOTE_AGENT_NOT_AUTHORIZED")
        self.assertFalse(result["session_blocked"])
        self.assertEqual(self.turns, [])

    def test_uncertain_task_not_retried(self):
        with patch.object(service, "perform", side_effect=TimeoutError()):
            result = self.submit()
        self.assertEqual(result["phase"], "unknown")
        self.assertTrue(result["session_blocked"])
        self.assertEqual(self.store.status()["phase"], "blocked")
        self.assertFalse(self.submit()["new_task"])
        self.assertEqual(self.turns, [])

    def test_crash_left_accepted_is_unconfirmed(self):
        self.store.reserve_remote(self.task, "fixture")
        self.assertEqual(service.get_task("pilot", self.task)["phase"], "unconfirmed")
        with self.assertRaisesRegex(RegistryError, "SESSION_NOT_AVAILABLE"):
            service.submit_task("pilot", str(uuid.uuid4()), "another")

    def test_public_error_does_not_leak_raw_message(self):
        @service.public_tool
        def bad():
            raise RuntimeError("secret fixture")
        self.assertEqual(bad(), {"ok": False, "code": "UNEXPECTED_ERROR"})
