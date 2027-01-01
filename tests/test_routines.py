"""Work that starts by the clock: when, once, and only where a routine says so (areed145/relay#784)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config, load_config
from dispatch.db import Database, iso, now
from dispatch.errors import WorkError
from dispatch.models import CaseState
from dispatch.paging import site_of
from dispatch.routines import Routine
from dispatch.service import DispatchService
from dispatch.setups import Setup, merge

CHICAGO = ZoneInfo("America/Chicago")
DAY = timedelta(days=1)
ROUND: dict[str, Any] = {"title": "Morning round", "at": "06:00", "queue": "operator"}
NODE: dict[str, Any] = {
    "site": "hub",
    "store": "memory",
    "roles": {"omar": ["operator"]},
    "paging": {"batch": "0s", "settle": "0s", "escalation": {"operator": [{"to": "operator"}]}},
}
FIELD: dict[str, Any] = {"on_call": {"timezone": "America/Chicago"}, "routines": {"round": ROUND}}


def node(db: Database | None = None, **kw: Any) -> DispatchService:
    return DispatchService(Config.model_validate(NODE | kw), db or Database("memory"), MemoryBus("dispatch", "hub"))


def routine(**kw: Any) -> Routine:
    return Routine.model_validate({"title": "x", "at": "06:00"} | kw)


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def since(svc: DispatchService, at: datetime) -> None:
    """Say that every routine has been here since ``at``."""
    svc.db.execute("UPDATE dispatch_routines SET seen = ?", (iso(at),))


# -- when --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("said", "at", "last", "following"),
    [
        ({}, "2027-01-05T12:00", "2027-01-05T12:00", "2027-01-06T12:00"),
        ({}, "2027-01-05T11:59", "2027-01-04T12:00", "2027-01-05T12:00"),
        ({"at": ["18:00", "06:00"]}, "2027-01-05T13:00", "2027-01-05T12:00", "2027-01-06T00:00"),
        ({"days": ["mon"]}, "2027-01-05T12:00", "2027-01-04T12:00", "2027-01-11T12:00"),
        ({"every": "90d", "since": "2027-01-09"}, "2027-01-08T00:00", None, "2027-01-09T12:00"),
        ({"every": "90d", "since": "2027-01-09"}, "2027-05-01T00:00", "2027-04-09T11:00", "2027-07-08T11:00"),
        ({"every": "2w", "since": "2029-01-01"}, "2027-05-01T00:00", None, "2029-01-01T12:00"),
        ({"every": "1mo", "since": "2027-01-31"}, "2027-03-01T00:00", "2027-02-28T12:00", "2027-03-31T11:00"),
        ({"every": "1mo", "since": "2027-01-31"}, "2027-02-10T00:00", "2027-01-31T12:00", "2027-02-28T12:00"),
        ({"every": "1y", "since": "2024-02-29"}, "2027-01-05T00:00", "2026-02-28T12:00", "2027-02-28T12:00"),
        ({"every": "1y", "since": "2030-02-01"}, "2027-01-05T00:00", None, "2030-02-01T12:00"),
        ({"timezone": "America/New_York"}, "2027-01-05T11:30", "2027-01-05T11:00", "2027-01-06T11:00"),
    ],
)
def test_when_it_comes_due_by_the_sites_clock(said: dict[str, Any], at: str, last: str | None, following: str) -> None:
    r = routine(**said)
    assert r.last(utc(at), CHICAGO) == (utc(last) if last else None)
    assert r.next(utc(at), CHICAGO) == utc(following)


def test_a_change_of_the_clock_neither_repeats_nor_skips_a_day() -> None:
    def all_of(at: str, start: str) -> list[datetime]:
        r, t, out = routine(at=at), utc(start), []
        for _ in range(3):
            t = r.next(t, CHICAGO) or t
            out.append(t)
        return out

    # summer time begins on March 14, when there is no 02:30
    assert all_of("02:30", "2027-03-13T00:00") == [utc("2027-03-13T08:30"), utc("2027-03-14T08:30"), utc("2027-03-15T07:30")]
    # and ends on November 7, when 01:30 comes twice
    assert all_of("01:30", "2027-11-06T00:00") == [utc("2027-11-06T06:30"), utc("2027-11-07T06:30"), utc("2027-11-08T07:30")]


@pytest.mark.parametrize(
    "said",
    [
        {"at": "25:00"}, {"at": []}, {"days": ["someday"]}, {"every": "90d"}, {"since": "2027-01-01"},
        {"every": "0d", "since": "2027-01-01"},
        {"every": "4h", "since": "2027-01-01"}, {"every": "11y", "since": "2027-01-01"},
        {"every": "1d", "since": "2027-01-01", "days": ["mon"]},
        {"within": "0s"}, {"timezone": "Mars/Base"}, {"title": ""},
    ],
)  # fmt: skip
def test_one_that_makes_no_sense_is_refused(said: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        routine(**said)


def test_an_unquoted_time_in_yaml_is_a_time() -> None:
    assert routine(at=1080).at == ["18:00"]


# -- what it opens -----------------------------------------------------------------------------------------------
async def test_nothing_starts_by_the_clock_without_a_routine() -> None:
    svc = node()
    assert await svc.routines.sweep(now() + 400 * DAY) == []
    assert svc.cases() == [] and svc.routines.find() == []


async def test_it_opens_one_case_at_its_time_and_pages_who_has_the_queue() -> None:
    svc = node()
    await svc.connect()
    await svc.set_up("field", Setup.model_validate(FIELD | {"routines": {"round": ROUND | {"within": "4h"}}}), "omar")
    due = svc.routines.find()[0].next
    assert due and due.astimezone(CHICAGO).hour == 6
    assert await svc.routines.sweep(due - timedelta(seconds=1)) == []
    [case_id] = await svc.routines.sweep(due)
    assert await svc.routines.sweep(due + timedelta(hours=1)) == []
    case = svc.case(case_id)
    assert (case.title, case.process, case.data["routine"], case.data["planned"]) == ("Morning round", "task", "round", iso(due))
    [task] = svc.open_tasks(case)
    assert task.queue == "operator" and task.due and abs(task.due - now() - timedelta(hours=4)) < timedelta(minutes=1)
    svc.page()
    await svc.outbox.flush()
    sent = [e for e in svc.bus.published if e.kind == "work.page.requested"]  # type: ignore[attr-defined]
    assert len(sent) == 1
    [seen] = svc.routines.find()
    assert (seen.site, seen.last, seen.case_id, seen.open) == ("field", due, case_id, True)


async def test_while_the_last_one_is_open_no_second_opens() -> None:
    svc = node(routines={"round": ROUND})
    due = svc.routines.find()[0].next
    assert due
    [first] = await svc.routines.sweep(due)
    assert await svc.routines.sweep(due + DAY) == [first]
    assert svc.case(first).occurrences == 2 and len(svc.cases()) == 1
    await svc.claim(svc.open_tasks(svc.case(first))[0].id, "omar")
    await svc.complete(svc.open_tasks(svc.case(first))[0].id, "omar", {})
    assert svc.case(first).state is CaseState.CLOSED and not svc.routines.find()[0].open
    [second] = await svc.routines.sweep(due + 2 * DAY)
    assert second != first


async def test_after_it_was_down_only_the_last_one_missed_opens(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path}/d.db"
    since(node(Database(db), routines={"round": ROUND}), now() - 5 * DAY)
    svc = node(Database(db), routines={"round": ROUND})  # it starts again, with the same file
    [case_id] = await svc.routines.sweep()
    assert svc.case(case_id).occurrences == 1 and len(svc.cases()) == 1
    assert await node(Database(db), routines={"round": ROUND}).routines.sweep() == []


async def test_a_new_one_or_another_time_counts_from_now(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path}/d.db"
    svc = node(Database(db), routines={"round": ROUND})
    assert await svc.routines.sweep() == []
    since(svc, now() - 5 * DAY)
    svc = node(Database(db), routines={"round": ROUND | {"at": "05:00"}})
    assert await svc.routines.sweep() == []
    since(svc, now() - 5 * DAY)
    svc = node(Database(db), routines={"round": ROUND | {"at": "05:00"}}, on_call={"timezone": "America/Chicago"})
    assert await svc.routines.sweep() == []  # the same words by another clock are another time
    since(svc, now() - 5 * DAY)
    node(Database(db))  # taken away, and back later
    svc = node(Database(db), routines={"round": ROUND | {"at": "05:00"}}, on_call={"timezone": "America/Chicago"})
    assert await svc.routines.sweep() == []


async def test_other_words_keep_its_place(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path}/d.db"
    since(node(Database(db), routines={"round": ROUND}), now() - 5 * DAY)
    svc = node(Database(db), routines={"round": ROUND | {"title": "Walk round"}})
    [case_id] = await svc.routines.sweep()
    assert svc.case(case_id).title == "Walk round"


async def test_one_that_fails_is_tried_again_and_keeps_no_other_back(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = node(routines={"bad": ROUND | {"title": "bad"}, "good": ROUND | {"title": "good"}})
    due, start = svc.routines.find()[0].next, svc.start_case
    assert due

    async def fails(process: str, title: str, **kw: Any) -> Any:
        if title == "bad":
            raise RuntimeError("the store is busy")
        return await start(process, title, **kw)

    monkeypatch.setattr(svc, "start_case", fails)
    assert [svc.case(c).title for c in await svc.routines.sweep(due)] == ["good"]
    monkeypatch.undo()
    assert [svc.case(c).title for c in await svc.routines.sweep(due)] == ["bad"]


async def test_each_day_has_a_report_of_its_own() -> None:
    report = ROUND | {"title": "Report {date}", "each": True, "timezone": "America/Chicago", "at": "20:00"}
    svc = node(routines={"report": report})
    due = svc.routines.find()[0].next
    assert due
    day = due.astimezone(CHICAGO).date()
    [first] = await svc.routines.sweep(due)
    [second] = await svc.routines.sweep(due + DAY)
    assert [svc.case(c).title for c in (first, second)] == [f"Report {day}", f"Report {day + DAY}"]
    assert svc.case(first).occurrences == 1
    later = await svc.routines.sweep(due + 4 * DAY + timedelta(hours=2))  # it was down for two of them
    assert [svc.case(c).title for c in later] == [f"Report {day + n * DAY}" for n in (2, 3, 4)]
    assert await svc.routines.sweep(due + 4 * DAY + timedelta(hours=3)) == []


async def test_reports_missed_go_back_a_week_at_most_and_a_rare_one_isnt_lost() -> None:
    yearly = ROUND | {"each": True, "every": "1y", "since": "2026-12-01"}
    svc = node(routines={"report": ROUND | {"each": True}, "yearly": yearly})
    start = utc("2026-11-30T00:00")
    since(svc, start)
    opened = [svc.case(c).data["routine"] for c in await svc.routines.sweep(utc("2027-01-05T07:00"))]
    assert opened.count("report") == 7 and opened.count("yearly") == 1


async def test_one_report_that_fails_keeps_the_later_ones_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = node(routines={"report": ROUND | {"each": True}})
    since(svc, now() - 3 * DAY)
    start, calls = svc.start_case, []

    async def once(*a: Any, **kw: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("the store is busy")
        return await start(*a, **kw)

    monkeypatch.setattr(svc, "start_case", once)
    assert len(await svc.routines.sweep()) == 1
    assert len(await svc.routines.sweep()) == 2


# -- whose it is -------------------------------------------------------------------------------------------------
async def test_a_setup_brings_and_takes_its_routines() -> None:
    svc = node()
    plan = await svc.set_up("field", Setup.model_validate(FIELD), "omar", dry_run=True)
    assert plan.names["routines"] == ["round"] and svc.routines.find() == []
    await svc.set_up("field", Setup.model_validate(FIELD), "omar")
    assert [(r.name, r.site, r.timezone) for r in svc.routines.find()] == [("round", "field", "America/Chicago")]
    with pytest.raises(WorkError, match="already in field's setup"):
        await svc.set_up("other", Setup.model_validate(FIELD), "omar")
    with pytest.raises(WorkError, match="isn't here"):
        await svc.set_up("other", Setup.model_validate({"routines": {"x": ROUND | {"process": "nope"}}}), "omar")
    other = Setup.model_validate({"routines": {"x": ROUND | {"queue": "nobody"}}})
    unheld = await svc.set_up("other", other, "omar", dry_run=True)
    assert any("nobody holds 'nobody'" in w for w in unheld.warnings)
    await svc.take_down("field", "omar")
    assert svc.routines.find() == [] and svc.db.query("SELECT * FROM dispatch_routines") == []


def test_the_file_cant_name_a_process_that_isnt_there() -> None:
    with pytest.raises(ValueError, match="isn't here"):
        node(routines={"round": ROUND | {"process": "nope"}})


async def test_a_hub_leaves_it_to_the_sites_own_dispatch() -> None:
    svc = node(sites={"field": {}})
    await svc.set_up("field", Setup.model_validate(FIELD), "omar")
    since(svc, now() - 5 * DAY)
    assert await svc.routines.sweep() == [] and svc.routines.find()[0].next is None
    assert "whose own Dispatch" in svc.health()["detail"]


async def test_an_exercises_case_is_marked_as_one() -> None:
    svc = node()
    await svc.set_up("field", Setup.model_validate(FIELD | {"namespace": "made-up", "exercise": True}), "omar")
    since(svc, now() - 5 * DAY)
    [case_id] = await svc.routines.sweep()
    assert svc.case_detail(case_id)["exercise"] is True
    assert [r.name for r in svc.routines.find(project="made-up")] == ["round"] and svc.routines.find(project="default") == []


def test_the_api_says_what_comes_next_and_only_to_who_may_see_it() -> None:
    callers = [
        {"name": "service:conn", "token": "all"},
        {"name": "service:sim", "token": "sim", "exercises": ["field"]},
        {"name": "service:one", "token": "one", "cases_of": "made-up"},
    ]
    svc = node(http={"token": "t", "console": False, "callers": callers}, routines={"gutters": ROUND | {"at": "09:00"}})
    setup = Setup.model_validate(FIELD | {"namespace": "made-up", "exercise": True})

    def get(client: TestClient, token: str) -> Any:
        return client.get("/routines", headers={"Authorization": f"Bearer {token}"})

    with TestClient(create_app(svc.file, svc)) as client:
        assert client.portal
        client.portal.call(lambda: svc.set_up("field", setup, "omar"))
        both = get(client, "all").json()
        assert {r["name"] for r in both} == {"gutters", "round"}
        assert [r["next"] for r in both] == sorted(r["next"] for r in both)
        assert [r["name"] for r in get(client, "sim").json()] == ["round"]
        assert get(client, "one").status_code == 403


def test_a_setups_routine_is_its_own_sites() -> None:
    with pytest.raises(WorkError, match="for hewie"):
        merge(Config.model_validate(NODE), {"field": Setup.model_validate({"routines": {"x": ROUND | {"site": "hewie"}}})})


async def test_the_homes_hear_of_their_filters_once_when_they_are_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """The only work that starts by the clock at Adam's homes (#198)."""
    monkeypatch.setenv("DISPATCH_TOKEN", "t")
    raw = load_config(Path(__file__).parent.parent / "deploy" / "dispatch.lake.yaml").model_dump(exclude_unset=True)
    cfg = Config.model_validate(raw | {"store": "memory", "relay": {"enabled": False}})
    svc = DispatchService(cfg, Database("memory"), MemoryBus("dispatch", "lake"))
    await svc.connect()
    start = utc("2027-01-01T20:00")
    since(svc, start)
    hewie, lake = svc.routines.find(at=start)
    assert (hewie.site, hewie.next) == ("hewie", utc("2027-01-31T15:00"))
    assert (lake.site, lake.next) == ("lake", utc("2027-04-01T15:00"))
    assert await svc.routines.sweep(utc("2027-01-31T14:59")) == []
    [case_id] = await svc.routines.sweep(utc("2027-01-31T15:00"))
    assert await svc.routines.sweep(utc("2027-04-01T14:59")) == []
    case = svc.case(case_id)
    [task] = svc.open_tasks(case)
    assert (case.title, site_of(case)) == ("Change the air filter at Hewie", "hewie")
    assert (task.assignee, task.priority) == ("adam", "normal")
    for minutes in range(0, 180, 5):
        svc.page(now() + timedelta(minutes=minutes))
    await svc.outbox.flush()
    pages = [e for e in svc.bus.published if e.kind == "work.page.requested"]  # type: ignore[attr-defined]
    assert len(pages) == 1
