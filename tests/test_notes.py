"""Notes and reminders, on a case or on the shift (areed145/relay#580)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from textual.widgets import Input

from dispatch.app import create_app
from dispatch.db import now
from dispatch.errors import WorkError
from dispatch.notes import NotesConfig, when
from dispatch.service import DispatchService
from dispatch.tui import Ask, DispatchConsole, Server

from .test_recipients import deliver, pages, went_off
from .test_shelf import kinds, node
from .test_sites import pair
from .test_tui import pick, settle, shown

MIN = timedelta(minutes=1)


async def case_of(svc: DispatchService) -> str:
    await deliver(svc, went_off())
    [case] = svc.cases()
    return case.id


async def rang(svc: DispatchService, at: datetime) -> list[dict[str, Any]]:
    """The reminders that went out by then."""
    svc.sweep(at)
    svc.page(at)
    return [p for p in await pages(svc) if p.get("note_id")]


@pytest.mark.parametrize(
    ("said", "then"),
    [
        ("20m", "2026-12-28T20:50:00+00:00"),
        ("15:00", "2026-12-28T21:00:00+00:00"),  # half an hour from now on the clock at the site
        ("14:30", "2026-12-29T20:30:00+00:00"),  # that is now, so tomorrow
        ("tomorrow", "2026-12-29T15:00:00+00:00"),
        ("Friday", "2027-01-01T15:00:00+00:00"),  # at nine
        ("fri 14:00", "2027-01-01T20:00:00+00:00"),
        ("Monday 14:00", "2027-01-04T20:00:00+00:00"),  # today, half an hour ago
        ("2026-12-30T08:00", "2026-12-30T14:00:00+00:00"),
        ("2026-12-30", "2026-12-30T15:00:00+00:00"),  # at nine, as nobody means midnight
        ("2026-12-30T08:00:00Z", "2026-12-30T08:00:00+00:00"),
    ],
)
def test_when_to_remind(said: str, then: str) -> None:
    at = datetime(2026, 12, 28, 20, 30, tzinfo=UTC)
    assert when(said, at, ZoneInfo("America/Chicago")) == datetime.fromisoformat(then)


@pytest.mark.parametrize("said", ["at three", "25:00", "0m", "Friday at three", "2026-12-28T08:00:00Z", "91d"])
def test_what_is_no_time_to_remind(said: str) -> None:
    with pytest.raises(WorkError, match="remind"):
        when(said, datetime(2026, 12, 28, 20, 30, tzinfo=UTC), ZoneInfo("America/Chicago"))


@pytest.mark.parametrize(
    ("said", "then"),
    [
        ("12h", "2026-12-29T13:00:00+00:00"),  # half past two in the morning, so at seven
        ("8h", "2026-12-29T13:00:00+00:00"),  # half past ten in the evening
        ("7h", "2026-12-29T03:30:00+00:00"),  # half past nine in the evening
        ("3:00", "2026-12-29T09:00:00+00:00"),  # chosen
        ("2026-12-29T03:00", "2026-12-29T09:00:00+00:00"),
        ("tomorrow", "2026-12-29T15:00:00+00:00"),
    ],
)
def test_a_reminder_waits_for_the_morning_unless_its_time_was_chosen(said: str, then: str) -> None:
    at, tz = datetime(2026, 12, 28, 20, 30, tzinfo=UTC), ZoneInfo("America/Chicago")
    assert when(said, at, tz, NotesConfig(night="22:00-07:00")) == datetime.fromisoformat(then)


@pytest.mark.parametrize("said", ["tomorrow", "2026-12-29"])
def test_a_day_without_a_time_waits_for_a_late_morning(said: str) -> None:
    at, tz = datetime(2026, 12, 28, 20, 30, tzinfo=UTC), ZoneInfo("America/Chicago")
    assert when(said, at, tz, NotesConfig(night="22:00-10:00")) == datetime(2026, 12, 29, 16, tzinfo=UTC)


def test_the_longest_while_may_end_in_the_morning_after() -> None:
    at, tz = datetime(2026, 12, 29, 8, 0, tzinfo=UTC), ZoneInfo("America/Chicago")
    assert when("90d", at, tz, NotesConfig(night="22:00-07:00")).astimezone(tz).hour == 7


def test_a_short_while_at_night_is_meant() -> None:
    at, tz = datetime(2026, 12, 29, 8, 0, tzinfo=UTC), ZoneInfo("America/Chicago")
    assert when("20m", at, tz, NotesConfig(night="22:00-07:00")) == at + 20 * MIN


@pytest.mark.parametrize(
    ("night", "clock", "then"),
    [
        ("22:00-07:00", "06:59", "07:00"),
        ("22:00-07:00", "07:00", "07:00"),
        ("0:00-6:30", "00:00", "06:30"),
        (None, "03:00", "03:00"),
    ],
)
def test_when_the_night_is_over(night: str | None, clock: str, then: str) -> None:
    tz = ZoneInfo("America/Chicago")
    at = datetime.fromisoformat(f"2026-12-29T{clock}").replace(tzinfo=tz)
    assert NotesConfig(night=night).morning(at, tz) == datetime.fromisoformat(f"2026-12-29T{then}").replace(tzinfo=tz)


@pytest.mark.parametrize("night", ["22:00", "22:00-", "ten to seven", "22:00-22:00", "22:00-25:00"])
def test_what_is_no_night(night: str) -> None:
    with pytest.raises(ValueError, match="two times of day"):
        NotesConfig(night=night)


async def test_a_reminder_that_is_late_waits_for_the_morning_too() -> None:
    svc = await node(notes={"night": "22:00-07:00"}, on_call={"timezone": "America/Chicago"})
    tz = ZoneInfo("America/Chicago")
    day = (now().astimezone(tz) + timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
    await svc.notes.write("adam", "Close the gate", remind=day.replace(hour=3).isoformat())
    await svc.notes.write("adam", "Call the plumber", remind=day.replace(hour=1).isoformat())
    [chosen] = await rang(svc, day.replace(hour=3))  # Dispatch was down at one
    assert chosen["title"] == "Reminder: Close the gate"
    assert len(await rang(svc, day.replace(hour=6))) == 1
    assert len(await rang(svc, day.replace(hour=7))) == 2


async def test_a_note_on_a_case_reminds_its_writer_once() -> None:
    svc = await node()
    case = await case_of(svc)
    note = await svc.notes.write("adam", " Unit B sounds rough, look again ", remind="20m", case_id=case)
    [on_case] = svc.case_detail(case)["notes"]
    assert (on_case["text"], on_case["by"], on_case["holder"]) == ("Unit B sounds rough, look again", "adam", "adam")
    assert await rang(svc, now() + 19 * MIN) == []
    [page] = await rang(svc, now() + 21 * MIN)
    assert (page["to"], page["title"]) == (["adam"], "Reminder: Unit B sounds rough, look again")
    assert (page["about"], page["case_id"], page["note_id"]) == ("case", case, note.id)
    assert "Front door open {10 min}. You wrote it at" in page["message"]
    assert len(await rang(svc, now() + 60 * MIN)) == 1 and svc.notes.get(note.id).reminded
    assert [e["note_id"] for e in await kinds(svc, "work.note.reminded")] == [note.id]
    await svc.notes.remind(note.id, "adam", "2h")
    assert len(await rang(svc, now() + 121 * MIN)) == 2


async def test_a_reminder_goes_to_whoever_took_the_shift_over() -> None:
    svc = await node()
    case = await case_of(svc)
    on_case = await svc.notes.write("adam", "Unit B sounds rough", remind="20m", case_id=case)
    shift = await svc.notes.write("adam", "The water is off until the plumber leaves", remind="30m")
    done = await svc.notes.write("adam", "The airline called about gate 4")
    await svc.notes.finish(done.id, "sam")
    draft = await svc.handovers.draft("adam")
    assert [(n["text"], n["case_title"]) for n in draft["notes"]] == [
        ("Unit B sounds rough", "Front door open {10 min}"),
        ("The water is off until the plumber leaves", None),
    ]
    offer = await svc.handovers.offer("adam", person="sam")
    assert "2 notes" in offer.size()
    later = await svc.notes.write("adam", "Tell them this too", remind="25m")
    assert svc.notes.get(shift.id).holder == "adam"  # until it is accepted
    await svc.handovers.accept(offer.id, "sam")
    assert [svc.notes.get(n.id).holder for n in (on_case, shift, later, done)] == ["sam", "sam", "sam", "adam"]
    pages_ = {p["note_id"]: p for p in await rang(svc, now() + 31 * MIN)}
    assert {i: p["to"] for i, p in pages_.items()} == {on_case.id: ["sam"], shift.id: ["sam"], later.id: ["sam"]}
    assert pages_[shift.id]["about"] == "note" and "adam wrote it at" in pages_[shift.id]["message"]
    assert [n.id for n in svc.notes.held("sam")] == [on_case.id, shift.id, later.id]
    [event] = await kinds(svc, "work.handover.accepted")
    assert event["notes"] == [on_case.id, shift.id, later.id]


async def test_a_note_is_over_with_its_case_unless_it_still_reminds() -> None:
    svc = await node()
    case = await case_of(svc)
    await svc.notes.write("adam", "Loose hinge", case_id=case)
    waits = await svc.notes.write("adam", "See if it holds", remind="2h", case_id=case)
    await svc.update_case(case, "adam", close="done")
    assert [n.id for n in svc.notes.find("adam")] == [waits.id] and len(svc.notes.find("adam", ended=True)) == 2
    assert len(svc.case_detail(case)["notes"]) == 2
    assert len(await rang(svc, now() + 121 * MIN)) == 1 and svc.notes.find("adam") == []


async def test_a_merged_cases_notes_go_with_it() -> None:
    svc = await node(triggers=[(await node()).cfg.triggers[0] | {"triage": True}])
    await deliver(svc, went_off("a-1"), went_off("a-2"))
    one, two = (c.id for c in svc.cases())
    await svc.notes.write("adam", "Loose hinge", case_id=one)
    await svc.merge(one, two, "adam")
    assert [n["text"] for n in svc.case_detail(two)["notes"]] == ["Loose hinge"]


async def test_what_is_refused() -> None:
    svc = await node()
    note = await svc.notes.write("adam", "x")
    for by, text, error in (("agent:seer", "x", WorkError), ("nobody", "x", LookupError), ("adam", " ", WorkError)):
        with pytest.raises(error):
            await svc.notes.write(by, text)
    with pytest.raises(LookupError):
        await svc.notes.write("adam", "x", case_id="case_none")
    await svc.notes.finish(note.id, "sam")
    with pytest.raises(WorkError, match="sam said that this note is done"):
        await svc.notes.remind(note.id, "adam", "20m")


async def test_somebody_made_up_for_an_exercise_leaves_what_is_real_alone() -> None:
    svc = await node()
    svc.exercise_of = lambda person: "field" if person == "sam" else None  # type: ignore[method-assign]
    note = await svc.notes.write("adam", "x")
    with pytest.raises(WorkError, match="made up"):
        await svc.notes.finish(note.id, "sam")


async def test_over_http() -> None:
    svc = await node()
    case = await case_of(svc)
    with TestClient(create_app(svc.cfg, svc, start=False)) as http:
        made = http.post("/notes", json={"by": "adam", "text": "Water is off", "remind": "20m"})
        assert made.status_code == 201 and made.json()["remind"]
        assert http.post(f"/cases/{case}/notes", json={"by": "adam", "text": "Loose hinge"}).json()["case_id"] == case
        assert [n["text"] for n in http.get("/notes?for=adam").json()] == ["Loose hinge", "Water is off"]
        assert http.post("/notes", json={"by": "adam", "text": "x", "remind": "soon"}).status_code == 409
        note = made.json()["id"]
        assert http.post(f"/notes/{note}/remind", json={"by": "sam", "remind": None}).json()["holder"] == "sam"
        assert http.post(f"/notes/{note}/done", json={"person": "sam"}).json()["done_by"] == "sam"
        assert [n["text"] for n in http.get("/notes").json()] == ["Loose hinge"]


async def test_the_console_has_one_key_for_them() -> None:
    svc = await node()
    case = await case_of(svc)
    server = Server("http://dispatch", None, httpx.ASGITransport(app=create_app(svc.cfg, svc, start=False)))
    app = DispatchConsole(server, person="adam", splash=False, tab="cases")

    async def write(text: str, remind: str = "") -> None:
        await p.press("full_stop")
        await settle(app, p)
        assert isinstance(app.screen, Ask)
        app.screen.query_one("#field-0", Input).value = text
        app.screen.query_one("#field-1", Input).value = remind
        await p.press("enter")
        await settle(app, p)

    async with app.run_test(size=(120, 60)) as p:
        await settle(app, p)
        await pick(app, p, "cases", case)
        await write("Loose hinge", "20m")
        await p.press("r")
        await settle(app, p)
        assert "Loose hinge" in shown(app, "#cases-detail") and "reminds adam at" in shown(app, "#cases-detail")
        await p.press("1")
        await settle(app, p)
        await write("The water is off")
    shift, on_case = svc.notes.find("adam")
    assert (on_case.text, on_case.case_id, bool(on_case.remind)) == ("Loose hinge", case, True)
    assert (shift.text, shift.case_id, shift.remind) == ("The water is off", None, None)


async def test_a_note_from_the_hub_is_kept_at_the_cases_site() -> None:
    async with pair() as p:
        await p.alert()
        [case] = p.site.cases()
        await p.hub.sites.refresh("hewie")
        r = await p.api.post(f"/cases/{case.id}/notes", json={"by": "adam", "text": "Loose hinge", "remind": "20m"})
        assert r.status_code == 201 and [n.text for n in p.site.notes.find("adam")] == ["Loose hinge"], r.text
        await p.hub.sites.refresh("hewie")
        [note] = (await p.api.get("/notes?for=adam")).json()
        assert (await p.api.get(f"/cases/{case.id}")).json()["notes"][0]["id"] == note["id"]
        assert (await p.api.post(f"/notes/{note['id']}/done", json={"person": "adam"})).status_code == 200
        await p.hub.sites.refresh("hewie")
        assert (await p.api.get("/notes")).json() == [] and p.site.notes.get(note["id"]).done


async def test_a_note_on_a_thing_that_has_no_case() -> None:
    svc = await node()
    with TestClient(create_app(svc.cfg, svc, start=False)) as http:
        body = {"by": "adam", "text": "Batteries are ordered", "remind": "Friday"}
        body |= {"entity": "lt-1", "entity_name": "Bedroom sensor"}
        note = http.post("/notes", json=body).json()
        assert (note["entity"], note["entity_name"], note["case_id"]) == ("lt-1", "Bedroom sensor", None)
        http.post("/notes", json={"by": "adam", "text": "Water is off"})
        assert [n["id"] for n in http.get("/notes?entity=lt-1").json()] == [note["id"]]
    [page] = await rang(svc, svc.notes.get(note["id"]).remind or now())
    assert page["message"].startswith("Bedroom sensor. You wrote it") and page["about"] == "note"


async def test_a_case_about_the_thing_shows_it_until_it_is_done() -> None:
    svc = await node()
    case = svc.case(await case_of(svc))
    note = await svc.notes.write("adam", "Batteries are ordered", entity=case.entities[0], entity_name="Freezer")
    await svc.notes.write("adam", "Something else", entity="lt-other")
    assert [n.id for n in svc.notes.of(case)] == [note.id]
    await svc.notes.finish(note.id, "adam")
    assert svc.notes.of(case) == []


async def put_off(svc: DispatchService, days: int = 4, **kw: Any) -> Any:
    about: dict[str, Any] = {"entity": "lt-1", "title": "Bedroom sensor is silent", "reason": "Batteries are ordered"}
    return await svc.shelf.shelve("sensor-silent", "adam", **{"until": now() + timedelta(days=days)} | about | kw)


async def test_an_alarm_that_has_no_case_is_put_off_until_a_day() -> None:
    svc = await node()
    s = await put_off(svc)
    [note] = svc.notes.find(entity="lt-1")
    assert (note.text, note.holder, note.remind, note.shelved_id) == ("Batteries are ordered", "adam", s.until, s.id)
    [page] = await rang(svc, s.until + MIN)
    assert page["title"] == "Reminder: Batteries are ordered" and svc.shelf.shelved() == []


async def test_returned_or_put_off_again_the_old_reminder_is_gone() -> None:
    svc = await node()
    await put_off(svc)
    s = await put_off(svc, 9, reason="They come next week")
    assert [n.text for n in svc.notes.find("adam")] == ["They come next week"]
    await svc.shelf.take_back(s.id, "adam")
    assert svc.notes.find("adam") == []


async def test_who_may_not_put_one_off_for_days() -> None:
    svc = await node(deferral={"longest": "30d", "approve_by": "owner"})
    with pytest.raises(WorkError, match="only whoever is owner"):
        await put_off(svc)
    svc = await node()
    for wrong, why in (({"entity": None}, "at most 24h"), ({"days": 91}, "at most 90d")):
        with pytest.raises(WorkError, match=why):
            await put_off(svc, **wrong)
    case = svc.case(await case_of(svc))
    with pytest.raises(WorkError, match="a case is open about it"):
        await svc.shelf.shelve("front-door", "adam", until=now() + timedelta(days=4), reason="x", entity=case.entities[0])
    assert svc.notes.find("adam") == [] and svc.shelf.shelved() == []


async def test_one_put_off_until_tomorrow_reminds_too() -> None:
    svc = await node()
    await put_off(svc, 0, until=now() + timedelta(hours=23), put_off=True)
    assert [n.text for n in svc.notes.find("adam")] == ["Batteries are ordered"]
    with pytest.raises(WorkError, match="which thing"):
        await put_off(svc, entity=None, put_off=True)


async def test_what_is_noted_after_the_offer_goes_with_the_shift() -> None:
    svc = await node()
    await svc.notes.write("adam", "Water is off")
    h = await svc.handovers.offer("adam", person="sam")
    await svc.notes.write("adam", "One more thing", remind="20m")
    await svc.handovers.accept(h.id, "sam")
    assert [n.text for n in svc.notes.held("sam")] == ["Water is off", "One more thing"] and svc.notes.held("adam") == []
