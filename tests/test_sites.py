"""A site's Dispatch works its own cases, and the hub's has copies of them and passes answers on (relay#89)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from relay import Envelope, Relay, Source

from dispatch.app import create_app
from dispatch.bus import MemoryBus, RelayBus
from dispatch.config import Config
from dispatch.console import copy_of
from dispatch.db import Database, dumps, loads, now
from dispatch.errors import Unreachable, WorkError
from dispatch.models import CaseState
from dispatch.retrospectives import RetrospectiveWritten
from dispatch.service import DispatchService
from dispatch.setups import Setup
from dispatch.sites import COPIES, PASS

from .conftest import ALERTS, config
from .natsutil import eventually, leaf_pair

QUICK: dict[str, Any] = {"hewie": {"every": "1h"}}  # the tests ask when they want to
HUB: dict[str, Any] = {"site": "lake", "roles": ["ops"]}
ROLES = {"adam": ["ops", "eng"], "kim": ["eng"]}
PAGING = {"escalation": {"ops": [{"to": "ops"}]}, "batch": "0s"}
CASES = [ALERTS | {"triage": True}]


@dataclass
class Pair:
    hub: DispatchService
    site: DispatchService
    api: httpx.AsyncClient  # the hub's
    site_api: httpx.AsyncClient

    @property
    def wires(self) -> tuple[MemoryBus, MemoryBus]:
        assert isinstance(self.hub.bus, MemoryBus) and isinstance(self.site.bus, MemoryBus)
        return self.hub.bus, self.site.bus

    def cut(self) -> None:
        self.wires[0].links.clear()

    def join(self) -> None:
        self.wires[0].links["hewie"] = self.wires[1]

    async def alert(self, event: str = "opened", alert: str = "a-1", site: str = "hewie") -> None:
        """An alert at a site, which both sites' Relays carry."""
        env = Envelope(source=Source(service="sigint", site=site), kind=f"sigint.alert.{event}", entities=["ent_FURNACE"],
                       data={"alert_id": alert, "monitor": "cold", "severity": "critical"})  # fmt: skip
        for bus in self.wires:
            await bus.deliver(env)

    async def copied(self) -> list[dict[str, Any]]:
        await self.hub.sites.refresh("hewie")
        return [c.model_dump(mode="json") for c in self.hub.cases()]


@contextlib.asynccontextmanager
async def pair(hub: dict[str, Any] | None = None, site: dict[str, Any] | None = None, **both: Any) -> AsyncIterator[Pair]:
    both = {"roles": ROLES, "triggers": CASES, "paging": PAGING} | both
    at_hub = config(**both | {"sites": QUICK} | (hub or {}))
    at_site = config(**both | {"site": "hewie", "hub": HUB} | (site or {}))
    a = DispatchService(at_hub, Database("memory"), MemoryBus("dispatch", "lake"))
    b = DispatchService(at_site, Database("memory"), MemoryBus("dispatch", "hewie"))
    apps = [create_app(at_hub, a, start=False), create_app(at_site, b, start=False)]
    clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=x), base_url="http://d") for x in apps]
    p = Pair(a, b, *clients)
    p.join()
    await b.connect()
    await a.connect()
    yield p
    for c in clients:
        await c.aclose()
    await a.stop()
    await b.stop()


def pages(svc: DispatchService) -> list[Envelope]:
    assert isinstance(svc.bus, MemoryBus)
    return [e for e in svc.bus.published if e.kind.startswith("work.page.") and e.source.service == "dispatch"]


async def test_the_site_works_the_case_and_the_hub_has_a_copy() -> None:
    async with pair() as p:
        await p.alert()
        [own] = p.site.cases()
        assert p.hub.cases() == [] and own.copied is None and own.site == "hewie"
        for svc in (p.hub, p.site):
            await svc.outbox.flush()
        assert len(pages(p.site)) == 1 and not pages(p.hub)

        [copy] = await p.copied()
        assert copy["id"] == own.id and copy["copied"]["site"] == "hewie" and copy["copied"]["reachable"]
        listed = (await p.api.get("/cases", params={"state": "open", "site": "hewie"})).json()
        assert [c["id"] for c in listed] == [own.id]
        assert (await p.api.get("/cases", params={"site": "lake"})).json() == []
        detail = (await p.api.get(f"/cases/{own.id}")).json()
        assert detail["tasks"][0]["step"] == "look" and detail["history"]
        [work] = (await p.api.get("/work", params={"for": "adam"})).json()
        assert work["case_id"] == own.id and work["copied"]["site"] == "hewie"
        assert (await p.api.get("/queues")).json() == [{"queue": "ops", "waiting": 1, "escalated": 0}]
        assert (await p.api.get("/api/sites")).json()[0]["reachable"]


async def test_the_hub_still_works_its_own() -> None:
    async with pair() as p:
        await p.alert(site="lake", alert="b-1")
        [case] = p.hub.cases()
        assert case.site == "lake" and case.copied is None
        assert (await p.api.post(f"/cases/{case.id}/accept", json={"person": "adam"})).status_code == 200


async def test_a_case_the_hub_opened_before_still_clears() -> None:
    """A site gets its own Dispatch while the hub has a case about it."""
    db = Database("memory")
    before = DispatchService(config(), db, MemoryBus("dispatch", "lake"))
    await before.connect()
    said = {"source": Source(service="sigint", site="hewie"), "data": {"alert_id": "a-1"}, "entities": []}
    await before.bus.deliver(Envelope(kind="sigint.alert.opened", **said))  # type: ignore[attr-defined]
    after = DispatchService(config(sites=QUICK), db, bus := MemoryBus("dispatch", "lake"))
    await after.connect()
    await bus.deliver(Envelope(kind="sigint.alert.closed", **said))
    assert [c.state for c in after.cases()] == [CaseState.CLOSED]
    await after.stop()


async def test_an_answer_at_the_hub_is_the_sites_to_take() -> None:
    async with pair() as p:
        await p.alert()
        [case] = await p.copied()
        r = await p.api.post(f"/cases/{case['id']}/accept", json={"person": "adam"})
        assert r.status_code == 200 and r.json()["triage"] == "accepted"
        assert p.site.case(case["id"]).triage == "accepted"
        [copy] = p.hub.cases()  # without waiting for the next time it asks
        assert copy.triage == "accepted"
        # the site's own refusal comes back as it gave it
        again = await p.api.post(f"/cases/{case['id']}/accept", json={"person": "adam"})
        assert again.status_code == 409 and "not in triage" in again.json()["detail"]
        [task] = [t for t in p.hub.work_for("kim") if t.step == "fix"]
        bad = await p.api.post(f"/tasks/{task.id}/complete", json={"by": "kim", "result": {}})
        assert bad.status_code == 409 and "form" in bad.json()["detail"]
        done = await p.api.post(f"/tasks/{task.id}/complete", json={"by": "kim", "result": {"note": "new filter"}})
        assert done.json()["state"] == "closed" and p.hub.cases()[0].state is CaseState.CLOSED
        assert p.hub.work_for("kim") == []


async def test_a_made_up_person_answers_nothing_a_real_site_works() -> None:
    """The site doesn't know the hub's exercises, so the hub refuses it (areed145/relay#493)."""
    async with pair() as p:
        field = {"namespace": "field", "exercise": True, "roles": {"nora": ["pumper"]}}
        await p.hub.set_up("field", Setup.model_validate(field), "adam")
        await p.alert()
        [case] = await p.copied()
        r = await p.api.post(f"/cases/{case['id']}/accept", json={"person": "nora"})
        assert r.status_code == 409 and "made up for the exercise at field" in r.json()["detail"]
        assert p.site.case(case["id"]).triage == "pending"
        r = await p.api.post(f"/cases/{case['id']}/accept", json={"person": "adam"})
        assert r.status_code == 200


async def test_cut_off_the_site_goes_on_and_the_hub_refuses() -> None:
    async with pair() as p:
        await p.alert()
        [case] = await p.copied()
        p.cut()
        r = await p.api.post(f"/cases/{case['id']}/accept", json={"person": "adam"})
        assert r.status_code == 503 and "hewie can't be reached, so nothing was changed" in r.json()["detail"]
        [copy] = p.hub.cases()
        assert copy.copied and not copy.copied.reachable and copy.copied.heard
        assert (await p.site_api.post(f"/cases/{case['id']}/accept", json={"person": "kim"})).status_code == 200
        await p.alert(alert="a-2")
        await p.alert("closed", alert="a-1")
        with pytest.raises(Unreachable):
            await p.copied()
        p.join()
        after = {c["id"]: c for c in await p.copied()}
        assert len(after) == 2 and after[case["id"]]["state"] == "closed" and after[case["id"]]["triage"] == "accepted"
        assert p.site.case(case["id"]).model_dump(exclude={"copied"}) == p.hub.cases(state=CaseState.CLOSED)[0].model_dump(
            exclude={"copied"}
        )
        await p.hub.outbox.flush()
        assert not pages(p.hub)


async def test_an_answer_that_waited_out_a_dead_link_is_not_used() -> None:
    async with pair() as p:
        await p.alert()
        [case] = p.site.cases()
        late = {"method": "POST", "path": f"/cases/{case.id}/accept", "body": '{"person": "adam"}', "who": {"name": None}}
        assert p.site.hub
        got = await p.site.hub.passed(late | {"at": (now() - timedelta(minutes=5)).isoformat()}, "lake")
        assert got["status"] == 409 and p.site.case(case.id).triage == "pending"


async def test_the_hub_passes_on_answers_and_nothing_else() -> None:
    async with pair() as p:
        hub = p.wires[0]
        for path in (
            "/api/setups/hewie",
            "/api/recipients/x",
            "/cases",
            "/cases/x/../../api/setups/hewie",
            "/cases/../sweep",
            "/tasks/a%2Fb/claim",
        ):
            asked = {"method": "POST", "path": path, "body": "{}", "who": {"name": None}, "at": now().isoformat()}
            assert (await hub.ask(PASS, "hewie", asked, 1))["status"] == 403


async def test_who_is_on_call_at_the_hub_reaches_the_roles_the_site_shares() -> None:
    async with pair() as p:
        until = now() + timedelta(hours=8)
        o = await p.hub.override("ops", "kim", "adam", ends=until)
        await p.hub.override("eng", "adam", "adam", ends=until)
        await p.copied()
        assert p.site.on_call("ops").people == ["kim"] and p.site.on_call("eng").people == ["adam", "kim"]
        p.cut()  # it goes by the last it heard
        assert p.site.on_call("ops").people == ["kim"]
        with pytest.raises(WorkError, match="made at lake"):
            await p.site.restore(o.id, "kim")
        mine = await p.site.override("ops", "adam", "adam", ends=until)
        assert p.site.on_call("ops").people == ["kim", "adam"]
        p.join()
        await p.hub.restore(o.id, "adam")
        await p.copied()
        assert [x.id for x in p.site.overrides()] == [mine.id]


async def test_a_case_does_not_wait_for_the_hubs_agent_while_cut_off() -> None:
    steps = [{"name": "look", "role": "ops"}, {"name": "brief", "agent": "seer"}, {"name": "fix"}]
    async with pair(processes={"triage": {"close_on": ["cleared"], "steps": steps}}) as p:
        await p.alert()
        [case] = p.site.cases()
        await p.site.accept(case.id, "adam")
        assert p.site.hub
        assert await p.site.hub.pass_over_agents() == []  # the hub was heard a moment ago
        assert [t.step for t in p.site.work_for("agent:seer")] == ["brief"]
        p.site.hub.heard = now() - timedelta(minutes=3)
        assert len(await p.site.hub.pass_over_agents()) == 1
        assert [t.step for t in p.site.work_for("adam")] == ["fix"]
        done = next(t for t in p.site.case_detail(case.id)["tasks"] if t["step"] == "brief")
        assert done["result"] == {"passed_over": "lake can't be reached"} and done["assignee"] == "service:dispatch"


async def test_many_cases_come_over_in_parts_and_only_what_changed_after(monkeypatch: pytest.MonkeyPatch) -> None:
    async with pair() as p:
        for n in range(7):
            await p.alert(alert=f"a-{n}")
        monkeypatch.setattr("dispatch.sites.MOST", 3)
        assert len(await p.copied()) == 7
        monkeypatch.setattr("dispatch.sites.ROOM", 1)  # smaller than one case: each goes alone, and only what it can't do without
        await p.alert("closed", alert="a-3")
        assert p.site.hub
        had = p.hub.db.one("SELECT store, version FROM dispatch_sites") or {}
        got = await p.site.hub.copies({"store": had["store"], "since": had["version"], "overrides": []}, "lake")
        [alone] = got["cases"]
        assert alone["state"] == "closed" and alone["tasks"] and not (alone["history"] or alone["alerts"] or alone["data"])
        assert sum(c["state"] == "closed" for c in await p.copied()) == 1


async def test_a_site_whose_store_was_lost_starts_again() -> None:
    async with pair() as p:
        await p.alert()
        assert len(await p.copied()) == 1
        anew = DispatchService(p.site.file, Database("memory"), MemoryBus("dispatch", "hewie"))
        await anew.connect()
        p.wires[0].links["hewie"] = anew.bus  # type: ignore[assignment]
        assert await p.copied() == []
        await anew.stop()


async def test_copies_outlive_a_restart_of_the_hub() -> None:
    async with pair() as p:
        await p.alert()
        await p.copied()
        p.cut()
        with pytest.raises(Unreachable):
            await p.copied()
        again = DispatchService(p.hub.file, p.hub.db, MemoryBus("dispatch", "lake"))
        [case] = again.cases()
        assert case.copied and case.copied.heard and not case.copied.reachable
        assert [t.case_id for t in again.work_for("adam")] == [case.id]


async def test_a_token_that_may_not_work_may_not_pass_an_answer_on() -> None:
    callers = [{"name": "service:look", "token": "r", "may": []}, {"name": "kim", "token": "k"}]
    async with pair(hub={"http": {"callers": callers}}) as p:
        await p.alert()
        [case] = await p.copied()
        path = f"/cases/{case['id']}/accept"
        assert (await p.api.post(path, json={"person": "adam"})).status_code == 401
        assert (await p.api.post(path, json={}, headers={"authorization": "Bearer r"})).status_code == 403
        as_adam = await p.api.post(path, json={"person": "adam"}, headers={"authorization": "Bearer k"})
        assert as_adam.status_code == 403  # kim's token is kim's at the site too
        assert (await p.api.post(path, json={}, headers={"authorization": "Bearer k"})).json()["triage"] == "accepted"
        assert p.site.case_detail(case["id"])["tasks"][0]["assignee"] == "kim"


async def test_where_people_sign_in_the_hubs_word_is_not_enough() -> None:
    sign_in = {"issuer": "https://id.example.net", "audience": ["conn"]}
    async with pair(site={"sign_in": sign_in}) as p:
        await p.alert()
        [case] = await p.copied()
        r = await p.api.post(f"/cases/{case['id']}/accept", json={"person": "adam"})
        assert r.status_code == 401 and p.site.case(case["id"]).triage == "pending"


async def test_a_site_that_loses_its_connection_while_starting_still_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    async def lost(kind: str, handler: Any) -> None:
        raise ConnectionError("no connection")

    async with pair() as p:
        file = p.site.file.model_copy(update={"sla": p.site.file.sla.model_copy(update={"sweep": "50ms"})})
        svc = DispatchService(file, Database("memory"), bus := MemoryBus("dispatch", "hewie"))
        with monkeypatch.context() as m:
            m.setattr(bus, "answer", lost)
            await svc.connect()
        assert svc.hub and svc._reading.is_set()
        assert "no connection" in svc.health()["detail"]
        await svc.start()
        await eventually(lambda: svc.hub is not None and svc.hub.waiting is None)  # the sweep tries again
        assert svc.health()["ok"]
        await svc.stop()


@pytest.mark.parametrize("sign_in", [None, {"issuer": "https://id.example.net", "audience": ["conn"]}])
async def test_someone_the_site_does_not_know_does_not_silence_its_rota(sign_in: dict[str, Any] | None) -> None:
    async with pair(hub={"roles": ROLES | {"lee": ["ops"]}}, site={"sign_in": sign_in}) as p:
        await p.hub.override("ops", "lee", "adam", ends=now() + timedelta(hours=8))
        before = p.site.on_call("ops").people
        await p.copied()
        assert p.site.on_call("ops").people == before and p.site.overrides() == []
        [said] = (await p.api.get("/api/sites")).json()[0]["problems"]
        assert "lee" in said and "ops" in said


async def test_a_change_without_an_event_about_the_case_reaches_the_copy() -> None:
    async with pair() as p:
        await p.alert()
        [own] = p.site.cases()
        await p.site.accept(own.id, "adam")
        await p.site.claim(p.site.work_for("kim")[0].id, "kim")
        await p.copied()
        h = await p.site.handovers.offer("kim", person="adam")
        [copy] = await p.copied()
        assert [t["offer"]["person"] for t in p.hub.sites.detail(own.id)["tasks"] if t.get("offer")] == ["adam"]  # type: ignore[index]
        await p.site.handovers.withdraw(h.id, "kim")
        await p.copied()
        assert not any(t.get("offer") for t in p.hub.sites.detail(own.id)["tasks"])  # type: ignore[index]
        await p.site.complete(p.site.work_for("kim")[0].id, "kim", {"note": "new filter"})
        assert p.site.case(own.id).state is CaseState.CLOSED
        await p.copied()
        await p.alert("closed")  # the alert clears after a person closed its case
        await p.copied()
        there, here = p.hub.sites.detail(own.id), p.site.case_detail(own.id)
        assert there and there["alerts"] == here["alerts"] and copy["id"] == own.id


async def test_a_copy_is_the_same_as_the_case() -> None:
    """The last change is there too, and nothing is asked for twice."""
    async with pair() as p:
        for n in range(3):
            await p.alert(alert=f"a-{n}")
            await p.copied()
            for case in p.site.cases():
                there = p.hub.sites.detail(case.id)
                own = loads(dumps(p.site.case_detail(case.id)))
                for e in own["history"]:
                    e.pop("sent")
                assert there and there | {"copied": None} == own
        had = p.hub.db.one("SELECT store, version FROM dispatch_sites") or {}
        assert p.site.hub
        got = await p.site.hub.copies({"store": had["store"], "since": had["version"], "overrides": []}, "lake")
        assert got["cases"] == [] and not got["more"]


async def test_a_site_put_back_from_a_backup_starts_again() -> None:
    async with pair() as p:
        await p.alert()
        await p.copied()
        old = Database("memory")
        p.site.db._conn.backup(old._conn)
        await p.alert(alert="lost")
        assert len(await p.copied()) == 2

        site = DispatchService(p.site.file, old, MemoryBus("dispatch", "hewie"))
        await site.connect()
        p.wires[0].links["hewie"] = site.bus  # type: ignore[assignment]
        said = {"source": Source(service="sigint", site="hewie"), "entities": []}
        for n in range(5):  # more than was lost, before the hub asks again
            await site.bus.deliver(Envelope(kind="sigint.alert.opened", data={"alert_id": f"new-{n}"}, **said))  # type: ignore[attr-defined]
        assert {c["id"] for c in await p.copied()} == {c.id for c in site.cases()}
        await site.stop()


async def test_only_what_comes_from_this_store_counts_as_had() -> None:
    async with pair() as p:
        await p.alert()
        await p.copied()
        assert p.site.hub
        got = await p.site.hub.copies({"store": "another", "since": 1, "overrides": []}, "lake")
        assert len(got["cases"]) == 1


async def test_a_page_that_goes_on_reaches_the_copy() -> None:
    escalation = {"escalation": {"ops": [{"to": "ops"}, {"to": "eng", "after": "5m"}]}, "batch": "0s"}
    async with pair(paging=escalation) as p:
        await p.alert()
        [case] = await p.copied()
        before = p.site.case_detail(case["id"])["pages"]
        p.site.page(now() + timedelta(minutes=6))
        await p.copied()
        after = p.site.case_detail(case["id"])["pages"]
        there = p.hub.sites.detail(case["id"])
        assert there and there["pages"] == loads(dumps(after)) != loads(dumps(before))


async def test_the_hub_runs_no_trigger_of_any_type_for_a_site() -> None:
    class Mine:
        name = "mine"
        heard: list[str] = []

        async def handle(self, env: Envelope, svc: Any) -> None:
            self.heard.append(env.source.site)

    async with pair() as p:
        p.hub.triggers.append(Mine())  # type: ignore[arg-type]
        for site in ("hewie", "lake"):
            await p.hub._handler("mine")(Envelope(source=Source(service="x", site=site), kind="x.y.z", data={}))
        assert Mine.heard == ["lake"]


async def test_only_the_hub_is_answered() -> None:
    async with pair() as p:
        other = MemoryBus("dispatch", "tyler")
        other.links["hewie"] = p.wires[1]
        for kind in (COPIES, PASS):
            with pytest.raises(RuntimeError, match="is not this site's hub"):
                await other.ask(kind, "hewie", {}, 1)


async def test_an_answer_that_breaks_at_the_site_is_not_said_to_have_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    async with pair() as p:
        await p.alert()
        [case] = await p.copied()

        async def broken(*a: Any, **kw: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(p.site, "accept", broken)
        r = await p.api.post(f"/cases/{case['id']}/accept", json={"person": "adam"})
        assert r.status_code == 504 and "disk full" not in r.text


async def test_the_key_an_answer_comes_with_works_once(monkeypatch: pytest.MonkeyPatch) -> None:
    callers = {"http": {"callers": [{"name": "kim", "token": "k"}]}}
    async with pair(hub=callers, site=callers) as p:
        await p.alert()
        [case] = await p.copied()
        keys: list[str] = []

        def token(size: int) -> str:
            keys.append(f"key-{len(keys)}")
            return keys[-1]

        monkeypatch.setattr("dispatch.app.secrets.token_urlsafe", token)
        path = f"/cases/{case['id']}/accept"
        assert (await p.api.post(path, json={}, headers={"authorization": "Bearer k"})).status_code == 200
        again = await p.site_api.get("/cases", headers={"authorization": f"Bearer {keys[0]}"})
        assert len(keys) == 1 and again.status_code == 401


async def test_a_callers_token_stays_at_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    async with pair(hub={"http": {"callers": [{"name": "kim", "token": "secret-k"}]}}) as p:
        await p.alert()
        [case] = await p.copied()
        sent: list[dict[str, Any]] = []
        ask = p.wires[0].ask

        async def seen(kind: str, site: str, data: dict[str, Any], timeout: float) -> dict[str, Any]:
            sent.append(data)
            return await ask(kind, site, data, timeout)

        monkeypatch.setattr(p.wires[0], "ask", seen)
        path = f"/cases/{case['id']}/accept"
        assert (await p.api.post(path, json={}, headers={"authorization": "Bearer secret-k"})).status_code == 200
        assert sent and "secret-k" not in str(sent)


async def test_the_hubs_draft_handover_is_of_its_own_work() -> None:
    async with pair() as p:
        await p.alert()
        await p.copied()
        assert p.hub.work_for("adam")
        draft = await p.hub.handovers.draft("adam")
        assert draft["cases"] == draft["tasks"] == draft["queued"] == []


EXPIRED = {"name": "expired", "match": "control.*.command.expired", "title": "A command expired"}
WAITS = {"name": "approve", "match": "control.*.command.requested", "to": "ops", "about": "command", "title": "Approve it"}


async def test_the_hub_pages_whoever_has_the_step_when_a_command_for_a_sites_case_expires() -> None:
    paging = PAGING | {"escalation": {"ops": [{"to": "ops"}], "eng": [{"to": "eng"}]}}
    async with pair(hub={"paging": paging | {"events": [EXPIRED]}}) as p:
        await p.alert()
        [case] = p.site.cases()
        await p.site.accept(case.id, "adam")
        await p.copied()
        env = Envelope(source=Source(service="helm", site="lake"), kind="control.command.expired",
                       correlation=case.correlation, data={"id": "cmd-1"})  # fmt: skip
        await p.wires[0].deliver(env)
        await p.hub.outbox.flush()
        [page] = [e for e in pages(p.hub) if e.kind == "work.page.requested"]
        assert page.data["role"] == "eng" and page.data["priority"] == "urgent"


async def test_the_hub_leaves_what_a_site_says_to_the_site() -> None:
    """Page rules and every trigger: the site has its own."""
    async with pair(paging=PAGING | {"events": [WAITS]}) as p:
        env = Envelope(source=Source(service="helm", site="hewie"), kind="control.command.requested", data={"id": "cmd-1"})
        for bus in p.wires:
            await bus.deliver(env)
        for svc in (p.hub, p.site):
            await svc.outbox.flush()
        assert pages(p.site) and not pages(p.hub)


def test_the_console_says_whose_case_it_is() -> None:
    here = {"site": "hewie", "heard": now().isoformat(), "reachable": True}
    assert copy_of(here).plain == "Worked at hewie: what you do here is passed on"
    assert copy_of(here | {"reachable": False}).plain.startswith("hewie can't be reached since ")


def test_a_node_is_not_its_own_site() -> None:
    for wrong in ({"sites": {"lake": {}}}, {"hub": {"site": "lake"}}, {"sites": {"h": {}}, "hub": {"site": "h"}}):
        with pytest.raises(ValueError):
            Config.model_validate({"site": "lake"} | wrong)


async def test_across_a_real_link_that_drops(tmp_path: Path) -> None:
    async with leaf_pair(tmp_path, "lake", "hewie", ["sigint", "work"]) as (hub_url, site_url, link):
        both = {"roles": ROLES, "triggers": CASES, "relay": {"enabled": True}}
        hub = DispatchService(config(**both, sites={"hewie": {"every": "1s"}}), Database("memory"),
                              RelayBus("dispatch", "lake", [hub_url]))  # fmt: skip
        site = DispatchService(config(**both | {"site": "hewie", "hub": HUB}), Database("memory"),
                               RelayBus("dispatch", "hewie", [site_url]))  # fmt: skip
        app = create_app(hub.file, hub, start=False)
        create_app(site.file, site, start=False)
        await site.connect()
        await hub.connect()
        try:
            async with (
                Relay("sigint", "hewie", servers=[site_url]) as sigint,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://d") as api,
            ):
                await sigint.publish("sigint.alert.opened", {"alert_id": "a-1", "monitor": "cold"})
                await eventually(lambda: len(hub.cases()) == 1)
                [case] = hub.cases()
                assert case.copied and (await api.post(f"/cases/{case.id}/accept", json={"person": "adam"})).status_code == 200

                link.down()
                await sigint.publish("sigint.alert.opened", {"alert_id": "a-2", "monitor": "cold"})
                await eventually(lambda: len(site.cases()) == 2)
                refused = await api.post(f"/cases/{case.id}/decisions", json={"by": "adam", "decided": "x", "why": "y"})
                assert refused.status_code in (503, 504), refused.text
                assert site.decisions.of(case.id) == [] and len(hub.cases()) == 1
                await site.accept(next(c.id for c in site.cases() if c.id != case.id), "adam")
                await sigint.publish("sigint.alert.closed", {"alert_id": "a-1"})
                await eventually(lambda: site.case(case.id).state is CaseState.CLOSED)

                link.up()
                await eventually(lambda: len(hub.cases()) == 2 and hub.cases(state=CaseState.CLOSED), 40)
                await asyncio.sleep(2)  # the alerts that reach the hub's stream late open nothing either
                assert {c.id: (c.state, c.triage) for c in hub.cases()} == {c.id: (c.state, c.triage) for c in site.cases()}
                assert all(c.copied for c in hub.cases()) and site.decisions.of(case.id) == []
        finally:
            await hub.stop()
            await site.stop()


async def test_a_big_case_at_a_site_is_looked_back_on_at_the_hub() -> None:
    async with pair(site={"retrospectives": {"priority": "low"}}) as p:
        await p.alert()
        [case] = p.site.cases()
        await p.site.accept(case.id, "adam")
        await p.alert("closed")
        await p.copied()

        async def asked(who: str) -> list[str]:
            return [c["id"] for c in (await p.api.get("/cases", params={"retrospective_owed_by": who})).json()]

        assert await asked("adam") == [case.id] and await asked("kim") == []
        assert (await p.api.get("/retrospectives")).json() == []
        said = {"by": "adam", "lesson": "Check the pilot light", "follow_ups": ["Clean it"]}
        r = await p.api.post(f"/cases/{case.id}/retrospective", json=said)
        assert r.status_code == 201, r.text
        assert await asked("adam") == [] and p.site.retrospectives.of(case.id) and p.hub.retrospectives.of(case.id) is None
        [learned] = (await p.api.get("/retrospectives", params={"entity": "ent_FURNACE"})).json()
        assert (learned["case_id"], learned["lesson"]) == (case.id, "Check the pilot light")
        assert {c.title for c in p.site.cases()} >= {"Clean it"}, "what is left to do is a case at the site"


async def test_nothing_to_learn_is_passed_on_too() -> None:
    async with pair(site={"retrospectives": {"priority": "low"}}) as p:
        await p.alert()
        [case] = p.site.cases()
        await p.site.accept(case.id, "adam")
        await p.alert("closed")
        await p.copied()
        r = await p.api.post(f"/cases/{case.id}/retrospective/skip", json={"by": "adam"})
        assert r.status_code == 200 and p.site.case(case.id).retrospective_owed_by is None


async def test_a_hub_that_took_copies_before_it_knew_retrospectives_has_them_after() -> None:
    """The site was updated first, and doesn't send a case again until it changes."""
    async with pair(site={"retrospectives": {"priority": "low"}}) as p:
        for alert in ("a-1", "a-2"):
            await p.alert(alert=alert)
            await p.site.accept(p.site.cases()[0].id, "adam")
            await p.alert("closed", alert)
        [asked, learned] = [c.id for c in p.site.cases()]
        await p.site.look_back(learned, "adam", RetrospectiveWritten(lesson="Check the pilot light"))
        await p.copied()
        db = p.hub.db
        for column in ("asks", "learned"):
            db.execute(f"ALTER TABLE dispatch_copies DROP COLUMN {column}")
        after = DispatchService(p.hub.file, db, MemoryBus("dispatch", "lake"))
        assert [c.id for c in after.cases(retrospective_owed_by="adam")] == [asked]
        assert [r.case_id for r in after.find_retrospectives()] == [learned]
