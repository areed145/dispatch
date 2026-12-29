"""What the site expects of each option of a decision, and the step an option opens (areed145/relay#635)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from relay import Envelope, Source

from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.console import expects
from dispatch.db import Database, now
from dispatch.decisions import DecisionMade
from dispatch.errors import WorkError
from dispatch.models import Step, StepDecision
from dispatch.processes import StepsProcess
from dispatch.service import DispatchService

TOW, REPAIR, ELSE = "Tow it clear", "Repair it where it stands", "Something else"
WORTH = {"unit": "flights/h", "value": 900, "money": "$", "every": "1h"}
ESTIMATES: dict[str, Any] = {
    TOW: {"takes": "1h", "at_least": "45m", "at_most": "2h", "costs": 3500, "works": 1, "needs": ["The tow crew"]},
    REPAIR: {"takes": "40m", "costs": 400, "works": 0.5, "otherwise": TOW, "risk": "It can fail again"},
}
DECIDES: dict[str, Any] = {
    "options": [TOW, REPAIR, ELSE], "worth": WORTH, "estimates": ESTIMATES, "opens": {REPAIR: "repair", ELSE: "inspect"},
}  # fmt: skip
STEPS: list[dict[str, Any]] = [
    {"name": "look", "title": "What do we do?", "decision": DECIDES},
    {"name": "tow", "role": "tow"},
    {"name": "repair", "role": "techops"},
    {"name": "inspect", "role": "techops"},
]


@pytest.fixture
async def svc() -> DispatchService:
    raw = {"site": "airport", "store": "memory", "processes": {"runway": {"steps": STEPS}}}
    s = DispatchService(Config.model_validate(raw), Database("memory"), MemoryBus("dispatch", "airport"))
    await s.connect()
    return s


@pytest.mark.parametrize(
    ("said", "opened"),
    [({"decided": TOW}, "tow"), ({"decided": REPAIR}, "repair"), ({"decided": ELSE}, "inspect"),
     ({"decided": "Close the airport", "why": "Fog"}, "tow")],
)  # fmt: skip
async def test_the_option_a_person_chooses_opens_its_step(svc: DispatchService, said: dict[str, str], opened: str) -> None:
    case = svc.case_detail((await svc.start_case("runway", "Stuck")).id)
    [task] = case["tasks"]
    assert task["decision"]["estimates"][TOW]["costs"] == 3500 and task["decision"]["worth"]["money"] == "$"
    seen = await svc.complete(task["id"], "ivy", decision=DecisionMade.model_validate(said))
    assert [t["step"] for t in seen["tasks"] if t["state"] == "ready"] == [opened]


async def test_the_last_thing_they_said_opens_the_step(svc: DispatchService) -> None:
    case = svc.case_detail((await svc.start_case("runway", "Stuck")).id)
    await svc.decide(case["id"], "ivy", DecisionMade(decided=TOW))
    await svc.decide(case["id"], "ivy", DecisionMade(decided=REPAIR))
    seen = await svc.complete(case["tasks"][0]["id"], "ivy")
    assert [t["step"] for t in seen["tasks"] if t["state"] == "ready"] == ["repair"]


def test_own_words_open_the_step_for_anything_else() -> None:
    steps = [STEPS[0] | {"decision": DECIDES | {"opens": {REPAIR: "repair", "*": "inspect"}}}, *STEPS[1:]]
    process = StepsProcess("runway", steps)
    for said, opened in ((REPAIR, "repair"), (TOW, "inspect"), ("Push it with a bulldozer", "inspect")):
        got = process.chosen("look", said)
        assert got is not None and [s.name for s in got.steps] == [opened]


def test_a_step_without_estimates_is_kept_as_before() -> None:
    assert StepDecision(options=[TOW]).model_dump() == {"options": [TOW]}
    again = Step.model_validate(Step.model_validate(STEPS[0]).model_dump(mode="json", exclude_none=True))
    assert again == Step.model_validate(STEPS[0])


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"estimates": ESTIMATES | {"Wait": ESTIMATES[TOW]}}, "isn't one of the step's options"),
        ({"estimates": {REPAIR: ESTIMATES[REPAIR]}}, "which has no estimate"),
        ({"estimates": {TOW: {"takes": "1h", "costs": 0, "works": 0.5}}}, "says what follows"),
        ({"estimates": {TOW: {"takes": "1h", "costs": 0, "works": 1, "otherwise": REPAIR}}}, "always works"),
        ({"estimates": {TOW: {"takes": "1h", "works": 1}}}, "costs"),
        ({"estimates": {TOW: {"takes": "1h", "costs": 0}}}, "works"),
        ({"estimates": {TOW: {"takes": "1h", "at_most": "30m", "costs": 0, "works": 1}}}, "shortest to the longest"),
        ({"estimates": ESTIMATES | {TOW: {"takes": "1h", "costs": 0, "works": 0.9, "otherwise": REPAIR}}}, "in a circle"),
        ({"worth": None}, "need worth"),
        ({"worth": WORTH | {"every": "0h"}}, "above zero"),
        ({"loses": {"value": 4, "unit": "gates"}}, "in the same unit"),
        ({"opens": {"Wait": "tow"}}, "isn't one of the step's options"),
    ],
)  # fmt: skip
def test_what_makes_no_sense_is_refused(change: dict[str, Any], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        StepDecision.model_validate(DECIDES | change)


def test_an_option_opens_only_a_later_step() -> None:
    for to in ("look", "nowhere"):
        steps = [STEPS[0] | {"decision": DECIDES | {"opens": {TOW: to}}}, *STEPS[1:]]
        with pytest.raises(ValueError, match="no later step has that name"):
            StepsProcess("runway", steps)


def test_the_console_says_what_is_expected() -> None:
    d = StepDecision.model_validate(DECIDES).model_dump(mode="json")
    assert expects(d, TOW) == "takes 1h, 2h at most, costs 3,500 $, works 100% of the time; needs The tow crew"
    assert expects(d, REPAIR).endswith(f"works 50% of the time; else {TOW}; risk: It can fail again; opens repair")
    assert expects(d, ELSE) == "opens inspect"


# -- what isn't safe now (areed145/relay#671)
GAS = {"unsafe_while": {TOW: {"gas": "An engine can set gas off"}, REPAIR: {"gas": "Nobody goes in", "fog": "Nobody sees them"}}}
ALARM: dict[str, Any] = {"close_on": ["cleared"], "steps": [{"name": "respond", "role": "ops"}]}
LOUD: dict[str, Any] = {
    "name": "alarms", "open": "sigint.*.alert.opened", "close": "sigint.*.alert.closed", "process": "alarm",
    "key": ["data.alert_id"], "feedback": "data.alert_id", "title": "{data[record]} is on", "triage": True,
}  # fmt: skip


async def runway(**trigger: Any) -> tuple[DispatchService, str]:
    """A step with options that gas makes unsafe, at an airport that hears its own alarms."""
    steps = [STEPS[0] | {"decision": DECIDES | GAS}, *STEPS[1:]]
    raw = {"site": "airport", "store": "memory", "processes": {"runway": {"steps": steps}, "alarm": ALARM},
           "triggers": [LOUD | trigger], "roles": {"ivy": ["ops"]}}  # fmt: skip
    s = DispatchService(Config.model_validate(raw), Database("memory"), MemoryBus("dispatch", "airport"))
    await s.connect()
    return s, (await s.start_case("runway", "Stuck")).id


def unsafe(svc: DispatchService, case_id: str) -> dict[str, list[str]]:
    [task] = svc.case_detail(case_id)["tasks"]
    return {o: [x["alarm"] for x in xs] for o, xs in (task["unsafe"] or {}).items()}


async def alarm(svc: DispatchService, what: str, i: str, record: str = "gas", site: str = "airport") -> None:
    data = {"alert_id": i, "record": record}
    env = Envelope(kind=f"sigint.alert.{what}", source=Source(service="sigint", site=site), entities=["ent_1"], data=data)
    bus: Any = svc.bus
    await bus.deliver(env)


async def test_an_option_is_unsafe_while_its_alarm_is_on_in_any_case_of_the_site() -> None:
    svc, case = await runway()
    assert unsafe(svc, case) == {}
    await alarm(svc, "opened", "g-1")
    await alarm(svc, "opened", "f-1", "fog")
    assert unsafe(svc, case) == {TOW: ["gas"], REPAIR: ["gas", "fog"]}
    [task] = svc.case_detail(case)["tasks"]
    [other] = [c for c in svc.cases() if c.data.get("record") == "gas"]
    says = {"alarm": "gas", "title": "gas is on", "why": "An engine can set gas off", "case_id": other.id}
    assert task["unsafe"][TOW] == [says]
    await alarm(svc, "closed", "g-1")
    assert unsafe(svc, case) == {REPAIR: ["fog"]}


async def test_another_sites_alarm_makes_nothing_unsafe() -> None:
    svc, case = await runway()
    await alarm(svc, "opened", "g-1", site="harbor")
    assert unsafe(svc, case) == {}


async def test_an_alarm_whose_case_was_closed_or_shelved_still_counts_and_a_declined_one_doesnt() -> None:
    svc, case = await runway()
    await alarm(svc, "opened", "g-1")
    [gas] = [c for c in svc.cases() if c.data.get("record") == "gas"]
    await svc.update_case(gas.id, "ivy", close="done")
    assert unsafe(svc, case) == {TOW: ["gas"], REPAIR: ["gas"]}
    await alarm(svc, "closed", "g-1")
    assert unsafe(svc, case) == {}
    await svc.shelf.shelve("gas", "ivy", until=now() + timedelta(hours=1), reason="Testing the detector")
    await alarm(svc, "opened", "g-2")
    assert unsafe(svc, case) == {TOW: ["gas"], REPAIR: ["gas"]}
    await alarm(svc, "closed", "g-2")
    assert unsafe(svc, case) == {}
    await alarm(svc, "opened", "f-1", "fog")
    [fog] = [c for c in svc.cases() if c.data.get("record") == "fog"]
    await svc.decline(fog.id, "ivy", "A dirty lens")
    assert unsafe(svc, case) == {}


async def test_an_alarm_that_waits_to_settle_counts() -> None:
    svc, case = await runway()
    env = Envelope(kind="sigint.alert.opened", source=Source(service="sigint", site="airport"), entities=["ent_1"],
                   data={"alert_id": "g-1", "record": "gas", "summary": "Gas at the pump"})  # fmt: skip
    svc.settling.keep("alarms", "g-1", now() + timedelta(minutes=30), env)
    assert unsafe(svc, case) == {TOW: ["gas"], REPAIR: ["gas"]}


async def test_an_unsafe_option_is_taken_only_with_a_reason() -> None:
    svc, case = await runway()
    [task] = svc.case_detail(case)["tasks"]
    await alarm(svc, "opened", "g-1")
    with pytest.raises(WorkError, match="say why: it isn't safe now. gas is on: An engine can set gas off"):
        await svc.complete(task["id"], "ivy", decision=DecisionMade(decided=TOW))
    with pytest.raises(WorkError, match="isn't safe now"):
        await svc.decide(case, "ivy", DecisionMade(decided=TOW))
    await svc.complete(task["id"], "ivy", decision=DecisionMade(decided=TOW, why="I measured by hand, and there is none"))
    assert svc.case_detail(case)["decisions"][0]["decided"] == TOW


async def test_a_hub_hears_that_an_option_became_unsafe(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, case = await runway()
    touched: list[str] = []
    monkeypatch.setattr(svc, "touch", touched.append)
    await alarm(svc, "opened", "g-1")
    assert touched == [case]
    await alarm(svc, "closed", "g-1")
    assert touched == [case, case]
