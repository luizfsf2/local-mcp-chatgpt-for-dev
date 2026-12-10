"""Regression tests for the opt-in, one-shot Codex composer fallback."""
import ast
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_bridge import Bridge, BridgeError
from herdr_bridge.core import (
    _PENDING_SUBMISSIONS, _submission_identity_check, _submission_lines, _draft_match,
    _explicit_visible_delta,
)
from test_bridge import FakeHC


EMPTY = "Codex banner\n\n› Ask Codex to do anything\n  Context 0% used · monthly 50% left\n"


# Sanitized actual t1v empty and t1t filled snapshots (Codex 0.175.0).
# Only the local path, quota and surplus blank rows were replaced.
OBSERVED_EMPTY = "\n  >_ OpenAI Codex (v0.175.0)\n     D:\\Work\\project\n\n                                                                                               ⣀⣤⣤⣤⣀⣀\n                                                                                            ⣠⣶⣿⣿⣿⣿⣿⣿⣿⣿⣦⣤⣤⣤⣤⣤⣤⡀\n                                                                                          ⢀⣾⣿⣿⠿⠋⠉⠉⢉⣭⣿⣿⣿⣿⣿⠿⣿⣿⣿⣿⣷⣄\n                                                                                         ⣀⣾⣿⣿⠃ ⣀⣴⣾⣿⣿⡿⠟⠋ ⣀⡀ ⠈⠙⢿⣿⣿⣧\n                                                                                      ⣀⣶⣿⣿⣿⣿⡇ ⢸⣿⣿⡿⠛⠉⢀⣠⣴⣿⣿⣿⣷⣦⣀⠈⢻⣿⣿⡇\n                                                                                     ⣰⣿⣿⡿⢿⣿⣿⡇ ⢸⣿⣿⢀⣤⣶⣿⣿⣿⠟⠛⠻⣿⣿⣿⣿⣮⣿⣿⡷\n                                                                                    ⢰⣿⣿⡟⠁⢸⣿⣿⡇ ⢸⣿⣿⣿⣿⠿⠿⣿⣿⣿⣦⣄⡀⠈⠛⠿⣿⣿⣿⣧⡀\n                                                                                    ⣾⣿⣿⠃ ⢸⣿⣿⡇ ⢸⣿⣿⠋⠁  ⠈⠙⢻⣿⣿⣿⣶⣤⡀ ⠹⢿⣿⣷⡄\n                                                                                    ⢸⣿⣿⣇ ⠸⣿⣿⣷⣦⣼⣿⣿      ⢸⣿⣿⠻⢿⣿⣿⡇ ⠘⣿⣿⣿\n                                                                                    ⠈⢿⣿⣿⣦⡀⠈⠛⠿⣿⣿⣿⣿⣄⡀  ⢀⣠⣼⣿⣿  ⣿⣿⡇  ⣿⣿⣿⠇\n                                                                                      ⢻⣿⣿⣿⣷⣦⣀⠈⠙⠻⣿⣿⣿⣶⣶⣿⣿⣿⣿⣿  ⣿⣿⡇ ⣠⣿⣿⣿\n                                                                                      ⢸⣿⣿⡿⢿⣿⣿⣿⣦⣠⣴⣿⣿⣿⡿⠟⠋⢸⣿⣿  ⣿⣿⣷⣴⣿⣿⣿⠃\n                                                                                      ⠘⣿⣿⣷ ⠈⠛⢿⣿⣿⣿⠿⠋⠉ ⣠⣴⣿⣿⣿  ⣿⣿⣿⣿⣿⠟⠁\n                                                                                       ⠻⣿⣿⣿⣤⣀ ⠈⠉ ⢀⣤⣶⣿⣿⣿⠿⠟⠁ ⣰⣿⣿⡟⠋⠁\n                                                                                        ⠈⠿⣿⣿⣿⣿⣶⣾⣿⣿⣿⣿⠟⠋⠁  ⣠⣼⣿⣿⡟\n                                                                                           ⠙⠛⠛⠛⠻⠛⢿⣿⣿⣿⣿⣷⣾⣿⣿⣿⡿⠏\n                                                                                                  ⠈⠙⠛⠿⠿⠿⠿⠛⠉\n\n› Ask Codex to do anything\n\n  Context 0% used · monthly 50% left · GPT-6-Luna xhigh · D:\\Work\\project · main · hotfix/v0.5-phase-00-submit\n  ← for agents · ? for shortcuts                                                                                                                                               ⚠ 1 warning · f2 to view\n"
OBSERVED_FILLED = "\n  >_ OpenAI Codex (v0.175.0)\n     D:\\Work\\project\n\n› Responda apenas HOTFIX_OK. Nao use ferramentas.\n\n\n  Context 0% used · monthly 50% left · GPT-6-Luna xhigh · D:\\Work\\project · main · hotfix/v0.5-phase-00-submit\n                                                                                                                                                                               ⚠ 1 warning · f2 to view\n"
OBSERVED_MESSAGE = "Responda apenas HOTFIX_OK. Nao use ferramentas."


# Sanitized footer and message from the narrow t1k pane. History below is
# representative, not a claim that two complete raw snapshots were retained.
NARROW_CWD = r"D:\Work\herdr-agent-bridge-mcp-completo\phase-01"
NARROW_MESSAGE = r"P02/P03 sem turno SDK: autorizado %LOCALAPPDATA%\HerdrAgentBridge\codex-poc-phase01."
NARROW_HISTORY = (
    "  Earlier task completed.",
    "  The local SDK was installed.",
    "  No runtime or inference was started.",
    "  No credential or configuration contents",
    "  were read.",
)
NARROW_CONTEXT = (
    r"  Context 39% used · monthly 41% left · GPT-6-Luna xhigh · D:\Work\herdr-agent-bridge-mcp-",
    r"  completo\phase-01 · Validar PoC do Codex SDK · phase-01 · refactor/v0.5-phase-01",
)
NARROW_HINT = "  ← for agents · ? for shortcuts" + " " * 30 + "⚠ 1 warning · f2 to view"
NARROW_WARNING = " " * 60 + "⚠ 1 warning · f2 to view"
NARROW_BEFORE = NARROW_HISTORY + ("› Ask Codex to do anything",) + NARROW_CONTEXT + (NARROW_HINT,)
NARROW_AFTER = NARROW_HISTORY + ("› " + NARROW_MESSAGE,) + NARROW_CONTEXT + (NARROW_WARNING,)


class SubmitHC(FakeHC):
    def __init__(self, record):
        super().__init__([record])
        self.read_output = EMPTY
        self.send_result = {"started": False, "status": "idle", "turn": 4}
        self.after_send = None
        self.fail_key = False
        self.opaque = False

    def __call__(self, executable, args, timeout):
        if args[0] == "send":
            self.calls.append((executable, args, timeout))
            msg = args[-1]
            prompt = f"[Pasted Content {len(msg)} chars]" if self.opaque else msg
            self.read_output = EMPTY.replace("Ask Codex to do anything", prompt)
            if self.after_send:
                self.after_send()
            return json.dumps(self.send_result)
        if args[0] == "keys":
            self.calls.append((executable, args, timeout))
            if self.fail_key:
                raise BridgeError("simulated unknown key outcome")
            return "{}"
        return super().__call__(executable, args, timeout)


class RestrictedSubmitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.config = self.root / "config.json"
        self.cfg = {
            "projects": {"demo": {"path": str(self.repo), "agents": ["codex"]}},
            "allow_send": True, "allow_launch": False,
            "allow_submit_keys": True,
        }
        self.record = {
            "address": "t1", "name": "ab-demo-codex",
            "state": "live", "cwd": str(self.repo),
            "status": {"app": "codex", "state": "idle"},
            "foreground": {"name": "codex.exe", "pid": 1234},
            "turn": 4, "created_ms": 100, "status_ms": 200,
            "screen": "exact", "reported": True,
            "labels": {"agent_bridge": "yes", "project": "demo", "agent": "codex"},
        }
        self.fake = SubmitHC(self.record)
        self.reload()
        self.addCleanup(self.clear_pending)

    def clear_pending(self):
        _PENDING_SUBMISSIONS.pop((str(self.config.resolve()), "t1"), None)

    def reload(self):
        self.config.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.bridge = Bridge(self.config, self.fake)

    def operations(self, name):
        return [args for _, args, _ in self.fake.calls if args[0] == name]

    def pending(self):
        result = self.bridge.send_message("t1", "Review this test")
        self.assertEqual(result["submission_state"], "pending")
        return result["submission_id"]

    def test_default_off_never_reads_or_sends_key(self):
        self.cfg.pop("allow_submit_keys")
        self.reload()
        self.assertEqual(self.bridge.send_message("t1", "Review this test")["submission_state"], "manual_required")
        self.assertFalse(self.operations("read"))
        self.assertFalse(self.operations("keys"))
        self.assertEqual(self.operations("send"), [["send", "--json", "t1", "Review this test"]])

    def test_started_true_no_extra_enter(self):
        self.cfg["auto_submit_pending"] = True
        self.reload()
        self.fake.send_result["started"] = True
        self.assertEqual(self.bridge.send_message("t1", "Review this test")["submission_state"], "started")
        self.assertFalse(self.operations("keys"))

    def test_auto_visible_uses_one_enter_without_claiming_start(self):
        self.cfg["auto_submit_pending"] = True
        self.reload()
        r = self.bridge.send_message("t1", "Review this test")
        self.assertEqual(r["submission_state"], "key_sent_unconfirmed")
        self.assertTrue(r["key_sent"])
        self.assertNotIn("submission_id", r)
        self.assertEqual(self.operations("send"), [["send", "--json", "--if", "idle", "t1", "Review this test"]])
        self.assertEqual(self.operations("keys"), [["keys", "--json", "t1", "enter"]])

    def test_manual_token_across_bridge_instances_and_replay(self):
        token = self.pending()
        other = Bridge(self.config, self.fake)
        self.assertTrue(other.send_key("t1", "enter", token)["key_sent"])
        with self.assertRaises(BridgeError):
            other.send_key("t1", "enter", token)
        self.assertEqual(len(self.operations("keys")), 1)

    def test_only_enter_and_correct_token(self):
        token = self.pending()
        for key in ("esc", "up", "tab", "ctrl+c", "enter enter", "Enter"):
            with self.assertRaises(BridgeError):
                self.bridge.send_key("t1", key, token)
        for wrong in ("bad", "é"):
            with self.assertRaises(BridgeError):
                self.bridge.send_key("t1", "enter", wrong)
        self.assertFalse(self.operations("keys"))
        self.assertTrue(self.bridge.send_key("t1", "enter", token)["key_sent"])

    def test_opaque_disabled_by_default_even_with_auto(self):
        self.cfg["auto_submit_pending"] = True
        self.reload()
        self.fake.opaque = True
        r = self.bridge.send_message("t1", "Review this test")
        self.assertEqual(r["submission_state"], "manual_required")
        self.assertNotIn("submission_id", r)
        self.assertFalse(self.operations("keys"))

    def test_opaque_requires_separate_manual_call(self):
        self.cfg.update(auto_submit_pending=True, allow_opaque_submit=True)
        self.reload()
        self.fake.opaque = True
        r = self.bridge.send_message("t1", "Review this test\nSecond line")
        self.assertEqual(r["draft_evidence"], "opaque")
        self.assertFalse(self.operations("keys"))
        self.assertTrue(self.bridge.send_key("t1", "enter", r["submission_id"])["key_sent"])

    def test_preexisting_draft_refuses_send(self):
        self.fake.read_output = EMPTY.replace("Ask Codex to do anything", "Human draft")
        r = self.bridge.send_message("t1", "Review this test")
        self.assertFalse(r["accepted_by_hc"])
        self.assertEqual(r["submission_state"], "not_sent")
        self.assertEqual(r["submission_diagnostic"], {"code": "composer_mismatch", "phase": "before_send"})
        self.assertFalse(self.operations("send"))
        self.assertFalse(self.operations("keys"))

    def test_changed_screen_denies_and_consumes(self):
        token = self.pending()
        self.fake.read_output += "\nPermission required"
        r = self.bridge.send_key("t1", "enter", token)
        self.assertFalse(r["key_sent"])
        with self.assertRaises(BridgeError):
            self.bridge.send_key("t1", "enter", token)
        self.assertFalse(self.operations("keys"))

    def test_status_and_foreground_changes_deny(self):
        for change in (
            {"status": {"state": "blocked", "app": "codex", "kind": "permission"}},
            {"foreground": {"name": "powershell.exe", "pid": 1234}},
            {"foreground": {"name": "codex.exe", "pid": 9999}},
            {"turn": 5},
            {"status_ms": 201},
            {"state": "finished"},
        ):
            with self.subTest(change=change):
                original = self.record.copy()
                self.fake.read_output = EMPTY
                token = self.pending()
                self.record.update(change)
                try:
                    result = self.bridge.send_key("t1", "enter", token)
                    self.assertFalse(result["key_sent"])
                except BridgeError:
                    pass
                self.assertFalse(self.operations("keys"))
                self.record.clear()
                self.record.update(original)
                self.clear_pending()

    def test_new_snapshot_missing_fields_denies_fallback(self):
        self.record.pop("status_ms")
        r = self.bridge.send_message("t1", "Review this test")
        self.assertEqual(r["submission_state"], "manual_required")
        self.assertFalse(self.operations("keys"))

    def test_blocked_after_send_no_key(self):
        self.cfg["auto_submit_pending"] = True
        self.reload()
        self.fake.after_send = lambda: self.record.update(
            status={"app": "codex", "state": "blocked", "kind": "permission"})
        self.assertEqual(self.bridge.send_message("t1", "Review this test")["submission_state"], "manual_required")
        self.assertFalse(self.operations("keys"))

    def test_hc_turn_mismatch_denies(self):
        self.fake.send_result["turn"] = 3
        self.assertEqual(self.bridge.send_message("t1", "Review this test")["submission_state"], "manual_required")
        self.assertFalse(self.operations("keys"))

    def test_permission_revoked_between_calls(self):
        token = self.pending()
        self.cfg["allow_submit_keys"] = False
        self.reload()
        with self.assertRaises(BridgeError):
            self.bridge.send_key("t1", "enter", token)
        self.assertFalse(self.operations("keys"))

    def test_project_revoked_between_calls(self):
        token = self.pending()
        self.cfg["projects"]["demo"]["path"] = str(self.root / "other")
        self.reload()
        with self.assertRaises(BridgeError):
            self.bridge.send_key("t1", "enter", token)
        self.assertFalse(self.operations("keys"))

    def test_expired_token_denies(self):
        with patch("herdr_bridge.core.time.monotonic", return_value=1):
            token = self.pending()
        with patch("herdr_bridge.core.time.monotonic", return_value=62):
            self.assertFalse(self.bridge.send_key("t1", "enter", token)["key_sent"])
        self.assertFalse(self.operations("keys"))

    def test_key_failure_unknown_no_retry(self):
        token = self.pending()
        self.fake.fail_key = True
        r = self.bridge.send_key("t1", "enter", token)
        self.assertEqual(r["submission_state"], "key_outcome_unknown")
        self.assertIsNone(r["key_sent"])
        with self.assertRaises(BridgeError):
            self.bridge.send_key("t1", "enter", token)
        self.assertEqual(len(self.operations("keys")), 1)

    def test_no_second_send_while_pending(self):
        self.pending()
        with self.assertRaises(BridgeError):
            self.bridge.send_message("t1", "Another message")
        self.assertEqual(len(self.operations("send")), 1)

    def test_logs_only_safe_outcome(self):
        token = self.pending()
        self.bridge.send_key("t1", "enter", token)
        log = (self.root / "lifecycle.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(token, log)
        self.assertNotIn("Review this test", log)
        self.assertNotIn("Context 0%", log)
        self.assertIn("key_sent_unconfirmed", log)

    def test_wrong_draft_delta_rejected(self):
        self.fake.after_send = lambda: setattr(self.fake, "read_output", self.fake.read_output + "\nUnexpected menu")
        r = self.bridge.send_message("t1", "Review this test")
        self.assertEqual(r["submission_state"], "manual_required")
        self.assertFalse(self.operations("keys"))

    def assert_diagnostic(self, result, code, phase, fields=None):
        expected = {"code": code, "phase": phase}
        if fields is not None:
            expected["fields"] = fields
        self.assertEqual(result["submission_diagnostic"], expected)

    def test_diagnostic_submit_disabled(self):
        self.cfg["allow_submit_keys"] = False
        self.reload()
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "submit_disabled", "eligibility")
        self.assertEqual(r["submission_state"], "manual_required")
        self.assertFalse(self.operations("read"))
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_foreground_unverified(self):
        self.record.pop("foreground")
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "foreground_unverified", "eligibility", ["foreground.name"])
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_invalid_metadata_only_field_names(self):
        self.record["foreground"]["pid"] = 0
        self.record.pop("status_ms")
        self.record["turn"] = True
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "metadata_missing", "eligibility",
                               ["foreground.pid", "turn", "status_ms"])
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_inexact_screen_metadata(self):
        self.record.update(screen="unknown", reported=False)
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "metadata_missing", "eligibility", ["screen", "reported"])
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_status_kind_not_disclosed(self):
        self.record["status"]["kind"] = "SENSITIVE_RAW_KIND"
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "status_kind_unverified", "eligibility", ["status.kind"])
        self.assertNotIn("SENSITIVE_RAW_KIND", json.dumps(r["submission_diagnostic"]))
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_session_not_idle(self):
        self.record["status"]["state"] = "working"
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "session_not_idle", "eligibility")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_message_ineligible(self):
        r = self.bridge.send_message("t1", "/example")
        self.assert_diagnostic(r, "message_ineligible", "eligibility")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_screen_read_failure_before_send(self):
        original = self.fake
        def runner(executable, args, timeout):
            if args[0] == "read":
                raise BridgeError("SENSITIVE_RAW_ERROR")
            return original(executable, args, timeout)
        self.bridge.runner = runner
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "screen_read_failed", "before_send")
        self.assertEqual(r["submission_state"], "not_sent")
        self.assertFalse(r["accepted_by_hc"])
        self.assertNotIn("SENSITIVE_RAW_ERROR", json.dumps(r))
        self.assertFalse(self.operations("send"))
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_screen_incomplete_before_send(self):
        self.fake.read_output = "[hc] incomplete: older output may be missing\n" + EMPTY
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "screen_unverified", "before_send")
        self.assertFalse(r["accepted_by_hc"])
        self.assertFalse(self.operations("send"))

    def test_diagnostic_send_status_not_idle(self):
        self.fake.send_result["status"] = "working"
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "send_status_not_idle", "after_send")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_turn_mismatch(self):
        self.fake.send_result["turn"] = 99
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "turn_mismatch", "after_send", ["turn"])
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_snapshot_changed(self):
        self.fake.after_send = lambda: self.record.update(status_ms=201)
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "snapshot_changed", "after_send")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_after_send_authorization_lost(self):
        self.fake.after_send = lambda: self.record.update(labels={})
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "authorization_unverified", "after_send")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_after_send_composer_mismatch(self):
        self.fake.after_send = lambda: setattr(self.fake, "read_output", "Unexpected menu")
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "composer_mismatch", "after_send")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_opaque_disabled(self):
        self.fake.opaque = True
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "opaque_disabled", "after_send")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_manual_pending_then_key(self):
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "auto_submit_disabled", "pending")
        self.assertEqual(r["submission_state"], "pending")
        key = self.bridge.send_key("t1", "enter", r["submission_id"])
        self.assert_diagnostic(key, "key_sent_unconfirmed", "after_key")
        self.assertEqual(len(self.operations("keys")), 1)

    def test_diagnostic_opaque_manual_only(self):
        self.cfg.update(auto_submit_pending=True, allow_opaque_submit=True)
        self.reload()
        self.fake.opaque = True
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "opaque_manual_only", "pending")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_auto_success(self):
        self.cfg["auto_submit_pending"] = True
        self.reload()
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "key_sent_unconfirmed", "after_key")
        self.assertNotIn("submission_id", r)
        self.assertEqual(len(self.operations("keys")), 1)

    def test_diagnostic_started_true(self):
        self.fake.send_result["started"] = True
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "started_by_hc", "after_send")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_unconfirmed_result(self):
        self.fake.send_result.pop("started")
        r = self.bridge.send_message("t1", "Review this test")
        self.assert_diagnostic(r, "send_result_unconfirmed", "after_send")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_expired_key(self):
        with patch("herdr_bridge.core.time.monotonic", return_value=1):
            token = self.pending()
        with patch("herdr_bridge.core.time.monotonic", return_value=62):
            r = self.bridge.send_key("t1", "enter", token)
        self.assert_diagnostic(r, "submission_expired", "before_key")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_key_snapshot_changed(self):
        token = self.pending()
        self.fake.read_output += "\nUnexpected menu"
        r = self.bridge.send_key("t1", "enter", token)
        self.assert_diagnostic(r, "snapshot_changed", "before_key")
        self.assertFalse(self.operations("keys"))

    def test_diagnostic_key_outcome_unknown(self):
        token = self.pending()
        self.fake.fail_key = True
        r = self.bridge.send_key("t1", "enter", token)
        self.assert_diagnostic(r, "key_outcome_unknown", "after_key")
        self.assertIsNone(r["key_sent"])
        self.assertEqual(len(self.operations("keys")), 1)

    def test_observed_startup_delta_auto_sends_one_enter(self):
        self.cfg["auto_submit_pending"] = True
        self.reload()
        self.fake.read_output = OBSERVED_EMPTY
        self.fake.after_send = lambda: setattr(self.fake, "read_output", OBSERVED_FILLED)
        r = self.bridge.send_message("t1", OBSERVED_MESSAGE)
        self.assertEqual(r["submission_state"], "key_sent_unconfirmed")
        self.assertEqual(self.operations("keys"), [["keys", "--json", "t1", "enter"]])
        self.assertNotIn("submission_id", r)

    def test_observed_manual_token_keeps_full_filled_snapshot_digest(self):
        self.fake.read_output = OBSERVED_EMPTY
        self.fake.after_send = lambda: setattr(self.fake, "read_output", OBSERVED_FILLED)
        r = self.bridge.send_message("t1", OBSERVED_MESSAGE)
        self.assertEqual(r["submission_state"], "pending")
        self.fake.read_output = OBSERVED_FILLED.replace("⚠ 1 warning", "⚠ 2 warnings")
        denied = self.bridge.send_key("t1", "enter", r["submission_id"])
        self.assertEqual(denied["submission_diagnostic"]["code"], "snapshot_changed")
        self.assertFalse(self.operations("keys"))

    def test_observed_manual_token_submits_once(self):
        self.fake.read_output = OBSERVED_EMPTY
        self.fake.after_send = lambda: setattr(self.fake, "read_output", OBSERVED_FILLED)
        r = self.bridge.send_message("t1", OBSERVED_MESSAGE)
        self.assertEqual(r["draft_evidence"], "visible")
        self.assertTrue(self.bridge.send_key("t1", "enter", r["submission_id"])["key_sent"])
        with self.assertRaises(BridgeError):
            self.bridge.send_key("t1", "enter", r["submission_id"])
        self.assertEqual(len(self.operations("keys")), 1)

    def test_observed_unknown_delta_never_sends_key(self):
        self.cfg["auto_submit_pending"] = True
        self.reload()
        self.fake.read_output = OBSERVED_EMPTY
        self.fake.after_send = lambda: setattr(
            self.fake, "read_output", OBSERVED_FILLED + "\nPermission required")
        r = self.bridge.send_message("t1", OBSERVED_MESSAGE)
        self.assertEqual(r["submission_diagnostic"]["code"], "composer_mismatch")
        self.assertNotIn("submission_id", r)
        self.assertFalse(self.operations("keys"))

    def narrow_pending(self):
        # Authorize the real temporary test project on either OS, then pass the
        # captured Windows cwd to the viewport parser. All other checks are real.
        self.cfg["auto_submit_pending"] = True
        self.reload()
        self.fake.read_output = "\n".join(NARROW_BEFORE)
        self.fake.after_send = lambda: setattr(self.fake, "read_output", "\n".join(NARROW_AFTER))
        def proof(before, after, message, cwd):
            self.assertEqual(cwd, str(self.repo))
            return _explicit_visible_delta(before, after, message, NARROW_CWD)
        with patch("herdr_bridge.core._explicit_visible_delta", side_effect=proof):
            r = self.bridge.send_message("t1", NARROW_MESSAGE)
        self.assertEqual(r["submission_state"], "pending")
        self.assertEqual(r["draft_evidence"], "visible_explicit")
        self.assert_diagnostic(r, "visible_explicit_only", "pending")
        self.assertFalse(self.operations("keys"))
        return r["submission_id"]

    def test_narrow_explicit_even_with_auto_enabled(self):
        token = self.narrow_pending()
        r = self.bridge.send_key("t1", "enter", token)
        self.assertTrue(r["key_sent"])
        self.assertEqual(self.operations("keys"), [["keys", "--json", "t1", "enter"]])
        with self.assertRaises(BridgeError):
            self.bridge.send_key("t1", "enter", token)

    def test_narrow_explicit_still_revalidates_full_screen(self):
        token = self.narrow_pending()
        self.fake.read_output = self.fake.read_output.replace("Earlier task completed", "New text")
        r = self.bridge.send_key("t1", "enter", token)
        self.assert_diagnostic(r, "snapshot_changed", "before_key")
        self.assertFalse(self.operations("keys"))

    def test_narrow_explicit_still_rejects_permission_state(self):
        token = self.narrow_pending()
        self.record["status"] = {"app": "codex", "state": "blocked", "kind": "permission"}
        try:
            r = self.bridge.send_key("t1", "enter", token)
            self.assertFalse(r["key_sent"])
        except BridgeError:
            pass
        self.assertFalse(self.operations("keys"))

    def test_narrow_explicit_cannot_use_automatic_internal_path(self):
        token = self.narrow_pending()
        r = self.bridge._submit_pending("t1", token, automatic=True)
        self.assert_diagnostic(r, "auto_submit_disabled", "before_key")
        self.assertFalse(self.operations("keys"))

    def test_narrow_explicit_expiration_is_enforced(self):
        with patch("herdr_bridge.core.time.monotonic", return_value=100):
            token = self.narrow_pending()
        with patch("herdr_bridge.core.time.monotonic", return_value=161):
            r = self.bridge.send_key("t1", "enter", token)
        self.assert_diagnostic(r, "submission_expired", "before_key")
        self.assertFalse(self.operations("keys"))

    def test_schema_only_enter(self):
        # Static check so the regression suite does not depend on an installed MCP.
        tree = ast.parse((Path(__file__).resolve().parents[1] / "server.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "send_key")
        self.assertEqual(ast.unparse(fn.args.args[1].annotation), "Literal['enter']")
        self.assertEqual([a.arg for a in fn.args.args], ["session", "key", "submission_id"])


class ObservedComposerDeltaTests(unittest.TestCase):
    def setUp(self):
        self.before = _submission_lines(OBSERVED_EMPTY)
        self.after = _submission_lines(OBSERVED_FILLED)

    def match(self, before=None, after=None, message=OBSERVED_MESSAGE):
        return _draft_match(self.before if before is None else before,
                            self.after if after is None else after, message)

    def test_observed_real_delta(self):
        self.assertEqual(self.match(), "visible")

    def test_shortcut_removal_without_art(self):
        before = self.before[:2] + self.before[-3:]
        self.assertEqual(self.match(before=before), "visible")

    def test_art_removal_without_shortcut_change(self):
        after = self.after[:-1] + (self.before[-1],)
        self.assertEqual(self.match(after=after), "visible")

    def test_art_must_match_whole_observed_block_and_position(self):
        for before in (
            self.before[:2] + self.before[3:],
            self.before[:2] + ("  ⣿⣿",) + self.before[3:],
            self.before[:2] + ("Permission required",) + self.before[2:],
            ("  >_ OpenAI Codex (v0.999.0)",) + self.before[1:],
            self.before[:1] + ("     relative",) + self.before[2:],
        ):
            with self.subTest(before=before):
                self.assertIsNone(self.match(before=before))

    def test_reject_footer_changes_and_new_menus(self):
        for after in (
            self.after[:-1],
            self.after[:-1] + ("  ⚠ 2 warnings · f2 to view",),
            self.after[:-1] + ("  ⚠ 1 warning · f2 to view: permission required",),
            self.after[:-1] + ("  ⚠ 1 warning · f2 to view", "Approve?"),
            self.after[:3] + (self.after[3].replace("Context 0%", "Context 1%"),) + self.after[4:],
            self.after[:2] + ("› Approve command",) + self.after[2:],
            self.after[:2] + ("Unexpected menu",) + self.after[2:],
            self.after[:1] + ("     D:\\Other",) + self.after[2:],
        ):
            with self.subTest(after=after):
                self.assertIsNone(self.match(after=after))

    def test_reject_unexpected_shortcut_text(self):
        before = self.before[:-1] + (
            self.before[-1].replace("? for shortcuts", "? for approvals"),)
        self.assertIsNone(self.match(before=before))

    def test_reject_different_wrapped_or_opaque_draft(self):
        for prompt in ("› Different draft", "› " + OBSERVED_MESSAGE + " extra",
                       "› [Pasted Content 44 chars]"):
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.match(after=self.after[:2] + (prompt,) + self.after[3:]))
        self.assertIsNone(self.match(after=self.after[:2] + ("› Responda", "  apenas HOTFIX_OK.") + self.after[3:]))
        self.assertIsNone(self.match(message=OBSERVED_MESSAGE + "\n"))

    def test_opaque_never_uses_transient_delta(self):
        marker = "› [Pasted Content " + str(len(OBSERVED_MESSAGE)) + " chars]"
        after = self.after[:2] + (marker,) + self.after[3:]
        self.assertIsNone(self.match(after=after))
        strict = self.before[:-3] + (marker,) + self.before[-2:]
        self.assertEqual(self.match(after=strict), "opaque")

    def test_no_reverse_transition_or_inserted_art(self):
        before = self.before[:2] + self.before[-3:]
        after = self.before[:-3] + ("› " + OBSERVED_MESSAGE,) + self.before[-2:]
        self.assertIsNone(self.match(before=before, after=after))


class ExplicitViewportTests(unittest.TestCase):
    def proof(self, before=NARROW_BEFORE, after=NARROW_AFTER,
              message=NARROW_MESSAGE, cwd=NARROW_CWD):
        return _explicit_visible_delta(before, after, message, cwd)

    def test_observed_wrapped_footer(self):
        self.assertIsNone(_draft_match(NARROW_BEFORE, NARROW_AFTER, NARROW_MESSAGE))
        self.assertTrue(self.proof())

    def test_bounded_leading_history_clipping(self):
        self.assertTrue(self.proof(after=NARROW_AFTER[2:]))
        self.assertFalse(self.proof(after=NARROW_AFTER[3:]))
        extra = tuple("Historical row " + str(i) for i in range(9))
        self.assertFalse(self.proof(before=extra + NARROW_BEFORE))

    def test_context_wrap_inside_path_only(self):
        joined = NARROW_CONTEXT[0] + NARROW_CONTEXT[1][2:]
        after = NARROW_HISTORY + ("› " + NARROW_MESSAGE, joined, NARROW_WARNING)
        self.assertTrue(self.proof(after=after))
        # The same text broken outside the known cwd is not a recognized layout.
        i = joined.index("monthly")
        wrong = NARROW_HISTORY + ("› " + NARROW_MESSAGE, joined[:i], "  " + joined[i:], NARROW_WARNING)
        self.assertFalse(self.proof(after=wrong))

    def test_reject_new_or_changed_history_including_recap(self):
        for after in (
            ("New row",) + NARROW_AFTER,
            NARROW_AFTER[:1] + ("Changed row",) + NARROW_AFTER[2:],
            NARROW_AFTER[:5] + ("  Recap: new content",) + NARROW_AFTER[5:],
            NARROW_AFTER[:4] + NARROW_AFTER[5:],
        ):
            with self.subTest(after=after):
                self.assertFalse(self.proof(after=after))

    def test_reject_menus_or_extra_rows(self):
        for extra in ("› Approve command", "  Permission required", "  1. Yes", "  [y/N]"):
            for i in range(5, len(NARROW_AFTER) + 1):
                with self.subTest(extra=extra, index=i):
                    self.assertFalse(self.proof(after=NARROW_AFTER[:i] + (extra,) + NARROW_AFTER[i:]))

    def test_reject_wrong_draft_and_unverified_paste(self):
        for draft in ("› Different", "› " + NARROW_MESSAGE + " extra",
                      "› [Pasted Content " + str(len(NARROW_MESSAGE)) + " chars]"):
            self.assertFalse(self.proof(after=NARROW_AFTER[:5] + (draft,) + NARROW_AFTER[6:]))
        self.assertFalse(self.proof(message=NARROW_MESSAGE + "\n"))

    def test_reject_changed_footer_or_warning(self):
        for old, new in (("39%", "40%"), ("41%", "40%"),
                         ("phase-01 · refactor", "phase-02 · refactor"),
                         ("⚠ 1 warning", "⚠ 2 warnings"),
                         ("f2 to view", "f2 to approve")):
            after = tuple(line.replace(old, new) for line in NARROW_AFTER)
            self.assertFalse(self.proof(after=after))
        self.assertFalse(self.proof(after=NARROW_AFTER[:-1]))
        self.assertFalse(self.proof(cwd=r"D:\Other"))

    def test_reject_reverse_hint_transition(self):
        before = NARROW_BEFORE[:-1] + (NARROW_WARNING,)
        after = NARROW_AFTER[:-1] + (NARROW_HINT,)
        self.assertFalse(self.proof(before=before, after=after))

    def test_reject_preexisting_draft(self):
        before = NARROW_BEFORE[:5] + ("› Human draft",) + NARROW_BEFORE[6:]
        self.assertFalse(self.proof(before=before))


class WindowsNpmIdentityTests(unittest.TestCase):
    def setUp(self):
        # Sanitized fixture matching the actual hc get schema observed on Windows.
        self.cwd = r"D:\Work\project"
        self.exe = r"C:\Program Files\nodejs\node.exe"
        self.script = r"C:\Program Files\nodejs/node_modules/@openai/codex/bin/codex.js"
        self.record = {
            "address": "t1", "name": "ab-demo-codex", "cwd": self.cwd,
            "foreground": {"name": "node.exe", "pid": 1234,
                           "argv": [self.exe, self.script], "cwd": self.cwd},
            "created_ms": 100, "turn": 0, "status_ms": 200,
            "state": "live", "status": {"app": "codex", "state": "idle"},
            "screen": "exact", "reported": True,
        }

    def check(self):
        return _submission_identity_check(self.record, "eligibility")

    def test_observed_launcher_is_eligible(self):
        identity, diagnostic = self.check()
        self.assertIsNone(diagnostic)
        self.assertIsNotNone(identity)
        self.assertEqual(identity[5], 0)

    def test_windows_case_and_slash_variations(self):
        self.record["foreground"]["argv"] = [self.exe.upper(), self.script.lower()]
        self.record["foreground"]["cwd"] = self.cwd.lower().replace("\\", "/")
        self.assertIsNotNone(self.check()[0])

    def test_reject_generic_or_untrusted_node_launchers(self):
        for argv in (
            None, [], [self.exe], [self.exe, self.script, "--help"],
            [self.exe, "-e", "code"], [self.exe, r"C:\Temp\codex.js"],
            [r"C:\Temp\node.exe", self.script],
            [r"node.exe", self.script], [self.exe, "codex.js"],
            [self.exe, self.script + ".bak"],
            [self.exe, self.script.replace("@openai", "@other")],
            [self.exe, self.script.replace("/bin/", "/bin/../bin/")],
            [self.exe, r"\\server\share\codex.js"],
            [self.exe, self.script + "\x00"],
            "node.exe codex.js",
        ):
            with self.subTest(argv=argv):
                self.record["foreground"]["argv"] = argv
                identity, diagnostic = self.check()
                self.assertIsNone(identity)
                self.assertEqual(diagnostic, {"code": "foreground_unverified",
                                              "phase": "eligibility",
                                              "fields": ["foreground.argv"]})

    def test_reject_foreground_cwd_mismatch_or_missing(self):
        for cwd in (None, r"D:\Other", "project", r"D:\Work\other\..\project"):
            with self.subTest(cwd=cwd):
                self.record["foreground"]["cwd"] = cwd
                identity, diagnostic = self.check()
                self.assertIsNone(identity)
                self.assertEqual(diagnostic["fields"], ["foreground.cwd"])

    def test_reject_stale_or_unverified_status(self):
        for patch_record in (
            {"status": {"app": "codex", "state": "working"}},
            {"status": {"app": "claude", "state": "idle"}},
            {"status": {"app": "codex", "state": "idle", "kind": "permission"}},
            {"screen": "unknown"}, {"reported": False}, {"turn": True},
            {"state": "finished"},
        ):
            with self.subTest(patch_record=patch_record):
                original = self.record.copy()
                self.record.update(patch_record)
                self.assertIsNone(self.check()[0])
                self.record = original

    def test_identity_binds_launcher_and_pid(self):
        identity, _ = self.check()
        self.record["foreground"]["pid"] = 1235
        self.assertNotEqual(self.check()[0], identity)
        self.record["foreground"] = {"name": "codex.exe", "pid": 1234}
        self.assertNotEqual(self.check()[0], identity)


if __name__ == "__main__":
    unittest.main()
