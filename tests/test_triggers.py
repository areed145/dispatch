from __future__ import annotations

from relay import Envelope, Source

from dispatch.bus import MemoryBus
from dispatch.models import CaseState, Priority
from dispatch.service import DispatchService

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
    assert bus.durables == ["dispatch-alarms"]  # one consumer per trigger, by a name that survives a restart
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
