"""Who has said that they are out at a place, and who is late to check in (areed145/relay#577)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database, iso, now
from dispatch.errors import WorkError
from dispatch.models import CaseState
from dispatch.service import DispatchService
from dispatch.setups import Setup
from dispatch.visits import Visit

from .test_areas import Field, at
from .test_recipients import ALARMS, deliver

HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
KEEPS = {"process": "missed", "every": "1h", "grace": "10m", "hierarchy": "routes"}
NODE: dict[str, Any] = {
    "site": "hub",
    "store": "memory",
    "processes": {
        "alarm": {"close_on": ["cleared"], "steps": [{"name": "respond", "role": "operator"}]},
        "missed": {"close_on": ["cleared"], "steps": [{"name": "reach", "title": "Reach them", "role": "pumper"}]},
    },
    "triggers": [ALARMS | {"triage": False}],
    "roles": {"sol": ["pumper"], "omar": ["operator"], "fay": ["foreman"]},
    "paging": {
        "batch": "0s",
        "settle": "0s",
        "escalation": {"pumper": [{"to": "pumper"}, {"to": "foreman", "after": "5m"}], "operator": [{"to": "operator"}]},
    },
    "lattice": {"url": "http://lattice", "namespace": "field"},
    "visits": KEEPS,
}


async def field(db: Database | None = None, **kw: Any) -> tuple[DispatchService, Field]:
    """A field whose compressor station has two units and a gas detector, and a pad."""
    svc = DispatchService(Config.model_validate(NODE | kw), db or Database("memory"), MemoryBus("dispatch", "hub"))
    lattice = Field(svc, station="lt-field", gas="lt-station", unit="lt-station", pad="lt-field", well="lt-pad")
    await svc.connect()
    return svc, lattice


async def out(svc: DispatchService, person: str = "sol", place: str = "lt-station", **kw: Any) -> Visit:
    return await svc.visits.start(kw.pop("by", person), place, person=person, until=kw.pop("until", now() + 4 * HOUR), **kw)


async def rung(svc: DispatchService) -> list[tuple[str, tuple[str, ...]]]:
    """Every page that went out: its title and whom it rang."""
    svc.page()
    await svc.outbox.flush()
    bus: Any = svc.bus
    return [(e.data["title"], tuple(e.data["to"])) for e in bus.published if e.kind == "work.page.requested"]


async def test_a_missed_check_in_pages_someone_who_can_answer() -> None:
    """Sol is the pumper on call, and is the one who is missing: the foreman hears at once."""
    svc, _ = await field()
    v = await out(svc)
    assert await svc.visits.sweep(now() + 59 * MINUTE) == [] and await rung(svc) == []
    assert await svc.visits.sweep(now() + 61 * MINUTE) == []
    assert await rung(svc) == [("Check in from LT-STATION", ("sol",))]
    assert await svc.visits.sweep(now() + 62 * MINUTE) == [] and len(await rung(svc)) == 1  # reminded once
    [case_id] = await svc.visits.sweep(now() + 71 * MINUTE)
    case = svc.case(case_id)
    assert (case.title, case.entities, case.priority) == ("sol hasn't checked in from LT-STATION", ["lt-station"], "urgent")
    assert (await rung(svc))[1:] == [("sol hasn't checked in from LT-STATION", ("fay",))]
    assert await svc.visits.sweep(now() + 90 * MINUTE) == [] and svc.visits.find()[0].case_id == case_id
    assert svc.visits.find()[0].id == v.id


async def test_a_check_in_in_time_pages_nobody() -> None:
    svc, _ = await field()
    v = await out(svc)
    svc.db.execute("UPDATE dispatch_visits SET due = ?", (iso(now() - MINUTE),))
    assert (await svc.visits.check_in(v.id, "sol")).due > now() + 59 * MINUTE
    assert await svc.visits.sweep() == [] and await rung(svc) == [] and svc.cases() == []


@pytest.mark.parametrize("how", ["check in", "leave", "move"])
async def test_hearing_from_them_late_clears_the_case(how: str) -> None:
    svc, _ = await field()
    v = await out(svc)
    [case_id] = await svc.visits.sweep(now() + 2 * HOUR)
    if how == "check in":
        after = await svc.visits.check_in(v.id, "omar")  # over the radio
        assert (after.heard_by, after.case_id, after.late) == ("omar", None, False)
    elif how == "leave":
        assert (await svc.visits.end(v.id, "sol")).why == "out"
    else:
        await out(svc, place="lt-pad")
        assert [x.place for x in svc.visits.find()] == ["lt-pad"]
    assert (svc.case(case_id).state, svc.case(case_id).outcome) == (CaseState.CLOSED, "cleared")


async def test_each_missed_check_in_has_a_case_of_its_own() -> None:
    """One whose process doesn't close by itself is still open when they go quiet again, and that is news."""
    missed = {"steps": NODE["processes"]["missed"]["steps"]}
    svc, _ = await field(processes=NODE["processes"] | {"missed": missed})
    v = await out(svc)
    [first] = await svc.visits.sweep(now() + 2 * HOUR)
    await svc.visits.check_in(v.id, "sol")
    assert svc.case(first).state is CaseState.OPEN
    [second] = await svc.visits.sweep(now() + 2 * HOUR)
    assert second != first


async def test_nobody_is_forgotten_when_their_case_is_closed() -> None:
    svc, _ = await field()
    await out(svc)
    [first] = await svc.visits.sweep(now() + 2 * HOUR)
    left = svc.case_detail(first)["still_on"]
    assert left["again_after_s"] == 70 * 60 and not left["may_stay_closed"]
    await svc.update_case(first, "fay", close="a mistake")
    assert await svc.visits.sweep(now() + 2 * HOUR) == []  # asked for again, a round after it closed
    assert now() + 59 * MINUTE < svc.visits.find()[0].due < now() + 61 * MINUTE
    [second] = await svc.visits.sweep(now() + 72 * MINUTE)
    assert second != first


async def test_the_last_check_in_is_when_they_said_they_would_be_out() -> None:
    svc, _ = await field()
    end = now() + 20 * MINUTE
    v = await out(svc, until=end)
    assert abs(v.due - end) < timedelta(seconds=1)
    svc.db.execute("UPDATE dispatch_visits SET until = ?, due = ?", (iso(now() - MINUTE), iso(now() - MINUTE)))
    late = await svc.visits.check_in(v.id, "sol")  # still there: another round
    assert late.until == late.due > now() + 59 * MINUTE


async def test_a_case_lists_who_is_where_it_is() -> None:
    svc, _ = await field(roles=NODE["roles"] | {"sam": ["pumper"], "sue": ["pumper"], "lee": ["pumper"]})
    await out(svc, "sol", "lt-unit")  # beside the detector, in the same station
    await out(svc, "sue", "lt-station")
    await out(svc, "sam", "lt-well")
    await out(svc, "lee", "lt-field")  # somewhere in the field, so perhaps there
    await deliver(svc, at("lt-gas"))
    [case] = svc.cases()
    seen = await svc.visits.at_case(case.id)
    assert {(v.person, v.near) for v in seen.visits} == {("sol", "LT-STATION"), ("sue", "LT-STATION"), ("lee", "LT-FIELD")}
    assert seen.kept and seen.unsure is None and {v.because for v in seen.visits} == {"there"}


async def test_a_case_lists_who_is_at_what_it_affects() -> None:
    """Lightning is at the weather station, and the crew is on the ramp."""
    svc, _ = await field()
    await out(svc, place="lt-pad")
    case = await svc.start_case("alarm", "Lightning", entities=["lt-gas"], data={"_impact": [{"id": "lt-pad", "name": "Pad"}]})
    [v] = (await svc.visits.at_case(case.id)).visits
    assert (v.person, v.because, v.near) == ("sol", "affected", "LT-PAD")


async def test_an_empty_list_says_when_it_may_be_wrong() -> None:
    svc, lattice = await field()
    await out(svc)
    await deliver(svc, at("lt-gas"), at("lt-station", "a-2", record="other"))
    cases = {c.entities[0]: c.id for c in svc.cases()}
    lattice.down = True
    seen = await svc.visits.at_case(cases["lt-gas"])
    assert seen.visits == [] and seen.unsure == "Lattice didn't say where everything is"
    seen = await svc.visits.at_case(cases["lt-station"])  # the very place they gave
    assert [v.person for v in seen.visits] == ["sol"] and seen.unsure


async def test_somebody_can_go_out_while_lattice_is_down() -> None:
    svc, lattice = await field()
    lattice.down = True
    await out(svc)
    lattice.down = False
    await deliver(svc, at("lt-gas"))
    assert [v.person for v in (await svc.visits.at_case(svc.cases()[0].id)).visits] == ["sol"]


async def test_what_is_refused() -> None:
    svc, _ = await field()
    with pytest.raises(LookupError, match="no place"):
        await out(svc, place="nowhere")
    with pytest.raises(LookupError, match="no person"):
        await out(svc, "soll")
    for wrong, why in (
        ({"every": "2h"}, "longer than 1h"),
        ({"every": "soon"}, "duration|soon"),
        ({"until": now() - HOUR}, "future"),
        ({"until": now() + timedelta(days=365)}, "14 days"),
        ({"by": "agent:seer"}, "a person's to say"),
        ({"site": "lake"}, "keeps no visits"),
    ):
        with pytest.raises(WorkError, match=why):
            await out(svc, **wrong)
    v = await out(svc, "acme welder", by="omar", every="30m")  # a contractor, whom nothing here names
    assert abs(v.due - now() - 30 * MINUTE) < timedelta(seconds=5)
    await svc.visits.sweep(now() + 31 * MINUTE)
    assert await rung(svc) == []  # with no phone here to remind
    with pytest.raises(WorkError, match="a person's to say"):
        await svc.visits.check_in(v.id, "agent:seer")
    await svc.visits.end(v.id, "omar")
    with pytest.raises(WorkError, match="over already"):
        await svc.visits.check_in(v.id, "omar")


async def test_a_node_without_it_keeps_no_visits() -> None:
    svc, _ = await field(visits=None)
    with pytest.raises(WorkError, match="keeps no visits"):
        await out(svc)
    case = await svc.start_case("alarm", "Gas", entities=["lt-gas"])
    assert not (await svc.visits.at_case(case.id)).kept and svc.visits.sites() == []


async def test_an_exercise_keeps_its_own() -> None:
    """The house keeps none, and what a made-up crew says is marked and rings nobody real."""
    svc, _ = await field(site="lake", visits=None, lattice={"url": "http://lattice", "namespace": "home"}, triggers=[])
    crew = {
        "namespace": "field", "exercise": True, "roles": {"nora": ["field-pumper"], "omar2": ["field-operator"]},
        "processes": {"field-missed": {"close_on": ["cleared"], "steps": [{"name": "reach", "role": "field-operator"}]}},
        "paging": {"escalation": {"field-operator": [{"to": "field-operator"}]}},
        "visits": KEEPS | {"process": "field-missed"},
    }  # fmt: skip
    await svc.set_up("northfield", Setup.model_validate(crew), "sol")
    v = await out(svc, "nora")
    assert v.exercise and (await field())[0].visits.find() == []
    assert (v.site, [x.id for x in svc.visits.find(project="field")], svc.visits.find(project="home")) == (
        "northfield",
        [v.id],
        [],
    )
    with pytest.raises(WorkError, match="nora still out at northfield"):
        await svc.take_down("northfield", "sol")
    with pytest.raises(WorkError, match="nora still out at northfield"):
        await svc.set_up("northfield", Setup.model_validate({**crew, "visits": None}), "sol")
    await svc.visits.sweep(now() + 61 * MINUTE)
    await svc.visits.sweep(now() + 71 * MINUTE)
    await rung(svc)
    bus: Any = svc.bus
    pages = [e.data for e in bus.published if e.kind == "work.page.requested"]
    assert [(p["exercise"], p["quiet"], p["to"], p["about"]) for p in pages] == [
        (True, True, ["nora"], "visit"),
        (True, True, ["omar2"], "case"),
    ]
    await svc.visits.end(v.id, "nora")
    await svc.take_down("northfield", "sol")


async def test_a_made_up_crew_puts_nobody_real_on_its_list_and_nobody_on_a_real_one() -> None:
    """A reminder about a made-up place would ring a real phone, and a made-up word says nothing about a real one."""
    svc, _ = await field()
    crew = {
        "namespace": "toy", "exercise": True, "roles": {"nora": ["toy-pumper"], "ned": ["toy-pumper"]}, "taking_part": ["fay"],
        "visits": {"process": "queue_item"},
    }  # fmt: skip
    await svc.set_up("toyfield", Setup.model_validate(crew), "sol")
    real = await out(svc, "sol", site="hub")
    for person in ("sol", "SOL", "fay"):
        with pytest.raises(WorkError, match="is real, and toyfield is an exercise"):
            await out(svc, person, by="nora", site="toyfield")
    assert [v.id for v in svc.visits.find()] == [real.id]
    await svc.visits.end((await out(svc, "ned", by="nora", site="toyfield")).id, "nora")
    await svc.visits.end((await out(svc, "a made-up welder", by="nora", site="toyfield")).id, "nora")
    assert (await out(svc, "fay", site="toyfield")).exercise  # who tries it out says so themselves
    for person in ("nora", "sol"):
        with pytest.raises(WorkError, match="made up for the exercise"):
            await out(svc, person, by="nora", site="hub")
    with pytest.raises(WorkError, match="made up for the exercise"):
        await out(svc, "nora", by="sol", site="hub")
    for act in (svc.visits.check_in, svc.visits.end):
        with pytest.raises(WorkError, match="made up for the exercise"):
            await act(real.id, "nora")
    [case_id] = [c for c in await svc.visits.sweep(now() + 71 * MINUTE) if svc.case(c).data["person"] == "sol"]
    assert (await svc.visits.at_case(case_id)).visits[0].person == "sol"


async def test_a_process_that_is_not_there_is_refused() -> None:
    with pytest.raises(ValueError, match="which isn't here"):
        await field(visits=KEEPS | {"process": "nothing"})
    svc, _ = await field()
    with pytest.raises(WorkError, match="which isn't here"):
        await svc.set_up("lake", Setup.model_validate({"visits": {"process": "nothing"}}), "sol")


async def test_where_somebody_was_is_forgotten() -> None:
    svc, _ = await field()
    v = await out(svc)
    await svc.visits.end(v.id, "sol")
    await svc.outbox.flush()
    await svc.visits.sweep(now() + timedelta(days=29))
    assert [x.why for x in svc.visits.find(ended=True)] == ["out"]
    await svc.visits.sweep(now() + timedelta(days=31))
    assert svc.visits.find(ended=True) == [] and svc.outbox.history(v.id) == []


async def test_a_restart_forgets_nobody() -> None:
    db = Database("memory")
    svc, _ = await field(db)
    await out(svc)
    again, _ = await field(db)
    assert len(await again.visits.sweep(now() + 2 * HOUR)) == 1


async def test_over_http() -> None:
    svc, _ = await field()
    with TestClient(create_app(svc.cfg, svc, start=False)) as http:
        end = iso(now() + 2 * HOUR)
        r = http.post("/visits", json={"by": "sol", "place": "lt-station", "until": end, "note": "Oil change"})
        assert r.status_code == 201 and r.json()["place_name"] == "LT-STATION"
        i = r.json()["id"]
        assert [v["id"] for v in http.get("/visits").json()] == [i]
        assert http.get("/visits/sites").json() == [{"site": "hub", "every": "1h", "grace": "10m", "exercise": False}]
        case = http.post("/cases", json={"process": "alarm", "title": "Gas", "entities": ["lt-gas"]}).json()
        got = http.get(f"/cases/{case['id']}/visits").json()
        assert [v["person"] for v in got["visits"]] == ["sol"] and got["kept"]
        assert http.post(f"/visits/{i}/check-in", json={"by": "sol"}).json()["heard_by"] == "sol"
        assert http.post(f"/visits/{i}/end", json={"by": "sol"}).json()["why"] == "out"
        assert http.post(f"/visits/{i}/end", json={"by": "sol"}).status_code == 409
        assert http.post("/visits/none/check-in", json={"by": "sol"}).status_code == 404
        assert http.get("/visits").json() == [] and len(http.get("/visits?ended=true").json()) == 1


async def test_a_setup_that_shares_a_process_stays() -> None:
    svc, _ = await field()
    a = Setup.model_validate({"processes": {"shared": NODE["processes"]["missed"]}})
    await svc.set_up("a", a, "sol")
    await svc.set_up("b", Setup.model_validate({"visits": {"process": "shared"}}), "sol")
    await svc.set_up("a", a, "sol")
    assert svc.left_out == {} and "b" in svc.visits.rules
    with pytest.raises(WorkError, match="which isn't here"):
        await svc.take_down("a", "sol")


ALONE = {"steps": [{"name": "reach", "person": "sol"}]}
AGENT = {"steps": [{"name": "brief", "agent": "seer"}, {"name": "reach", "role": "pumper"}]}
NOBODY = {"steps": [{"name": "reach", "role": "night-watch"}]}


@pytest.mark.parametrize("missed", [ALONE, AGENT, NOBODY, None])
async def test_somebody_is_always_paged(missed: dict[str, Any] | None) -> None:
    """Whatever the process says, or when it is only the built-in one that pages nobody."""
    more = {"processes": NODE["processes"] | {"missed": missed}} if missed else {"visits": KEEPS | {"process": "queue_item"}}
    svc, _ = await field(**more)
    await out(svc)
    await svc.visits.sweep(now() + 2 * HOUR)
    assert [to for title, to in await rung(svc) if "hasn't checked in" in title and "sol" not in to] != []


async def test_a_site_that_lost_its_rule_still_pages() -> None:
    db = Database("memory")
    svc, _ = await field(db)
    await out(svc)
    svc, _ = await field(db, visits=None)
    assert "keeps no visits any more" in svc.health()["detail"]
    await svc.visits.sweep(now() + 2 * HOUR)
    assert [to for _, to in await rung(svc)] == [("fay",)]


async def test_a_drill_ends_no_real_visit() -> None:
    svc, _ = await field(lattice={"url": "http://lattice", "namespace": "home"})
    drill = {"namespace": "field", "exercise": True, "visits": {"process": "queue_item", "hierarchy": "routes"}}
    await svc.set_up("drill", Setup.model_validate(drill), "sol")
    lattice: Any = svc.lattice
    lattice.link.url = None  # it only answers for the field
    await out(svc, site="hub")
    await out(svc, site="drill")
    assert {v.site for v in svc.visits.find()} == {"hub", "drill"}


async def test_an_answer_admits_what_it_does_not_know() -> None:
    svc, lattice = await field()
    await out(svc, place="lt-pad")
    lattice.up["lt-loose"] = []

    async def seen(*about: str, **data: Any) -> Any:
        case = await svc.start_case("alarm", "Gas", entities=list(about), data=data)
        return await svc.visits.at_case(case.id)

    assert "names no thing" in (await seen()).unsure
    assert "where lt-gone is" in (await seen("lt-gone")).unsure
    assert "where lt-loose is" in (await seen("lt-loose")).unsure
    assert (await seen("lt-field")).unsure is None  # the top, which has nothing above it
    assert [v.because for v in (await seen("lt-gas", _impact=[{"id": "lt-well"}])).visits] == ["affected"]
    lattice.up["lt-pad"] = ["lt-station"]  # it was moved since they went
    assert [v.because for v in (await seen("lt-gas")).visits] == ["there"]


async def test_a_missing_person_is_late_until_they_are_heard_from() -> None:
    svc, _ = await field()
    v = await out(svc)
    [case] = await svc.visits.sweep(now() + 2 * HOUR)
    with pytest.raises(WorkError, match="can't be put off"):
        await svc.shelf.defer(case, "fay", due=now() + 48 * HOUR, reason="Later")
    await svc.update_case(case, "fay", close="a mistake")
    await svc.visits.sweep(now() + 2 * HOUR)
    [missing] = svc.visits.find()
    assert missing.late and missing.missed == v.due and missing.due > now()
    assert not (await svc.visits.check_in(v.id, "sol")).late


async def test_a_setup_for_the_nodes_own_site_can_change_while_somebody_is_out() -> None:
    svc, _ = await field()
    await out(svc)
    await svc.set_up("hub", Setup.model_validate({"roles": {"gus": ["pumper"]}}), "sol")
    await svc.take_down("hub", "sol")


async def test_a_name_is_who_dispatch_knows_by_it() -> None:
    svc, _ = await field()
    v = await out(svc, "SOL", by="omar")
    assert v.person == "sol" and v.can_be_reminded
    assert not (await out(svc, "welder", by="omar")).can_be_reminded
    with pytest.raises(WorkError, match="tell the two apart"):
        await out(svc, "welder", by="fay", place="lt-pad")


async def test_no_reminder_goes_out_after_the_check_in() -> None:
    svc, _ = await field()
    v = await out(svc)
    await svc.visits.sweep(now() + 61 * MINUTE)
    await svc.visits.check_in(v.id, "sol")
    assert await rung(svc) == []
