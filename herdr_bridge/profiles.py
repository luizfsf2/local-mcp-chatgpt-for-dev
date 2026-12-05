"""Discover local profile directories, never their contents or credentials."""
from __future__ import annotations

import os
from pathlib import Path

from .core import BridgeError

PROFILE_ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}


def discover_profiles(agent: str, home: Path | None = None) -> list[Path]:
    if agent not in PROFILE_ENV:
        raise BridgeError("Agente desconhecido.")
    root = Path.home() if home is None else Path(home)
    prefix = "." + agent
    # Only immediate children; .claude.json, auth files and backups that
    # are regular files are not candidates. Directory existence isn't login.
    return sorted(
        (p for p in root.glob(prefix + "*") if p.is_dir()),
        key=lambda p: (p.name != prefix, p.name.casefold(), p.name),
    )


def profile_command(agent: str, profile: str | Path | None, *, windows: bool | None = None,
                    cli_args: list[str] | None = None) -> list[str]:
    if agent not in PROFILE_ENV:
        raise BridgeError("Agente desconhecido.")
    cli_args = cli_args or []
    if not profile:
        return [agent, *cli_args]
    folder = Path(os.path.expandvars(os.path.expanduser(str(profile)))).resolve()
    if not folder.is_dir():
        raise BridgeError(f"Diretório de perfil {agent} não encontrado.")
    variable = PROFILE_ENV[agent]
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return ["env", f"{variable}={folder}", agent, *cli_args]
    literal = str(folder).replace("'", "''")
    args_literal = " ".join("'" + arg.replace("'", "''") + "'" for arg in cli_args)
    invocation = f"& {agent}" + (f" {args_literal}" if args_literal else "")
    return ["powershell.exe", "-NoLogo", "-NoProfile", "-Command",
            f"$env:{variable} = '{literal}'; {invocation}; exit $LASTEXITCODE"]
