"""Acceptance probe fixture; no inference, network, or personal profile."""
from contextlib import redirect_stderr
import io
import unittest
import uuid

from scripts import verify_dedicated_mcp as probe


class FakeClient:
    def __init__(self):
        self.pending = False
        self.calls = []
        self.count = 0
        self.task_id = None
        self.response = probe.MARKER

    def initialize(self):
        self.calls.append("initialize")

    def tool(self, name, **args):
        self.calls.append(name)
        if name == "list_agents":
            return {"ok": True, "agents": [{"agent_id": "pilot"}]}
        if name == "get_agent":
            return {"ok": True, "phase": "idle", "has_thread": True, "available": True}
        if name == "submit_task":
            self.count += 1
            self.task_id = args["request_id"]
            return {"ok": True, "task_id": self.task_id,
                    "new_task": self.count == 1,
                    "phase": "accepted" if self.count == 1 else "completed"}
        if name == "get_task":
            return {"ok": True, "phase": "completed",
                    "code": "PILOT_FINISHED", "session_blocked": False}
        if name == "list_artifacts":
            return {"ok": True, "artifacts": [{"artifact_id": "response"}]}
        if name == "read_artifact":
            if args["artifact_id"] != "response":
                return {"ok": False, "code": "ARTIFACT_UNKNOWN"}
            return {"ok": True, "eof": True, "response_text": self.response}
        raise AssertionError(name)


class ProbeTests(unittest.TestCase):
    def test_default_no_inference(self):
        client = FakeClient()
        result = probe.probe(client, "pilot")
        self.assertEqual(result["protocol"], "PASS")
        self.assertNotIn("submit_task", client.calls)

    def test_fixed_live_canary(self):
        client = FakeClient()
        task_id = str(uuid.uuid4())
        with redirect_stderr(io.StringIO()):
            result = probe.probe(client, "pilot", True, task_id, pause=lambda _: None)
        self.assertEqual(result["response"], probe.MARKER)
        self.assertEqual(result["task_id"], task_id)
        self.assertEqual(client.count, 2)
        self.assertFalse(client.pending)

    def test_wrong_response_fails_without_new_task(self):
        client = FakeClient()
        client.response = "different"
        with redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(probe.ProbeError, "CANARY_RESPONSE_MISMATCH"):
                probe.probe(client, "pilot", True, pause=lambda _: None)
        self.assertEqual(client.count, 2)

    def test_unauthorized_agent_cannot_submit(self):
        client = FakeClient()
        with self.assertRaisesRegex(probe.ProbeError, "REMOTE_AGENT_NOT_AUTHORIZED"):
            probe.probe(client, "other", True)
        self.assertEqual(client.count, 0)
