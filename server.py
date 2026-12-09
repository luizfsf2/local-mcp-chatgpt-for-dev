"""Local stdio MCP server that brokers allowlisted Herdr Core sessions.

Start through `python server.py`, or let the official tunnel-client start it.
"""

import os
from pathlib import Path
from typing import Literal

from mcp.server import MCPServer
from herdr_bridge import Bridge
from herdr_bridge.lifecycle import open_agent

CONFIG = Path(os.environ.get("HERDR_BRIDGE_CONFIG", str(Path(__file__).with_name("config.json"))))
def get_bridge() -> Bridge:
    # Configuration is updated locally by the TUI, atomically.
    return Bridge(CONFIG)

mcp = MCPServer("Herdr Agent Bridge")


@mcp.tool()
def list_projects() -> list[dict]:
    """List only projects explicitly authorized in the local config."""
    return get_bridge().list_projects()


@mcp.tool()
def list_sessions() -> list[dict]:
    """List authorized Claude/Codex Herdr Core terminals, including finished ones."""
    return get_bridge().list_sessions()


@mcp.tool()
def get_session(session: str) -> dict:
    """Read the state/status for a listed session. Unknown is not idle or done."""
    return get_bridge().get_session(session)


@mcp.tool()
def read_session(session: str, lines: int = 60) -> dict:
    """Read visible screen plus limited history (0..200 lines) for an authorized session."""
    return get_bridge().read_session(session, lines)


@mcp.tool()
def start_agent(project: str, agent: str, new_conversation: bool = False) -> dict:
    """Reconnect or exactly resume the saved conversation; set new_conversation=true to create another."""
    return open_agent(get_bridge(), project, agent,
                      new_conversation=new_conversation)


@mcp.tool()
def send_message(session: str, message: str) -> dict:
    """Send natural-language instructions to a CONFIRMED Claude/Codex CLI, never to an unverified shell. No --force."""
    return get_bridge().send_message(session, message)


@mcp.tool()
def send_key(session: str, key: Literal["enter"], submission_id: str) -> dict:
    """Submit a fresh, single-use pending Codex draft issued by send_message. No approval or generic keys."""
    return get_bridge().send_key(session, key, submission_id)


@mcp.tool()
def wait_session(session: str, seconds: int = 8) -> dict:
    """Wait up to 15 seconds for a session status change; timeout is not completion."""
    return get_bridge().wait_session(session, seconds)


@mcp.tool()
def interrupt_session(session: str) -> dict:
    """Request interruption of a confirmed agent. Disabled by default in local config."""
    return get_bridge().interrupt_session(session)


if __name__ == "__main__":
    mcp.run(transport="stdio")
