"""The cards about one thing (areed145/relay#32): the cases that are open about it or about what is in it, and the ones before."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.models import Priority
from dispatch.service import DispatchService

from .test_one_project_callers import ask, both


def cards(svc: DispatchService, entity: str, *inside: str) -> dict[str, dict[str, Any]]:
    c = TestClient(create_app(svc.cfg, svc, start=False))
    got = c.get("/api/cards", params={"entity": entity, "inside": list(inside)})
    assert got.status_code == 200, got.text
    return {x["id"]: x for x in got.json()["cards"]}


async def test_what_is_open_comes_apart_from_what_was(svc: DispatchService) -> None:
    for end in ("completed", "The belt was worn"):
        c = await svc.start_case("triage", "Pump runs hot", entities=["lt-p"])
        await svc.update_case(c.id, "kim", close=end)
    now = await svc.start_case("triage", "Pump leaks", entities=["lt-p"], priority=Priority.URGENT, assignee="kim")
    part = await svc.start_case("triage", "Seal pressure is low", entities=["lt-seal"])
    await svc.start_case("triage", "Something else", entities=["lt-x"])
    got = cards(svc, "lt-p", "lt-seal", "lt-p")
    assert [(k, c["rank"], c["total"]) for k, c in got.items()] == [
        ("open", "act", 1),
        ("open-inside", "act", 1),
        ("past", "know", 2),
    ]
    row = got["open"]["rows"][0]
    assert (row["text"], row["note"], row["tone"]) == ("Pump leaks", "urgent, kim has it", "bad")
    assert row["to"] == {"kind": "case", "id": now.id} and row["at"]
    row = got["open-inside"]["rows"][0]
    assert (row["to"]["id"], row["note"], row["tone"]) == (part.id, "normal, nobody has it", "warning")
    assert {r["note"] for r in got["past"]["rows"]} == {"completed", "The belt was worn"}


async def test_a_thing_nothing_happened_to_has_no_cards(svc: DispatchService) -> None:
    await svc.start_case("triage", "Something else", entities=["lt-x"])
    assert cards(svc, "lt-p") == {}


async def test_a_caller_with_a_limit_sees_its_own_cases_only() -> None:
    svc, house, field = await both()
    for case in (house, field):
        for token, whose in (("s", {house.id}), ("r", {house.id, field.id})):  # the first reads the house's cases, the other all
            got = ask(svc, f"/api/cards?entity={case.entities[0]}", token).json()["cards"]
            assert {r["to"]["id"] for c in got for r in c["rows"]} <= whose
    assert ask(svc, f"/api/cards?entity={house.entities[0]}").json()["cards"]
