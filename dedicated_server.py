"""Experimental dedicated MCP, separate from the legacy terminal gateway."""
from mcp.server import MCPServer

from herdr_bridge import dedicated_mcp as service

mcp = MCPServer("Herdr Dedicated Agents — pilot")


@mcp.tool()
@service.public_tool
def list_agents() -> dict:
    """List only SDK agents explicitly authorized for this remote pilot."""
    return service.list_agents()


@mcp.tool()
@service.public_tool
def get_agent(agent_id: str) -> dict:
    """Read availability and ownership state for an authorized agent."""
    return service.get_agent(agent_id)


@mcp.tool()
@service.public_tool
def submit_task(agent_id: str, request_id: str, instruction: str) -> dict:
    """Submit a read-only task. Use a fresh canonical UUID request_id for a new
    task and the same UUID and instruction for retries. No automatic retries
    after uncertain execution. Poll get_task; acceptance is not completion."""
    return service.submit_task(agent_id, request_id, instruction)


@mcp.tool()
@service.public_tool
def get_task(agent_id: str, task_id: str) -> dict:
    """Read durable task status. Unconfirmed/unknown is not completion."""
    return service.get_task(agent_id, task_id)


@mcp.tool()
@service.public_tool
def list_artifacts(agent_id: str, task_id: str) -> dict:
    """List approved response artifacts for a completed remote task."""
    return service.list_artifacts(agent_id, task_id)


@mcp.tool()
@service.public_tool
def read_artifact(agent_id: str, task_id: str, artifact_id: str,
                  offset: int = 0, limit: int = 16000) -> dict:
    """Read a bounded text chunk of an approved artifact using its opaque ID.
    Only response is supported. No filesystem path is accepted."""
    return service.read_artifact(agent_id, task_id, artifact_id, offset, limit)


if __name__ == "__main__":
    mcp.run(transport="stdio")
