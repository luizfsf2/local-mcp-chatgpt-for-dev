"""Regression tests for the shared persistent conversation manager."""
import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from herdr_bridge import Bridge, BridgeError
from herdr_bridge.lifecycle import launch_lock, manage_conversation
from herdr_bridge.native_sessions import ConversationStore
from herdr_bridge.profiles import profile_command


class FakeCore:
    def __init__(self, project, on_run=None, fail=False):
        self.project = project
        self.entries = []
        self.calls = []
        self.on_run = on_run
        self.fail = fail
        self.read_output = ""
        self.transient_shell_reads = 0

    def __call__(self, exe, args, timeout):
        self.calls.append(args)
        if args[0] == "ls":
            return json.dumps({"terminals": self.entries})
        if args[0] == "get":
            addr = args[-1]
            row = next((item for item in self.entries if item["address"] == addr), None)
            if row and self.transient_shell_reads:
                self.transient_shell_reads -= 1
                row["foreground"] = {"name": "powershell.exe"}
                result = json.loads(json.dumps(row))
                row.pop("foreground", None)
                return json.dumps({"terminal": result})
            return json.dumps({"terminal": row})
        if args[0] == "read":
            return self.read_output
        if args[0] == "run":
            if self.fail:
                raise BridgeError("simulated launch failure")
            agent = next((args[i + 1].split("=", 1)[1]
                          for i, value in enumerate(args[:-1])
                          if value == "--label" and args[i + 1].startswith("agent=")), "claude")
            name = args[args.index("--name") + 1]
            self.entries = [{
                "address": "t81", "name": name, "cwd": str(self.project),
                "state": "live", "agent": agent,
                "status": {"app": "claude-code" if agent == "claude" else "codex",
                           "state": "idle"},
                "labels": {"agent_bridge": "yes", "project": "demo", "agent": agent},
            }]
            if self.on_run:
                self.on_run(args)
            return json.dumps({"address": "t81"})
        raise AssertionError(args)

    def add_live_claude(self, project):
        self.entries = [{
            "address": "t81", "name": "bridge-claude", "cwd": str(project),
            "state": "live", "agent": "claude", "status": {"app": "claude-code", "state": "idle"},
            "labels": {"agent_bridge": "yes", "project": "demo", "agent": "claude"},
        }]


class ConversationLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "repo"
        self.project.mkdir()
        self.config_path = self.root / "config.json"
        self.config = {
            "projects": {"demo": {"path": str(self.project), "agents": ["claude", "codex"]}},
            "agent_commands": {"claude": ["claude"], "codex": ["codex"]},
            "allow_launch": True, "attached_sessions": {},
        }
        self.core = FakeCore(self.project)
        self.bridge = self.make_bridge()

    def make_bridge(self):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        return Bridge(self.config_path, self.core)

    def test_claude_creation_then_confirmed_reconnection(self):
        created = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(created["action"], "created")
        session_id = created["conversation_id"]
        launch_call = [call for call in self.core.calls if call[0] == "run"][-1]
        self.assertIn("--session-id", launch_call)
        self.assertIn(session_id, launch_call)
        self.core.add_live_claude(self.project)
        reopened = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(reopened["action"], "reconnected")
        self.assertEqual(reopened["conversation_id"], session_id)
        self.assertEqual(sum(call[0] == "run" for call in self.core.calls), 1)

    def test_closed_claude_recovers_exact_id(self):
        created = manage_conversation(self.bridge, "demo", "claude")
        session_id = created["conversation_id"]
        self.core.entries = []
        recovered = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(recovered["action"], "recovered")
        self.assertEqual(recovered["conversation_id"], session_id)
        launch_call = [call for call in self.core.calls if call[0] == "run"][-1]
        self.assertEqual(launch_call[-3:], ["claude", "--resume", session_id])

    def test_explicit_new_conversation_preserves_old_record(self):
        first = manage_conversation(self.bridge, "demo", "claude")
        second = manage_conversation(self.bridge, "demo", "claude", new_conversation=True)
        records = ConversationStore(self.config_path).records("demo", "claude")
        self.assertNotEqual(first["conversation_id"], second["conversation_id"])
        self.assertEqual(len(records), 2)

    def test_profile_change_blocks_recovery(self):
        profile_a = self.root / ".claude-a"
        profile_b = self.root / ".claude-b"
        profile_a.mkdir()
        profile_b.mkdir()
        self.config["projects"]["demo"]["agent_commands"] = {
            "claude": profile_command("claude", profile_a, windows=False)
        }
        self.bridge = self.make_bridge()
        created = manage_conversation(self.bridge, "demo", "claude")
        self.config["projects"]["demo"]["agent_commands"]["claude"] = profile_command(
            "claude", profile_b, windows=False)
        self.bridge = self.make_bridge()
        self.core.entries = []
        result = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(result["recovery_state"], "profile_mismatch")
        self.assertEqual(sum(call[0] == "run" for call in self.core.calls), 1)

    def test_launch_failure_is_visible_and_does_not_repeat(self):
        self.core.fail = True
        first = manage_conversation(self.bridge, "demo", "claude")
        second = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(first["recovery_state"], "launch_failed")
        self.assertEqual(second["recovery_state"], "previous_launch_failed")
        self.assertEqual(sum(call[0] == "run" for call in self.core.calls), 1)

    def test_cli_exiting_before_confirmation_marks_conversation_unavailable(self):
        def exit_immediately(_args):
            self.core.entries[0]["state"] = "finished"
            self.core.entries[0]["exit_code"] = 2
            self.core.read_output = (
                "ordinary conversation text\nError: bad option at C:\\Users\\alice; "
                "ANTHROPIC_API_KEY=sk-ant-1234567890abcdef"
            )

        self.core.on_run = exit_immediately
        result = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(result["recovery_state"], "agent_exited_on_start")
        self.assertIsNotNone(result["conversation_id"])
        saved = ConversationStore(self.config_path).records("demo", "claude")
        self.assertEqual(saved[0]["status"], "unavailable")
        self.assertEqual(result["failure"]["exit_code"], 2)
        self.assertIn("bad option", result["failure"]["message"])
        self.assertNotIn("ordinary conversation text", result["failure"]["message"])
        self.assertNotIn("alice", result["failure"]["message"])
        self.assertNotIn("sk-ant-1234567890abcdef", result["failure"]["message"])
        self.assertEqual(saved[0]["failure"]["message"], result["failure"]["message"])

    def test_failed_claude_start_can_retry_same_id_after_terminal_finished(self):
        self.core.on_run = lambda _args: self.core.entries[0].update(
            state="finished", exit_code=2)
        failed = manage_conversation(self.bridge, "demo", "claude")
        cid = failed["conversation_id"]
        self.core.on_run = None
        retried = manage_conversation(self.bridge, "demo", "claude", retry_failed=True)
        self.assertEqual(retried["action"], "created")
        self.assertEqual(retried["conversation_id"], cid)
        run_calls = [call for call in self.core.calls if call[0] == "run"]
        self.assertEqual(len(run_calls), 2)
        self.assertIn(cid, run_calls[1])

    def test_retry_blocked_while_failed_terminal_may_be_live(self):
        def return_to_shell(_args):
            self.core.entries[0]["state"] = "live"
            self.core.entries[0]["foreground"] = {"name": "powershell.exe"}
        self.core.on_run = return_to_shell
        failed = manage_conversation(self.bridge, "demo", "claude")
        self.assertFalse(failed["retry_safe"])
        retry = manage_conversation(self.bridge, "demo", "claude", retry_failed=True)
        self.assertEqual(retry["recovery_state"], "retry_blocked_terminal_active")
        self.assertEqual(sum(call[0] == "run" for call in self.core.calls), 1)

    def test_transient_powershell_observation_does_not_fail_claude_start(self):
        self.core.transient_shell_reads = 1
        result = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(result["action"], "created")
        self.assertEqual(result["recovery_state"], "registered")

    def test_legacy_finished_session_id_is_never_guessed(self):
        self.core.entries = [{
            "address": "t12", "name": "legacy", "cwd": str(self.project),
            "state": "finished", "agent": "claude", "status": "done",
            "labels": {"agent_bridge": "yes", "project": "demo", "agent": "claude"},
        }]
        result = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(result["recovery_state"], "legacy_id_unknown")
        self.assertFalse(any(call[0] == "run" for call in self.core.calls))

    def test_launch_lock_blocks_competing_invocation(self):
        with launch_lock(self.config_path):
            with self.assertRaises(BridgeError):
                manage_conversation(self.bridge, "demo", "claude")
        self.assertFalse(any(call[0] == "run" for call in self.core.calls))

    def test_codex_session_id_is_matched_by_new_rollout_and_worktree(self):
        codex_home = self.root / ".codex-hv"
        profile = codex_home
        profile.mkdir()
        self.config["projects"]["demo"].setdefault("agent_commands", {})["codex"] = profile_command(
            "codex", profile, windows=False)
        rollout = codex_home / "sessions" / "2026" / "rollout-one.jsonl"
        session_id = str(uuid.uuid4())

        def write_rollout(_args):
            rollout.parent.mkdir(parents=True)
            rollout.write_text(json.dumps({
                "type": "session_meta", "payload": {"id": session_id, "cwd": str(self.project)}
            }) + "\n", encoding="utf-8")

        self.core.on_run = write_rollout
        self.bridge = self.make_bridge()
        result = manage_conversation(self.bridge, "demo", "codex", codex_wait_seconds=0.2)
        self.assertEqual(result["conversation_id"], session_id)
        self.assertEqual(ConversationStore(self.config_path).get("demo", "codex", profile)["session_id"],
                         session_id)

    def test_codex_closed_conversation_recovers_exact_id(self):
        codex_home = self.root / ".codex-hv"
        codex_home.mkdir()
        self.config["projects"]["demo"].setdefault("agent_commands", {})["codex"] = profile_command(
            "codex", codex_home, windows=False)
        session_id = str(uuid.uuid4())
        ConversationStore(self.config_path).save(
            "demo", "codex", session_id, self.project, codex_home,
            terminal="t39", status="active")
        self.core.entries = []
        self.bridge = self.make_bridge()
        result = manage_conversation(self.bridge, "demo", "codex")
        self.assertEqual(result["action"], "recovered")
        self.assertEqual(result["conversation_id"], session_id)
        launch_call = next(call for call in self.core.calls if call[0] == "run")
        self.assertEqual(launch_call[-3:], ["codex", "resume", session_id])

    def test_unknown_native_id_is_not_replaced_by_another_session(self):
        unknown_id = str(uuid.uuid4())
        ConversationStore(self.config_path).save(
            "demo", "claude", unknown_id, self.project, terminal="t5")
        self.core.fail = True
        first = manage_conversation(self.bridge, "demo", "claude")
        second = manage_conversation(self.bridge, "demo", "claude")
        self.assertEqual(first["recovery_state"], "launch_failed")
        self.assertEqual(second["recovery_state"], "previous_launch_failed")
        self.assertEqual(sum(call[0] == "run" for call in self.core.calls), 1)

    def test_codex_concurrent_new_rollouts_are_not_misassigned(self):
        codex_home = self.root / ".codex-hv"
        codex_home.mkdir()
        self.config["projects"]["demo"].setdefault("agent_commands", {})["codex"] = profile_command(
            "codex", codex_home, windows=False)

        def write_rollouts(_args):
            folder = codex_home / "sessions" / "2026"
            folder.mkdir(parents=True)
            for number in (1, 2):
                path = folder / f"rollout-{number}.jsonl"
                path.write_text(json.dumps({
                    "type": "session_meta", "payload": {
                        "id": str(uuid.uuid4()), "cwd": str(self.project)}
                }) + "\n", encoding="utf-8")

        self.core.on_run = write_rollouts
        self.bridge = self.make_bridge()
        result = manage_conversation(self.bridge, "demo", "codex", codex_wait_seconds=0.2)
        self.assertEqual(result["recovery_state"], "unavailable_id")
        saved = ConversationStore(self.config_path).records("demo", "codex")
        self.assertIsNone(saved[0]["session_id"])

    def test_codex_id_can_be_bound_after_initial_terminal_launch(self):
        codex_home = self.root / ".codex-hv"
        codex_home.mkdir()
        self.config["projects"]["demo"].setdefault("agent_commands", {})["codex"] = profile_command(
            "codex", codex_home, windows=False)
        self.bridge = self.make_bridge()
        created = manage_conversation(self.bridge, "demo", "codex", codex_wait_seconds=0)
        self.assertEqual(created["recovery_state"], "unavailable_id")
        self.assertIsNone(created["conversation_id"])
        session_id = str(uuid.uuid4())
        rollout = codex_home / "sessions" / "2026" / "rollout-later.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text(json.dumps({
            "type": "session_meta", "payload": {"id": session_id, "cwd": str(self.project)}
        }) + "\n", encoding="utf-8")
        self.core.add_live_claude(self.project)
        # The same Herdr terminal now reports Codex and retains its address.
        self.core.entries[0]["agent"] = "codex"
        self.core.entries[0]["status"] = {"app": "codex", "state": "idle"}
        self.core.entries[0]["labels"]["agent"] = "codex"
        connected = manage_conversation(self.bridge, "demo", "codex", codex_wait_seconds=0)
        self.assertEqual(connected["action"], "reconnected")
        self.assertEqual(connected["conversation_id"], session_id)


if __name__ == "__main__":
    unittest.main()
