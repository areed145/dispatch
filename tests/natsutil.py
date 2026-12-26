"""A real nats-server with JetStream and Relay's streams, for the tests that cross Relay.

Those tests skip when ``nats-server`` is not on the PATH (or ``NATS_SERVER`` is not set). CI installs it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import pytest

NATS_BIN = os.environ.get("NATS_SERVER") or shutil.which("nats-server")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def nats_server(tmp: Path) -> Iterator[str]:
    if NATS_BIN is None:
        pytest.skip("nats-server not on PATH (set NATS_SERVER)")
    port = free_port()
    conf = tmp / "nats.conf"
    conf.write_text(f'listen: 127.0.0.1:{port}\njetstream {{ store_dir: "{tmp / "js"}", domain: local }}\n')
    proc = subprocess.Popen([NATS_BIN, "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end = time.time() + 10
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)
    try:
        yield f"nats://127.0.0.1:{port}"
    finally:
        proc.terminate()
        proc.wait(10)


async def apply_streams(url: str, domains: list[str], site: str = "local") -> None:
    """Create the streams a standalone Relay node keeps, the way ``relay streams --apply`` does."""
    from relay import Relay
    from relay.config import Config
    from relay.topology import apply

    cfg = Config.model_validate({"site": site, "nats": {"servers": [url]}, "store": "memory",
                                 "topology": {"role": "standalone", "domains": {d: {} for d in domains}}})
    async with Relay("test", site, servers=[url]) as r:
        await apply(r.js, cfg)


async def eventually(check: object, timeout: float = 10.0, every: float = 0.05) -> None:
    end = time.monotonic() + timeout
    while True:
        r = check()  # type: ignore[operator]
        if asyncio.iscoroutine(r):
            r = await r
        if r:
            return
        if time.monotonic() > end:
            raise AssertionError("condition never became true")
        await asyncio.sleep(every)


class Link:
    """A site's way to the hub that a test can cut: every connection drops, and new ones are refused until ``up``."""

    def __init__(self, target: int) -> None:
        self.target, self.port, self._open = target, free_port(), True
        self._pipes: set[asyncio.StreamWriter] = set()
        self._srv: asyncio.Server | None = None

    async def start(self) -> None:
        self._srv = await asyncio.start_server(self._accept, "127.0.0.1", self.port)

    async def _accept(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        if not self._open:
            w.close()
            return
        r2, w2 = await asyncio.open_connection("127.0.0.1", self.target)
        self._pipes |= {w, w2}
        await asyncio.gather(self._copy(r, w2), self._copy(r2, w))

    async def _copy(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await r.read(65536):
                w.write(data)
                await w.drain()
        w.close()

    def down(self) -> None:
        self._open = False
        for w in self._pipes:
            w.transport.abort()
        self._pipes.clear()

    def up(self) -> None:
        self._open = True

    async def close(self) -> None:
        self.down()
        if self._srv:
            self._srv.close()


@asynccontextmanager
async def leaf_pair(tmp: Path, hub: str, leaf: str, domains: list[str]) -> AsyncIterator[tuple[str, str, Link]]:
    """A hub's NATS and a site's, linked as a leaf node through a :class:`Link`, each with Relay's streams."""
    if NATS_BIN is None:
        pytest.skip("nats-server not on PATH (set NATS_SERVER)")
    from relay import Relay
    from relay.config import Config
    from relay.topology import apply

    ports = {hub: free_port(), leaf: free_port()}
    link = Link(free_port())
    await link.start()
    extra = {
        hub: f'leafnodes {{ listen: 127.0.0.1:{link.target}, advertise: "127.0.0.1:{link.port}" }}',
        leaf: f'leafnodes {{ reconnect: "1s", remotes: [{{ url: "nats-leaf://127.0.0.1:{link.port}" }}] }}',
    }
    procs = []
    try:
        for site, port in ports.items():
            conf = tmp / f"{site}.conf"
            store = f'jetstream {{ store_dir: "{tmp / site}", domain: {site} }}'
            conf.write_text(f"server_name: {site}\nlisten: 127.0.0.1:{port}\n{store}\n{extra[site]}\n")
            procs.append(subprocess.Popen([NATS_BIN, "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for site, port in reversed(ports.items()):  # the site's streams first, since the hub's copy from them
            role = {"role": "hub", "sites": [hub, leaf]} if site == hub else {"role": "leaf", "hub_site": hub}
            topology = role | {"domains": {d: {} for d in domains}}
            cfg = Config.model_validate({"site": site, "store": "memory", "topology": topology})
            async with Relay("test", site, servers=[f"nats://127.0.0.1:{port}"]) as r:
                await apply(r.js, cfg)
        yield f"nats://127.0.0.1:{ports[hub]}", f"nats://127.0.0.1:{ports[leaf]}", link
    finally:
        await link.close()
        for p in procs:
            p.terminate()
            p.wait(10)
