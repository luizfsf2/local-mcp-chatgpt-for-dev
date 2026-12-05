"""Project-oriented session lifecycle, shared by TUI and MCP.

The local operator authorizes projects/sessions. Discovery never authorizes
unregistered terminals by inference, and no active process is killed on a
timer or just because it reports idle.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

from .audit import LifecycleAudit, profile_label, safe_snapshot
from .core import Bridge, BridgeError, _agent, _path_is_allowed, _state


@contextmanager
def launch_lock(config: Path):
    """Serialize launch decisions across processes using the same config."""
    path = config.resolve().with_name(config.name + ".launch.lock")
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BridgeError("Outro pedido está iniciando um agente. Atualize o painel.") from exc
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise BridgeError("Outro pedido está iniciando um agente. Atualize o painel.") from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def project_sessions(bridge: Bridge, project: str, agent: str) -> list[dict]:
    if project not in bridge.projects or agent not in bridge.projects[project]["agents"]:
        raise BridgeError("Projeto ou agente não autorizado.")
    return [row for row in bridge.list_sessions()
            if row["project"] == project and row["agent"] == agent]


def open_agent(bridge: Bridge, project: str, agent: str) -> dict:
    """Reuse existing authorized live terminals; launch only when safe.

    Multiple sessions are reported, never resolved by killing a process.
    An unregistered terminal in the project prevents accidental duplication.
    """
    audit = LifecycleAudit(bridge.path)
    profile = profile_label(
        agent,
        bridge.projects.get(project, {}).get("commands", {}).get(
            agent, bridge.commands.get(agent)
        ),
    )
    with launch_lock(bridge.path):
        try:
            live = [row for row in project_sessions(bridge, project, agent)
                    if row["state"] == "live"]
        except (BridgeError, OSError) as exc:
            audit.write("lifecycle_decision", decision="block", reason="herdr_unavailable",
                        project=project, requested_agent=agent, cwd=str(
                            bridge.projects.get(project, {}).get("path", "")),
                        profile=profile, error_type=type(exc).__name__)
            raise
        if live:
            for row in live:
                try:
                    record = bridge._get(row["address"])
                    snapshot = safe_snapshot(record, profile=profile)
                except BridgeError:
                    snapshot = safe_snapshot(None, address=row["address"], profile=profile)
                audit.write("lifecycle_decision", decision="reuse" if len(live) == 1 else "choose",
                            project=project, requested_agent=agent, **snapshot)
            return {"action": "reuse" if len(live) == 1 else "choose",
                    "sessions": live,
                    "note": "Sessões existentes mantêm a conta usada na inicialização."}
        root = bridge.projects[project]["path"]
        if not root.is_dir():
            raise BridgeError("Pasta do projeto indisponível.")
        # Conservative: also block when a matching terminal cannot be classified.
        # Only count candidates; do not disclose unauthorized terminal IDs to MCP.
        ambiguous = [row for row in bridge._ls()
                     if _state(row) in ("live", "unknown")
                     and _path_is_allowed(row.get("cwd"), root)
                     and _agent(row) in (None, agent)]
        if ambiguous:
            audit.write("lifecycle_decision", decision="block", reason="ambiguous_terminals",
                        project=project, requested_agent=agent, count=len(ambiguous),
                        cwd=str(root), profile=profile)
            return {"action": "needs_attention", "count": len(ambiguous),
                    "note": "Há terminais existentes não associados a este agente/projeto. Revise na TUI local."}
        audit.write("lifecycle_decision", decision="create", project=project,
                    requested_agent=agent, cwd=str(root), profile=profile)
        try:
            result = bridge.start_agent(project, agent)
        except (BridgeError, OSError) as exc:
            audit.write("lifecycle_decision", decision="block", reason="launch_failed",
                        project=project, requested_agent=agent, cwd=str(root),
                        profile=profile, error_type=type(exc).__name__)
            raise
        audit.write("lifecycle_created", project=project, requested_agent=agent,
                    terminal_name=result.get("name"), cwd=str(root), profile=profile,
                    result_address=(result.get("result", {}).get("address")
                                    if isinstance(result.get("result"), dict) else None))
        return {"action": "started", **result,
                "note": "Inicialização solicitada. Atualize o painel antes de tentar novamente."}


def lifecycle_diagnostics(bridge: Bridge, limit: int = 40) -> dict:
    """Return recent local audit entries and current authorized terminal snapshots."""
    audit = LifecycleAudit(bridge.path)
    current = []
    for row in bridge.list_sessions():
        try:
            rec = bridge._get(row["address"])
            profile = profile_label(row["agent"],
                                    bridge.projects[row["project"]]["commands"].get(
                                        row["agent"], bridge.commands[row["agent"]]))
            current.append(safe_snapshot(rec, profile=profile))
        except BridgeError:
            current.append(safe_snapshot(None, address=row["address"]))
    return {"log_path": str(audit.path), "events": audit.read(limit),
            "current_authorized_terminals": current}


def attach_local(bridge: Bridge, session: str, *, observe: bool = False) -> int:
    """Attach to an authorized terminal and audit safe snapshots on both sides."""
    audit = LifecycleAudit(bridge.path)
    try:
        permit, before = bridge._authorize(session)
    except (BridgeError, OSError) as exc:
        audit.write("attach_before", decision="attach_blocked", terminal=session,
                    state="unavailable", error_type=type(exc).__name__)
        raise
    profile = profile_label(permit["agent"],
                            bridge.projects[permit["project"]]["commands"].get(
                                permit["agent"], bridge.commands[permit["agent"]]))
    before_snapshot = safe_snapshot(before, profile=profile)
    audit.write("attach_before", decision="attach", **before_snapshot)
    args = [bridge.hc, "attach"]
    if observe:
        args.append("--observe")
    result_code = -1
    error_type = None
    try:
        import subprocess
        result = subprocess.run([*args, permit["address"]], shell=False, check=False)
        result_code = result.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        error_type = type(exc).__name__
    try:
        after = bridge._get(permit["address"])
        after_snapshot = safe_snapshot(after, profile=profile)
    except BridgeError:
        after_snapshot = safe_snapshot(None, address=permit["address"], profile=profile)
    audit.write("attach_after", decision="attach_returned", **after_snapshot,
                return_code=result_code, error_type=error_type)
    return result_code


def close_local(bridge: Bridge, session: str, expected_name: str | None) -> dict:
    """Human-confirmed local operation only; never exported as an MCP tool."""
    permit, current = bridge._authorize(session)
    if current.get("name") != expected_name:
        raise BridgeError("A sessão mudou. Atualize antes de encerrar.")
    if _state(current) != "live":
        raise BridgeError("A sessão não está ativa; atualize o painel.")
    bridge._call("kill", "--json", permit["address"], timeout=30)
    return {"session": permit["address"], "requested": True}


def remove_finished_local(bridge: Bridge, session: str, expected_name: str | None) -> None:
    permit, current = bridge._authorize(session)
    if current.get("name") != expected_name or _state(current) != "finished":
        raise BridgeError("A sessão mudou ou não está finalizada.")
    bridge._call("rm", "--json", permit["address"], timeout=30)
