from __future__ import annotations

from relay import Envelope, Source

from dispatch.bus import MemoryBus
from dispatch.models import CaseState, Priority
from dispatch.service import DispatchService

SIGINT = Source(service="sigint", site="lake")


def alert(kind: str, alert_id: str, **data: object) -> Envelope:
    return Envelope(source=SIGINT, kind=f"sigint.alert.{kind}", entities=["ent_BOILER"],
                    data={"alert_id": alert_id, **data})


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
