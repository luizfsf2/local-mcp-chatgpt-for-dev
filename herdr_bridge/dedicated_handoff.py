"""Operator-only handoff of the exact persistent SDK thread to Herdr App.

No arbitrary command, prompt, profile or native thread ID accepted from MCP.
The existing durable session claim prevents overlapping bridge writers.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import uuid

from .core import Bridge, _parse_json
from .dedicated_adapter import REPOSITORY, local_preflight, native_id, override_arguments
from .dedicated_pilot import perform, safe_code
from .dedicated_policy import strict_path
from .dedicated_projects import config_path, registered_project, assert_no_legacy_terminal
from .dedicated_registry import require
from .dedicated_session import SessionStore

HUMAN_BOOT = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
              "from herdr_bridge.dedicated_handoff import human_entry; "
              "raise SystemExit(human_entry(sys.argv[1:]))")


def human_command(agent, lease, path):
    native_id(lease)
    return [str(strict_path(sys.executable)), "-I", "-B", "-c", HUMAN_BOOT,
            str(REPOSITORY), str(strict_path(path)), agent.agent_id, lease]


def handoff(agent, *, path=None):
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
    require(agent.permits("task"), "OPERATION_NOT_ALLOWED")
    path = config_path() if path is None else path
    require(registered_project(agent.agent_id, "run", path=path) == agent,
            "SESSION_IDENTITY_CHANGED")
    bridge = Bridge(path)
    require(bridge.allow_launch, "HUMAN_LAUNCH_NOT_ALLOWED")
    store = SessionStore(agent)
    state = store.status()
    require(state["phase"] == "idle", "SESSION_NOT_AVAILABLE")
    require(state["has_thread"], "THREAD_REQUIRED")
    # Validate the stored thread via the same supervised SDK preflight, no
    # model turn. Reserve afterwards under SQLite's exclusive transaction.
    check = perform(agent, "check")
    require(check["status"] == "PASS" and not check["session_blocked"],
            "HUMAN_PREFLIGHT_FAILED")
    lease = str(uuid.uuid4())
    thread_id = store.reserve_human(lease)
    try:
        assert_no_legacy_terminal(agent, path)
        command = human_command(agent, lease, path)
    except Exception:
        store.release_human("human_reserved", lease)
        raise
    # From this point, a failed or ambiguous hc call leaves the reservation.
    # Revoking an unclaimed lease is safe; a claimed CLI must report exit.
    name = ("sdk-" + agent.agent_id[:16] + "-" + lease[:8])[:32]
    try:
        result = _parse_json(bridge._call(
            "run", "--json", "--bg", "--no-parent", "--name", name,
            "--cwd", str(agent.worktree),
            "--label", "sdk_handoff=yes",
            "--label", f"herdr.space={bridge._app_space(agent.agent_id)}",
            "--label", f"herdr.tab={lease}",
            *command, timeout=40), "run")
        require(isinstance(result, dict), "HUMAN_LAUNCH_UNCONFIRMED")
    except Exception:
        require(False, "HUMAN_LAUNCH_UNCONFIRMED")
    return {"terminal_name": name, "thread_id": thread_id,
            "phase": store.status()["phase"]}


def human_entry(argv):
    # Only a registered, enabled project and one-time durable lease may
    # start the local CLI. Never use resume --last or a PATH-resolved codex.
    if len(argv) != 3:
        return 2
    path, name, lease = argv
    try:
        require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
        require(not any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS")),
                "PILOT_LIVE_CI_FORBIDDEN")
        path = strict_path(path)
        agent = registered_project(name, "run", path=path)
        store = SessionStore(agent)
        thread_id = store.begin_human(lease)
        try:
            codex, env, _ = local_preflight(agent)
        except Exception:
            # No interactive CLI was started.
            store.end_human(lease)
            raise
        print("Herdr SDK handoff | thread: " + thread_id, flush=True)
        # Interactive stdio inherited from Herdr's terminal; no captured
        # prompts, no shell and no generic execution capability.
        result = subprocess.run([str(codex), *override_arguments(), "resume", thread_id],
                                cwd=agent.worktree, env=env, shell=False, check=False)
        # A normal wait proves this CLI exited. An exception/crash retains
        # human_running; never silently release a possibly active writer.
        store.end_human(lease)
        return result.returncode
    except Exception as exc:
        print("Herdr SDK handoff: " + safe_code(exc), flush=True)
        return 1


def return_to_sdk(agent, *, path=None):
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
    path = config_path() if path is None else path
    require(registered_project(agent.agent_id, "run", path=path) == agent,
            "SESSION_IDENTITY_CHANGED")
    store = SessionStore(agent)
    phase, lease = store.human_reservation()
    require(phase != "human_running", "HUMAN_CLI_STILL_RUNNING")
    assert_no_legacy_terminal(agent, path)
    # CAS invalidates a delayed launcher or returns an exited CLI. If the
    # launcher starts between inventory and release, the CAS rejects it.
    store.release_human(phase, lease)
    return store.status()
