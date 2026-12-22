"""Across a real Relay: a Sigint alert on NATS opens a case, and the case's events land in JetStream."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from relay import Relay

from dispatch.bus import RelayBus
from dispatch.db import Database
from dispatch.service import DispatchService
from dispatch.setups import Setup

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
                assert kinds[0] == "work.case.opened" and kinds[-2:] == ["work.case.closed", "work.task.cancelled"]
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
            await eventually(lambda: seen(svc) == ["a-1", "a-missed"])
            await sigint.publish("sigint.door.opened", {"alert_id": "door-new"})
            await eventually(lambda: "door-new" in seen(svc))
            await svc.stop()

            await sigint.publish("sigint.door.opened", {"alert_id": "door-missed"})
            svc = await dispatch(url, db, BOTH)  # its place is kept from here on
            await eventually(lambda: "door-missed" in seen(svc))
            assert seen(svc) == ["a-1", "a-missed", "door-missed", "door-new"]
            assert all(c.occurrences == 1 for c in svc.cases())
            await svc.stop()


async def test_a_standing_alarm_keeps_its_case_through_a_change(tmp_path: Path) -> None:
    """Opened, closed and opened again around the restart that adds ``close``: handled in that order, so a case is open."""
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await dispatch(url, db, FREEZER)
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-0"})
            await eventually(lambda: seen(svc) == ["a-0"])
            await svc.stop()
            await sigint.publish("sigint.alert.opened", {"alert_id": "x"})
            await stored(sigint, 2)

            svc = await dispatch(url, db, FREEZER | {"close": "sigint.*.alert.closed"})
            await sigint.publish("sigint.alert.closed", {"alert_id": "x"})
            await sigint.publish("sigint.alert.opened", {"alert_id": "x"})
            await sigint.publish("sigint.alert.opened", {"alert_id": "last"})
            await eventually(lambda: "last" in seen(svc))
            assert sorted(c.state.value for c in svc.cases() if c.data["alert_id"] == "x") == ["closed", "open"]
            await svc.stop()


async def test_a_trigger_taken_out_and_put_back_starts_with_what_is_new(tmp_path: Path) -> None:
    """dispatch#33: its consumer stayed, so putting it back opened cases for every alarm in between."""
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await dispatch(url, db, FREEZER)
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-1"})
            await eventually(lambda: seen(svc) == ["a-1"])
            await svc.stop()

            await (await dispatch(url, db, FREEZER | {"name": "other", "open": "sigint.*.door.*"})).stop()
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-while-out"})
            await stored(sigint, 2)

            svc = await dispatch(url, db, FREEZER)
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-2"})
            await eventually(lambda: "a-2" in seen(svc))
            assert seen(svc) == ["a-1", "a-2"]
            left = await sigint.js.consumers_info(await sigint.stream_for("sigint.>"))
            assert [c.name for c in left] == ["dispatch-alarms"]
            await svc.stop()


async def test_a_trigger_moved_to_another_domain_and_back_starts_with_what_is_new(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "sensor", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            await (await dispatch(url, db, FREEZER)).stop()
            svc = await dispatch(url, db, FREEZER | {"open": "sensor.*.alert.opened"})
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-while-away"})
            await sigint.publish("sensor.alert.opened", {"alert_id": "s-1"})
            await stored(sigint, 1)
            await eventually(lambda: seen(svc) == ["s-1"])
            await svc.stop()

            svc = await dispatch(url, db, FREEZER)
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-2"})
            await eventually(lambda: "a-2" in seen(svc))
            assert seen(svc) == ["a-2", "s-1"]
            await svc.stop()


async def test_a_trigger_that_keeps_a_domain_as_another_joins_loses_nothing(tmp_path: Path) -> None:
    """``open`` moves to another domain and ``close`` stays on the old one: its place there is kept."""
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "sensor", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            both = FREEZER | {"close": "sigint.*.alert.closed", "key": ["data.alert_id"]}
            svc = await dispatch(url, db, both)
            await sigint.publish("sigint.alert.opened", {"alert_id": "x"})
            await eventually(lambda: seen(svc) == ["x"])
            await svc.stop()
            await sigint.publish("sigint.alert.closed", {"alert_id": "x"})
            await stored(sigint, 2)
            svc = await dispatch(url, db, both | {"open": "sensor.*.alert.opened"})
            await sigint.publish("sensor.alert.opened", {"alert_id": "y"})
            await eventually(lambda: seen(svc) == ["x", "y"])
            await eventually(lambda: svc.cases()[0].state.value == "closed" or svc.cases()[1].state.value == "closed")
            await svc.stop()


async def test_the_first_start_that_writes_consumers_down_keeps_their_place(tmp_path: Path) -> None:
    """A Dispatch upgraded over an older one still hears what it missed."""
    db = tmp_path / "d.db"
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await dispatch(url, db, FREEZER)
            svc.db.execute("DELETE FROM dispatch_consumers")
            await svc.stop()
            await sigint.publish("sigint.alert.opened", {"alert_id": "a-missed"})
            svc = await dispatch(url, db, FREEZER)
            await eventually(lambda: seen(svc) == ["a-missed"])
            await svc.stop()


@pytest.mark.parametrize("upgraded", [False, True])  # upgraded: no consumer was written down before it was left out
async def test_a_setup_left_out_for_now_catches_up_once_it_fits(tmp_path: Path, upgraded: bool) -> None:
    """The file takes the name of a setup's trigger for a while, for other events in the same domain."""
    db, setup = tmp_path / "d.db", Setup(triggers=[FREEZER])

    async def start(*triggers: dict[str, Any]) -> DispatchService:
        cfg = config(relay={"enabled": True}, nats={"servers": [url]}, triggers=list(triggers))
        svc = DispatchService(cfg, Database(f"sqlite:///{db}"), RelayBus("dispatch", "lake", [url]))
        await svc.connect()
        return svc

    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await start()
            await svc.set_up("hewie", setup, "adam")
            if upgraded:
                svc.db.execute("DELETE FROM dispatch_consumers")
            await svc.stop()

            svc = await start(FREEZER | {"open": "sigint.*.door.opened"})
            assert "hewie" in svc.left_out
            await sigint.publish("sigint.alert.opened", {"alert_id": "while-aside"})
            await sigint.publish("sigint.door.opened", {"alert_id": "door"})
            await eventually(lambda: seen(svc) == ["door"])
            await svc.stop()

            svc = await start()
            await eventually(lambda: seen(svc) == ["door", "while-aside"])
            assert not svc.left_out
            await svc.stop()


@pytest.mark.parametrize("change", [{}, {"title": "Freezer"}])
async def test_a_trigger_and_a_page_rule_copied_from_a_setup_to_the_file_miss_nothing(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    db, rule = tmp_path / "d.db", {"name": "door", "match": "sigint.*.door.opened", "to": "owner", "title": "Door"}
    setup = Setup.model_validate({"triggers": [FREEZER], "paging": {"events": [rule]}})

    async def start(**kw: Any) -> DispatchService:
        cfg = config(**{"relay": {"enabled": True}, "nats": {"servers": [url]}, "triggers": [], "paging": {}} | kw)
        svc = DispatchService(cfg, Database(f"sqlite:///{db}"), RelayBus("dispatch", "lake", [url]))
        await svc.connect()
        return svc

    def paged(svc: DispatchService) -> int:
        return len(svc.db.query("SELECT id FROM dispatch_pages"))

    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await start()
            await svc.set_up("hewie", setup, "adam")
            await svc.stop()
            await sigint.publish("sigint.alert.opened", {"alert_id": "stopped"})
            await sigint.publish("sigint.door.opened", {"door": "back"})

            svc = await start(triggers=[FREEZER | change], paging={"events": [rule | change]})
            assert "hewie" in svc.left_out
            await eventually(lambda: seen(svc) == ["stopped"] and paged(svc) == 1)
            await svc.take_down("hewie", "adam")  # what it had is the file's now
            await sigint.publish("sigint.door.opened", {"door": "side"})
            await eventually(lambda: paged(svc) == 2)
            await svc.stop()


async def test_a_trigger_that_filters_differently_leaves_the_setups_place_alone(tmp_path: Path) -> None:
    db, setup = tmp_path / "d.db", Setup(triggers=[FREEZER])

    async def start(*triggers: dict[str, Any]) -> DispatchService:
        cfg = config(relay={"enabled": True}, nats={"servers": [url]}, triggers=list(triggers))
        svc = DispatchService(cfg, Database(f"sqlite:///{db}"), RelayBus("dispatch", "lake", [url]))
        await svc.connect()
        return svc

    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        async with Relay("sigint", "lake", servers=[url]) as sigint:
            svc = await start()
            await svc.set_up("hewie", setup, "adam")
            await svc.stop()
            svc = await start(FREEZER | {"when": {"data.kind": "door"}})
            await sigint.publish("sigint.alert.opened", {"alert_id": "aside", "kind": "freezer"})
            await sigint.publish("sigint.alert.opened", {"alert_id": "door", "kind": "door"})
            await eventually(lambda: seen(svc) == ["door"])
            await svc.stop()
            svc = await start()
            await eventually(lambda: "aside" in seen(svc))
            await svc.stop()
