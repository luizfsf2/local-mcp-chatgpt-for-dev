"""Operator-only pilot CLI. Not connected to the MCP or legacy gateway."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import uuid

from .dedicated_registry import RegistryError, load_registry, canonical_directory, require
from .dedicated_adapter import (
    REPOSITORY, MAX_PROMPT, native_id, prepare_adapter, open_writer, execute_turn,
    diagnostic_step,
)
from .dedicated_session import SessionStore, identity
from .dedicated_profiles import discover_profiles
from .dedicated_projects import registered_project, assert_no_legacy_terminal, remote_project
from .dedicated_supervisor import run_worker
from .dedicated_trace import trace_file, event, read_trace, exception_facts
from .dedicated_policy import GateError, exception_code, strict_path

REGISTRY = REPOSITORY / "dedicated-agents.json"
CANARY = "Responda apenas HERDR_PILOT_OK. Não use ferramentas."
MAX_JSON = 131072


def safe_code(exc):
    if isinstance(exc, RegistryError):
        return str(exc)
    return exception_code(exc)


def registered(agent_id, mode=None):
    return registered_project(agent_id, mode)


def run_directory(agent, run_id, *, create=False):
    native_id(run_id)
    root = canonical_directory(str(agent.artifacts))
    runs = root / "runs"
    if create:
        runs.mkdir(exist_ok=True)
    canonical_directory(str(runs))
    folder = runs / run_id
    if create:
        folder.mkdir()
    return canonical_directory(str(folder))


def write_json(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=True)


def read_json(path):
    strict_path(path)
    require(path.is_file() and path.stat().st_size <= MAX_JSON, "PILOT_RECORD_INVALID")
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def worker_entry(argv):
    # Only local code can call this; the durable claim and registry must agree.
    if len(argv) != 3:
        return 2
    agent_id, run_id, mode = argv
    stage = "preflight"
    folder = None
    trace = ExitStack()
    try:
        require(mode in {"check", "run"}, "PILOT_MODE_INVALID")
        agent = registered(agent_id, mode)
        store = SessionStore(agent)
        thread_id = store.claimed_thread(run_id)
        folder = run_directory(agent, run_id)
        trace.enter_context(trace_file(folder, "worker"))
        event("WORKER", "start", has_thread=thread_id is not None)
        request = read_json(folder / "request.json")
        require(isinstance(request, dict) and set(request) == {
            "identity", "mode", "allow_inference", "message", "herdr_checked", "remote"},
            "PILOT_REQUEST_INVALID")
        require(request["identity"] == identity(agent) and request["mode"] == mode,
                "PILOT_REQUEST_MISMATCH")
        require(request["allow_inference"] is (mode == "run"), "INFERENCE_OPT_IN_REQUIRED")
        require(request["herdr_checked"] is True, "HERDR_PARENT_CHECK_REQUIRED")
        require(type(request["remote"]) is bool, "PILOT_REQUEST_INVALID")
        if request["remote"]:
            require(mode == "run" and remote_project(agent_id) == agent,
                    "REMOTE_AGENT_NOT_AUTHORIZED")
        message = request["message"]
        if mode == "run":
            require(isinstance(message, str) and 0 < len(message) <= MAX_PROMPT
                    and bool(message.strip()), "PROMPT_INVALID")
        else:
            require(message is None, "PILOT_REQUEST_INVALID")
        (folder / "request.json").unlink()
        event("HERDR_PARENT_CHECK", "pass")
        with diagnostic_step("ADAPTER_PREFLIGHT"):
            config = prepare_adapter(agent, thread_id)
        if mode == "run":
            stage = "writer"
            with open_writer(agent, config, thread_id) as (thread, restrictions):
                store.remember_thread(run_id, thread.id)
                response = execute_turn(thread, restrictions, message)
            with (folder / "response.txt").open("x", encoding="utf-8") as f:
                f.write(response)
        event("WORKER", "pass")
        write_json(folder / "result.json", {"status": "PASS", "stage": stage,
                                            "code": "PILOT_FINISHED"})
        return 0
    except Exception as exc:
        event("WORKER", "fail", code=safe_code(exc), **exception_facts(exc))
        if folder is not None:
            try:
                write_json(folder / "result.json", {"status": "FAIL", "stage": stage,
                                                    "code": safe_code(exc)})
            except Exception:
                pass
        return 1
    finally:
        trace.close()


def perform(agent, mode, message=None, *, allow_inference=False, launch=run_worker,
            remote_task_id=None):
    require(mode in {"check", "run"}, "PILOT_MODE_INVALID")
    require(mode != "run" or allow_inference is True, "INFERENCE_OPT_IN_REQUIRED")
    require(mode != "check" or (message is None and not allow_inference),
            "PILOT_REQUEST_INVALID")
    if mode == "run":
        require(isinstance(message, str) and bool(message.strip())
                and len(message) <= MAX_PROMPT, "PROMPT_INVALID")
    require(agent.permits("task"), "OPERATION_NOT_ALLOWED")
    store = SessionStore(agent)
    run_id = str(uuid.uuid4()) if remote_task_id is None else native_id(remote_task_id)
    if remote_task_id is None:
        folder = run_directory(agent, run_id, create=True)
        store.claim(run_id)
    else:
        require(mode == "run", "PILOT_MODE_INVALID")
        store.claimed_thread(run_id)
        folder = run_directory(agent, run_id, create=True)
    blocked = True
    trace = ExitStack()
    try:
        trace.enter_context(trace_file(folder, "parent"))
        event("PILOT", "start", inference=allow_inference)
        # The trusted operator process owns Herdr administration. A
        # detached worker must not contact the interactive Herdr daemon.
        # Check immediately before launch for every operation; failures
        # cannot authorize a worker or leave an uncertain model turn.
        try:
            if remote_task_id is not None:
                require(remote_project(agent.agent_id) == agent, "REMOTE_AGENT_NOT_AUTHORIZED")
            with diagnostic_step("HERDR_PREFLIGHT"):
                assert_no_legacy_terminal(agent)
        except Exception as exc:
            result = {"status": "FAIL", "stage": "preflight", "code": safe_code(exc)}
            write_json(folder / "result.json", result)
            blocked = False
            event("PILOT", "fail", code=result["code"], blocked=False)
            return {**result, "run_id": run_id, "session_blocked": False}
        event("SUPERVISOR", "start")
        write_json(folder / "request.json", {"identity": identity(agent),
                                             "mode": mode, "allow_inference": allow_inference,
                                             "message": message, "herdr_checked": True,
                                             "remote": remote_task_id is not None})
        exit_code = launch(agent, run_id, mode)
        event("SUPERVISOR", "exit", returncode=exit_code)
        result = read_json(folder / "result.json")
        require(isinstance(result, dict) and set(result) == {"status", "stage", "code"}
                and result["status"] in {"PASS", "FAIL"}
                and result["stage"] in {"preflight", "writer"}
                and isinstance(result["code"], str) and len(result["code"]) <= 128,
                "PILOT_RESULT_INVALID")
        if result["status"] == "PASS":
            require(exit_code == 0 and result["stage"] == ("writer" if mode == "run" else "preflight"),
                    "PILOT_RESULT_MISMATCH")
            if mode == "run":
                response = strict_path(folder / "response.txt")
                require(response.is_file() and 0 < response.stat().st_size <= 512000,
                        "PILOT_RESPONSE_MISSING")
            blocked = False
        else:
            require(exit_code != 0, "PILOT_RESULT_MISMATCH")
            # Only a reported preflight failure from a fully reaped worker is
            # retryable. An unknown outcome or writer error blocks the session.
            blocked = result["stage"] != "preflight"
        event("PILOT", "pass" if result["status"] == "PASS" else "fail",
              code=result["code"], blocked=blocked)
        return {**result, "run_id": run_id, "session_blocked": blocked}
    except Exception as exc:
        event("PILOT", "fail", code=safe_code(exc), **exception_facts(exc))
        raise
    finally:
        trace.close()
        # Do not leave the request containing the prompt on disk after a
        # normal parent return. A hard crash can still leave local state.
        request = folder / "request.json"
        if request.exists():
            request.unlink()
        store.finish(run_id, blocked=blocked)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("profiles", "status", "check", "run", "logs"))
    parser.add_argument("agent", nargs="?")
    parser.add_argument("--allow-inference", action="store_true")
    parser.add_argument("--message")
    parser.add_argument("--canary", action="store_true")
    parser.add_argument("--run-id")
    args = parser.parse_args(argv)
    try:
        require(not any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS")),
                "PILOT_LIVE_CI_FORBIDDEN")
        require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
        require(not (args.canary and args.message is not None), "PILOT_REQUEST_INVALID")
        require(args.mode == "run" or not (args.canary or args.message is not None
                or args.allow_inference), "PILOT_REQUEST_INVALID")
        if args.mode == "profiles":
            require(args.agent is None, "PILOT_REQUEST_INVALID")
            print(json.dumps({"status": "PASS", "profiles": [
                {"runtime": p.runtime, "name": p.name, "path": str(p.path),
                 "source": p.source, "authentication": "unverified"}
                for p in discover_profiles()]}, ensure_ascii=True))
            return 0
        require(args.agent is not None, "AGENT_UNKNOWN")
        require((args.mode == "logs") == (args.run_id is not None), "PILOT_REQUEST_INVALID")
        if args.mode == "logs":
            agent = registered(args.agent, "status")
            print(read_trace(run_directory(agent, args.run_id)))
            return 0
        agent = registered(args.agent, args.mode)
        if args.mode == "status":
            result = {"status": "PASS", **SessionStore(agent).status()}
        else:
            result = perform(agent, args.mode, CANARY if args.canary else args.message,
                             allow_inference=args.allow_inference)
        print(json.dumps(result, ensure_ascii=True))
        return int(result["status"] != "PASS")
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "code": safe_code(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
