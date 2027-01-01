"""After Dispatch was put back from a backup, nobody is paged about what they answered since (relay#744)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from dispatch.bus import MemoryBus
from dispatch.cli import main
from dispatch.db import now
from dispatch.service import DispatchService

from .test_paging import GAS, RULE, _svc, after, alert, command, deliver, looks, pages
from .test_visits import field, out, rung


async def _put_back(s: DispatchService) -> DispatchService:
    """The same store an hour and a half later: the next level of its page is long due."""
    s.db.execute("UPDATE dispatch_pages SET next_at = ?", ((now() - timedelta(minutes=80)).isoformat(),))
    again = DispatchService(s.cfg, s.db, MemoryBus("dispatch", "lake"))
    await again.connect()
    return again


async def test_what_began_before_it_stopped_pages_only_once_there_was_time_to_look() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1"))
    s.page()
    s = await _put_back(s)
    s.rebuilt.wait(now(), after(hours=1))
    s.page(after(minutes=30))
    s.sweep(after(minutes=30))
    assert len(pages(s)) == 1  # the one from before
    s.page(after(minutes=61))
    assert [p["reason"] for p in pages(s)] == ["new", "unanswered"]
    await s.outbox.stop()


async def test_what_was_closed_meanwhile_never_rings_and_done_ends_the_wait() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-1"), alert("opened", "a-2"))
    s.page()
    was = len(pages(s))
    s = await _put_back(s)
    s.rebuilt.wait(now(), after(hours=1))
    done = next(c for c in s.cases() if c.key == "a-1" or "a-1" in c.title)
    await s.decline(done.id, "adam", "it was done before the rebuild")
    s.page(after(minutes=1))
    s.rebuilt.over()
    s.page(after(minutes=2))
    rung = pages(s)[was:]
    assert rung and all(done.id not in (p.get("case_id"), *p.get("cases", [])) for p in rung if p["event"] == "requested")
    await s.outbox.stop()


async def test_a_backlog_is_as_old_as_its_alarms_and_news_pages_at_once() -> None:
    s = await _svc()
    s.rebuilt.wait(now() - timedelta(minutes=20), after(hours=1))
    old, old_ask = alert("opened", "a-1"), command("requested", None)
    old.time = old_ask.time = now() - timedelta(minutes=30)  # a site sends again what it still keeps
    await deliver(s, old, old_ask)
    s.page(after(minutes=1))
    assert pages(s) == []
    missed = alert("opened", "a-2", "ent_PUMP")
    missed.time = now() - timedelta(minutes=10)  # there was no Dispatch to hear it
    await deliver(s, missed)
    s.page(after(minutes=2))
    assert [p["title"] for p in pages(s)] == [next(c.title for c in s.cases() if "a-2" in c.title)]
    await s.outbox.stop()


async def test_what_is_new_about_an_old_case_pages_at_once() -> None:
    """Its next step, a more urgent alarm that joins it, and a command that waits for approval."""
    steps = looks({"name": "look", "role": "on-call"}, {"name": "fix", "role": "on-call"})
    s = await _svc(**steps)
    await deliver(s, alert("opened", "a-0", "ent_ROOT", priority="high"))
    [case] = s.cases()
    s.page()
    s.rebuilt.wait(now(), after(hours=1))
    was = len(pages(s))
    await deliver(s, alert("opened", "a-2", "ent_2", **GAS))
    await deliver(s, command("requested", case.correlation))
    s.page()
    assert sorted(p["title"] for p in pages(s)[was:] if p["event"] == "requested") == ["Approve boiler.reset", "Gas at GL-12"]
    was = len(pages(s))
    await s.accept(case.id, "adam")  # which is the first step
    fix = next(t for t in s.case_detail(case.id)["tasks"] if t["step"] == "fix")
    if fix["assignee"]:
        await s.release(fix["id"], fix["assignee"])
    s.page(after(minutes=2))
    assert any(p.get("task_id") == fix["id"] for p in pages(s)[was:] if p["event"] == "requested")
    await s.outbox.stop()


@pytest.mark.parametrize("again", [{"root_entity": "ent_ROOT"}, {"key": "trip"}])
async def test_a_new_alarm_that_joins_an_old_case_rings_once(again: dict[str, Any]) -> None:
    """The case may have been closed since the backup, and then this alarm would have had one of its own."""
    s = await _svc(triggers=[RULE | {"key": ["data.key"]}] if "key" in again else [RULE])
    await deliver(s, alert("opened", "a-0", "ent_ROOT", **again))
    s.page()
    s = await _put_back(s)
    s.rebuilt.wait(now(), after(hours=1))
    was = len(pages(s))
    for i in range(1, 4):
        await deliver(s, alert("opened", f"a-{i}", "ent_ROOT", **again))
    s.page(after(minutes=2))
    assert len(s.cases()) == 1
    assert [p["title"] for p in pages(s)[was:] if p["event"] == "requested"] == ["Alarm a-1"]
    await s.outbox.stop()


async def test_an_alarm_that_was_on_in_the_backup_rings_when_it_trips_again() -> None:
    """Its trigger knows alarms only by the case's key, so the new one looks like the old one told twice."""
    s = await _svc(triggers=[{k: v for k, v in RULE.items() if k not in ("feedback", "group_by")} | {"key": ["data.key"]}])
    old = alert("opened", "a-0", key="k")
    await deliver(s, old)
    s.page()
    s = await _put_back(s)
    s.rebuilt.wait(now(), after(hours=1))
    was = len(pages(s))
    await deliver(s, old)  # only the message again
    s.page(after(minutes=1))
    assert len(pages(s)) == was
    await deliver(s, alert("opened", "a-1", key="k"))
    s.page(after(minutes=2))
    assert [p["title"] for p in pages(s)[was:] if p["event"] == "requested"] == ["Alarm a-1"]
    await s.outbox.stop()


async def test_an_old_alarm_told_again_doesnt_keep_a_new_one_quiet() -> None:
    s = await _svc()
    await deliver(s, alert("opened", "a-0", "ent_ROOT"))
    s.page()
    s = await _put_back(s)
    s.rebuilt.wait(now(), after(hours=1))
    was = len(pages(s))
    old = alert("opened", "a-1", "ent_1", root_entity="ent_ROOT", priority="high")
    old.time = now() - timedelta(minutes=30)
    await deliver(s, old, alert("opened", "a-2", "ent_2", root_entity="ent_ROOT", priority="high"))
    s.page(after(minutes=2))
    assert [p["title"] for p in pages(s)[was:] if p["event"] == "requested"] == ["Alarm a-2"]
    await s.outbox.stop()


async def test_somebody_who_isnt_heard_from_is_never_kept_quiet() -> None:
    svc, _ = await field()
    await out(svc)
    due = now() + timedelta(minutes=60)
    svc.rebuilt.wait(due + timedelta(minutes=5), due + timedelta(hours=1))
    await svc.visits.sweep(due + timedelta(minutes=11))
    assert any("hasn't checked in" in title for title, _ in await rung(svc))


def test_the_command_lists_what_to_look_at(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf = tmp_path / "d.yaml"
    conf.write_text(json.dumps({"site": "lake", "store": f"sqlite:///{tmp_path}/d.db", "relay": {"enabled": False}}))
    with pytest.raises(SystemExit, match="time zone"):
        main(["-c", str(conf), "rebuilt", "--stopped", "2027-01-01T14:05"])
    with pytest.raises(SystemExit, match="still to come"):
        main(["-c", str(conf), "rebuilt", "--stopped", after(hours=6).isoformat()])
    main(["-c", str(conf), "rebuilt", "--stopped", "2026-10-01T14:05-06:00"])
    said = json.loads(capsys.readouterr().out)
    assert said["stopped"] == "2026-10-01T20:05:00.000+00:00" and said["cases"] == []
    main(["-c", str(conf), "rebuilt", "--done"])
