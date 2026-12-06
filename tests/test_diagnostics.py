"""Lifecycle instrumentation and native session ID parsing tests."""
import json
import tempfile
import unittest
from pathlib import Path

from herdr_bridge.audit import LifecycleAudit, profile_label, safe_snapshot
from herdr_bridge.native_sessions import (
    extract_claude_session_id, extract_codex_session_id, recovery_command,
    new_claude_session, ConversationStore,
)
from herdr_bridge.profiles import profile_command


class DiagnosticsTests(unittest.TestCase):
    def test_snapshot_uses_only_safe_metadata(self):
        snap = safe_snapshot({
            "address": "t7", "state": "live", "cwd": "C:/work/repo",
            "pid": 1234, "status": {"app": "claude-code", "state": "idle"},
            "foreground": {"name": "claude.exe", "pid": 1234},
            "screen": "private conversation", "token": "secret",
        }, profile=".claude-hv (C:/Users/me/.claude-hv)")
        self.assertEqual((snap["terminal"], snap["pid"], snap["agent"]), ("t7", 1234, "claude"))
        self.assertNotIn("screen", snap)
        self.assertNotIn("token", snap)

    def test_audit_jsonl_roundtrip_and_secret_exclusion(self):
        with tempfile.TemporaryDirectory() as folder:
            audit = LifecycleAudit(Path(folder) / "config.json")
            audit.write("lifecycle_decision", decision="reuse", terminal="t7")
            text = audit.path.read_text(encoding="utf-8")
            self.assertNotIn("token", text)
            self.assertEqual(audit.read()[0]["terminal"], "t7")

    def test_profile_label_does_not_log_command(self):
        self.assertEqual(profile_label("claude", [
            "powershell.exe", "-Command",
            "$env:CLAUDE_CONFIG_DIR = 'C:/Users/me/.claude-hv'; & claude",
        ]), ".claude-hv (C:/Users/me/.claude-hv)")
        self.assertEqual(profile_label("codex", ["env", "CODEX_HOME=C:/Users/me/.codex-hv", "codex"]),
                         ".codex-hv (C:/Users/me/.codex-hv)")

    def test_native_session_ids_extracted_without_returning_content(self):
        claude_id = "123e4567-e89b-42d3-a456-426614174000"
        codex_id = "123e4567-e89b-42d3-a456-426614174001"
        with tempfile.TemporaryDirectory() as folder:
            claude = Path(folder) / "claude.jsonl"
            codex = Path(folder) / "codex.jsonl"
            claude.write_text(json.dumps({"sessionId": claude_id, "message": "private"}) + "\n")
            codex.write_text(json.dumps({"type": "session_meta", "payload": {"id": codex_id}}) + "\n" +
                             json.dumps({"type": "message", "text": "private"}) + "\n")
            self.assertEqual(extract_claude_session_id(claude), claude_id)
            self.assertEqual(extract_codex_session_id(codex), codex_id)
            self.assertEqual(recovery_command("claude", claude_id), ["claude", "--resume", claude_id])
            self.assertEqual(recovery_command("codex", codex_id), ["codex", "resume", codex_id])
            profile = Path(folder) / ".claude-hv"
            profile.mkdir()
            resumed = recovery_command("claude", claude_id, profile, windows=False)
            self.assertEqual(resumed, ["env", f"CLAUDE_CONFIG_DIR={profile.resolve()}",
                                       "claude", "--resume", claude_id])
            codex_profile = Path(folder) / ".codex-hv"
            codex_profile.mkdir()
            resumed_codex = recovery_command("codex", codex_id, codex_profile, windows=True)
            self.assertIn("$env:CODEX_HOME = ", resumed_codex[-1])
            self.assertIn("& codex 'resume' '" + codex_id + "'", resumed_codex[-1])
            self.assertNotIn("--last", " ".join(resumed_codex))

    def test_invalid_native_session_ids_rejected(self):
        with self.assertRaises(ValueError):
            recovery_command("claude", "not-a-uuid")
        with self.assertRaises(ValueError):
            recovery_command("unknown", "123e4567-e89b-42d3-a456-426614174000")

    def test_claude_start_uses_explicit_uuid(self):
        session_id, command = new_claude_session(windows=False)
        self.assertEqual(command, ["claude", "--session-id", session_id])
        self.assertEqual(len(session_id), 36)

    def test_claude_windows_profile_quotes_explicit_session_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / ".claude-hv"
            profile.mkdir()
            command = profile_command(
                "claude", profile, windows=True,
                cli_args=["--session-id", "123e4567-e89b-42d3-a456-426614174000"],
            )
            self.assertIn("$env:CLAUDE_CONFIG_DIR =", command[-1])
            self.assertIn("& claude '--session-id' '123e4567-e89b-42d3-a456-426614174000'", command[-1])
            self.assertTrue(command[-1].endswith("exit $LASTEXITCODE"))

    def test_conversation_store_persists_metadata_and_rejects_profile_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            profile = root / ".claude-hv"
            profile.mkdir()
            store = ConversationStore(root / "config.json")
            session_id = "123e4567-e89b-42d3-a456-426614174000"
            store.save("demo", "claude", session_id, root / "repo", profile)
            saved = json.loads(store.path.read_text(encoding="utf-8"))
            encoded = json.dumps(saved)
            self.assertNotIn("conversation text", encoded)
            self.assertEqual(store.get("demo", "claude", profile)["session_id"], session_id)
            other_profile = root / ".claude-other"
            other_profile.mkdir()
            with self.assertRaisesRegex(ValueError, "different auth profile"):
                store.get("demo", "claude", other_profile)

    def test_legacy_store_preserves_only_explicit_valid_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "conversations.json"
            valid_id = "123e4567-e89b-42d3-a456-426614174000"
            path.write_text(json.dumps({
                "demo:claude": {"project": "demo", "agent": "claude",
                                "session_id": valid_id, "cwd": str(root), "profile": "default"},
                "demo:codex": {"project": "demo", "agent": "codex", "cwd": str(root)},
            }), encoding="utf-8")
            store = ConversationStore(root / "config.json")
            self.assertEqual(store.get("demo", "claude")["session_id"], valid_id)
            records = store.records("demo")
            self.assertIsNone(next(row for row in records if row["agent"] == "codex")["session_id"])


if __name__ == "__main__":
    unittest.main()
