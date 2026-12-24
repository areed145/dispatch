"""An alarm that is worked by a process of its own (areed145/dispatch#72)."""

from __future__ import annotations

from typing import Any

import pytest

from dispatch.errors import WorkError
from dispatch.service import DispatchService

from .test_changes import walk
from .test_recipients import ALARMS, NODE, deliver, node, rule, went_off
from .test_setups import setup

COLD: dict[str, Any] = {
    "description": "Keep the pipes from freezing",
    "close_on": ["cleared"],
    "steps": [{"name": "triage", "role": "on-call"}, {"name": "heat", "title": "Check the heat"}, {"name": "send"}],
}
OWN: dict[str, Any] = {
    "processes": NODE["processes"] | {"cold": COLD},
    "triggers": [ALARMS | {"processes": {"kitchen-cold": "cold"}}],
}


def case_of(svc: DispatchService, alert_id: str) -> Any:
    return next(c for c in svc.cases() if c.data["alert_id"] == alert_id)


async def test_the_alarm_starts_its_own_steps_and_others_the_usual_ones() -> None:
    svc = await node(**OWN)
    await deliver(svc, went_off("a-1", record="kitchen-cold"), went_off("a-2", record="front-door"))
    cold, door = case_of(svc, "a-1"), case_of(svc, "a-2")
    seen = svc.case_detail(cold.id)
    assert (seen["process"], seen["about"]) == ("cold", "Keep the pipes from freezing")
    assert [s["name"] for s in seen["steps"]] == ["triage", "heat", "send"], "all of them, before any is reached"
    assert await walk(svc, cold.id) == ["triage", "heat", "send"] and await walk(svc, door.id) == ["triage", "respond"]


async def test_it_clears_and_goes_to_who_a_recipient_rule_names() -> None:
    svc = await node(**OWN)
    await svc.set_recipient("kitchen-cold", rule(), "adam")
    await deliver(svc, went_off("a-1", record="kitchen-cold"))
    case = case_of(svc, "a-1")
    assert case.process == "cold" and [t.queue for t in svc.work_for("sam")] == ["owner"]
    await deliver(svc, went_off("a-1", record="kitchen-cold", kind="closed"))
    assert svc.case(case.id).outcome == "cleared"


async def test_a_knock_on_starts_its_own_steps_once_its_root_was_a_false_alarm() -> None:
    svc = await node(**OWN)
    root = went_off("a-1", record="power-out")
    root.entities[:] = ["ent_MAINS"]
    await deliver(svc, root, went_off("a-2", record="kitchen-cold", root_entity="ent_MAINS"))
    [first] = svc.cases()
    assert first.process == "alarm"
    await svc.decline(first.id, "adam")
    assert [c.process for c in svc.cases() if c.id != first.id] == ["cold"]


async def test_a_root_can_be_declined_after_its_knock_ons_process_was_taken_away() -> None:
    theirs = {k: v for k, v in OWN["processes"].items() if k == "cold"}
    plain: dict[str, Any] = {"triggers": [], "paging": {}, "on_call": {}, "roles": {}}
    trigger = ALARMS | {"name": "theirs", "open": "sigint.*.alert.opened", "when": {"data.class": "alarm"}}
    svc = await node(triggers=[])
    given = {"processes": theirs, "triggers": [trigger | {"processes": {"kitchen-cold": "cold"}}]}
    await svc.set_up("lake", setup(**plain | given), "adam")
    root = went_off("a-1", record="power-out")
    root.entities[:] = ["ent_MAINS"]
    await deliver(svc, root, went_off("a-2", record="kitchen-cold", root_entity="ent_MAINS"))
    [first] = svc.cases()
    await svc.set_up("lake", setup(**plain | {"processes": {}, "triggers": [trigger]}), "adam")
    await svc.decline(first.id, "adam")
    assert [c.process for c in svc.cases() if c.id != first.id] == ["alarm"]


async def test_a_process_that_is_not_here_never_loses_the_alarm() -> None:
    svc = await node(triggers=[ALARMS | {"processes": {"kitchen-cold": "gone"}}])
    await deliver(svc, went_off("a-1", record="kitchen-cold"), went_off("a-2", record=["odd"]))  # type: ignore[arg-type]
    assert [c.process for c in svc.cases()] == ["alarm", "alarm"]
    assert "'gone'" in svc.health()["detail"] and not svc.health()["ok"], "nobody should find out when the alarm goes off"
    theirs = ALARMS | {"name": "theirs", "open": "sigint.hewie.alert.opened", "processes": {"kitchen-cold": "gone"}}
    with pytest.raises(WorkError, match="starts process 'gone', which isn't here"):
        await svc.set_up("hewie", setup(processes={}, triggers=[theirs], paging={}, on_call={}, roles={}), "adam")


async def test_a_screen_can_tell_which_alarms_start_it() -> None:
    svc = await node(**OWN)
    assert [t["alarms"] for t in svc.process("cold")["started_by"]] == [["kitchen-cold"]]
    assert [t["alarms"] for t in svc.process("alarm")["started_by"]] == [None]
    own = {"kitchen-cold": {"process": "cold", "to": "on-call", "person": None}}
    assert [t["alarms"] for t in svc.triggers_for()] == [own] and svc.standing_rule("trigger:sigint-alarms").alarms == own
