"""A sandbox that cannot start fails fast (holly-deployment design D10)."""

import asyncio
import time

import pytest

from dev_mcp_server import server
from dev_mcp_server.lib import microsandbox_sandbox as msb
from dev_mcp_server.lib.microsandbox_sandbox import (
    MicrosandboxSandbox,
    SandboxStartError,
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def _never(*args, **kwargs):
    await asyncio.Event().wait()


@pytest.mark.anyio
async def test_a_launch_that_never_returns_fails_within_its_timeout(monkeypatch):
    removed: list[str] = []

    async def fake_build(cls, **kwargs):
        return "vista-sandbox:latest"

    async def fake_remove(name: str) -> None:
        removed.append(name)

    monkeypatch.setattr(MicrosandboxSandbox, "_build", classmethod(fake_build))
    monkeypatch.setattr(msb.MsbSandbox, "create", _never)
    monkeypatch.setattr(msb.MsbSandbox, "remove", fake_remove)

    start = time.monotonic()
    with pytest.raises(SandboxStartError, match="Launching the sandbox .* 0.2 s"):
        await MicrosandboxSandbox.spawn(image="vista-sandbox:latest", start_timeout=0.2)
    assert time.monotonic() - start < 2
    assert len(removed) == 1 and removed[0].startswith("vista-sandbox-")


@pytest.mark.anyio
async def test_an_image_check_that_never_returns_fails_within_its_timeout(monkeypatch):
    monkeypatch.setattr(msb.Image, "inspect", _never)
    monkeypatch.setattr(msb.MsbSandbox, "create", _never)

    with pytest.raises(
        SandboxStartError, match="Checking the sandbox image vista-sandbox:latest"
    ):
        await MicrosandboxSandbox.spawn(
            image="vista-sandbox:latest", dockerfile=None, start_timeout=0.2
        )


@pytest.mark.anyio
async def test_the_server_exits_with_the_reason_when_its_sandbox_cannot_start(
    monkeypatch, caplog
):
    class Exited(BaseException):
        pass

    def fake_exit(status: int):
        raise Exited(status)

    async def failing_spawn(volumes=None, env=None):
        raise SandboxStartError("Launching the sandbox x did not return within 25 s")

    monkeypatch.setattr(server.os, "_exit", fake_exit)
    monkeypatch.setitem(
        server.SANDBOX_SPAWN_FUNCS, server.settings.sandbox_mode, failing_spawn
    )
    monkeypatch.setattr(server.settings, "volumes", [])

    with pytest.raises(Exited) as exited:
        async with server.app_lifespan(server.mcp):
            pass
    assert exited.value.args == (server.SANDBOX_START_FAILED,)
    assert "The code sandbox could not start: Launching the sandbox x" in caplog.text
