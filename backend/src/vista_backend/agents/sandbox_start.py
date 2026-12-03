"""
Starting a conversation's code sandbox, and failing fast when it cannot start
(openspec change holly-deployment, design D10).

The dev MCP server starts its sandbox before it answers `initialize`, and exits with the
reason when the sandbox's image check or launch does not return in time. Here, a dev server
that ends (or fails) during start becomes `SandboxUnavailable`, whose `detail` is the turn's
reason, instead of a generic task-group error once the MCP timeout has passed.
"""

import logging

from pydantic_ai.mcp import MCPServer

log = logging.getLogger(__name__)

SANDBOX_UNAVAILABLE_DETAIL = (
    "The code sandbox could not start, so this conversation cannot run commands or "
    "read its files right now. Try again in a minute; if it keeps happening, the "
    "server's log says why."
)


class SandboxUnavailable(Exception):
    """The conversation's dev MCP server ended or failed while starting its sandbox."""

    def __init__(self) -> None:
        self.detail = SANDBOX_UNAVAILABLE_DETAIL
        super().__init__(self.detail)


async def enter_dev_server(server: MCPServer) -> None:
    """
    Enter `server` (reference-counted, so the agent's own enter later shares this
    connection), raising `SandboxUnavailable` if it cannot start. The caller exits it once
    more when done.
    """
    try:
        await server.__aenter__()
    except Exception as exc:
        log.error("The dev MCP server did not start its sandbox: %r", exc)
        raise SandboxUnavailable() from exc
