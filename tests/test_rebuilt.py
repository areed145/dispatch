"""After Dispatch was put back from a backup, nobody is paged about what they answered since (relay#744)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from dispatch.bus import MemoryBus
from dispatch.cli import main
from dispatch.db import now
from dispatch.service import DispatchService

from .test_paging import _svc, after, alert, command, deliver, pages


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


def test_the_command_lists_what_to_look_at(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf = tmp_path / "d.yaml"
    conf.write_text(json.dumps({"site": "lake", "store": f"sqlite:///{tmp_path}/d.db", "relay": {"enabled": False}}))
    with pytest.raises(SystemExit, match="time zone"):
        main(["-c", str(conf), "rebuilt", "--stopped", "2027-01-01T14:05"])
    main(["-c", str(conf), "rebuilt", "--stopped", "2027-01-01T14:05-06:00"])
    said = json.loads(capsys.readouterr().out)
    assert said["stopped"] == "2027-01-01T20:05:00.000+00:00" and said["cases"] == []
    main(["-c", str(conf), "rebuilt", "--done"])
