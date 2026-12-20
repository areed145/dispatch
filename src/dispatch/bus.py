"""The connection to Relay, and the outbox that makes publishing reliable.

Every change Dispatch makes is written to its ``dispatch_events`` table in the same transaction as the change. The
outbox pump then publishes unsent rows through Relay, in order, and marks them sent, so an event is never lost when
NATS is down and never published for a change that rolled back. The same table is each record's history.

``RelayBus`` talks to a real NATS through ``relay.client``. ``MemoryBus`` keeps everything in-process, for tests and
for running Dispatch alone (see the "every piece runs alone" rule).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from relay import Envelope, Kind, Registry, Relay, Source, SubjectError, ValidationFailed, matches, new_id

from .db import Database, dumps, iso, loads, now

log = logging.getLogger("dispatch.bus")

Handler = Callable[[Envelope], Awaitable[None]]

EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS dispatch_events (
  seq         {serial},
  id          TEXT NOT NULL UNIQUE,
  kind        TEXT NOT NULL,
  ref         TEXT NOT NULL,
  entities    TEXT NOT NULL DEFAULT '[]',
  correlation TEXT,
  actor       TEXT,
  data        TEXT NOT NULL DEFAULT '{}',
  at          TEXT NOT NULL,
  sent        TEXT,
  error       TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_events_ref ON dispatch_events (ref);
CREATE INDEX IF NOT EXISTS dispatch_events_unsent ON dispatch_events (sent)
"""


class Bus(Protocol):
    site: str

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def publish(self, kind: str, data: Any, *, entities: list[str], correlation: str | None) -> None: ...
    async def consume(self, pattern: str, durable: str, handler: Handler) -> None: ...

    @property
    def connected(self) -> bool: ...


class MemoryBus:
    """In-process bus: published envelopes are kept and handed to matching consumers. No NATS needed."""

    def __init__(self, service: str = "dispatch", site: str = "local") -> None:
        self.source = Source(service=service, site=site)
        self.site = site
        self.published: list[Envelope] = []
        self._consumers: list[tuple[str, Handler]] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @property
    def connected(self) -> bool:
        return True

    async def publish(self, kind: str, data: Any, *, entities: list[str], correlation: str | None) -> None:
        await self.deliver(Envelope(source=self.source, kind=kind, data=data, entities=entities, correlation=correlation))

    async def deliver(self, env: Envelope) -> None:
        """Hand an envelope to every matching consumer, as if it had arrived from Relay."""
        self.published.append(env)
        for pattern, handler in list(self._consumers):
            if matches(pattern, str(env.subject)):
                await handler(env)

    async def consume(self, pattern: str, durable: str, handler: Handler) -> None:
        self._consumers.append((pattern, handler))


class RelayBus:
    """A real Relay connection. Consumers are durable, so Dispatch picks up where it left off after a restart."""

    def __init__(self, service: str, site: str, servers: list[str], *, registry_paths: list[str] | None = None,
                 connect_options: dict[str, Any] | None = None) -> None:
        registry = Registry.from_paths(registry_paths) if registry_paths else None
        self.relay = Relay(service, site, servers=servers, registry=registry, connect_options=connect_options)
        self.site = site

    async def start(self) -> None:
        await self.relay.connect(wait=None)

    async def close(self) -> None:
        await self.relay.close()

    @property
    def connected(self) -> bool:
        return bool(self.relay.connected)

    async def publish(self, kind: str, data: Any, *, entities: list[str], correlation: str | None) -> None:
        await self.relay.publish(kind, data, entities=entities, correlation=correlation)

    async def consume(self, pattern: str, durable: str, handler: Handler) -> None:
        await self.relay.consume(pattern, durable, handler)


class Outbox:
    """Writes events beside the change they describe, and publishes them through the bus in order."""

    def __init__(self, db: Database, bus: Bus, domain: str) -> None:
        self.db = db
        self.bus = bus
        self.domain = domain
        db.script(EVENTS_DDL)
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def record(self, event: str, ref: str, data: dict[str, Any], *, entities: list[str] | None = None,
               correlation: str | None = None, actor: str | None = None) -> str:
        """Add one event in the caller's transaction. ``event`` is ``<kind>.<event>``, e.g. ``case.opened``."""
        kind = f"{self.domain}.{event}"
        Kind.parse(kind)
        eid = str(new_id())
        self.db.execute(
            "INSERT INTO dispatch_events (id, kind, ref, entities, correlation, actor, data, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (eid, kind, ref, dumps(entities or []), correlation, actor, dumps(data), iso(now())),
        )
        self._wake.set()
        return eid

    def history(self, ref: str) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM dispatch_events WHERE ref = ? ORDER BY seq", (ref,))
        return [{"id": r["id"], "kind": r["kind"], "at": r["at"], "actor": r["actor"], "data": loads(r["data"]),
                 "sent": r["sent"] is not None and r["error"] is None, "error": r["error"]} for r in rows]

    def unsent(self) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM dispatch_events WHERE sent IS NULL")
        return int(row["n"]) if row else 0

    async def flush(self) -> int:
        """Publish every unsent event, oldest first. Stops at the first failure and tries again later."""
        n = 0
        rows = self.db.query("SELECT * FROM dispatch_events WHERE sent IS NULL ORDER BY seq LIMIT 500")
        for r in rows:
            try:
                await self.bus.publish(r["kind"], loads(r["data"]), entities=loads(r["entities"]),
                                       correlation=r["correlation"])
            except (ValidationFailed, SubjectError) as e:  # will never succeed: park it, keep the rest moving
                log.error("outbox: %s refused by Relay: %s", r["kind"], e)
                self.db.execute("UPDATE dispatch_events SET sent = ?, error = ? WHERE seq = ?", (iso(now()), str(e), r["seq"]))
                continue
            except Exception as e:  # NATS down, no stream yet: keep the row and retry
                log.warning("outbox: %s not sent yet (%s)", r["kind"], e)
                break
            self.db.execute("UPDATE dispatch_events SET sent = ? WHERE seq = ?", (iso(now()), r["seq"]))
            n += 1
        return n

    async def run(self, interval: float = 2.0) -> None:
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), interval)
            self._wake.clear()
            await self.flush()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="dispatch-outbox")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush()
