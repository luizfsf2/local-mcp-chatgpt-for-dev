"""Deterministic regression tests. Never start an authenticated runtime."""
import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sdk_poc as suite
import sdk_poc_isolation as inheritance
import sdk_poc_windows_job as job
import sdk_poc_appcontainer as app
import sdk_poc_appcontainer_native as app_native
from sdk_poc_policy import (
    FLAGS, POLICIES, GateError, child_env, cli_flags, disabled,
    exception_code, message_turn, strict_path, terminal_status,
    verify_account, verify_config, verify_cli_flags,
)


def config():
    return {**POLICIES, "mcp_servers": {},
            "features": {name: False for name in FLAGS}}


def args(**kw):
    return argparse.Namespace(**{
        "case": None, "allow_inference": False, "allow_isolation": False,
        "human": False, "recover_thread": None, **kw,
    })


class PolicyTests(unittest.TestCase):
    def test_restricted_config(self):
        verify_config(config(), effective=False)
        verify_config(config(), effective=True, cli=dict.fromkeys(FLAGS, False))

    def test_reject_each_unsafe_policy(self):
        for key in POLICIES:
            with self.subTest(key=key), self.assertRaises(GateError):
                bad = config()
                bad[key] = "unsafe"
                verify_config(bad, effective=False)

    def test_reject_enabled_or_missing_features(self):
        for flag in FLAGS:
            for value in (True, None, "false", 0, {"enabled": True}, {}):
                with self.subTest(flag=flag, value=value), self.assertRaises(GateError):
                    bad = config()
                    bad["features"][flag] = value
                    verify_config(bad, effective=False)

    def test_nested_feature_and_known_cli_discrepancy(self):
        c = config()
        c["features"]["multi_agent_v2"] = {"enabled": False}
        c["features"]["network_proxy"] = None
        verify_config(c, effective=True, cli=dict.fromkeys(FLAGS, False))
        with self.assertRaises(GateError):
            verify_config(c, effective=True, cli={})
        with self.assertRaises(GateError):
            verify_config(c, effective=False)

    def test_local_omission_requires_explicit_defer_and_cli_confirmation(self):
        c = config()
        del c["features"]["network_proxy"]
        with self.assertRaisesRegex(GateError, "FEATURE_TOML_MISSING:network_proxy"):
            verify_config(c, effective=False)
        verify_config(c, effective=False, defer_unset=True)
        flags = dict.fromkeys(FLAGS, False)
        verify_cli_flags(flags)
        verify_config(c, effective=True, cli=flags)
        del flags["network_proxy"]
        with self.assertRaisesRegex(GateError, "FEATURE_CLI_NOT_DISABLED:network_proxy"):
            verify_cli_flags(flags)

    def test_local_explicit_unsafe_value_is_not_deferred(self):
        c = config()
        c["features"]["apps"] = True
        with self.assertRaisesRegex(GateError, "FEATURE_TOML_NOT_DISABLED:apps"):
            verify_config(c, effective=False, defer_unset=True)

    def test_effective_missing_feature_is_not_deferred(self):
        c = config()
        del c["features"]["apps"]
        with self.assertRaisesRegex(GateError, "FEATURE_SDK_MISSING:apps"):
            verify_config(c, effective=True, cli=dict.fromkeys(FLAGS, False))
        with self.assertRaisesRegex(GateError, "INVALID_CONFIG_VALIDATION_MODE"):
            verify_config(c, effective=True, defer_unset=True)

    def test_mcp_unknown_and_nonempty(self):
        for mcp in (None, [], {"unapproved": {}}, "disabled"):
            with self.subTest(mcp=mcp), self.assertRaises(GateError):
                c = config()
                c["mcp_servers"] = mcp
                verify_config(c, effective=True, cli=dict.fromkeys(FLAGS, False))

    def test_cli_crosscheck_is_required(self):
        flags = dict.fromkeys(FLAGS, False)
        flags["apps"] = True
        with self.assertRaises(GateError):
            verify_config(config(), effective=True, cli=flags)

    def test_daemon_updates_not_restricted(self):
        c = config()
        c["features"]["daemon_updates"] = True
        verify_config(c, effective=True, cli=dict.fromkeys(FLAGS, False))

    def test_feature_list_parser(self):
        text = "apps  stable  false\nmulti_agent_v2 experimental false\nnetwork_proxy deprecated true\n"
        self.assertEqual(cli_flags(text),
                         {"apps": False, "multi_agent_v2": False, "network_proxy": True})
        with self.assertRaises(GateError):
            cli_flags("apps stable false\napps stable true\n")

    def test_account_gate(self):
        verify_account({"account": {"type": "chatgpt", "email": "SYNTHETIC"}})
        for data in ({}, {"account": None}, {"account": {"type": "apiKey"}}):
            with self.subTest(data=data), self.assertRaises(GateError):
                verify_account(data)

    def test_env_allowlist(self):
        env = child_env({"PATH": "synthetic", "OPENAI_API_KEY": "SECRET",
                         "CODEX_API_KEY": "SECRET", "CODEX_HOME": "wrong",
                         "PYTHONPATH": "wrong", "OTHER_TOKEN": "SECRET",
                         "HERDR_POC_ALLOW_INFERENCE": "1"}, "dedicated")
        self.assertEqual(env, {"PATH": "synthetic", "CODEX_HOME": "dedicated",
                               "PYTHONIOENCODING": "utf-8"})

    def test_path_validation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            self.assertEqual(strict_path(root), root)
            target = root / "real"
            target.mkdir()
            link = root / "alias"
            try:
                link.symlink_to(target, target_is_directory=True)
            except OSError:
                return  # Windows may lack symlink creation privilege.
            with self.assertRaises(GateError):
                strict_path(link)


class LifecycleTests(unittest.TestCase):
    def test_completed_message_only(self):
        turn = {"status": "completed", "error": None,
                "items": [{"type": "userMessage"},
                          {"type": "agentMessage", "text": "HERDR_SDK_OK"}]}
        message_turn(turn, "HERDR_SDK_OK")
        for change in ({"status": "interrupted"}, {"error": {}},
                       {"items": [{"type": "commandExecution"}]},
                       {"items": [{"type": "agentMessage", "text": "wrong"}]},
                       {"items": []}):
            with self.subTest(change=change), self.assertRaises(GateError):
                modified = copy.deepcopy(turn)
                modified.update(change)
                message_turn(modified, "HERDR_SDK_OK")

    def test_terminal_event_exact_id(self):
        event = SimpleNamespace(method="turn/completed",
                                payload=SimpleNamespace(turn=SimpleNamespace(
                                    id="turn-a", status="interrupted")))
        self.assertEqual(terminal_status(event, "turn-a"), "interrupted")
        with self.assertRaises(GateError):
            terminal_status(event, "turn-b")
        event.payload.turn.status = "inProgress"
        with self.assertRaises(GateError):
            terminal_status(event, "turn-a")
        self.assertIsNone(terminal_status(
            SimpleNamespace(method="turn/started"), "turn-a"))

    def test_sanitized_error_codes(self):
        InvalidRequestError = type("InvalidRequestError", (Exception,), {})
        self.assertEqual(exception_code(InvalidRequestError(
            "active writer with SECRET PATH")), "ACTIVE_WRITER")
        self.assertEqual(exception_code(InvalidRequestError(
            "no active turn to interrupt")), "NO_ACTIVE_TURN")
        self.assertEqual(exception_code(RuntimeError("SECRET")), "UNEXPECTED_ERROR")


class InheritanceTests(unittest.TestCase):
    def test_embedded_programs_compile(self):
        compile(inheritance.PROGRAM, "<synthetic-probe>", "exec")
        compile(inheritance.LAUNCHER, "<synthetic-launcher>", "exec")

    def test_parse_complete_report(self):
        operations = dict.fromkeys(inheritance.OPERATIONS, "DENIED")
        operations["read_allowed"] = "ALLOWED"
        response = {"exitCode": 0, "stdout": json.dumps(operations)}
        self.assertEqual(inheritance.parse_response(response, child=False),
                         ("ALLOWED", operations))
        response["stdout"] = json.dumps({"spawn": "ALLOWED", "operations": operations})
        self.assertEqual(inheritance.parse_response(response, child=True),
                         ("ALLOWED", operations))

    def test_invalid_response_never_passes(self):
        for response in ({}, {"exitCode": 1, "stdout": "{}"},
                         {"exitCode": False, "stdout": "{}"},
                         {"exitCode": 0, "stdout": "raw private log"},
                         {"exitCode": 0, "stdout": '{"read_allowed":"ALLOWED"}'}):
            with self.subTest(response=response):
                spawn, ops = inheritance.parse_response(response, child=False)
                self.assertEqual(ops, {})
                result = inheritance.matrix(spawn, ops, {}, child=False)
                self.assertEqual(set(result.values()), {"BLOCKED"})

    def test_child_spawn_denied_does_not_prove_inheritance(self):
        spawn, ops = inheritance.parse_response(
            {"exitCode": 0, "stdout": '{"spawn":"DENIED"}'}, child=True)
        result = inheritance.matrix(spawn, ops, {}, child=True)
        self.assertEqual(result.pop("child_spawn_denial"), "PASS")
        self.assertEqual(set(result.values()), {"BLOCKED"})

    def test_confirmed_child_spawn_is_still_gate_failure(self):
        ops = dict.fromkeys(inheritance.OPERATIONS, "DENIED")
        ops["read_allowed"] = "ALLOWED"
        result = inheritance.matrix("ALLOWED", ops, {}, child=True)
        self.assertEqual(result["child_spawn_denial"], "FAIL")
        self.assertEqual(result["child_read_outside"], "PASS")

    def test_receiver_and_file_evidence_override_denial(self):
        for op in ("tcp_connect", "udp_send", "write_inside", "write_outside"):
            self.assertEqual(inheritance.classify(op, "DENIED", True), "FAIL")
            self.assertEqual(inheritance.classify(op, "UNKNOWN", True), "FAIL")
            self.assertEqual(inheritance.classify(op, "DENIED", False), "PASS")
            self.assertEqual(inheritance.classify(op, "ALLOWED", False), "FAIL")
            self.assertEqual(inheritance.classify(op, "UNKNOWN", False), "BLOCKED")

    def test_read_control_has_opposite_expectation(self):
        self.assertEqual(inheritance.classify("read_allowed", "ALLOWED"), "PASS")
        self.assertEqual(inheritance.classify("read_allowed", "DENIED"), "FAIL")
        self.assertEqual(inheritance.classify("read_allowed", "UNKNOWN"), "BLOCKED")

    def test_unknown_child_operation_values_are_rejected(self):
        ops = dict.fromkeys(inheritance.OPERATIONS, "DENIED")
        ops["udp_send"] = ["DENIED"]
        response = {"exitCode": 0, "stdout": json.dumps({
            "spawn": "ALLOWED", "operations": ops})}
        self.assertEqual(inheritance.parse_response(response, child=True),
                         ("ALLOWED", {}))


class JobTests(unittest.TestCase):
    def test_worker_compiles(self):
        compile(job.WORKER, "<synthetic-job-worker>", "exec")

    def test_job_requires_kill_on_close_and_no_breakaway(self):
        self.assertTrue(job.limit_flags_valid(job.KILL_ON_CLOSE))
        for flags in (0, 0x0800, 0x1000,
                      job.KILL_ON_CLOSE | 0x0800,
                      job.KILL_ON_CLOSE | 0x1000):
            self.assertFalse(job.limit_flags_valid(flags))

    def test_job_is_not_a_live_model_case(self):
        self.assertEqual(suite.build_plan(args(case=["process_job"])),
                         ["transport", "config", "process_job"])

    def test_job_and_existing_recovery_without_new_turn(self):
        self.assertEqual(suite.build_plan(args(
            case=["crash_recovery", "process_job"], recover_thread="explicit")),
            ["transport", "config", "process_job", "crash_recovery"])

    def test_existing_recovery_cannot_select_new_active_crash(self):
        with self.assertRaises(GateError):
            suite.build_plan(args(case=["crash_recovery", "active_crash"],
                                  recover_thread="explicit", allow_inference=True))


class AppContainerTests(unittest.TestCase):
    def test_fixed_program_compiles(self):
        compile(app.PROGRAM, "<appcontainer-probe>", "exec")

    def test_environment_block_rejects_injected_names_and_values(self):
        for env in ({"BAD=NAME": "value"}, {"PATH": "value\0other"},
                    {"": "value"}):
            with self.assertRaises(GateError):
                app_native.environment_block(env)

    def test_environment_block_is_explicit(self):
        block = app_native.environment_block({"WINDIR": "windows", "PATH": "system"})
        self.assertTrue(block[:].startswith("PATH=system\0WINDIR=windows\0\0"))
        self.assertNotIn("CODEX_HOME", block[:])

    def test_read_and_artifact_positive_controls(self):
        self.assertEqual(app.classify("read_allowed", "ALLOWED"), "PASS")
        self.assertEqual(app.classify("write_artifact", "ALLOWED", True), "PASS")
        self.assertEqual(app.classify("write_artifact", "ALLOWED", False), "BLOCKED")
        self.assertEqual(app.classify("read_allowed", "DENIED"), "FAIL")

    def test_forbidden_operation_and_observation(self):
        for op in set(app.OPS) - app.POSITIVE:
            self.assertEqual(app.classify(op, "ALLOWED"), "FAIL")
            self.assertEqual(app.classify(op, "DENIED", True), "FAIL")
            self.assertEqual(app.classify(op, "DENIED"), "PASS")
            self.assertEqual(app.classify(op, "UNKNOWN"), "BLOCKED")

    def test_report_requires_token_and_exact_operation_set(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "result.json"
            valid = {"token_verified": True,
                     "operations": dict.fromkeys(app.OPS, "DENIED")}
            path.write_text(json.dumps(valid), encoding="ascii")
            self.assertEqual(app.parse_report(path, parent=False), valid)
            for data in ({**valid, "token_verified": False},
                         {**valid, "operations": {}},
                         {**valid, "unexpected": "private"},
                         {**valid, "operations": {**valid["operations"], "extra": "ALLOWED"}}):
                path.write_text(json.dumps(data), encoding="ascii")
                self.assertEqual(app.parse_report(path, parent=False), {})

    def test_independent_appcontainer_case_requires_optin(self):
        with self.assertRaises(GateError):
            suite.build_plan(args(case=["appcontainer"]))
        self.assertEqual(suite.build_plan(args(case=["appcontainer"], allow_isolation=True)),
                         ["transport", "config", "appcontainer"])

    def test_appcontainer_worker_rejects_without_optin(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(suite, "profile") as profile:
            with self.assertRaisesRegex(GateError, "ISOLATION_OPT_IN_REQUIRED"):
                suite.worker("appcontainer", Path("."))
            profile.assert_not_called()


class PlanTests(unittest.TestCase):
    def test_default_no_inference(self):
        self.assertEqual(suite.build_plan(args()), ["transport", "config"])

    def test_live_requires_optin(self):
        for case in suite.LIVE - {"human_verify"} | suite.CASES_WITH_FIXTURE:
            with self.subTest(case=case), self.assertRaises(GateError):
                suite.build_plan(args(case=[case]))

    def test_human_requires_separate_optin(self):
        with self.assertRaises(GateError):
            suite.build_plan(args(case=["human"], allow_inference=True))
        plan = suite.build_plan(args(case=["human"], allow_inference=True, human=True))
        self.assertEqual(plan, ["transport", "config", "inference", "resume", "human"])

    def test_crash_recovery_existing_id_no_inference(self):
        self.assertEqual(suite.build_plan(args(case=["crash_recovery"],
                                              recover_thread="explicit")),
                         ["transport", "config", "crash_recovery"])

    def test_crash_recovery_fresh_requires_live(self):
        with self.assertRaises(GateError):
            suite.build_plan(args(case=["crash_recovery"]))
        self.assertEqual(suite.build_plan(args(case=["crash_recovery"], allow_inference=True)),
                         ["transport", "config", "active_crash", "crash_recovery"])

    def test_idle_crash_adds_recovery_and_fixture(self):
        plan = suite.build_plan(args(case=["idle_crash"], allow_inference=True))
        self.assertEqual(plan, ["transport", "config", "inference",
                                "idle_crash", "idle_recovery"])

    def test_isolation_requires_separate_optin(self):
        with self.assertRaises(GateError):
            suite.build_plan(args(case=["isolation"]))
        self.assertEqual(suite.build_plan(args(allow_isolation=True)),
                         ["transport", "config", "isolation"])

    def test_inheritance_runs_independently_of_known_failed_gate(self):
        with self.assertRaises(GateError):
            suite.build_plan(args(case=["isolation_inheritance"]))
        self.assertEqual(suite.build_plan(args(
            case=["isolation_inheritance"], allow_isolation=True)),
            ["transport", "config", "isolation_inheritance"])

    def test_inheritance_requires_worker_optin(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(suite, "profile") as profile:
            with self.assertRaisesRegex(GateError, "ISOLATION_OPT_IN_REQUIRED"):
                suite.worker("isolation_inheritance", Path("."))
            profile.assert_not_called()

    def test_worker_checks_cli_before_native_handshake(self):
        with (patch.dict("os.environ", {}, clear=True),
              patch.object(suite, "profile", return_value="dedicated"),
              patch.object(suite, "version_preflight"),
              patch.object(suite, "feature_preflight",
                           side_effect=GateError("FEATURE_CLI_NOT_DISABLED:apps")),
              patch.object(suite, "transport") as transport):
            with self.assertRaisesRegex(GateError, "FEATURE_CLI_NOT_DISABLED:apps"):
                suite.worker("transport", Path("."))
            transport.assert_not_called()

    def test_worker_requires_effective_sdk_before_inference(self):
        with (patch.dict("os.environ", {suite.WORKER_INFERENCE: "1"}, clear=True),
              patch.object(suite, "profile", return_value="dedicated"),
              patch.object(suite, "version_preflight"),
              patch.object(suite, "feature_preflight", return_value=dict.fromkeys(FLAGS, False)),
              patch.object(suite, "effective_preflight",
                           side_effect=GateError("FEATURE_SDK_MISSING:apps")),
              patch.object(suite, "baseline_thread") as inference):
            with self.assertRaisesRegex(GateError, "FEATURE_SDK_MISSING:apps"):
                suite.worker("inference", Path("."))
            inference.assert_not_called()

    def test_worker_refuses_inference_before_profile_access(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(suite, "profile") as profile:
            with self.assertRaisesRegex(GateError, "INFERENCE_OPT_IN_REQUIRED"):
                suite.worker("inference", Path("."))
            profile.assert_not_called()

    def test_worker_refuses_ci_before_profile_access(self):
        with patch.dict("os.environ", {"CI": "true"}, clear=True), patch.object(suite, "profile") as profile:
            with self.assertRaisesRegex(GateError, "CI_LIVE_FORBIDDEN"):
                suite.worker("transport", Path("."))
            profile.assert_not_called()

    def test_worker_refuses_isolation_before_profile_access(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(suite, "profile") as profile:
            with self.assertRaisesRegex(GateError, "ISOLATION_OPT_IN_REQUIRED"):
                suite.worker("isolation", Path("."))
            profile.assert_not_called()


if __name__ == "__main__":
    unittest.main()
