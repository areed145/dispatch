"""Dispatch's own message kinds, and what happens to an event Relay refuses (#24)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from relay import ValidationFailed

from dispatch.app import create_app
from dispatch.bus import MemoryBus, Outbox, RelayBus
from dispatch.db import Database, now
from dispatch.service import DispatchService

from .conftest import config

PAGE: dict[str, Any] = {
    "page_id": "page_1",
    "tag": "case_1",
    "to": ["adam"],
    "reason": "new",
    "about": "case",
    "at": "2026-12-22T05:00:00+00:00",
    "count": 1,
    "priority": "high",
    "title": "Kitchen cold",
    "message": "High at lake",
    "quiet": False,
    "withdraw": False,
    "final": False,
}
PAGING: dict[str, Any] = {"escalation": {"ops": [{"to": "ops"}]}, "batch": "0s"}


def test_an_old_kinds_folder_cant_make_dispatch_refuse_its_own_events(tmp_path: Path) -> None:
    """The lake started with a folder from before paging: its first page was refused by Dispatch's own check."""
    (tmp_path / "work.yaml").write_text("kinds:\n- {kind: work.case.opened, versions: {1: {type: object, required: [gone]}}}\n")
    for paths in ([str(tmp_path)], None):
        bus = RelayBus("dispatch", "lake", [], registry_paths=paths)
        bus.relay.check(bus.relay.envelope("work.page.requested", PAGE))
        assert bus.relay.registry.get("work.case.opened").versions[1].get("required") != ["gone"]


class Refusing(MemoryBus):
    """A bus whose registry doesn't know some kinds."""

    def __init__(self, *unknown: str) -> None:
        super().__init__("dispatch", "lake")
        self.unknown = set(unknown)

    async def publish(self, kind: str, data: Any, **kw: Any) -> None:
        if kind in self.unknown:
            raise ValidationFailed(kind, [f"kind {kind!r} is not registered"])
        await super().publish(kind, data, **kw)


async def test_a_refused_event_shows_and_goes_out_after_a_restart() -> None:
    db, bus = Database("memory"), Refusing("work.page.requested")
    s = DispatchService(config(paging=PAGING), db, bus)
    case = await s.start_case("triage", "Kitchen cold")
    s.page()
    await s.outbox.flush()
    assert s.info()["refused_events"] == 1 and s.info()["unsent_events"] == 0
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(s.cfg, s)), base_url="http://d") as http:
        r = await http.get("/healthz")
        assert r.status_code == 200  # alive: a restart by the container's health check wouldn't help
        assert r.json()["ok"] is False and "1 event" in r.json()["detail"]

    again = DispatchService(config(paging=PAGING), db, fixed := MemoryBus("dispatch", "lake"))
    await again.connect()
    assert again.page() == 0  # an answer may be waiting in the backlog
    assert again.page(now() + timedelta(seconds=11)) == 1
    await again.stop()
    [page] = fixed.published
    assert page.kind == "work.page.requested" and page.data["case_id"] == case.id and page.data["title"] == "Kitchen cold"
    assert again.info()["refused_events"] == 0


async def test_only_the_latest_of_several_refused_rings_goes_out_and_no_old_words() -> None:
    db = Database("memory")
    paging = PAGING | {"escalation": {"ops": [{"to": "ops"}, {"to": "eng", "after": "5m"}]}}
    cfg = config(paging=paging, roles={"adam": ["ops"], "sue": ["eng"]})
    s = DispatchService(cfg, db, Refusing("work.page.requested", "work.page.updated"))
    case = await s.start_case("triage", "Kitchen cold")
    s.page()
    s.page(now() + timedelta(minutes=6))
    assert s.paging
    with db.transaction():
        s.paging.joined(case)
    s.page(now() + timedelta(minutes=7))
    await s.outbox.flush()
    assert s.info()["refused_events"] == 3
    again = DispatchService(cfg, db, fixed := MemoryBus("dispatch", "lake"))
    await again.connect()
    again.page(now() + timedelta(minutes=8))
    await again.stop()
    assert [(e.kind, e.data["to"]) for e in fixed.published] == [("work.page.requested", ["sue"])]


async def test_a_refused_page_that_is_answered_by_the_restart_or_in_the_backlog_doesnt_ring() -> None:
    for late in (False, True):
        db = Database("memory")
        s = DispatchService(config(paging=PAGING), db, Refusing("work.page.requested"))
        case = await s.start_case("triage", "Kitchen cold")
        s.page()
        await s.outbox.flush()
        task = s.case_detail(case.id)["tasks"][0]["id"]
        if not late:
            await s.claim(task, "adam")
            await s.outbox.flush()
        again = DispatchService(config(paging=PAGING), db, fixed := MemoryBus("dispatch", "lake"))
        await again.connect()
        if late:
            await again.claim(task, "adam")
        assert again.page(now() + timedelta(seconds=11)) == 0
        await again.stop()
        assert "work.page.requested" not in [e.kind for e in fixed.published]
        assert again.info()["refused_events"] == 0


async def test_an_event_that_is_wrong_in_itself_stays_counted() -> None:
    db = Database("memory")
    box = Outbox(db, Refusing("work.case.opened"), "work")
    with db.transaction():
        box.record("case.opened", "case_1", {})
    for _ in range(2):
        await box.flush()
        assert box.refused() == 1
        box.retry()
