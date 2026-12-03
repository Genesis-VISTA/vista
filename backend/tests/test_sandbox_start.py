"""A dev MCP server that ends during start fails the turn as the code sandbox (holly-deployment D10)."""

import sys
import time

import pytest
from pydantic_ai.mcp import MCPServerStdio

from vista_backend.agents.inference import describe_run_failure
from vista_backend.agents.sandbox_start import (
    SANDBOX_UNAVAILABLE_DETAIL,
    SandboxUnavailable,
    enter_dev_server,
)

# What the dev server does when its sandbox's launch times out: say why, exit 3.
_EXITS_DURING_START = (
    "import sys; sys.stderr.write('The code sandbox could not start: launch timed out\\n'); "
    "sys.exit(3)"
)


@pytest.mark.anyio
async def test_a_dev_server_that_exits_during_start_gives_the_sandbox_message():
    # The same start timeout as `get_dev_mcp_server`, so a pass here is not that timeout.
    server = MCPServerStdio(sys.executable, ["-c", _EXITS_DURING_START], timeout=120)
    start = time.monotonic()
    with pytest.raises(SandboxUnavailable) as raised:
        await enter_dev_server(server)
    assert time.monotonic() - start < 60
    assert describe_run_failure(raised.value) == SANDBOX_UNAVAILABLE_DETAIL
    assert "code sandbox could not start" in SANDBOX_UNAVAILABLE_DETAIL
