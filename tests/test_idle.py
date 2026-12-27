"""A request to another piece never goes out on a connection that the piece is about to close."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from dispatch import helm, lattice
from dispatch.settings import KEPT


@asynccontextmanager
async def piece() -> AsyncIterator[tuple[str, list[None]]]:
    """A piece on a real socket: its address, and one entry for each connection it was asked on."""
    opened: list[None] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        opened.append(None)
        try:
            while await reader.readuntil(b"\r\n\r\n"):
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: 2\r\n\r\n{}")
                await writer.drain()
        except asyncio.IncompleteReadError:
            writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", opened


@pytest.mark.parametrize("name", ["helm", "lattice"])
async def test_an_idle_connection_goes_before_the_piece_hangs_up(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A piece keeps its end for 5 seconds, and what is sent as it hangs up is lost."""
    assert KEPT.keepalive_expiry and KEPT.keepalive_expiry < 5
    monkeypatch.setattr(f"dispatch.{name}.KEPT", httpx.Limits(keepalive_expiry=0.1))
    async with piece() as (url, opened):
        link: Any = helm.Helm(helm.HelmLink(url=url)) if name == "helm" else lattice.Lattice(lattice.LatticeLink(url=url))
        ask = link._call if name == "helm" else link._client().request
        try:
            await ask("GET", "/x")
            await ask("GET", "/x")
            assert len(opened) == 1
            await asyncio.sleep(0.2)
            await ask("GET", "/x")
            assert len(opened) == 2
        finally:
            await link._http.aclose()
