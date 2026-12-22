"""Across a real Relay: a Sigint alert on NATS opens a case, and the case's events land in JetStream."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from nats.js import JetStreamContext
from relay import Envelope, Relay

from dispatch.bus import RelayBus
from dispatch.db import Database
from dispatch.service import DispatchService

from .conftest import config
from .natsutil import apply_streams, eventually, nats_server


async def test_alert_to_case_over_relay(tmp_path: Path) -> None:
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        cfg = config(relay={"enabled": True}, nats={"servers": [url]})
        svc = DispatchService(cfg, Database("memory"), RelayBus("dispatch", "lake", [url]))
        await svc.connect()
        try:
            async with Relay("sigint", "lake", servers=[url]) as sigint:
                await sigint.publish("sigint.alert.opened", {"alert_id": "a-1", "monitor": "boiler", "severity": "warning"},
                                     entities=["ent_BOILER"])
                await eventually(lambda: len(svc.cases()) == 1)
                await sigint.publish("sigint.alert.closed", {"alert_id": "a-1"}, entities=["ent_BOILER"])
                await eventually(lambda: svc.cases()[0].state.value == "closed")
                await eventually(lambda: svc.outbox.unsent() == 0)
                kinds = [e.kind for e in await sigint.replay("work.lake.>", limit=50)]
                assert kinds[0] == "work.case.opened" and kinds[-1] == "work.case.closed"
        finally:
            await svc.stop()


FREEZER = {"name": "alarms", "process": "triage", "key": ["data.alert_id"], "open": "sigint.*.alert.opened"}
DOOR = FREEZER | {"open": "sigint.*.door.*"}
BOTH = FREEZER | {"open": "sigint.*.*.*"}


async def dispatch(url: str, db: Path, trigger: dict[str, Any]) -> DispatchService:
    """Dispatch started on this trigger, as after a change to its config file."""
    cfg = config(relay={"enabled": True}, nats={"servers": [url]}, triggers=[trigger])
    svc = DispatchService(cfg, Database(f"sqlite:///{db}"), RelayBus("dispatch", "lake", [url]))
    await svc.connect()
    return svc


def seen(svc: DispatchService) -> list[str]:
    return sorted(c.data["alert_id"] for c in svc.cases())


async def stored(relay: Relay, seq: int) -> None:
    """Wait for the stream triggers read to hold ``seq`` messages: it copies them from the site's own stream."""
    stream = await relay.stream_for("sigint.>")

    async def there() -> bool:
        return bool((await relay.js.stream_info(stream)).state.last_seq >= seq)

    await eventually(there)


async def test_a_changed_pattern_is_read_after_a_restart(tmp_path: Path) -> None:
    """dispatch#22: the durable kept the filter it was made with, so the new pattern's alarms opened nothing."""
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await dispatch(url, db, FREEZER)
            await sigint.publish("sigint.door.opened", {"alert_id": "door-before"})
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-1"})
            await eventually(lambda: seen(svc) == ["a-1"])
            await svc.stop()

            svc = await dispatch(url, db, DOOR)
            assert not svc.unheard
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-not-ours"})
            await sigint.publish("sigint.door.opened", {"alert_id": "door-1"})
            await eventually(lambda: "door-1" in seen(svc))
            assert seen(svc) == ["a-1", "door-1"]
            await svc.stop()


async def test_a_changed_pattern_neither_loses_nor_replays(tmp_path: Path) -> None:
    """What it missed on subjects it already read opens cases once; the new subjects start from the change."""
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await dispatch(url, db, FREEZER)
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-1"})
            await eventually(lambda: seen(svc) == ["a-1"])
            await svc.stop()
            await sigint.publish("sigint.door.opened", {"alert_id": "door-old"})
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-missed"})
            await stored(sigint, 3)

            svc = await dispatch(url, db, BOTH)
            assert seen(svc) == ["a-1", "a-missed"]
            await sigint.publish("sigint.door.opened", {"alert_id": "door-new"})
            await eventually(lambda: "door-new" in seen(svc))
            await svc.stop()

            await sigint.publish("sigint.door.opened", {"alert_id": "door-missed"})
            svc = await dispatch(url, db, BOTH)  # its place is kept from here on
            await eventually(lambda: "door-missed" in seen(svc))
            assert seen(svc) == ["a-1", "a-missed", "door-missed", "door-new"]
            assert all(c.occurrences == 1 for c in svc.cases())
            await svc.stop()


@pytest.mark.parametrize("fails", ["delete_consumer", "add_consumer"])
async def test_a_move_cut_short_is_finished_by_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            await (await dispatch(url, db, FREEZER)).stop()

            real = getattr(JetStreamContext, fails)

            async def cut(self: Any, stream: str, what: Any, *a: Any, **kw: Any) -> Any:
                name = what if isinstance(what, str) else what.durable_name
                if name == "dispatch-alarms":
                    raise RuntimeError("cut short")
                return await real(self, stream, what, *a, **kw)

            with monkeypatch.context() as m:
                m.setattr(JetStreamContext, fails, cut)
                svc = await dispatch(url, db, BOTH)
                assert "cut short" in svc.unheard["dispatch-alarms"] and not svc.health()["ok"]
                await svc.stop()
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-1"})
            await sigint.publish("sigint.door.opened", {"alert_id": "door-1"})

            svc = await dispatch(url, db, BOTH)
            await eventually(lambda: seen(svc) == ["a-1", "door-1"])
            left = await sigint.js.consumers_info(await sigint.stream_for("sigint.>"))
            assert [c.name for c in left] == ["dispatch-alarms"]
            await svc.stop()


async def test_what_arrives_during_a_move_is_handled_once(tmp_path: Path) -> None:
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint"], site="lake")
        got: list[str] = []
        async with Relay("sigint", "lake", servers=[url]) as sigint:

            async def handle(env: Envelope) -> None:
                if env.data["alert_id"] == "a-1":  # while the old pattern's backlog is being handled
                    await sigint.publish("sigint.alert.opened", {"alert_id": "a-2"})
                    await sigint.publish("sigint.door.opened", {"alert_id": "door-1"})
                got.append(env.data["alert_id"])

            bus = RelayBus("dispatch", "lake", [url])
            await bus.start()
            await bus.consume("sigint.*.alert.opened", "dispatch-alarms", handle)
            await bus.close()
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-1"})
            await stored(sigint, 1)

            bus = RelayBus("dispatch", "lake", [url])
            await bus.start()
            await bus.consume("sigint.*.*.*", "dispatch-alarms", handle)
            await sigint.publish("sigint.door.opened", {"alert_id": "door-2"})
            await eventually(lambda: "door-2" in got)
            # the stream has a-2 before door-1, and the old pattern's a-2 isn't handled again by the new one
            assert got == ["a-1", "a-2", "door-1", "door-2"]
            await bus.close()
