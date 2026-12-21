"""A real nats-server with JetStream and Relay's streams, for the tests that cross Relay.

Those tests skip when ``nats-server`` is not on the PATH (or ``NATS_SERVER`` is not set). CI installs it.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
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
