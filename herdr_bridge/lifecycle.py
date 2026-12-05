"""Project-oriented session lifecycle, shared by TUI and MCP.

The local operator authorizes projects/sessions. Discovery never authorizes
unregistered terminals by inference, and no active process is killed on a
timer or just because it reports idle.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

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
    with launch_lock(bridge.path):
        live = [row for row in project_sessions(bridge, project, agent)
                if row["state"] == "live"]
        if live:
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
            return {"action": "needs_attention", "count": len(ambiguous),
                    "note": "Há terminais existentes não associados a este agente/projeto. Revise na TUI local."}
        result = bridge.start_agent(project, agent)
        return {"action": "started", **result,
                "note": "Inicialização solicitada. Atualize o painel antes de tentar novamente."}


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
