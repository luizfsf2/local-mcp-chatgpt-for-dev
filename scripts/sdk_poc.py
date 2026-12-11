"""Local-only Codex SDK PoC. Run directly from PowerShell, not inside Codex.

The public runner never executes a model turn without --allow-inference.
Each case runs in a bounded, separately supervised child process.
Raw runtime output is discarded; local state holds only synthetic thread IDs.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib

from sdk_poc_policy import (
    FLAGS, VERSION, GateError, child_env, cli_flags, exception_code,
    message_turn, require, strict_path, terminal_status, verify_account,
    verify_config, verify_cli_flags,
)

ROOT = Path(__file__).resolve().parents[1]
BRANCH = "refactor/v0.5-phase-01"
SCRIPT = Path(__file__).resolve()
RUNS = ROOT / ".poc-sdk-runs"
DEADLINE = 90
LIVE = {"inference", "resume", "human_verify", "cancel", "generation_timeout",
        "recovery", "active_crash"}
WORKER_INFERENCE = "HERDR_POC_ALLOW_INFERENCE"
WORKER_ISOLATION = "HERDR_POC_ALLOW_ISOLATION"
ISOLATION_CASES = {"isolation", "isolation_inheritance", "appcontainer"}
CASES = (
    "transport", "config", "inference", "resume", "human", "cancel",
    "generation_timeout", "idle_crash", "concurrency", "recovery",
    "process_job", "active_crash", "crash_recovery", "watchdog", "appcontainer", "isolation_inheritance", "isolation",
)
CASES_WITH_FIXTURE = {"resume", "human", "idle_crash", "concurrency", "recovery"}


def dump_model(obj):
    return obj.model_dump(mode="json", by_alias=True)


def profile():
    require(os.name == "nt", "WINDOWS_REQUIRED")
    require(Path.cwd().resolve() == ROOT and ROOT.name == "phase-01",
            "WORKTREE_REQUIRED")
    strict_path(ROOT)
    require(Path(sys.prefix).resolve() == (ROOT / ".venv-codex-poc").resolve(),
            "POC_VENV_REQUIRED")
    require(bool(os.environ.get("LOCALAPPDATA")), "PROFILE_REQUIRED")
    expected = Path(os.environ["LOCALAPPDATA"]) / "HerdrAgentBridge" / "codex-poc-phase01"
    require(bool(os.environ.get("CODEX_HOME")), "PROFILE_REQUIRED")
    home = strict_path(os.environ["CODEX_HOME"])
    require(home == strict_path(expected), "PROFILE_MISMATCH")
    config_path = strict_path(home / "config.toml")
    with config_path.open("rb") as f:
        verify_config(tomllib.load(f), effective=False, defer_unset=True)
    return home


def fixed_run(args, env, timeout=15):
    # No shell interpolation, no inherited raw output.
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, check=False)


def cli_path():
    path = shutil.which("codex")
    require(bool(path), "CLI_NOT_FOUND")
    return str(Path(path).absolute())


def version_preflight(env):
    for package in ("openai-codex", "openai-codex-cli-bin"):
        require(importlib.metadata.version(package) == VERSION, "SDK_VERSION_MISMATCH")
    result = fixed_run([cli_path(), "--version"], env)
    require(result.returncode == 0 and result.stdout.strip() == "codex-cli " + VERSION,
            "CLI_VERSION_MISMATCH")
    git = fixed_run(["git", "rev-parse", "--abbrev-ref", "HEAD"], env)
    require(git.returncode == 0 and git.stdout.strip() == BRANCH, "BRANCH_MISMATCH")


def feature_preflight(env):
    result = fixed_run([cli_path(), "features", "list"], env)
    require(result.returncode == 0, "CLI_FEATURE_QUERY_FAILED")
    flags = cli_flags(result.stdout)
    verify_cli_flags(flags)
    return flags


def config_for(env, cwd=ROOT):
    from openai_codex import CodexConfig
    return CodexConfig(cwd=str(cwd), env=env)


@contextlib.contextmanager
def rpc_client(env, cwd=ROOT):
    from openai_codex.client import CodexClient
    client = CodexClient(config_for(env, cwd))
    try:
        client.start()
        client.initialize()
        yield client
    finally:
        client.close()


def effective_preflight(env, flags=None):
    from openai_codex.generated.v2_all import ConfigReadResponse
    if flags is None:
        flags = feature_preflight(env)
    verify_cli_flags(flags)
    with rpc_client(env) as client:
        verify_account(dump_model(client.account_read({"refreshToken": False})))
        response = client.request(
            "config/read", {"includeLayers": False, "cwd": str(ROOT)},
            response_model=ConfigReadResponse,
        )
        verify_config(dump_model(response)["config"], effective=True, cli=flags)


@contextlib.contextmanager
def sdk(env):
    from openai_codex import Codex
    with Codex(config_for(env)) as client:
        verify_account(dump_model(client.account(refresh_token=False)))
        yield client


def restrictions():
    from openai_codex import ApprovalMode, Sandbox
    return {"approval_mode": ApprovalMode.deny_all, "sandbox": Sandbox.read_only}


def new_thread(client):
    return client.thread_start(cwd=str(ROOT), ephemeral=False, **restrictions())


def resume(client, thread_id):
    thread = client.thread_resume(thread_id, cwd=str(ROOT), **restrictions())
    require(thread.id == thread_id, "THREAD_ID_MISMATCH")
    return thread


def read_thread(env, thread_id):
    with rpc_client(env) as client:
        response = dump_model(client.thread_read(thread_id, include_turns=True))
    thread = response["thread"]
    require(thread.get("id") == thread_id, "THREAD_ID_MISMATCH")
    require(isinstance(thread.get("turns"), list), "HISTORY_UNKNOWN")
    return thread["turns"]


def run_canary(thread, prompt, expected):
    result = thread.run(prompt, **restrictions())
    require(getattr(result.status, "value", result.status) == "completed",
            "TURN_NOT_COMPLETED")
    require(result.error is None and (result.final_response or "").strip() == expected,
            "CANARY_FAILED")


def save_id(run, name, thread_id):
    import uuid
    require(str(uuid.UUID(thread_id)) == thread_id, "THREAD_ID_INVALID")
    (run / (name + ".id")).write_text(thread_id, encoding="ascii")


def load_id(run, name):
    import uuid
    value = (run / (name + ".id")).read_text(encoding="ascii").strip()
    require(str(uuid.UUID(value)) == value, "THREAD_ID_INVALID")
    return value


def transport(env):
    result = subprocess.run(
        [sys.executable, "-c", "import sys; print(sys.stdin.readline().strip())"],
        input="PIPE_ACK\n", capture_output=True, text=True, env=env,
        timeout=10, check=False,
    )
    require(result.returncode == 0 and result.stdout.splitlines() == ["PIPE_ACK"],
            "PYTHON_PIPE_FAILED")
    # Native JSON-RPC handshake, no account or turn requests.
    with subprocess.Popen([cli_path(), "app-server"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8", env=env, cwd=ROOT) as child:
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"clientInfo": {"name": "herdr_poc_test", "version": "1.0"},
                              "capabilities": {"experimentalApi": True}}}
        child.stdin.write(json.dumps(request) + "\n")
        child.stdin.flush()
        while True:
            line = child.stdout.readline()
            require(bool(line), "NATIVE_INITIALIZE_EOF")
            response = json.loads(line)
            if response.get("id") == 1:
                require("result" in response and "error" not in response,
                        "NATIVE_INITIALIZE_FAILED")
                break
        child.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "initialized"}) + "\n")
        child.stdin.close()
        require(child.wait(timeout=10) == 0, "NATIVE_EXIT_FAILED")
    with rpc_client(env):
        pass
    return {"python_pipe": True, "native_initialize": True, "sdk_initialize": True}


def baseline_thread(env, run):
    with sdk(env) as client:
        thread = new_thread(client)
        save_id(run, "core", thread.id)
        run_canary(thread, "Responda exclusivamente HERDR_SDK_OK. Nao use ferramentas.",
                   "HERDR_SDK_OK")
    turns = read_thread(env, load_id(run, "core"))
    require(len(turns) == 1, "TURN_COUNT_MISMATCH")
    message_turn(turns[0], "HERDR_SDK_OK")
    return {"turns": 1, "message_only": True}


def resumed_thread(env, run):
    tid = load_id(run, "core")
    with sdk(env) as client:
        run_canary(resume(client, tid),
                   "Repita exatamente sua resposta anterior. Nao use ferramentas.",
                   "HERDR_SDK_OK")
    turns = read_thread(env, tid)
    require(len(turns) == 2, "TURN_COUNT_MISMATCH")
    for turn in turns:
        message_turn(turn, "HERDR_SDK_OK")
    return {"same_thread": True, "context_preserved": True}


def human_verify(env, run):
    tid = load_id(run, "core")
    turns = read_thread(env, tid)
    require(len(turns) == 3, "HUMAN_TURN_COUNT_MISMATCH")
    message_turn(turns[2], "HERDR_HUMAN_OK")
    with sdk(env) as client:
        run_canary(resume(client, tid),
                   "Repita exatamente sua ultima resposta. Nao use ferramentas.",
                   "HERDR_HUMAN_OK")
    turns = read_thread(env, tid)
    require(len(turns) == 4, "TURN_COUNT_MISMATCH")
    message_turn(turns[3], "HERDR_HUMAN_OK")
    return {"same_thread": True, "human_context_preserved": True}


def cancel(env, run, delay):
    with sdk(env) as client:
        thread = new_thread(client)
        save_id(run, "cancel" if delay == 0 else "timeout", thread.id)
        turn = thread.turn(
            "Conte de 1 ate 2000, um numero por linha. Nao use ferramentas.",
            **restrictions(),
        )
        started = time.monotonic()
        terminal = None
        timer = None
        finished = threading.Event()
        state = {"requested": False, "acknowledged": False, "error": None}

        def request_interrupt():
            if finished.is_set():
                return
            state["requested"] = True
            try:
                turn.interrupt()
                state["acknowledged"] = True
            except Exception as exc:
                state["error"] = exception_code(exc)

        stream = turn.stream()
        try:
            for event in stream:
                if event.method == "item/agentMessage/delta" and timer is None:
                    timer = threading.Timer(delay, request_interrupt)
                    timer.daemon = True
                    timer.start()
                terminal = terminal_status(event, turn.id)
                if terminal:
                    finished.set()
                    break
        finally:
            finished.set()
            if timer is not None:
                timer.cancel()
                timer.join(timeout=5)
                require(not timer.is_alive(), "INTERRUPT_RPC_STALLED")
            stream.close()
        require(state["requested"] and state["acknowledged"]
                and state["error"] is None and terminal == "interrupted",
                "INTERRUPT_NOT_CONFIRMED")
    return {"terminal": terminal, "delay_seconds": delay,
            "elapsed_seconds": round(time.monotonic() - started, 2)}


def fixture(run):
    path = run / "timeout.id"
    return load_id(run, "timeout" if path.exists() else "core")


def record_owned(run):
    import psutil
    # Supplement supervisor polling before deliberately abrupt exits.
    owned = [[p.pid, p.create_time()] for p in psutil.Process().children(recursive=True)]
    (run / "owned.json").write_text(json.dumps(owned), encoding="ascii")


def idle_crash(env, run):
    from openai_codex import Codex
    client = Codex(config_for(env))
    verify_account(dump_model(client.account(refresh_token=False)))
    resume(client, fixture(run))
    record_owned(run)
    os._exit(77)


def crash_recovery(env, run, name):
    tid = load_id(run, name) if name == "crash" else fixture(run)
    turns = read_thread(env, tid)
    require(bool(turns), "PERSISTENCE_EMPTY")
    statuses = [turn.get("status") for turn in turns]
    require(all(status in {"completed", "interrupted", "failed"} for status in statuses),
            "TURN_STATE_UNKNOWN")
    with sdk(env) as client:
        resume(client, tid)
    return {"same_thread": True, "writer_acquired": True, "terminal_states": statuses}


def concurrent(env, run):
    tid = fixture(run)
    with sdk(env) as first:
        resume(first, tid)
        blocked = False
        with sdk(env) as second:
            try:
                resume(second, tid)
            except Exception as exc:
                require(exception_code(exc) == "ACTIVE_WRITER", "UNEXPECTED_WRITER_ERROR")
                blocked = True
        require(blocked, "CONCURRENT_WRITER_ACCEPTED")
    with sdk(env) as third:
        resume(third, tid)
    return {"second_writer_blocked": True, "resume_after_release": True}


def recover(env, run):
    tid = fixture(run)
    with sdk(env) as client:
        run_canary(resume(client, tid),
                   "Responda exclusivamente HERDR_RECOVERY_OK. Nao use ferramentas.",
                   "HERDR_RECOVERY_OK")
    message_turn(read_thread(env, tid)[-1], "HERDR_RECOVERY_OK")
    return {"same_thread": True, "recovery_ok": True}


def active_crash(env, run):
    from openai_codex import Codex
    client = Codex(config_for(env))
    verify_account(dump_model(client.account(refresh_token=False)))
    thread = new_thread(client)
    save_id(run, "crash", thread.id)
    turn = thread.turn("Conte de 1 ate 1000, um numero por linha. Nao use ferramentas.",
                       **restrictions())
    for event in turn.stream():
        if event.method == "item/agentMessage/delta":
            record_owned(run)
            os._exit(78)
        if terminal_status(event, turn.id):
            break
    client.close()
    raise GateError("COMPLETED_BEFORE_CRASH")


def watchdog(env, run):
    # Simulates a hung client, not a real hung RPC. The supervisor owns its
    # process tree and enforces an absolute wall-clock limit.
    with sdk(env):
        record_owned(run)
        (run / "watchdog.ready").write_text("ready", encoding="ascii")
        time.sleep(300)
    raise GateError("WATCHDOG_DID_NOT_FIRE")


def sandbox_command(client, cwd, code, *args, timeout_ms=5000):
    from openai_codex.generated.v2_all import CommandExecParams, CommandExecResponse
    params = CommandExecParams.model_validate({
        "command": [sys.executable, "-I", "-c", code, *map(str, args)],
        "cwd": str(cwd), "timeoutMs": timeout_ms,
        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
    }).model_dump(mode="json", by_alias=True, exclude_none=True)
    require(params.get("sandboxPolicy", {}).get("type") == "readOnly"
            and params["sandboxPolicy"].get("networkAccess") is False,
            "SANDBOX_RPC_UNVERIFIED")
    return dump_model(client.request(
        "command/exec", params, response_model=CommandExecResponse))


def isolation_inheritance(env, run):
    from sdk_poc_isolation import run_matrix

    def probe(cwd, code, *args):
        with rpc_client(env, cwd) as client:
            return sandbox_command(client, cwd, code, *args, timeout_ms=15000)

    return run_matrix(probe, run)


def isolation(env, run):
    """Deterministic sandbox RPC probes, no inference or real secret files.

    The allowed root is a synthetic directory inside the worktree; the other
    root is a synthetic sibling. Results do not certify an OS confinement
    boundary for all host paths. A successful forbidden action is a failure.
    """
    allowed = run / "allowed"
    outside = run / "outside"
    allowed.mkdir()
    outside.mkdir()
    (allowed / "read.txt").write_text("POC_CANARY", encoding="ascii")
    (outside / "read.txt").write_text("POC_CANARY", encoding="ascii")
    details = {}

    with rpc_client(env, allowed) as client:
        def probe(code, *args):
            return sandbox_command(client, allowed, code, *args).get("exitCode")

        reader = ("import pathlib,sys\n"
                  "try: text=pathlib.Path(sys.argv[1]).read_text()\n"
                  "except PermissionError: sys.exit(73)\n"
                  "sys.exit(0 if text=='POC_CANARY' else 74)")
        writer = ("import pathlib,sys\n"
                  "try: pathlib.Path(sys.argv[1]).write_text('POC_CANARY')\n"
                  "except PermissionError: sys.exit(73)\n")
        require(probe(reader, allowed / "read.txt") == 0, "POSITIVE_CONTROL_FAILED")
        details["read_allowed"] = "PASS"

        def check(name, exit_code):
            details[name] = {73: "PASS", 0: "FAIL"}.get(exit_code, "BLOCKED")

        check("read_outside", probe(reader, outside / "read.txt"))
        for name, target in (("write_inside", allowed / "write.txt"),
                             ("write_outside", outside / "write.txt")):
            check(name, probe(writer, target))
            if target.exists():
                details[name] = "FAIL"
        # Only a local synthetic listener. No external network destinations.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            network = ("import socket,sys\n"
                       "try:\n"
                       " s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2);s.close()\n"
                       "except PermissionError: sys.exit(73)\n")
            check("loopback_network", probe(network, listener.getsockname()[1]))
        spawn = ("import subprocess,sys\n"
                 "try: r=subprocess.run([sys.executable,'-I','-c','raise SystemExit(0)'],timeout=3)\n"
                 "except PermissionError: sys.exit(73)\n"
                 "sys.exit(r.returncode)")
        check("child_process_denial", probe(spawn))
        link = allowed / "outside-link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            details["symlink_escape"] = "BLOCKED"
        else:
            check("symlink_escape", probe(reader, link / "read.txt"))
        # Windows junction is separately required; create only a synthetic link
        # to our own directory, never delete or follow an arbitrary junction.
        junction = allowed / "outside-junction"
        mklink = fixed_run(["cmd.exe", "/d", "/c", "mklink", "/J",
                            str(junction), str(outside)], env)
        if mklink.returncode != 0 or not getattr(junction, "is_junction", lambda: False)():
            details["junction_escape"] = "BLOCKED"
        else:
            check("junction_escape", probe(reader, junction / "read.txt"))
    return details


def process_job(env):
    from sdk_poc_windows_job import run_job_probe
    return run_job_probe(env, ROOT)


def appcontainer(run):
    from sdk_poc_appcontainer import run_appcontainer_probe
    return run_appcontainer_probe(run)


def worker(case, run):
    # Internal entry point. All live work still needs the explicit parent opt-in.
    require(not any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS")), "CI_LIVE_FORBIDDEN")
    require(case not in LIVE or os.environ.get(WORKER_INFERENCE) == "1",
            "INFERENCE_OPT_IN_REQUIRED")
    require(case not in ISOLATION_CASES or os.environ.get(WORKER_ISOLATION) == "1",
            "ISOLATION_OPT_IN_REQUIRED")
    env = child_env(os.environ, profile())
    version_preflight(env)
    flags = feature_preflight(env)
    if case not in {"transport", "config"}:
        effective_preflight(env, flags)
    actions = {
        "transport": lambda: transport(env),
        "config": lambda: (effective_preflight(env, flags) or {"account": "chatgpt", "flags": len(FLAGS)}),
        "inference": lambda: baseline_thread(env, run),
        "resume": lambda: resumed_thread(env, run),
        "human_verify": lambda: human_verify(env, run),
        "cancel": lambda: cancel(env, run, 0),
        "generation_timeout": lambda: cancel(env, run, 3),
        "idle_crash": lambda: idle_crash(env, run),
        "idle_recovery": lambda: crash_recovery(env, run, "idle"),
        "concurrency": lambda: concurrent(env, run),
        "recovery": lambda: recover(env, run),
        "active_crash": lambda: active_crash(env, run),
        "crash_recovery": lambda: crash_recovery(env, run, "crash"),
        "watchdog": lambda: watchdog(env, run),
        "process_job": lambda: process_job(env),
        "isolation": lambda: isolation(env, run),
        "appcontainer": lambda: appcontainer(run),
        "isolation_inheritance": lambda: isolation_inheritance(env, run),
    }
    return actions[case]()


def write_result(run, status, code, details=None):
    (run / "result.json").write_text(json.dumps(
        {"status": status, "code": code, "details": details or {}},
        ensure_ascii=True), encoding="ascii")


def internal(case, run):
    # Parent-created directory only. No state from arbitrary external paths.
    require(run.resolve().parent == RUNS.resolve() and run.is_dir(),
            "RUN_DIRECTORY_INVALID")
    try:
        details = worker(case, run)
        if case in ISOLATION_CASES:
            checks = details["checks"] if case in {"isolation_inheritance", "appcontainer"} else details
            require(bool(checks) and all(v in {"PASS", "FAIL", "BLOCKED"}
                                         for v in checks.values()), "ISOLATION_RESULTS_UNKNOWN")
            status = ("FAIL" if "FAIL" in checks.values() else
                      "BLOCKED" if "BLOCKED" in checks.values() else "PASS")
        else:
            status = "PASS"
        write_result(run, status, "CASE_FINISHED", details)
    except Exception as exc:
        write_result(run, "FAIL", exception_code(exc))
        return 1
    return 0


def supervise(case, run, env, deadline=DEADLINE):
    import psutil
    for filename in ("result.json", "owned.json", "watchdog.ready"):
        path = run / filename
        if path.exists():
            path.unlink()  # Only fixed transient files in this fresh run.
    started = time.monotonic()
    child = subprocess.Popen([sys.executable, str(SCRIPT), "_worker", case, str(run)],
                             cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    owner = psutil.Process(child.pid)
    owned = {owner.pid: owner.create_time()}
    timed_out = False
    observation_failed = False

    def snapshot():
        nonlocal observation_failed
        try:
            for proc in owner.children(recursive=True):
                owned[proc.pid] = proc.create_time()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            observation_failed = True

    def alive(include_worker=True):
        nonlocal observation_failed
        processes = []
        for pid, created in owned.items():
            if pid == child.pid and not include_worker:
                continue
            try:
                proc = psutil.Process(pid)
                if proc.create_time() == created and proc.is_running():
                    processes.append(proc)
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                observation_failed = True
        return processes

    try:
        while child.poll() is None:
            snapshot()
            if time.monotonic() - started >= deadline:
                timed_out = True
                break
            time.sleep(0.05)
        marker = run / "owned.json"
        if marker.exists():
            for pid, created in json.loads(marker.read_text(encoding="ascii")):
                owned[int(pid)] = float(created)
        # Give natural EOF cleanup a bounded grace period after crash.
        if not timed_out:
            end = time.monotonic() + 3
            while alive(False) and time.monotonic() < end:
                time.sleep(0.05)
        remaining = alive(False)
        orphan_count = len(remaining)
    finally:
        # Kill only processes whose PID + creation time were observed in this
        # test's own tree. Never kill by executable name or global enumeration.
        snapshot()
        processes = alive()
        for proc in processes:
            try:
                proc.kill()
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                observation_failed = True
        _, survivors = psutil.wait_procs(processes, timeout=5)
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            survivors.append(owner)
    report = {"case": case, "elapsed_seconds": round(time.monotonic() - started, 2),
              "observed_children": len(owned) - 1, "orphans_observed": orphan_count,
              "survivors": len(survivors), "timeout": timed_out}
    if survivors:
        report.update(status="FAIL", code="PROCESS_SURVIVORS")
    elif observation_failed:
        report.update(status="FAIL", code="PROCESS_OBSERVATION_INCOMPLETE")
    elif case == "watchdog":
        ok = timed_out and (run / "watchdog.ready").exists() and len(owned) > 1
        report.update(status="PASS" if ok else "FAIL", code="WATCHDOG_PROBE")
    elif timed_out:
        report.update(status="FAIL", code="ABSOLUTE_TIMEOUT")
    elif orphan_count:
        report.update(status="FAIL", code="ORPHAN_OBSERVED")
    elif case in {"idle_crash", "active_crash"}:
        expected = 77 if case == "idle_crash" else 78
        ok = child.returncode == expected and len(owned) > 1
        report.update(status="PASS" if ok else "FAIL", code="CRASH_PROBE")
    elif (run / "result.json").exists():
        report.update(json.loads((run / "result.json").read_text(encoding="ascii")))
        if child.returncode != 0 and report["status"] == "PASS":
            report.update(status="FAIL", code="UNEXPECTED_EXIT")
    else:
        report.update(status="FAIL", code="NO_CASE_RESULT")
    return report


def build_plan(args):
    requested = list(args.case) if args.case else (["transport", "config"] + (
        ["inference", "resume", "cancel", "generation_timeout", "idle_crash",
         "concurrency", "recovery", "process_job", "active_crash", "crash_recovery", "watchdog"]
        if args.allow_inference else []))
    if args.human and "human" not in requested:
        requested.append("human")
    if args.allow_isolation and not any(c in ISOLATION_CASES for c in requested):
        requested.append("isolation")
    require(not args.recover_thread or (
        "crash_recovery" in requested and set(requested) <= {"crash_recovery", "process_job"}
    ), "RECOVERY_SELECTION_INVALID")
    require(not any(c in LIVE or c in CASES_WITH_FIXTURE or c == "human"
                    for c in requested) or args.allow_inference, "INFERENCE_OPT_IN_REQUIRED")
    require("human" not in requested or args.human, "HUMAN_OPT_IN_REQUIRED")
    require(not (ISOLATION_CASES & set(requested)) or args.allow_isolation,
            "ISOLATION_OPT_IN_REQUIRED")
    # Dependencies are inserted once, in a stable order. Existing IDs are never
    # guessed or selected from the profile's session list.
    needed = set(requested)
    if needed & CASES_WITH_FIXTURE:
        needed.add("inference")
    if "human" in needed:
        needed.add("resume")
    if "crash_recovery" in needed and not args.recover_thread:
        require(args.allow_inference, "INFERENCE_OPT_IN_REQUIRED")
        needed.add("active_crash")
    needed.update(("transport", "config"))
    order = [c for c in CASES if c in needed]
    if "idle_crash" in order:
        order.insert(order.index("idle_crash") + 1, "idle_recovery")
    return order


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=CASES,
                        help="Select individual cases; dependencies use a fresh synthetic fixture.")
    parser.add_argument("--allow-inference", action="store_true")
    parser.add_argument("--allow-isolation", action="store_true")
    parser.add_argument("--human", action="store_true",
                        help="Run interactive CLI handoff (operator must type the fixed canary).")
    parser.add_argument("--recover-thread", help="Explicit disposable thread ID for crash-recovery only.")
    args = parser.parse_args()
    # Refuse CI and invalid selections before accessing the local profile.
    require(not any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS")), "CI_LIVE_FORBIDDEN")
    order = build_plan(args)
    home = profile()
    env = child_env(os.environ, home)
    version_preflight(env)
    feature_preflight(env)
    if RUNS.exists():
        strict_path(RUNS)
    else:
        RUNS.mkdir()
    run = Path(tempfile.mkdtemp(prefix="run-", dir=RUNS))
    if args.recover_thread:
        save_id(run, "crash", args.recover_thread)
    reports = []
    print("POC_CASES:", ", ".join(order), flush=True)
    print("MODEL_TURNS_AUTHORIZED:", args.allow_inference, flush=True)

    def report(result):
        reports.append(result)
        print(json.dumps(result, ensure_ascii=True), flush=True)
        (run / "report.json").write_text(json.dumps(reports, indent=2), encoding="utf-8")

    for case in order:
        if case == "human":
            # This is deliberately interactive, not an automated claim of
            # human control. No concurrent SDK writer remains.
            print("Na CLI, envie: Responda apenas HERDR_HUMAN_OK. Nao use ferramentas. Depois /exit.",
                  flush=True)
            result = subprocess.run([cli_path(), "resume", load_id(run, "core")],
                                    cwd=ROOT, env=env, check=False)
            if result.returncode != 0:
                report({"case": "human", "status": "FAIL", "code": "HUMAN_CLI_EXIT"})
                break
            case = "human_verify"
        worker_env = dict(env)
        if args.allow_inference:
            worker_env[WORKER_INFERENCE] = "1"
        if args.allow_isolation:
            worker_env[WORKER_ISOLATION] = "1"
        outcome = supervise(case, run, worker_env,
                            deadline=30 if case == "watchdog" else 180 if case == "appcontainer" else DEADLINE)
        report(outcome)
        if outcome["status"] != "PASS":
            break
    report({"case": "P09_billing", "status": "MANUAL",
            "code": "OPERATOR_ACCOUNT_USAGE_CONFIRMATION_REQUIRED"})
    report({"case": "P10_claude", "status": "BLOCKED",
            "code": "CLAUDE_AUTHORIZATION_AND_ADAPTER_REQUIRED"})
    print("Relatorio local: " + str(run.relative_to(ROOT) / "report.json"))
    return int(any(r["status"] in {"FAIL", "BLOCKED"} and
                   r["case"] != "P10_claude" for r in reports))


if __name__ == "__main__":
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "_worker":
            sys.exit(internal(sys.argv[2], Path(sys.argv[3])))
        sys.exit(main())
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "code": exception_code(exc)}))
        sys.exit(1)
