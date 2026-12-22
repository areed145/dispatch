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
