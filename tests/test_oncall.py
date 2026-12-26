from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database, now
from dispatch.oncall import OnCallConfig, Override, on_call
from dispatch.service import DispatchService, WorkError

from .conftest import config

CHICAGO = ZoneInfo("America/Chicago")
ROLES = {"kim": ["operator"], "lee": ["operator"], "adam": ["on-call"], "kate": ["on-call"], "sue": ["owner"]}
CFG = OnCallConfig.model_validate(
    {
        "timezone": "America/Chicago",
        "rotas": {
            "operator": [
                {"people": ["kim"], "starts": "18:00", "ends": "06:00"},
                {"people": ["lee"], "starts": 360, "ends": 1080},  # as YAML reads an unquoted 6:00 and 18:00
            ],
            "on-call": [{"people": ["adam", "kate"], "every": "7d", "since": "2026-12-21T09:00:00"}],
            "weekend": [{"people": ["sam"], "days": ["sat", "sun"]}],
        },
    }
)


def local(*a: int) -> datetime:
    return datetime(*a, tzinfo=CHICAGO)  # type: ignore[arg-type, misc]


def who(role: str, at: datetime, overrides: list[Override] | None = None) -> tuple[list[str], str]:
    o = on_call(role, at, CFG, ROLES, overrides or [])
    return o.people, o.source


def test_shifts_follow_the_sites_clock_across_midnight() -> None:
    assert who("operator", local(2026, 12, 21, 18, 0)) == (["kim"], "rota")
    assert who("operator", local(2026, 12, 22, 3, 0)) == (["kim"], "rota")
    assert who("operator", local(2026, 12, 22, 6, 0)) == (["lee"], "rota")
    o = on_call("operator", local(2026, 12, 22, 3, 0), CFG, ROLES, [])
    assert o.until == local(2026, 12, 22, 6, 0) and o.next == ["lee"]


def test_a_rotation_passes_on_at_its_own_hour_even_when_the_clocks_change() -> None:
    assert who("on-call", local(2026, 12, 28, 8, 59)) == (["adam"], "rota")
    assert who("on-call", local(2026, 12, 28, 9, 0)) == (["kate"], "rota")
    # 12 weeks on, a day after daylight saving starts: still 09:00 local
    assert who("on-call", local(2027, 3, 15, 8, 59)) == (["kate"], "rota")
    assert who("on-call", local(2027, 3, 15, 9, 0)) == (["adam"], "rota")
    o = on_call("on-call", local(2026, 12, 22, 12, 0), CFG, ROLES, [])
    assert o.until == local(2026, 12, 28, 9, 0) and o.next == ["kate"]


def test_a_timed_rotation_starts_with_the_first_person_on_the_day_it_names() -> None:
    day = {"people": ["adam", "kate"], "starts": "06:00", "ends": "18:00", "every": "7d", "since": "2026-12-21T09:00:00"}
    night = day | {"starts": "18:00", "ends": "06:00", "since": "2026-12-22T02:00:00"}  # in the shift of the 21st
    cfg = OnCallConfig.model_validate({"timezone": "America/Chicago", "rotas": {"day": [day], "night": [night]}})

    def on(role: str, at: datetime) -> list[str]:
        return on_call(role, at, cfg, {}, []).people

    assert on("day", local(2026, 12, 21, 10)) == ["adam"] and on("day", local(2026, 12, 27, 10)) == ["adam"]
    assert on("day", local(2026, 12, 28, 7)) == ["kate"] and on("day", local(2027, 1, 4, 7)) == ["adam"]
    assert on("night", local(2026, 12, 21, 19)) == ["adam"] and on("night", local(2026, 12, 28, 5)) == ["adam"]
    assert on("night", local(2026, 12, 28, 19)) == ["kate"]


def test_a_gap_or_a_role_without_a_rota_falls_back_to_everyone_who_holds_it() -> None:
    assert who("owner", now()) == (["sue"], "role")
    assert who("weekend", local(2026, 12, 26, 12, 0)) == (["sam"], "rota")
    assert who("weekend", local(2026, 12, 28, 12, 0)) == ([], "role")


def test_an_override_stands_in_for_the_rota() -> None:
    t = local(2026, 12, 22, 3, 0)
    o = Override(id="o1", role="operator", person="sue", starts=t - timedelta(hours=1), ends=t + timedelta(hours=1), by="kim")
    assert who("operator", t, [o]) == (["sue"], "override")
    assert who("operator", o.ends, [o]) == (["kim"], "rota")
    assert on_call("operator", t, CFG, ROLES, [o]).until == o.ends.astimezone(UTC)


@pytest.mark.parametrize(
    "bad",
    [{"people": []}, {"people": ["a"], "starts": "25:00"}, {"people": ["a"], "every": "7d"}, {"people": ["a"], "days": ["m"]}],
)
def test_a_bad_shift_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        OnCallConfig.model_validate({"rotas": {"r": [bad]}})


def _config() -> Config:
    # both hold ops; only adam is on
    return config(roles={"adam": ["ops"], "kate": ["ops", "eng"]}, on_call={"rotas": {"ops": [{"people": ["adam"]}]}})


async def test_a_queue_belongs_to_whoever_is_on_call() -> None:
    s = DispatchService(_config(), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.start_case("triage", "Boiler")
    assert len(s.work_for("adam")) == 1 and s.work_for("kate") == []
    assert s.roles_of("kate") == ["eng"]
    o = await s.override("ops", "kate", "adam", ends=now() + timedelta(hours=2))
    assert s.work_for("adam") == [] and len(s.work_for("kate")) == 1
    await s.restore(o.id, "adam")
    assert len(s.work_for("adam")) == 1
    kinds = [r["kind"] for r in s.outbox.history("ops")]
    assert kinds == ["work.rota.overridden", "work.rota.restored"]
    with pytest.raises(WorkError):
        await s.override("ops", "kate", "adam", ends=now() - timedelta(hours=1))
    with pytest.raises(LookupError, match="no person 'kat'"):  # or every page would go to nobody
        await s.override("ops", "kat", "adam", ends=now() + timedelta(hours=1))
    with pytest.raises(WorkError, match="a person's"):
        await s.override("ops", "kate", "agent:seer", ends=now() + timedelta(hours=1))
    s.db.execute(
        "INSERT INTO dispatch_overrides (id, role, person, starts, ends, by) VALUES ('o', 'ops', 'kate', ?, ?, 'adam')",
        ((now() - timedelta(hours=9)).isoformat(), (now() - timedelta(hours=3)).isoformat()),
    )
    assert s.on_call("ops", now() - timedelta(hours=5)).people == ["kate"]  # who was on, not who the rota says
    with pytest.raises(LookupError):
        await s.override("opps", "kate", "adam", ends=now() + timedelta(hours=1))


def test_on_call_over_http() -> None:
    http = TestClient(create_app(_config(), start=False))
    [eng, ops] = http.get("/api/on-call").json()
    assert (eng["role"], eng["people"], eng["source"]) == ("eng", ["kate"], "role")
    assert (ops["role"], ops["people"], ops["source"], ops["until"]) == ("ops", ["adam"], "rota", None)
    ends = (now() + timedelta(hours=1)).isoformat()
    r = http.post("/api/on-call/overrides", json={"role": "ops", "person": "kate", "by": "adam", "ends": ends})
    assert r.status_code == 201
    [ops] = http.get("/api/on-call", params={"role": "ops"}).json()
    assert ops["people"] == ["kate"] and ops["next"] == ["adam"]
    assert [o["id"] for o in http.get("/api/on-call/overrides").json()] == [r.json()["id"]]
    assert http.delete(f"/api/on-call/overrides/{r.json()['id']}", params={"by": "adam"}).status_code == 200
    assert http.get("/api/on-call", params={"role": "ops"}).json()[0]["people"] == ["adam"]
    bad = {"role": "ops", "person": "kate", "by": "adam", "ends": "2099-01-01T00:00:00"}
    assert http.post("/api/on-call/overrides", json=bad).status_code == 409
    assert http.delete("/api/on-call/overrides/nope", params={"by": "adam"}).status_code == 404
