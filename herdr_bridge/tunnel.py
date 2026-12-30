"""Local entry point for the dedicated MCP tunnel (Windows).

The official Go client remains unmodified. Only the control-plane key is
loaded from the repository's .env; no dotenv values are printed or persisted.
"""
from __future__ import annotations

import argparse
import importlib.metadata as metadata
import os
from pathlib import Path
import subprocess
import sys

from .dedicated_policy import VERSION

ROOT = Path(__file__).resolve().parents[1]
KEY = "CONTROL_PLANE_API_KEY"
PROFILE = "herdr-bridge"


class StartupError(Exception):
    """Fixed, operator-safe startup message."""


def tunnel_env(root, source):
    env = dict(source)
    # An explicit environment variable has priority over the local file.
    if not env.get(KEY, "").strip():
        path = root / ".env"
        if not path.is_file():
            raise StartupError("CONTROL_PLANE_API_KEY ausente: configure o .env da raiz.")
        try:
            from dotenv import dotenv_values
            key = dotenv_values(path, encoding="utf-8-sig", interpolate=False).get(KEY)
        except (ImportError, OSError, UnicodeError):
            raise StartupError("Não foi possível carregar o .env.") from None
        if not key or not key.strip():
            raise StartupError("CONTROL_PLANE_API_KEY ausente no .env.")
        env[KEY] = key
    if any(char.isspace() for char in env[KEY]) or "\0" in env[KEY]:
        raise StartupError("CONTROL_PLANE_API_KEY inválida.")
    return env


def tunnel_command(root, python):
    client = root / "tunnel-client" / "bin" / "tunnel-client.exe"
    server = root / "dedicated_server.py"
    # Preserve the interpreter selected by uv, including custom or external
    # virtual environments. Do not resolve symlinks to a base interpreter.
    if not python.is_absolute() or not python.is_file():
        raise StartupError("Interpretador Python atual inválido.")
    if not client.is_file():
        raise StartupError("tunnel-client/bin/tunnel-client.exe não encontrado.")
    if not server.is_file():
        raise StartupError("dedicated_server.py não encontrado.")
    # The Go client's command parser treats backslashes as escapes.
    mcp_command = f'"{python.as_posix()}" "{server.as_posix()}"'
    return [str(client), "run", "--profile", PROFILE, "--mcp.command", mcp_command]


def check_sdk():
    try:
        for name in ("openai-codex", "openai-codex-cli-bin"):
            if metadata.version(name) != VERSION:
                raise StartupError("Versão do SDK divergente; execute uv sync --extra pilot.")
        from openai_codex import CodexConfig
        from openai_codex.client import CodexClient
        from openai_codex.generated.v2_all import ConfigReadResponse
    except (ImportError, metadata.PackageNotFoundError):
        raise StartupError("SDK indisponível; execute uv sync --extra pilot.") from None


def main():
    argparse.ArgumentParser(description="Inicia o MCP dedicado com a chave do .env local.").parse_args()
    try:
        if os.name != "nt":
            raise StartupError("Este launcher é destinado ao Windows.")
        if sys.prefix == sys.base_prefix:
            raise StartupError("Execute uv run --extra pilot herdr-tunnel em um ambiente virtual.")
        command = tunnel_command(ROOT, Path(sys.executable))
        env = tunnel_env(ROOT, os.environ)
        check_sdk()
        return subprocess.run(command, cwd=ROOT, env=env, shell=False).returncode
    except StartupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except OSError:
        print("Não foi possível iniciar o tunnel-client.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
