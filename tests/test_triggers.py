from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
import yaml
from relay import Envelope, Source
from rich.console import Console

from dispatch.bus import MemoryBus
from dispatch.console import case_view
from dispatch.decisions import DecisionMade
from dispatch.models import CaseState, Priority, Triage
from dispatch.service import GROUP, DispatchService

SIGINT = Source(service="sigint", site="lake")


def alert(kind: str, alert_id: str, **data: object) -> Envelope:
    return Envelope(source=SIGINT, kind=f"sigint.alert.{kind}", entities=["ent_BOILER"], data={"alert_id": alert_id, **data})


async def test_alert_opens_and_closes_a_case(svc: DispatchService) -> None:
    bus: MemoryBus = svc.bus  # type: ignore[assignment]
    await bus.deliver(alert("opened", "a-1", monitor="boiler", severity="critical"))
    [case] = svc.cases()
    assert case.title == "Triage boiler" and case.priority is Priority.URGENT and case.entities == ["ent_BOILER"]
    await bus.deliver(alert("opened", "a-1", monitor="boiler", severity="critical"))
    assert svc.case(case.id).occurrences == 2
    await bus.deliver(alert("closed", "a-2"))
    assert svc.case(case.id).state is CaseState.OPEN
    await bus.deliver(alert("closed", "a-1"))
    c = svc.case(case.id)
    assert c.state is CaseState.CLOSED and c.outcome == "cleared"


async def test_title_falls_back(svc: DispatchService) -> None:
    bus: MemoryBus = svc.bus  # type: ignore[assignment]
    await bus.deliver(alert("opened", "a-9"))
    assert svc.cases()[0].title == "Triage ?"


# -- one ordered life per case (relay#120) -------------------------------------------------------------------------
from datetime import timedelta  # noqa: E402

from dispatch.db import Database  # noqa: E402

from .conftest import config  # noqa: E402

ALARM: dict[str, object] = {
    "close_on": ["cleared"],
    "steps": [{"name": "triage", "title": "Triage", "role": "ops"}, {"name": "respond", "title": "Respond"}],
}


async def _svc(**trigger: object) -> DispatchService:
    rule = {
        "name": "alarms",
        "open": "sigint.*.alert.opened",
        "close": "sigint.*.alert.closed",
        "process": "alarm",
        "key": ["data.alert_id"],
        "feedback": "data.alert_id",
        "triage": True,
        **trigger,
    }
    s = DispatchService(config(processes={"alarm": ALARM}, triggers=[rule]), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    return s


async def test_a_trigger_reads_open_and_close_through_one_ordered_consumer() -> None:
    s = await _svc()
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    assert bus.durables == ["dispatch-retired", "dispatch-alarms"]  # one consumer per trigger, by a name that survives a restart
    await s.outbox.stop()


async def test_a_close_that_beats_its_open_is_held_until_the_open_arrives() -> None:
    """relay#108: after a backlog the close was handled first, matched no case and was dropped; the case never closed."""
    s = await _svc()
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    await bus.deliver(alert("closed", "a-1"))
    assert s.cases() == []
    await bus.deliver(alert("opened", "a-1", monitor="sump"))
    [case] = s.cases()
    assert case.state is CaseState.CLOSED and case.outcome == "cleared"  # opened already cleared
    await s.outbox.flush()
    kinds = [e.kind for e in bus.published if e.kind.startswith("work.case")]
    assert kinds[0] == "work.case.opened" and kinds[-1] == "work.case.closed"
    await bus.deliver(alert("opened", "a-1", monitor="sump"))  # the held close was used once
    assert len(s.cases(state=CaseState.OPEN)) == 1
    await s.outbox.stop()


async def test_a_held_close_expires() -> None:
    s = await _svc(hold="10m")
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    await bus.deliver(alert("closed", "a-1"))
    s.sweep(at=s_now() + timedelta(minutes=11))
    await bus.deliver(alert("opened", "a-1"))
    assert s.cases()[0].state is CaseState.OPEN
    await s.outbox.stop()


async def test_a_case_clears_when_its_last_alert_clears() -> None:
    """Two alerts on one key make one case; the first close doesn't close it."""
    s = await _svc(key=["entities"])
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    await bus.deliver(alert("opened", "a-1"))
    await bus.deliver(alert("opened", "a-2"))
    [case] = s.cases()
    assert case.occurrences == 2
    await bus.deliver(alert("closed", "a-1"))
    assert s.case(case.id).state is CaseState.OPEN
    await bus.deliver(alert("closed", "a-1"))  # the same close again changes nothing
    assert s.case(case.id).state is CaseState.OPEN
    await bus.deliver(alert("closed", "a-2"))
    assert s.case(case.id).state is CaseState.CLOSED
    await s.outbox.stop()


async def test_a_case_with_merged_alerts_stays_open_until_they_clear() -> None:
    """relay#99: the trip's case closed when unit B ran again while 23 alerts merged into it were still open."""
    s = await _svc()
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    await bus.deliver(alert("opened", "trip"))
    await bus.deliver(alert("opened", "well-1"))
    await bus.deliver(alert("opened", "well-2"))
    root = next(c for c in s.cases() if c.key == "alarms:trip")
    await s.accept(root.id, "adam")
    for c in s.triage_queue():
        await s.merge(c.id, root.id, "adam")
    await bus.deliver(alert("closed", "trip"))
    assert s.case(root.id).state is CaseState.OPEN  # its wells haven't recovered
    await bus.deliver(alert("closed", "well-1"))  # a merged alert's close reaches the case it was merged into
    assert s.case(root.id).state is CaseState.OPEN
    await bus.deliver(alert("closed", "well-2"))
    assert s.case(root.id).state is CaseState.CLOSED
    await s.outbox.flush()
    [closed] = [e for e in bus.published if e.kind == "work.case.closed"]
    assert closed.data["alerts"] == {"trip": "cleared", "well-1": "cleared", "well-2": "cleared"}
    await s.outbox.stop()


async def test_a_person_closing_a_case_sees_which_alerts_are_still_open() -> None:
    s = await _svc()
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    await bus.deliver(alert("opened", "trip"))
    await bus.deliver(alert("opened", "well-1"))
    root = next(c for c in s.cases() if c.key == "alarms:trip")
    await s.accept(root.id, "adam")
    await s.merge(s.triage_queue()[0].id, root.id, "adam")
    await bus.deliver(alert("closed", "trip"))
    detail = await s.update_case(root.id, "adam", close="restarted; well-1 recovering")
    assert detail["state"] == "closed"
    await s.outbox.flush()
    [closed] = [e for e in bus.published if e.kind == "work.case.closed"]
    assert closed.data["alerts"] == {"trip": "cleared", "well-1": "open"}
    await s.outbox.stop()


def s_now():  # type: ignore[no-untyped-def]
    from dispatch.db import now

    return now()


# -- time to respond from the alarm (relay#112) --------------------------------------------------------------------
async def test_a_step_is_due_by_the_alarms_time_to_respond() -> None:
    """relay#112: the glide slope's record gives 2 minutes and the edge lights' 15; both got the process's SLA."""
    from dispatch.db import parse_time

    s = await _svc(sla_from={"field": "data.respond_within_s", "steps": ["respond"]})
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    await bus.deliver(alert("opened", "gs", respond_within_s=120))
    await bus.deliver(alert("opened", "lights", respond_within_s=900))
    await bus.deliver(alert("opened", "none"))  # no time to respond: the step's own SLA
    cases = {c.key: c for c in s.cases()}
    for key, within in (("alarms:gs", 120), ("alarms:lights", 900)):
        case = cases[key]
        assert case.data["_respond"]["within_s"] == within
        assert parse_time(case.data["_respond"]["by"]) == case.opened + timedelta(seconds=within)
    gs = cases["alarms:gs"]
    triage = next(t for t in s.case_detail(gs.id)["tasks"] if t["step"] == "triage")
    assert triage["due"] is None  # not one of the steps the alarm times
    detail = await s.accept(gs.id, "adam")
    respond = next(t for t in detail["tasks"] if t["step"] == "respond")
    assert parse_time(respond["due"]) == gs.opened + timedelta(seconds=120)
    assert "_respond" not in cases["alarms:none"].data
    await s.outbox.stop()


async def test_a_drill_can_scale_the_time_to_respond() -> None:
    s = await _svc(sla_from={"field": "data.respond_within_s", "scale": 0.01})
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    await bus.deliver(alert("opened", "mw-04", respond_within_s=14400))
    [case] = s.cases()
    assert case.data["_respond"]["within_s"] == 144
    [triage] = s.case_detail(case.id)["tasks"]
    assert triage["due"] is not None  # no steps named: every step is due by it
    await s.outbox.stop()


# -- one failure, one case (relay#98, relay#72) ---------------------------------------------------------------------
from typing import Any  # noqa: E402

import httpx  # noqa: E402

from dispatch.lattice import Lattice, LatticeLink  # noqa: E402

GROUPED: dict[str, Any] = {
    "group_by": "data.root_entity",
    "title": "{data[summary]}",
    "priority": {"field": "data.priority", "map": {"urgent": "urgent", "high": "high", "low": "low"}},
}


def opened(alert_id: str, entity: str, root: str | None = None, **data: object) -> Envelope:
    marks = {"consequence_of": "a-trip", "root_entity": root} if root else {}
    body = {"alert_id": alert_id, "summary": f"{entity} is low", **marks, **data}
    return Envelope(source=SIGINT, kind="sigint.alert.opened", entities=[entity], data=body)


async def _deliver(s: DispatchService, *envs: Envelope) -> None:
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    for e in envs:
        await bus.deliver(e)



async def test_knock_on_alerts_join_the_roots_case() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-own", "lt-w7"), opened("a-trip", "lt-unit"), opened("a-hdr", "lt-hdr", "lt-unit"),
                   opened("a-w1", "lt-w1", "lt-unit"))
    assert len(s.cases()) == 2 and len(s.triage_queue()) == 2  # the trip, and the well with a fault of its own
    [trip] = s.cases(entity="lt-unit")
    assert trip.occurrences == 3 and len(s.case_detail(trip.id)["tasks"]) == 1  # one triage, so one page
    assert s.case_detail(trip.id)["alerts"] == [
        {"id": i, "title": t, "entities": [e], "state": "open", "joined": j, "at": a["at"]}
        for (i, t, e, j), a in zip(
            [("a-trip", "lt-unit is low", "lt-unit", "opened"), ("a-hdr", "lt-hdr is low", "lt-hdr", "grouped"),
             ("a-w1", "lt-w1 is low", "lt-w1", "grouped")], s.case_detail(trip.id)["alerts"], strict=True)
    ]
    assert [c.id for c in s.cases(entity="lt-w1")] == [trip.id]  # asked about the well, Dispatch names the trip's case
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"))  # delivered twice
    assert s.case(trip.id).occurrences == 3
    await _deliver(s, alert("closed", "a-trip"), alert("closed", "a-hdr"))
    assert s.case(trip.id).state is CaseState.OPEN  # one well is still low
    await _deliver(s, alert("closed", "a-w1"))
    assert s.case(trip.id).state is CaseState.CLOSED and s.case(trip.id).outcome == "cleared"


async def test_without_a_root_case_the_first_knock_on_opens_one_and_the_rest_join_it() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"), opened("a-w2", "lt-w2", "lt-unit"), opened("a-x", "lt-x", "lt-other"))
    assert sorted(c.occurrences for c in s.cases()) == [1, 2]


async def test_the_window_and_the_trigger_bound_a_group() -> None:
    s = await _svc(**GROUPED, window="1h")
    await _deliver(s, opened("a-trip", "lt-unit"))
    late = opened("a-w1", "lt-w1", "lt-unit")
    late.time = late.time + timedelta(hours=2)
    await _deliver(s, late)
    assert len(s.cases()) == 2
    ungrouped = await _svc()
    await _deliver(ungrouped, opened("a-trip", "lt-unit"), opened("a-w1", "lt-w1", "lt-unit"))
    assert len(ungrouped.cases()) == 2  # off unless the trigger asks
    with pytest.raises(ValueError):
        await _svc(**GROUPED, window="soon")


async def test_a_knock_on_follows_a_merge_and_raises_the_priority() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-other", "lt-power"), opened("a-trip", "lt-unit"), opened("a-w1", "lt-w1", "lt-unit"))
    [power], [trip] = s.cases(entity="lt-power"), s.cases(entity="lt-unit")
    await s.merge(trip.id, power.id, "jo")
    await _deliver(s, opened("a-w2", "lt-w2", "lt-unit", priority="urgent"))
    d = s.case_detail(power.id)
    assert [(a["id"], a["joined"]) for a in d["alerts"]] == [
        ("a-other", "opened"), ("a-trip", "merged"), ("a-w1", "grouped"), ("a-w2", "grouped")]
    assert d["priority"] == "urgent" and d["tasks"][0]["priority"] == "urgent"
    await _deliver(s, *(alert("closed", a) for a in ("a-other", "a-trip", "a-w1", "a-w2")))
    assert s.case(power.id).state is CaseState.CLOSED


async def test_declining_the_root_gives_its_open_knock_ons_a_case() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"), *(opened(f"a-w{i}", f"lt-w{i}", "lt-unit") for i in (1, 2, 3)),
                   alert("closed", "a-w1"))
    [trip] = s.cases()
    await s.decline(trip.id, "jo", "the speed sensor failed")
    [left] = s.cases(state=CaseState.OPEN)  # one case, one page, for the two wells still low
    assert left.triage is Triage.PENDING and left.title == "lt-w2 is low"
    assert [a["id"] for a in s.case_detail(left.id)["alerts"]] == ["a-w2", "a-w3"]
    await _deliver(s, alert("closed", "a-w2"), alert("closed", "a-w3"))
    assert s.case(left.id).state is CaseState.CLOSED


async def test_a_close_that_beats_a_knock_on_is_held() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"), alert("closed", "a-w1"), opened("a-w1", "lt-w1", "lt-unit"))
    [trip] = s.cases()
    assert [a["state"] for a in s.case_detail(trip.id)["alerts"]] == ["open", "cleared"] and trip.state is CaseState.OPEN


# -- a knock-on of what is just over (areed145/relay#542) ----------------------------------------------------------
def left(s: DispatchService) -> list[str]:
    return sorted(c.title for c in s.cases(state=CaseState.OPEN))


async def _tripped_and_over(**trigger: Any) -> DispatchService:
    s = await _svc(**{**GROUPED, **trigger})
    await _deliver(s, opened("a-trip", "lt-unit"), alert("closed", "a-trip"))
    assert left(s) == []
    return s


async def test_a_knock_on_of_what_is_just_over_opens_a_case_unless_the_trigger_says_wait() -> None:
    s = await _tripped_and_over()
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"))
    assert left(s) == ["lt-w1 is low"]


async def test_a_knock_on_that_clears_while_it_waits_opens_nothing() -> None:
    s = await _tripped_and_over(settle="15m")
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"), opened("a-w1", "lt-w1", "lt-unit"))  # delivered twice
    assert left(s) == [] and await s.settling.give_back() == 0
    await _deliver(s, alert("closed", "a-w1"))
    assert await s.settling.give_back(at=s_now() + timedelta(hours=1)) == 0 and len(s.cases()) == 1
    await _deliver(s, opened("a-w1", "lt-w1"))  # its close was used: when it goes off by itself, that is news
    assert left(s) == ["lt-w1 is low"]


async def test_a_knock_on_still_on_after_the_wait_opens_a_case_also_after_a_restart() -> None:
    s = await _tripped_and_over(settle="15m")
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"), opened("a-w2", "lt-w2", "lt-unit"))
    s = DispatchService(s.cfg, s.db, MemoryBus("dispatch", "lake"))
    await s.connect()
    assert await s.settling.give_back(at=s_now() + timedelta(minutes=14)) == 0
    assert await s.settling.give_back(at=s_now() + timedelta(minutes=16)) == 2
    [case] = s.cases(state=CaseState.OPEN)  # the second joins the first, as before
    assert case.title == "lt-w1 is low" and case.triage is Triage.PENDING and case.occurrences == 2
    assert await s.settling.give_back(at=s_now() + timedelta(minutes=17)) == 0
    await _deliver(s, alert("closed", "a-w1"), alert("closed", "a-w2"))
    assert left(s) == []


async def test_a_waiting_knock_on_joins_its_root_when_that_fails_again() -> None:
    s = await _tripped_and_over(settle="15m")
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"), opened("a-trip2", "lt-unit"))
    assert await s.settling.give_back() == 1
    [trip] = s.cases(state=CaseState.OPEN)
    assert [a["id"] for a in s.case_detail(trip.id)["alerts"]] == ["a-trip2", "a-w1"]


async def test_the_wait_counts_from_when_the_roots_case_closed() -> None:
    s = await _tripped_and_over(settle="15m")
    s.db.execute("UPDATE dispatch_cases SET closed = ?", ((s_now() - timedelta(minutes=16)).isoformat(),))
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"))
    assert left(s) == ["lt-w1 is low"]


async def test_a_wait_follows_the_case_that_the_roots_was_merged_into() -> None:
    s = await _svc(**GROUPED, settle="15m")
    await _deliver(s, opened("a-power", "lt-power"), opened("a-trip", "lt-unit"))
    [power], [trip] = s.cases(entity="lt-power"), s.cases(entity="lt-unit")
    await s.merge(trip.id, power.id, "jo")
    await _deliver(s, alert("closed", "a-trip"), alert("closed", "a-power"), opened("a-w1", "lt-w1", "lt-unit"))
    assert left(s) == []


async def test_what_never_waits() -> None:
    s = await _tripped_and_over(settle="15m", apart=["gas-high"])
    await _deliver(
        s,
        opened("a-gas", "lt-gas", "lt-unit", record="gas-high"),  # never somebody else's knock-on
        opened("a-own", "lt-own"),  # nobody's knock-on
        opened("a-w9", "lt-w9", "lt-other"),  # its root never had a case
        opened("a-w1", "lt-w1", "lt-unit", priority="urgent"),  # more urgent than what is over
    )
    assert left(s) == ["lt-gas is low", "lt-own is low", "lt-w1 is low", "lt-w9 is low"]


@pytest.mark.parametrize("how", ["declined", "closed by hand"])
async def test_a_knock_on_doesnt_wait_when_a_person_ended_the_case_with_its_alarm_on(how: str) -> None:
    s = await _svc(**GROUPED, settle="15m")
    await _deliver(s, opened("a-trip", "lt-unit"))
    [trip] = s.cases()
    if how == "declined":
        await s.decline(trip.id, "jo", "the speed sensor failed")
    else:
        await s.update_case(trip.id, "jo", close="looked at")
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"))
    assert left(s) == ["lt-w1 is low"]


async def test_a_close_that_comes_while_a_waiting_knock_on_opens_its_case_clears_it(monkeypatch: pytest.MonkeyPatch) -> None:
    s = await _tripped_and_over(settle="15m")
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"))
    hear, failed = s.hear_again, []

    async def meanwhile(*args: Any, **kw: Any) -> None:
        if not failed:
            failed.append(1)
            raise OSError("not now")
        await _deliver(s, alert("closed", "a-w1"))
        await hear(*args, **kw)

    monkeypatch.setattr(s, "hear_again", meanwhile)
    later = s_now() + timedelta(minutes=16)
    assert await s.settling.give_back(later) == 0  # tried again with the next sweep
    assert await s.settling.give_back(later) == 1
    assert left(s) == [] and len(s.cases()) == 2


async def test_a_wait_needs_a_group_and_a_duration() -> None:
    with pytest.raises(ValueError, match="without `group_by`"):
        await _svc(settle="15m")
    with pytest.raises(ValueError, match="must look like"):
        await _svc(**GROUPED, settle="a while")


PUMP = {"id": "lt-water", "name": "lake/Water", "kind": "service", "depth": 1}


def _lattice(answer: Any, truncated: bool = False) -> tuple[Lattice, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        asked.append(req)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json={"entities": answer, "truncated": truncated})

    return Lattice(LatticeLink(url="http://lattice", token="t"), transport=httpx.MockTransport(handler)), asked


async def test_a_well_pump_alarm_affects_the_houses_water() -> None:
    """relay#72: the case says what it affects and how urgent that makes it, and what is downstream joins it."""
    s = await _svc(**GROUPED, impact={"priority": {"service": "high"}})
    s.lattice, asked = _lattice([PUMP])
    await _deliver(s, opened("a-pump", "lt-pump", priority="low"))
    [case] = s.cases()
    assert s.case_detail(case.id)["impact"] == [PUMP] and case.priority is Priority.HIGH
    assert asked[0].url.path == "/api/ns/home/entities/lt-pump/impact" and asked[0].headers["authorization"] == "Bearer t"
    sent = next(e for e in s.outbox.history(case.id) if "opened" in str(e))
    assert sent["data"]["impact"] == [PUMP] and "impact_truncated" not in sent["data"]
    assert s.case_detail(case.id)["impact_truncated"] is False
    await _deliver(s, opened("a-tank", "lt-tank", "lt-pump"), opened("a-tap", "lt-tap", "lt-pump"))
    assert len(s.cases()) == 1 and s.case(case.id).occurrences == 3
    assert len(asked) == 1  # only the case that opened


async def test_a_case_that_affects_more_than_lattice_counts_says_so() -> None:
    """relay#349: Lattice stops at 500 and says that it did, so 500 isn't how many there are."""
    s = await _svc(**GROUPED, impact={})
    s.lattice, _ = _lattice([PUMP], truncated=True)
    await _deliver(s, opened("a-pump", "lt-pump"))
    [case] = s.cases()
    assert s.case_detail(case.id)["impact_truncated"] is True
    [sent] = [e for e in s.outbox.history(case.id) if e["kind"] == "work.case.opened"]
    assert sent["data"]["impact_truncated"] is True
    drawn = Console(record=True, width=200)
    drawn.print(case_view(s.case_detail(case.id)))
    assert "1 or more, such as lake/Water" in drawn.export_text()


def bbl(value: float, unit: str = "bbl/d") -> dict[str, object]:
    return {"value": value, "unit": unit}


def losing(s: DispatchService, case_id: str) -> tuple[float, str] | None:
    """What a case is losing, which the list of cases and its own page agree on."""
    found = next(c for c in s.cases() if c.id == case_id).loss
    assert s.case_detail(case_id)["loss"] == (found.model_dump() if found else None)
    return (found.value, found.unit) if found else None


async def test_a_case_adds_up_what_its_open_alerts_lose() -> None:
    """relay#350: a trip is worth the wells it took down, for as long as each is down."""
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"))
    [trip] = s.cases()
    assert losing(s, trip.id) is None
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit", loss=bbl(90)), opened("a-w2", "lt-w2", "lt-unit", loss=bbl(410)))
    assert losing(s, trip.id) == (500, "bbl/d") and s.case(trip.id).priority is trip.priority
    drawn = Console(record=True, width=200)
    drawn.print(case_view(s.case_detail(trip.id)))
    assert "500 bbl/d" in drawn.export_text()
    await _deliver(s, alert("closed", "a-w2"))
    assert losing(s, trip.id) == (90, "bbl/d")
    await _deliver(s, opened("a-w2", "lt-w2", "lt-unit", loss=bbl(410)))  # down again
    assert losing(s, trip.id) == (500, "bbl/d")
    await _deliver(s, *(alert("closed", a) for a in ("a-trip", "a-w1", "a-w2")))
    assert s.case(trip.id).state is CaseState.CLOSED and losing(s, trip.id) is None


async def test_two_alarms_about_one_thing_lose_it_once() -> None:
    s = await _svc(**GROUPED)
    await _deliver(
        s,
        opened("a-low", "lt-w1", loss=bbl(90)),
        opened("a-seen", "lt-w1", "lt-w1", same_as="a-low", loss=bbl(90)),
        opened("a-dead", "lt-w1", "lt-w1", loss=bbl(410)),
    )
    [case] = s.cases()
    assert losing(s, case.id) == (410, "bbl/d")
    await _deliver(s, alert("closed", "a-dead"), alert("closed", "a-low"))
    assert losing(s, case.id) == (90, "bbl/d")  # it still stands, seen the other way


async def test_one_alarm_seen_twice_counts_once_when_nobody_says_what_it_is_about() -> None:
    s = await _svc(**GROUPED)
    first, second = opened("a-1", "x", loss=bbl(90)), opened("a-2", "x", "x", same_as="a-1", loss=bbl(90))
    first.entities, second.entities = [], []
    await _deliver(s, first, second)
    [case] = s.cases()
    assert len(s.case_detail(case.id)["alerts"]) == 2 and losing(s, case.id) == (90, "bbl/d")


async def test_an_alert_that_opens_again_loses_what_it_says_now() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"), opened("a-w1", "lt-w1", "lt-unit", loss=bbl(90)), alert("closed", "a-w1"),
                   opened("a-w1", "lt-w1", "lt-unit", loss=bbl(300)))
    [case] = s.cases()
    assert losing(s, case.id) == (300, "bbl/d")
    await s.decline(case.id, "jo")
    [left] = s.cases(state=CaseState.OPEN)
    assert losing(s, left.id) == (300, "bbl/d")


async def test_numbers_too_large_to_be_true_still_leave_the_cases_listed() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-w1", "lt-w1", loss=bbl(9e14)), opened("a-w2", "lt-w2", "lt-w1", loss=bbl(9e14)))
    [case] = s.cases()
    assert losing(s, case.id) == (1e15, "bbl/d")


async def test_what_is_lost_goes_with_the_alerts_when_a_person_merges_or_declines() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"), opened("a-w1", "lt-w1", "lt-unit", loss=bbl(90)),
                   opened("a-w9", "lt-w9", loss=bbl(5)))
    trip, own = s.cases(entity="lt-unit")[0], s.cases(entity="lt-w9")[0]
    await s.merge(own.id, trip.id, "jo")
    assert losing(s, trip.id) == (95, "bbl/d") and losing(s, own.id) is None
    await s.decline(trip.id, "jo", "the speed sensor failed")
    [left] = s.cases(state=CaseState.OPEN)
    assert losing(s, left.id) == (90, "bbl/d")


async def test_units_that_differ_are_not_added_and_a_wrong_loss_opens_the_case_all_the_same() -> None:
    s = await _svc(**GROUPED)
    wrong = [90, {"value": "many", "unit": "bbl/d"}, {"value": -1, "unit": "bbl/d"}, {"value": 1e308, "unit": "bbl/d"}]
    await _deliver(s, opened("a-trip", "lt-unit", loss=bbl(10)), opened("a-w1", "lt-w1", "lt-unit", loss=bbl(3, "MMscf/d")),
                   *(opened(f"a-x{i}", f"lt-x{i}", "lt-unit", loss=x) for i, x in enumerate(wrong)))
    [trip] = s.cases()
    assert losing(s, trip.id) == (10, "bbl/d") and trip.occurrences == 6


async def test_lattice_being_down_never_holds_a_case_back() -> None:
    s = await _svc(**GROUPED, impact={})
    s.lattice, asked = _lattice(httpx.ConnectError("down"))
    await _deliver(s, opened("a-1", "lt-1"), opened("a-2", "lt-2"))
    assert len(s.cases()) == 2 and all(s.case_detail(c.id)["impact"] == [] for c in s.cases())
    assert len(asked) == 1  # then left alone for a minute


async def test_a_quiet_site_opens_a_case_that_closes_when_it_is_back() -> None:
    """The lake's own trigger (deploy/dispatch.lake.yaml), as Relay's hub drives it (relay#110)."""
    from pathlib import Path

    import pytest
    import yaml
    from relay import Kind

    try:
        Kind.parse("relay.site.quiet")
    except ValueError:
        pytest.skip("the installed relay-bus has no site liveness yet")
    lake = yaml.safe_load((Path(__file__).parents[1] / "deploy" / "dispatch.lake.yaml").read_text())
    [rule] = [t for t in lake["triggers"] if t["name"] == "quiet-sites"]
    s = DispatchService(config(processes=lake["processes"], triggers=[rule]), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    bus: MemoryBus = s.bus  # type: ignore[assignment]
    hub = Source(service="relay", site="lake")

    def say(event: str, site: str) -> Envelope:
        data = {"site": site, "last_seen": "2026-12-21T00:40:00+00:00"}
        return Envelope(source=hub, kind=f"relay.site.{event}", data=data)

    await bus.deliver(say("quiet", "hewie"))
    [case] = s.cases()
    assert case.title == "hewie went quiet"
    assert case.priority is Priority.HIGH and case.triage == "pending"
    await bus.deliver(say("heartbeat", "hewie"))
    await bus.deliver(say("back", "barn"))
    assert s.case(case.id).state is CaseState.OPEN
    await bus.deliver(say("back", "hewie"))
    assert s.case(case.id).state is CaseState.CLOSED
    await s.outbox.stop()


async def test_a_site_running_out_of_room_opens_a_case_that_closes_when_it_has_room() -> None:
    """The lake's own triggers, with a site that is quiet as well: two cases, each closed by its own event (relay#235)."""
    from pathlib import Path

    import pytest
    import yaml
    from relay import Kind

    try:
        Kind.parse("relay.space.low")
    except ValueError:
        pytest.skip("the installed relay-bus says nothing about room yet")
    lake = yaml.safe_load((Path(__file__).parents[1] / "deploy" / "dispatch.lake.yaml").read_text())
    rules = [t for t in lake["triggers"] if t["name"] in ("quiet-sites", "low-space")]
    s = DispatchService(config(processes=lake["processes"], triggers=rules), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    bus: MemoryBus = s.bus  # type: ignore[assignment]

    def say(kind: str, site: str) -> Envelope:
        data = {"site": site, "summary": f"{site} is running out of room: has 1.0 GB of disk left", "low": ["disk"]}
        return Envelope(source=Source(service="relay", site="lake"), kind=kind, data=data)

    await bus.deliver(say("relay.site.quiet", "hewie"))
    await bus.deliver(say("relay.space.low", "hewie"))
    [low] = [c for c in s.cases() if "room" in c.title]
    assert low.title == "hewie is running out of room: has 1.0 GB of disk left"
    assert low.priority is Priority.HIGH and low.triage == "pending" and len(s.cases()) == 2
    await bus.deliver(say("relay.space.ok", "lake"))
    await bus.deliver(say("relay.site.back", "hewie"))
    assert s.case(low.id).state is CaseState.OPEN
    await bus.deliver(say("relay.space.ok", "hewie"))
    assert s.case(low.id).state is CaseState.CLOSED
    await s.outbox.stop()


@pytest.mark.parametrize("ends", ["decline", "close", "merge"])
@pytest.mark.parametrize(
    ("name", "low", "ok"), [("quiet-sites", "site.quiet", "site.back"), ("low-space", "space.low", "space.ok")]
)
async def test_a_site_that_goes_again_soon_after_a_person_ended_its_case_opens_one_that_stays(
    name: str, low: str, ok: str, ends: str
) -> None:
    """The lake's own triggers: the first alarm's close found no open case, was held, and closed the second's (#78)."""
    lake = yaml.safe_load((Path(__file__).parents[1] / "deploy" / "dispatch.lake.yaml").read_text())
    rules = [t for t in lake["triggers"] if t["name"] == name]
    s = DispatchService(config(processes=lake["processes"], triggers=rules), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()

    def say(kind: str, site: str = "hewie") -> Envelope:
        return Envelope(source=Source(service="relay", site="lake"), kind=f"relay.{kind}", data={"site": site, "summary": site})

    await _deliver(s, say(low))
    [first] = s.cases()
    made = DecisionMade(decided="Leave it", why="It is known")
    if ends == "decline":
        await s.decline(first.id, "adam", "known")
    elif ends == "close":
        await s.update_case(first.id, "adam", close="done", decision=made)
    else:
        await _deliver(s, say(low, "barn"))
        [root] = [c for c in s.cases() if c.id != first.id]
        await s.merge(first.id, root.id, "adam")
        await s.update_case(root.id, "adam", close="done", decision=made)
    was = {c.id for c in s.cases()}
    await _deliver(s, say(ok), say(low))
    [second] = [c for c in s.cases() if c.id not in was]
    assert second.state is CaseState.OPEN and second.triage is Triage.PENDING
    await _deliver(s, say(ok))
    assert s.case(second.id).state is CaseState.CLOSED
    await _deliver(s, say(ok), say(low))  # a close whose alarm hasn't come yet is still held for it
    assert not s.cases(state=CaseState.OPEN)
    await s.outbox.stop()


async def merged(s: DispatchService, alert_id: str, into: str) -> str:
    """The open case of an alert, merged into the open case of another. That one's id."""
    by = {str(c.key): c.id for c in s.cases(state=CaseState.OPEN)}
    await s.merge(by[f"alarms:{alert_id}"], by[f"alarms:{into}"], "adam")
    return by[f"alarms:{into}"]


async def test_an_alert_merged_twice_into_a_case_a_person_ended_does_not_close_the_next_one() -> None:
    s = await _svc()
    await _deliver(s, alert("opened", "root"), alert("opened", "a-1"))
    root = await merged(s, "a-1", "root")
    await _deliver(s, alert("closed", "a-1"), alert("opened", "a-1"))
    assert await merged(s, "a-1", "root") == root
    await s.update_case(root, "adam", close="done")
    await _deliver(s, alert("closed", "a-1"), alert("opened", "a-1"))
    [case] = s.cases(state=CaseState.OPEN)
    assert case.key == "alarms:a-1"
    await s.outbox.stop()


async def test_an_alerts_close_reaches_the_case_it_was_merged_into_when_its_key_has_had_another_since() -> None:
    s = await _svc(key=["data.pump"], member="data.alert_id")
    await _deliver(s, alert("opened", "r-1", pump="one"), alert("opened", "a-1", pump="two"))
    one = await merged(s, "two", "one")
    await _deliver(s, alert("opened", "r-2", pump="three"), alert("opened", "a-2", pump="two"))
    three = await merged(s, "two", "three")
    await s.update_case(three, "adam", close="done")
    await _deliver(s, alert("closed", "r-1", pump="one"), alert("closed", "a-1", pump="two"))
    assert s.case(one).state is CaseState.CLOSED
    await s.outbox.stop()


async def watching_pieces() -> DispatchService:
    """With the lake's own trigger for a stopped piece."""
    from pathlib import Path

    import pytest
    import yaml
    from relay import Kind

    try:
        Kind.parse("relay.piece.stopped")
    except ValueError:
        pytest.skip("the installed relay-bus doesn't watch the pieces yet")
    lake = yaml.safe_load((Path(__file__).parents[1] / "deploy" / "dispatch.lake.yaml").read_text())
    rules = [t for t in lake["triggers"] if t["name"] == "stopped-pieces"]
    s = DispatchService(config(processes=lake["processes"], triggers=rules), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    return s


async def test_a_stopped_piece_opens_a_case_that_closes_when_it_is_back() -> None:
    """The lake's own trigger, with two pieces stopped at once: two cases, each closed by its own event (relay#37)."""
    s = await watching_pieces()
    bus: MemoryBus = s.bus  # type: ignore[assignment]

    def say(event: str, piece: str) -> Envelope:
        data = {"site": "lake", "piece": piece, "summary": f"{piece} stopped: no alarm can go off until it is back"}
        return Envelope(source=Source(service="relay", site="lake"), kind=f"relay.piece.{event}", data=data)

    await bus.deliver(say("stopped", "Sigint"))
    await bus.deliver(say("stopped", "Conn"))
    [case] = [c for c in s.cases() if "Sigint" in c.title]
    assert case.title == "Sigint stopped: no alarm can go off until it is back"
    assert case.priority is Priority.HIGH and case.triage == "pending" and len(s.cases()) == 2
    await bus.deliver(say("back", "Conn"))
    assert s.case(case.id).state is CaseState.OPEN
    await bus.deliver(say("back", "Sigint"))
    assert s.case(case.id).state is CaseState.CLOSED
    await s.outbox.stop()


async def test_a_piece_that_stops_again_soon_opens_a_case_that_stays_open() -> None:
    """A ``back`` that finds no open case, because a person declined it, must not close the case for the next stop."""
    s = await watching_pieces()
    bus: MemoryBus = s.bus  # type: ignore[assignment]

    def say(event: str) -> Envelope:
        data = {"site": "lake", "piece": "sigint", "summary": "Sigint stopped"}
        return Envelope(source=Source(service="relay", site="lake"), kind=f"relay.piece.{event}", data=data)

    await bus.deliver(say("stopped"))
    [first] = s.cases()
    await s.decline(first.id, "adam", "updating")
    await bus.deliver(say("back"))
    await asyncio.sleep(1.1)  # Relay takes minutes to call it stopped again
    await bus.deliver(say("stopped"))
    [second] = [c for c in s.cases() if c.id != first.id]
    assert second.state is CaseState.OPEN
    await s.outbox.stop()


# -- one alarm seen two ways (relay#347) ----------------------------------------------------------------------------
async def _joined(s: DispatchService, case_id: str) -> list[tuple[str, str]]:
    return [(a["id"], a["joined"]) for a in s.case_detail(case_id)["alerts"]]


async def test_the_same_alarm_seen_another_way_joins_the_first_ones_case_however_old() -> None:
    s = await _svc(**GROUPED, window="1h", apart=["gas-high"])
    await _deliver(s, opened("a-low", "lt-w1", record="gas-high"))
    [case] = s.cases()
    late = opened("a-scada", "lt-w1", "lt-w1", record="gas-high", same_as="a-low")
    late.time = late.time + timedelta(hours=9)
    await _deliver(s, late, late)  # delivered twice
    assert [c.id for c in s.cases()] == [case.id] and len(s.case_detail(case.id)["tasks"]) == 1
    assert await _joined(s, case.id) == [("a-low", "opened"), ("a-scada", "same")]
    await _deliver(s, alert("closed", "a-low"))
    assert s.case(case.id).state is CaseState.OPEN  # the control system still says so
    await _deliver(s, alert("closed", "a-scada"))
    assert s.case(case.id).state is CaseState.CLOSED


async def test_a_fault_of_its_own_seen_again_during_a_trip_stays_out_of_the_trips_case() -> None:
    s = await _svc(**GROUPED)
    await _deliver(
        s,
        opened("a-low", "lt-w1"),
        opened("a-trip", "lt-unit"),
        opened("a-w2", "lt-w2", "lt-unit"),
        opened("a-scada", "lt-w1", "lt-w1", same_as="a-low"),
        opened("a-w2s", "lt-w2", "lt-unit", same_as="a-w2"),
    )
    [own], [trip] = s.cases(entity="lt-w1"), s.cases(entity="lt-unit")
    assert await _joined(s, own.id) == [("a-low", "opened"), ("a-scada", "same")]
    assert await _joined(s, trip.id) == [("a-trip", "opened"), ("a-w2", "grouped"), ("a-w2s", "same")]


async def test_it_follows_the_first_one_into_a_merged_case() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-power", "lt-power"), opened("a-low", "lt-w1"))
    [power], [low] = s.cases(entity="lt-power"), s.cases(entity="lt-w1")
    await s.merge(low.id, power.id, "jo")
    await _deliver(s, opened("a-scada", "lt-w1", "lt-w1", same_as="a-low"))
    assert (await _joined(s, power.id))[-1] == ("a-scada", "same")


async def test_declining_an_alarm_declines_both_ways_of_seeing_it_and_not_its_knock_ons() -> None:
    s = await _svc(**GROUPED)
    await _deliver(
        s,
        opened("a-trip", "lt-unit"),
        opened("a-speed", "lt-unit", "lt-unit", same_as="a-trip"),
        opened("a-w1", "lt-w1", "lt-unit"),
        opened("a-w1s", "lt-w1", "lt-unit", same_as="a-w1"),
    )
    [trip] = s.cases()
    await s.decline(trip.id, "jo", "a test of the panel")
    [left] = s.cases(state=CaseState.OPEN)
    assert await _joined(s, left.id) == [("a-w1", "opened"), ("a-w1s", "same")]


@pytest.mark.parametrize("first", ["a-trip", "a-speed"])
async def test_when_both_open_again_either_may_be_first(first: str) -> None:
    s = await _svc(**GROUPED)
    trip, speed = opened("a-trip", "lt-unit"), opened("a-speed", "lt-unit", "lt-unit", same_as="a-trip")
    await _deliver(s, trip, speed, alert("closed", "a-trip"), alert("closed", "a-speed"))
    again = [opened("a-trip", "lt-unit"), opened("a-speed", "lt-unit", "lt-unit", same_as="a-trip")]
    await _deliver(s, *(again if first == "a-trip" else again[::-1]))
    [case] = s.cases(state=CaseState.OPEN)
    assert dict(await _joined(s, case.id)) == {"a-trip": "same", "a-speed": "same"} | {first: "opened"}
    await s.decline(case.id, "jo", "a test")
    assert s.cases(state=CaseState.OPEN) == []


async def test_the_second_way_of_seeing_it_leaves_the_priority_a_person_gave() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"))
    [case] = s.cases()
    await s.update_case(case.id, "jo", priority=Priority.LOW)
    await _deliver(s, opened("a-speed", "lt-unit", "lt-unit", same_as="a-trip"))
    assert s.case(case.id).priority is Priority.LOW
    await _deliver(s, opened("a-w1", "lt-w1", "lt-unit"))
    assert s.case(case.id).priority is Priority.NORMAL  # a more urgent knock-on still raises it


async def test_a_more_urgent_second_way_raises_the_case() -> None:
    urgent = {"field": "data.severity", "map": {"critical": "urgent", "warning": "high"}}
    s = await _svc(**{**GROUPED, "priority": urgent})
    await _deliver(s, opened("a-speed", "lt-unit", severity="warning"))
    await _deliver(s, opened("a-trip", "lt-unit", "lt-unit", same_as="a-speed", severity="critical"))
    [case] = s.cases()
    assert case.priority is Priority.URGENT


async def test_one_that_opens_again_goes_where_the_same_alarm_is_now() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"), opened("a-low", "lt-w1", "lt-unit"), opened("a-w2", "lt-w2", "lt-unit"))
    [trip] = s.cases()
    await _deliver(s, alert("closed", "a-low"), alert("closed", "a-trip"))  # a-w2 keeps the trip's case open
    await _deliver(s, opened("a-scada", "lt-w1"), opened("a-low", "lt-w1", "lt-w1", same_as="a-scada"))
    [own] = [c for c in s.cases(state=CaseState.OPEN) if c.id != trip.id]
    assert await _joined(s, own.id) == [("a-scada", "opened"), ("a-low", "same")]
    assert {a["id"]: a["state"] for a in s.case_detail(trip.id)["alerts"]}["a-low"] != "open"
    await _deliver(s, alert("closed", "a-scada"), alert("closed", "a-low"))
    assert s.case(own.id).state is CaseState.CLOSED and s.case(trip.id).state is CaseState.OPEN


async def test_a_more_urgent_second_way_joins_a_case_from_before_grouping() -> None:
    s = await _svc(**{**GROUPED, "priority": {"field": "data.severity", "map": {"critical": "urgent"}}})
    await _deliver(s, opened("a-speed", "lt-unit"))
    [case] = s.cases()
    old = {k: v for k, v in case.data.items() if k != GROUP}
    s.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (json.dumps(old), case.id))
    await _deliver(s, opened("a-trip", "lt-unit", "lt-unit", same_as="a-speed", severity="critical"))
    assert await _joined(s, case.id) == [("a-speed", "opened"), ("a-trip", "same")]
    assert s.case(case.id).priority is Priority.URGENT


async def test_a_close_finds_the_case_an_alert_went_back_to() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-trip", "lt-unit"), opened("a-low", "lt-w1", "lt-unit"), alert("closed", "a-low"))
    await _deliver(s, opened("a-scada", "lt-w1"), opened("a-low", "lt-w1", "lt-w1", same_as="a-scada"))
    await _deliver(s, opened("a-pump", "lt-p1", "lt-w1"), alert("closed", "a-scada"), alert("closed", "a-low"))
    await _deliver(s, opened("a-x", "lt-w1", "lt-unit"), opened("a-low", "lt-w1", "lt-unit", same_as="a-x"))
    [trip] = s.cases(entity="lt-unit")
    assert {a["id"]: a["state"] for a in s.case_detail(trip.id)["alerts"]}["a-low"] == "open"
    await _deliver(s, *(alert("closed", i) for i in ("a-low", "a-x", "a-trip", "a-pump")))
    assert s.cases(state=CaseState.OPEN) == []


async def test_declining_reaches_a_third_way_that_names_the_second() -> None:
    s = await _svc(**GROUPED)
    await _deliver(
        s,
        opened("a", "lt-unit"),
        opened("b", "lt-unit", "lt-unit", same_as="a"),
        opened("c", "lt-unit", "lt-unit", same_as="b"),
    )
    [case] = s.cases()
    await s.decline(case.id, "jo", "a test")
    assert s.cases(state=CaseState.OPEN) == []


async def test_the_first_one_follows_the_second_into_a_merged_case() -> None:
    s = await _svc(**GROUPED)
    await _deliver(s, opened("a-power", "lt-power"), opened("a-speed", "lt-unit", "lt-unit", same_as="a-trip"))
    [power], [speed] = s.cases(entity="lt-power"), s.cases(entity="lt-unit")
    await s.merge(speed.id, power.id, "jo")
    await _deliver(s, opened("a-trip", "lt-unit"))
    assert (await _joined(s, power.id))[-1] == ("a-trip", "same")
    await s.decline(power.id, "jo", "a test")
    assert s.cases(state=CaseState.OPEN) == []


def test_no_step_at_the_lake_writes_out_an_alarms_limit() -> None:
    """Sigint has the limit. A step that says it too is wrong as soon as somebody changes it (#160)."""
    lake = yaml.safe_load((Path(__file__).parents[1] / "deploy" / "dispatch.lake.yaml").read_text())
    titles = [str(s["title"]) for p in lake["processes"].values() for s in p["steps"]]
    assert titles and [t for t in titles if re.search(r"\b(below|above|under|over|past)\s+-?\d", t)] == []
