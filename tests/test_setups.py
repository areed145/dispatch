"""What each site adds to a node over the API, without a restart (areed145/relay#115)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relay import Envelope, Relay, Source

from dispatch.app import create_app
from dispatch.bus import MemoryBus, RelayBus
from dispatch.config import Config
from dispatch.db import Database
from dispatch.oncall import on_call
from dispatch.service import DispatchService, WorkError
from dispatch.setups import Setup, merge

from .conftest import config
from .natsutil import apply_streams, eventually, nats_server

LATTICE = "dispatch-retired"  # what every node listens to, whatever its setups say
HEWIE: dict[str, Any] = {
    "processes": {
        "house-alarm": {
            "close_on": ["cleared"],
            "steps": [{"name": "triage", "title": "Triage", "role": "on-call", "sla": "15m"}],
        }
    },
    "triggers": [
        {"name": "hewie-alarms", "open": "sigint.hewie.alert.opened", "close": "sigint.hewie.alert.closed",
         "process": "house-alarm", "key": ["data.alert_id"], "title": "{data[summary]}"}
    ],
    "roles": {"adam": ["on-call"]},
    "on_call": {"timezone": "America/New_York", "rotas": {"on-call": [{"people": ["adam"]}]}},
    "paging": {"escalation": {"on-call": [{"to": "on-call"}]}},
}  # fmt: skip


def bare(**kw: Any) -> Config:
    """A node with no site in its config."""
    return Config.model_validate({"site": "lake", "store": "memory", "paging": {"batch": "0s"}} | kw)


def setup(**kw: Any) -> Setup:
    return Setup.model_validate(HEWIE | kw)


def alert(kind: str, i: str = "a-1", site: str = "hewie") -> Envelope:
    data = {"alert_id": i, "summary": "Freezer is warm"}
    return Envelope(source=Source(service="sigint", site=site), kind=kind, data=data, entities=["ent_F"])


async def node(cfg: Config | None = None, db: Database | None = None) -> DispatchService:
    svc = DispatchService(cfg or bare(), db or Database("memory"), MemoryBus("dispatch", "lake"))
    await svc.connect()
    return svc


async def test_a_node_with_no_site_works_a_sites_alarm_once_it_is_set_up() -> None:
    svc = await node()
    bus: Any = svc.bus
    await bus.deliver(alert("sigint.alert.opened", "a-0"))
    assert not svc.cases()
    plan = await svc.set_up("hewie", setup(), "service:onboard")
    assert plan.changed and not plan.warnings and plan.names["triggers"] == ["hewie-alarms"]
    await bus.deliver(alert("sigint.alert.opened"))
    [case] = svc.cases()
    assert case.process == "house-alarm" and svc.work_for("adam")[0].queue == "on-call"
    assert svc.on_call("on-call").people == ["adam"]
    svc.page()
    await svc.outbox.flush()
    kinds = [e.kind for e in bus.published]
    assert "work.setup.changed" in kinds and "work.page.requested" in kinds
    await bus.deliver(alert("sigint.alert.closed"))
    assert svc.case(case.id).state == "closed"
    await svc.stop()


async def test_the_same_setup_again_changes_nothing_and_another_replaces_it_whole() -> None:
    svc = await node()
    await svc.set_up("hewie", setup(), "adam")
    before = svc.setup("hewie").at
    assert not (await svc.set_up("hewie", setup(), "someone")).changed
    assert svc.setup("hewie").at == before and svc.setup("hewie").by == "adam"
    assert (await svc.set_up("hewie", setup(triggers=[]), "adam")).changed
    assert svc.triggers == [] and svc.bus.durables == [LATTICE]  # type: ignore[attr-defined]
    await svc.stop()


async def test_a_changed_trigger_is_used_from_the_next_event() -> None:
    svc = await node()
    await svc.set_up("hewie", setup(), "adam")
    names = svc.bus.durables  # type: ignore[attr-defined]
    await svc.set_up("hewie", setup(triggers=[HEWIE["triggers"][0] | {"title": "New: {data[summary]}"}]), "adam")
    assert svc.bus.durables == names  # type: ignore[attr-defined]  # the same events: its place is kept
    await svc.bus.deliver(alert("sigint.alert.opened"))  # type: ignore[attr-defined]
    assert svc.cases()[0].title == "New: Freezer is warm"
    await svc.stop()


async def test_a_setup_survives_a_restart(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path}/d.db"
    svc = await node(db=Database(url))
    await svc.set_up("hewie", setup(), "adam")
    await svc.stop()
    svc = await node(db=Database(url))
    assert [t.name for t in svc.triggers] == ["hewie-alarms"] and svc.on_call("on-call").people == ["adam"]
    await svc.stop()
    # its name is in the file now: the file wins, the node starts, and the health check says what is missing
    svc = await node(bare(processes=HEWIE["processes"]), Database(url))
    health = svc.health()
    assert not svc.triggers and not health["ok"] and "house-alarm" in health["detail"]
    assert (await svc.set_up("hewie", setup(processes={}), "adam")).changed and svc.health()["ok"]
    await svc.stop()


async def test_a_dry_run_only_checks() -> None:
    svc = await node()
    plan = await svc.set_up("hewie", setup(), "adam", dry_run=True)
    assert plan.changed and not svc.triggers and not svc.setups.rows() and not svc.outbox.unsent()
    await svc.stop()


async def test_what_would_reach_nobody_is_said() -> None:
    svc = await node()
    plan = await svc.set_up("hewie", setup(roles={}, on_call={}, paging={}), "adam", dry_run=True)
    assert plan.warnings == [
        "nobody holds 'on-call', so house-alarm's step 'triage' waits for no one",
        "work waiting for 'on-call' pages nobody: it has no escalation",
    ]
    await svc.stop()


async def test_a_name_belongs_to_the_file_or_to_one_site() -> None:
    svc = await node(config(paging={}))
    for part, says in [
        ({"processes": {"triage": HEWIE["processes"]["house-alarm"]}}, "this node's config file"),
        ({"processes": {"task": HEWIE["processes"]["house-alarm"]}}, "built in"),
        ({"triggers": [HEWIE["triggers"][0] | {"process": "gone"}]}, "gone"),
        ({"triggers": HEWIE["triggers"] * 2}, "hewie-alarms"),
    ]:
        with pytest.raises(WorkError, match=says):
            await svc.set_up("hewie", setup(**part), "adam")
    await svc.set_up("hewie", setup(), "adam")
    with pytest.raises(WorkError, match="hewie's setup"):
        await svc.set_up("mesa", setup(), "adam")
    # two sites may share a person, and one may use the other's process, which then can't be taken away
    ours = {"triggers": [HEWIE["triggers"][0] | {"name": "mesa-alarms", "open": "sigint.mesa.alert.opened"}]}
    await svc.set_up("mesa", Setup.model_validate(ours | {"roles": {"adam": ["owner"]}}), "adam")
    assert sorted(svc.cfg.roles["adam"]) == ["on-call", "ops", "owner"]
    with pytest.raises(WorkError, match="house-alarm"):
        await svc.take_down("hewie", "adam")
    await svc.stop()


async def test_open_cases_keep_their_process() -> None:
    svc = await node()
    await svc.set_up("hewie", setup(), "adam")
    await svc.bus.deliver(alert("sigint.alert.opened"))  # type: ignore[attr-defined]
    with pytest.raises(WorkError, match="1 open case"):
        await svc.take_down("hewie", "adam")
    await svc.bus.deliver(alert("sigint.alert.closed"))  # type: ignore[attr-defined]
    await svc.take_down("hewie", "adam")
    assert not svc.triggers and "house-alarm" not in [p.name for p in svc.processes.all()]
    with pytest.raises(LookupError):
        svc.setup("hewie")
    await svc.stop()


async def test_paging_for_a_site_needs_a_node_that_pages() -> None:
    svc = await node(bare(paging=None))
    with pytest.raises(WorkError, match="paging section"):
        await svc.set_up("hewie", setup(), "adam")
    await svc.stop()


def test_a_sites_shifts_go_by_its_own_clock() -> None:
    shifts = [{"people": ["kim"], "starts": "18:00", "ends": "06:00"}, {"people": ["lee"], "starts": "06:00", "ends": "18:00"}]
    cfg = merge(bare(on_call={"timezone": "America/Los_Angeles", "rotas": {"west": shifts}}),
                {"hewie": setup(on_call={"timezone": "America/New_York", "rotas": {"east": shifts}})})  # fmt: skip
    at = datetime(2026, 12, 22, 23, 30, tzinfo=UTC)  # 18:30 in New York, 15:30 in Los Angeles
    east, west = (on_call(r, at, cfg.on_call, {}, []) for r in ("east", "west"))
    assert east.people == ["kim"] and east.until == datetime(2026, 12, 23, 11, tzinfo=UTC)
    assert west.people == ["lee"] and west.until == datetime(2026, 12, 23, 2, tzinfo=UTC)


async def test_a_consumer_that_cant_subscribe_shows_and_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    consume = svc.bus.consume

    async def refuse(*a: Any) -> None:
        raise RuntimeError("no stream")

    monkeypatch.setattr(svc.bus, "consume", refuse)
    plan = await svc.set_up("hewie", setup(), "adam")
    assert "sigint.hewie.alert.*" in plan.warnings[0] and not svc.health()["ok"]
    monkeypatch.setattr(svc.bus, "consume", consume)
    await svc._subscribe()
    assert svc.health()["ok"] and set(svc.bus.durables) - {LATTICE}  # type: ignore[attr-defined]
    await svc.stop()


def test_the_api_and_who_may_use_it() -> None:
    callers = [{"name": "service:onboard", "token": "on-t", "may": ["setup"]}, {"name": "agent:seer", "token": "seer-t"}]
    with TestClient(create_app(bare(http={"callers": callers}))) as c:
        ours, seer = ({"Authorization": f"Bearer {t}"} for t in ("on-t", "seer-t"))
        assert c.put("/api/setups/hewie", json=HEWIE, headers=seer).status_code == 403
        assert c.put("/api/setups/hewie", json=HEWIE).status_code == 401
        assert c.put("/api/setups/hewie?dry_run=true", json=HEWIE, headers=ours).json()["changed"]
        assert c.get("/api/setups/hewie", headers=ours).status_code == 404
        assert c.put("/api/setups/hewie", json=HEWIE, headers=ours).json()["changed"]
        got = c.get("/api/setups", headers=seer).json()
        assert [s["site"] for s in got] == ["hewie"] and got[0]["by"] == "service:onboard" and got[0]["setup"] == HEWIE
        assert c.put("/api/setups/Hewie", json=HEWIE, headers=ours).status_code == 422
        for bad in ({"store": "memory"}, {"processes": {"x": {"steps": []}}}, {"processes": {"x": {"type": "nope"}}}):
            assert c.put("/api/setups/hewie", json=bad, headers=ours).status_code == 422
        assert c.put("/api/setups/mesa", json=HEWIE, headers=ours).status_code == 409
        assert c.delete("/api/setups/hewie", headers=ours).status_code == 200
        assert c.get("/api/processes", headers=ours).json()[0]["name"] == "queue_item"


async def test_over_relay_a_trigger_taken_away_and_put_back_skips_what_it_missed(tmp_path: Path) -> None:
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="hewie")
        cfg = bare(site="hewie", relay={"enabled": True}, nats={"servers": [url]})
        svc = DispatchService(cfg, Database("memory"), RelayBus("dispatch", "hewie", [url]))
        await svc.connect()
        try:
            async with Relay("sigint", "hewie", servers=[url]) as sigint:

                async def fire(i: str) -> None:
                    await sigint.publish("sigint.alert.opened", {"alert_id": i, "summary": i}, entities=["ent_F"])

                assert not (await svc.set_up("hewie", setup(), "adam")).warnings
                await fire("one")
                await eventually(lambda: [c.title for c in svc.cases()] == ["one"])
                await svc.set_up("hewie", setup(triggers=[]), "adam")
                await fire("missed")
                await svc.set_up("hewie", setup(), "adam")
                await fire("two")
                await eventually(lambda: [c.title for c in svc.cases()] == ["two", "one"])
        finally:
            await svc.stop()


PAGE = {"name": "quiet", "match": "relay.*.site.quiet", "to": "on-call", "title": "Quiet"}


async def test_a_setups_page_rules_wait_with_its_triggers(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path}/d.db"
    svc = await node(db=Database(url))
    await svc.set_up("hewie", setup(paging=HEWIE["paging"] | {"events": [PAGE]}), "adam")
    had = {w.owner for w in svc._wanted() if w.name != LATTICE}
    await svc.stop()
    svc = await node(bare(processes=HEWIE["processes"]), Database(url))
    assert len(had) == 2 and svc._set_aside() == had and not svc.consumers.stale()
    await svc.stop()


async def test_a_consumer_put_back_before_it_was_removed_is_not_removed_later(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    await svc.set_up("hewie", setup(), "adam")

    def locked() -> None:
        raise RuntimeError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(svc.consumers, "stale", locked)
        await svc.take_down("hewie", "adam")
    assert svc.consumers.stale()
    await svc.set_up("hewie", setup(), "adam")
    assert svc.health()["ok"] and not svc.consumers.stale()
    await svc.stop()


async def test_two_triggers_of_one_name_read_an_alarm_once() -> None:
    twice = HEWIE["triggers"][0] | {"process": "triage"}
    svc = await node(bare(triggers=[twice, twice]))
    assert len(set(svc.bus.durables) - {LATTICE}) == 1  # type: ignore[attr-defined]
    await svc.stop()


async def test_a_change_that_failed_and_was_undone_is_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()
    await svc.set_up("hewie", setup(), "adam")
    before = svc.bus.durables  # type: ignore[attr-defined]
    consume = svc.bus.consume

    async def stall(pattern: str, durable: str, handler: Any) -> None:
        await svc.bus.forget(durable)  # as RelayBus does: the old reader stops first
        raise TimeoutError

    monkeypatch.setattr(svc.bus, "consume", stall)
    other = HEWIE["triggers"][0] | {"open": "sigint.hewie.alarm.opened", "close": None}
    assert (await svc.set_up("hewie", setup(triggers=[other]), "adam")).warnings and not svc.health()["ok"]
    monkeypatch.setattr(svc.bus, "consume", consume)
    await svc.set_up("hewie", setup(), "adam")
    assert svc.bus.durables == before and svc.health()["ok"]  # type: ignore[attr-defined]
    await svc.bus.deliver(alert("sigint.alert.opened"))  # type: ignore[attr-defined]
    assert len(svc.cases()) == 1
    await svc.stop()


async def test_a_store_that_fails_shows_and_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()

    def locked(*a: Any) -> None:
        raise RuntimeError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(svc.consumers, "assign", locked)
        plan = await svc.set_up("hewie", setup(), "adam")
        assert "database is locked" in plan.warnings[0] and not svc.health()["ok"]
    await svc._subscribe()
    assert svc.health()["ok"] and set(svc.bus.durables) - {LATTICE}  # type: ignore[attr-defined]
    await svc.stop()


async def test_a_consumer_that_cant_be_cleared_keeps_one_name(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = await node()

    async def refuse(durable: str) -> None:
        raise TimeoutError

    with monkeypatch.context() as m:
        m.setattr(svc.bus, "forget", refuse)
        await svc.set_up("hewie", setup(), "adam")
        for _ in range(3):
            await svc._subscribe()
        assert not svc.health()["ok"] and len(svc.consumers.stale()) == len(svc.unheard)
    await svc._subscribe()
    assert svc.health()["ok"] and not svc.consumers.stale()
    await svc.stop()


@pytest.mark.parametrize("name", ["alarms@home", "a:b", "alarms-1", "@", "trigger@x:y"])
async def test_a_trigger_may_have_any_name(name: str) -> None:
    svc = await node(bare(processes=HEWIE["processes"], triggers=[HEWIE["triggers"][0] | {"name": name}]))
    await svc.bus.deliver(alert("sigint.alert.opened"))  # type: ignore[attr-defined]
    assert len(svc.cases()) == 1
    await svc.stop()


async def test_page_rules_of_one_name_are_all_read() -> None:
    svc = await node(bare(paging={"events": [PAGE, PAGE | {"match": "sigint.*.other.opened"}]}))
    assert len(set(svc.bus.durables) - {LATTICE}) == 2  # type: ignore[attr-defined]
    await svc.stop()


async def test_a_place_is_kept_while_copies_leave_the_file_one_by_one(tmp_path: Path) -> None:
    db, both = f"sqlite:///{tmp_path}/d.db", [PAGE, PAGE | {"name": "loud", "match": "relay.*.site.back"}]
    svc = await node(db=Database(db))
    await svc.set_up("hewie", Setup.model_validate({"paging": {"events": both}}), "adam")
    names = "SELECT name FROM dispatch_consumers ORDER BY name"
    had = svc.db.query(names)
    await svc.stop()
    for events in (both, both[1:], []):
        svc = await node(bare(paging={"events": events}), Database(db))
        assert ("hewie" in svc.left_out) == bool(events) and svc.db.query(names) == had
        await svc.stop()


async def test_another_sites_rule_doesnt_take_the_place_of_one_left_out(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path}/d.db"
    svc = await node(db=Database(db))
    await svc.set_up("hewie", setup(paging=HEWIE["paging"] | {"events": [PAGE]}), "adam")
    await svc.stop()
    svc = await node(bare(processes=HEWIE["processes"]), Database(db))
    await svc.set_up("donald", Setup.model_validate({"paging": {"events": [PAGE]}}), "adam")
    assert not {w.twin for w in svc._wanted()} - {""}
    await svc.stop()


async def test_a_store_from_before_places_were_lent_still_opens(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path}/d.db"
    svc = await node(db=Database(db))
    await svc.set_up("hewie", setup(), "adam")
    svc.db.execute("ALTER TABLE dispatch_consumers DROP COLUMN lender")
    had = svc.consumers.stale(), len(svc.db.query("SELECT name FROM dispatch_consumers"))
    await svc.stop()
    svc = await node(db=Database(db))
    assert svc.health()["ok"]
    assert (svc.consumers.stale(), len(svc.db.query("SELECT lender FROM dispatch_consumers"))) == had
    await svc.stop()
