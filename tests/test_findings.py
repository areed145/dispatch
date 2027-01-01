"""A bad reading on a round opens a case of its own (areed145/relay#786)."""

from __future__ import annotations

from typing import Any

import pytest

from dispatch.bus import MemoryBus
from dispatch.changes import plain
from dispatch.config import Config
from dispatch.db import Database
from dispatch.errors import WorkError
from dispatch.models import Case, CaseState, Finding, Step
from dispatch.service import DispatchService
from dispatch.setups import Setup

from .test_areas import NORTH, Field

WALK: dict[str, Any] = {
    "name": "walk", "title": "Walk the round", "role": "operator",
    "form": {"type": "object", "required": ["oil"], "properties": {
        "oil": {"type": "number", "title": "Oil level, %"}, "leak": {"type": "boolean", "title": "Any leak"},
        "note": {"type": "string"},
    }},
    "findings": {
        "oil": {"low": 20, "high": 80, "title": "Oil on P-101 is at {value} %", "entities": ["lt-p101"], "priority": "high"},
        "leak": {"bad": [True], "queue": "mechanic"},
    },
}  # fmt: skip
NODE: dict[str, Any] = {
    "site": "hub", "store": "memory", "processes": {"round": {"steps": [WALK]}},
    "roles": {"omar": ["operator"], "mo": ["mechanic"]},
}  # fmt: skip


def node(**kw: Any) -> DispatchService:
    return DispatchService(Config.model_validate(NODE | kw), Database("memory"), MemoryBus("dispatch", "hub"))


async def walk(svc: DispatchService, process: str = "round", **read: Any) -> dict[str, Any]:
    source = {"site": "field", "kind": "routine.due"}
    case = await svc.start_case(process, "Morning round", entities=["lt-station"], source=source)
    return await svc.complete(svc.open_tasks(case)[0].id, "omar", read)


def others(svc: DispatchService) -> list[Case]:
    return [c for c in svc.cases() if c.process != "round"]


async def test_a_round_with_nothing_bad_opens_nothing() -> None:
    svc = node()
    for read in ({"oil": 20}, {"oil": 80, "leak": False}, {"oil": 50, "note": "true"}):
        done = await walk(svc, **read)
        assert done["state"] == "closed" and done["found"] == []
    assert others(svc) == []


async def test_one_bad_reading_opens_one_case_that_leads_back_to_its_round() -> None:
    svc = node()
    done = await walk(svc, oil=12, leak=False)
    [found] = others(svc)
    assert done["state"] == "closed" and done["found"] == [{"case_id": found.id, "field": "oil", "value": 12}]
    assert (found.title, found.entities, found.priority) == ("Oil on P-101 is at 12 %", ["lt-p101"], "high")
    assert found.data["reading"]["case_id"] == done["id"] and found.data["reading"]["low"] == 20
    assert found.data["_source"]["site"] == "field"


async def test_each_bad_reading_has_its_own_and_says_so_plainly() -> None:
    svc = node()
    await walk(svc, oil=90, leak=True)
    leak = next(c for c in others(svc) if c.title == "Any leak: yes")
    assert leak.entities == ["lt-station"] and svc.open_tasks(leak)[0].queue == "mechanic"
    assert len(others(svc)) == 2


async def test_the_same_reading_is_counted_while_its_case_is_open() -> None:
    svc = node()
    await walk(svc, oil=12)
    done = await walk(svc, oil=9)
    [found] = others(svc)
    assert found.occurrences == 2 and done["found"][0]["case_id"] == found.id
    assert "found again" in str(svc.case_detail(found.id)["history"])
    await svc.complete(svc.open_tasks(found)[0].id, "mo", {})
    assert svc.case(found.id).state is CaseState.CLOSED
    await walk(svc, oil=9)
    assert len(others(svc)) == 2


async def test_a_form_that_doesnt_fit_opens_nothing() -> None:
    svc = node()
    case = await svc.start_case("round", "Morning round")
    with pytest.raises(WorkError, match="doesn't fit"):
        await svc.complete(svc.open_tasks(case)[0].id, "omar", {"oil": "low", "leak": True})
    assert others(svc) == []


async def test_one_that_cant_be_finished_opens_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = node()

    def refuses(*a: Any, **kw: Any) -> None:
        raise WorkError("someone else has just finished it")

    monkeypatch.setattr(svc, "finish", refuses)
    with pytest.raises(WorkError):
        await walk(svc, oil=1)
    assert others(svc) == []


def test_what_is_bad() -> None:
    assert Finding(bad=["worn", 3]).found("worn") and not Finding(bad=["worn", 3]).found("good")
    assert not Finding(bad=[1]).found(True) and not Finding(low=2).found(True) and not Finding(low=2).found(None)
    assert Finding(high=0).found(0.5) and not Finding(high=0).found(0)


@pytest.mark.parametrize("said", [{}, {"low": 5, "high": 4}, {"bad": []}, {"low": 1, "other": 2}])
def test_a_finding_that_says_nothing_is_refused(said: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Finding.model_validate(said)


async def test_it_names_a_field_and_a_process_that_are_there() -> None:
    with pytest.raises(ValueError, match="isn't a field"):
        Step.model_validate(WALK | {"findings": {"gas": {"high": 1}}})
    bad = WALK | {"findings": {"oil": {"low": 1, "process": "nope"}}}
    with pytest.raises(WorkError, match="isn't here"):
        await node().set_up("field", Setup.model_validate({"processes": {"other": {"steps": [bad]}}}), "omar")
    svc = node(processes={"round": {"steps": [bad]}})  # the file's own is said, and the reading isn't lost
    assert "isn't here" in svc.health()["detail"]
    await walk(svc, oil=0)
    assert [c.process for c in others(svc)] == ["task"]


def test_a_step_without_one_is_kept_as_it_was() -> None:
    assert plain([Step(name="look")]) == [{"name": "look"}]


async def test_things_are_named_by_reference_and_work_opens_without_one_that_isnt_known(caplog: pytest.LogCaptureFixture) -> None:
    finding = {"oil": {"low": 20, "entities": [NORTH]}}
    svc = node(
        lattice={"url": "http://lattice", "namespace": "field"},
        processes={"round": {"steps": [WALK | {"findings": finding}]}},
        routines={"walk": {"title": "Walk", "at": "06:00", "process": "round", "entities": [NORTH, "element=gone", "lt-x"]}},
    )
    lattice = Field(svc)
    due = svc.routines.find()[0].next
    [case_id] = await svc.routines.sweep(due)
    assert svc.case(case_id).entities == ["lt-north0", "lt-x"] and "element=gone" in caplog.text
    lattice.down = True
    await svc.complete(svc.open_tasks(svc.case(case_id))[0].id, "omar", {"oil": 1})
    assert others(svc)[0].entities == ["lt-north0"]  # as Lattice said before
    other = {"routines": {"x": {"title": "x", "at": "06:00", "entities": ["element=other"]}}}
    plan = await svc.set_up("field", Setup.model_validate(other), "omar", dry_run=True)
    assert any("element=other" in w for w in plan.warnings)
