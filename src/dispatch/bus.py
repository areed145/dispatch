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
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import replace
from importlib.resources import as_file, files
from typing import Any, Protocol

from nats.js.api import ConsumerInfo, DeliverPolicy
from nats.js.errors import NotFoundError
from relay import Envelope, Kind, Registry, Relay, Source, SubjectError, ValidationFailed, matches, new_id

from .db import Database, dumps, iso, loads, now

log = logging.getLogger("dispatch.bus")

DROPPED = "dropped: "  # starts the error of a refused event that isn't sent again as it was

Handler = Callable[[Envelope], Awaitable[None]]

# The message being handled, while a handler runs: the cause of the first event it writes (Relay's causation rule).
_CAUSE: ContextVar[str | None] = ContextVar("dispatch_cause", default=None)


@contextlib.contextmanager
def caused_by(message_id: str | None) -> Iterator[None]:
    """Events written inside name ``message_id`` as their cause (the first of each step; the rest name that one)."""
    token = _CAUSE.set(message_id)
    try:
        yield
    finally:
        _CAUSE.reset(token)


def _causation(causation: str | None) -> dict[str, str]:
    """``causation`` as a keyword, when the installed relay-bus has the field (older ones forbid unknown fields)."""
    return {"causation": causation} if causation and "causation" in Envelope.model_fields else {}


EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS dispatch_events (
  seq         {serial},
  id          TEXT NOT NULL UNIQUE,
  kind        TEXT NOT NULL,
  ref         TEXT NOT NULL,
  entities    TEXT NOT NULL DEFAULT '[]',
  correlation TEXT,
  causation   TEXT,
  actor       TEXT,
  data        TEXT NOT NULL DEFAULT '{}',
  at          TEXT NOT NULL,
  sent        TEXT,
  error       TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_events_ref ON dispatch_events (ref);
CREATE INDEX IF NOT EXISTS dispatch_events_unsent ON dispatch_events (sent)
"""


def own_registry(paths: list[str] | None = None) -> Registry:
    """The kinds Dispatch checks what it sends against. Its own ship with it and win over the same kinds in
    ``paths``, so a folder left from an older version can't make it refuse its own events."""
    with as_file(files("dispatch").joinpath("kinds")) as own:
        return Registry.from_paths([*(paths or []), own])


class Bus(Protocol):
    site: str

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def publish(
        self,
        kind: str,
        data: Any,
        *,
        entities: list[str],
        correlation: str | None,
        eid: str | None = None,
        causation: str | None = None,
    ) -> None: ...
    async def consume(self, pattern: str, durable: str, handler: Handler) -> None: ...
    async def forget(self, durable: str) -> None:
        """Stop a consumer for good: one of the same name later starts with what is new then."""
        ...

    @property
    def connected(self) -> bool: ...


class MemoryBus:
    """In-process bus: published envelopes are kept and handed to matching consumers. No NATS needed."""

    def __init__(self, service: str = "dispatch", site: str = "local") -> None:
        self.source = Source(service=service, site=site)
        self.site = site
        self.published: list[Envelope] = []
        self._consumers: dict[str, tuple[str, Handler]] = {}

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @property
    def connected(self) -> bool:
        return True

    async def publish(
        self,
        kind: str,
        data: Any,
        *,
        entities: list[str],
        correlation: str | None,
        eid: str | None = None,
        causation: str | None = None,
    ) -> None:
        env = Envelope(
            source=self.source, kind=kind, data=data, entities=entities, correlation=correlation, **_causation(causation)
        )
        if eid:
            env.id = eid
        await self.deliver(env)

    async def deliver(self, env: Envelope) -> None:
        """Hand an envelope to every matching consumer, as if it had arrived from Relay."""
        self.published.append(env)
        for pattern, handler in list(self._consumers.values()):
            if matches(pattern, str(env.subject)):
                await handler(env)

    async def consume(self, pattern: str, durable: str, handler: Handler) -> None:
        self._consumers[durable] = (pattern, handler)

    async def forget(self, durable: str) -> None:
        self._consumers.pop(durable, None)

    @property
    def durables(self) -> list[str]:
        return list(self._consumers)


class RelayBus:
    """A real Relay connection. Consumers are durable, so Dispatch picks up where it left off after a restart."""

    def __init__(
        self,
        service: str,
        site: str,
        servers: list[str],
        *,
        registry_paths: list[str] | None = None,
        connect_options: dict[str, Any] | None = None,
    ) -> None:
        self.relay = Relay(service, site, servers=servers, registry=own_registry(registry_paths), connect_options=connect_options)
        self.site = site
        self._consumers: dict[str, tuple[str, asyncio.Task[None]]] = {}
        self._drained: dict[str, set[str]] = {}  # what a consumer handled while it was being moved, by envelope id

    async def start(self) -> None:
        await self.relay.connect(wait=None)

    async def close(self) -> None:
        await self.relay.close()

    @property
    def connected(self) -> bool:
        return bool(self.relay.connected)

    async def publish(
        self,
        kind: str,
        data: Any,
        *,
        entities: list[str],
        correlation: str | None,
        eid: str | None = None,
        causation: str | None = None,
    ) -> None:
        env = self.relay.envelope(kind, data, entities=entities, correlation=correlation, **_causation(causation))
        if eid:
            env.id = eid  # the outbox row's id: a re-send is stored once, and causation can name it
        await self.relay.publish_envelope(env)

    async def consume(self, pattern: str, durable: str, handler: Handler) -> None:
        handler = await self._move(pattern, durable, handler)
        self._consumers[durable] = (pattern, await self.relay.consume(pattern, durable, handler))

    async def _move(self, pattern: str, durable: str, handler: Handler) -> Handler:
        """Point an existing consumer at ``pattern`` when it was made with another one, and return the handler to use.

        NATS keeps a durable's filter, whatever pattern it is asked for again. Changing the filter in place would hand
        over everything stored on the new subjects since the last message on the old ones, so the consumer is replaced:
        it first handles what it missed on its old pattern, then starts again on the new one from where the stream was
        when the move began. That place is kept in a second consumer until the move is done, so one cut short is
        finished by the next try."""
        js, stream, place = self.relay.js, await self.relay.stream_for(pattern), f"{durable}-moving"
        old, kept = await self._consumer(stream, durable), await self._consumer(stream, place)
        if old is not None and old.config.filter_subject != pattern:
            log.info("%s moves from %s to %s", durable, old.config.filter_subject, pattern)
            if kept is None:
                last = (await js.stream_info(stream)).state.last_seq
                cfg = replace(
                    old.config,
                    name=place,
                    durable_name=place,
                    deliver_policy=DeliverPolicy.BY_START_SEQUENCE,
                    opt_start_seq=last + 1,
                    opt_start_time=None,
                )
                kept = await js.add_consumer(stream, cfg)
            await self._drain(stream, old, durable, handler)
            await js.delete_consumer(stream, durable)
            old = None
        if kept is not None:
            if old is None:
                await js.add_consumer(stream, replace(kept.config, name=durable, durable_name=durable, filter_subject=pattern))
            await js.delete_consumer(stream, place)
        done = self._drained.pop(durable, None)
        if not done:
            return handler

        async def once(env: Envelope) -> None:
            if env.id not in done:
                await handler(env)

        return once

    async def _consumer(self, stream: str, durable: str) -> ConsumerInfo | None:
        try:
            info: ConsumerInfo = await self.relay.js.consumer_info(stream, durable)
        except NotFoundError:
            return None
        return info

    async def _drain(self, stream: str, old: ConsumerInfo, durable: str, handler: Handler, timeout: float = 90.0) -> None:
        """Handle everything ``old`` still has waiting. ``timeout`` outlasts a failing message's retries."""
        done = self._drained.setdefault(durable, set())

        async def noted(env: Envelope) -> None:
            await handler(env)
            done.add(env.id)

        task = await self.relay.consume(old.config.filter_subject, durable, noted, stream=stream)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    info = await self.relay.js.consumer_info(stream, durable)
                    if not info.num_pending and not info.num_ack_pending:
                        return
                    await asyncio.sleep(0.1)
        except TimeoutError as e:
            raise TimeoutError(f"still handling what {durable} missed on {old.config.filter_subject}") from e
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def forget(self, durable: str) -> None:
        pattern, task = self._consumers.pop(durable)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        # kept, it would hand everything it missed to a trigger given the same name later
        await self.relay.js.delete_consumer(await self.relay.stream_for(pattern), durable)


class Outbox:
    """Writes events beside the change they describe, and publishes them through the bus in order."""

    def __init__(self, db: Database, bus: Bus, domain: str) -> None:
        self.db = db
        self.bus = bus
        self.domain = domain
        db.script(EVENTS_DDL)
        if db.dialect == "postgres":  # stores made before causation was recorded
            db.execute("ALTER TABLE dispatch_events ADD COLUMN IF NOT EXISTS causation TEXT")
        else:
            with contextlib.suppress(Exception):  # sqlite has no IF NOT EXISTS here; it fails when the column is there
                db.execute("ALTER TABLE dispatch_events ADD COLUMN causation TEXT")
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._step: tuple[int, str | None] = (-1, None)  # (transaction, the first event written in it)

    def _cause(self, eid: str, causation: str | None) -> str | None:
        """Relay's causation rule. The first event a step writes names the message being handled, if any; the events
        after it in the same transaction name that first event."""
        tx, first = self._step
        if tx != self.db.tx:
            tx, first = self.db.tx, None
        self._step = (tx, first or eid)
        if causation:
            return causation
        return first if first else _CAUSE.get()

    def record(
        self,
        event: str,
        ref: str,
        data: dict[str, Any],
        *,
        entities: list[str] | None = None,
        correlation: str | None = None,
        actor: str | None = None,
        eid: str | None = None,
        causation: str | None = None,
    ) -> str:
        """Add one event in the caller's transaction. ``event`` is ``<kind>.<event>``, e.g. ``case.opened``."""
        kind = f"{self.domain}.{event}"
        Kind.parse(kind)
        eid = eid or str(new_id())
        self.db.execute(
            "INSERT INTO dispatch_events (id, kind, ref, entities, correlation, causation, actor, data, at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (eid, kind, ref, dumps(entities or []), correlation, self._cause(eid, causation), actor, dumps(data), iso(now())),
        )
        self._wake.set()
        return eid

    def history(self, ref: str) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM dispatch_events WHERE ref = ? ORDER BY seq", (ref,))
        return [
            {
                "id": r["id"],
                "kind": r["kind"],
                "at": r["at"],
                "actor": r["actor"],
                "data": loads(r["data"]),
                "sent": r["sent"] is not None and r["error"] is None,
                "error": r["error"],
            }
            for r in rows
        ]

    def unsent(self) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM dispatch_events WHERE sent IS NULL")
        return int(row["n"]) if row else 0

    def refused(self) -> int:
        """Events that failed a check on the way out, so nobody has heard them."""
        row = self.db.one(
            "SELECT COUNT(*) AS n FROM dispatch_events WHERE error IS NOT NULL AND error NOT LIKE ?", (DROPPED + "%",)
        )
        return int(row["n"]) if row else 0

    def retry(self, resend: Callable[[str, dict[str, Any]], bool] = lambda kind, data: True) -> int:
        """Queue every refused event again, for a start: what refused it may be fixed. One that ``resend``
        says no to, such as a page, which rings again in its own way, is dropped."""
        n = 0
        with self.db.transaction():
            for r in self.db.query(
                "SELECT seq, kind, data, error FROM dispatch_events WHERE error IS NOT NULL AND error NOT LIKE ? ORDER BY seq",
                (DROPPED + "%",),
            ):
                if resend(r["kind"], loads(r["data"])):
                    self.db.execute("UPDATE dispatch_events SET sent = NULL, error = NULL WHERE seq = ?", (r["seq"],))
                    n += 1
                else:
                    over = DROPPED + (r["error"] or "refused")
                    self.db.execute("UPDATE dispatch_events SET error = ? WHERE seq = ?", (over, r["seq"]))
        if n:
            log.warning("outbox: trying %d refused event(s) again", n)
        return n

    async def flush(self) -> int:
        """Publish every unsent event, oldest first. Stops at the first failure and tries again later."""
        n = 0
        rows = self.db.query("SELECT * FROM dispatch_events WHERE sent IS NULL ORDER BY seq LIMIT 500")
        for r in rows:
            try:
                await self.bus.publish(
                    r["kind"],
                    loads(r["data"]),
                    entities=loads(r["entities"]),
                    correlation=r["correlation"],
                    eid=r["id"],
                    causation=r["causation"],
                )
            except (ValidationFailed, SubjectError) as e:  # park it until the next start, keep the rest moving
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
