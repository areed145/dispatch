"""Rule changes: what a person says about the page rules and triggers a file or a setup brings (areed145/dispatch#68)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dispatch.app import create_app
from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database
from dispatch.errors import WorkError
from dispatch.models import CaseState
from dispatch.rules import RuleChange
from dispatch.service import DispatchService

from .test_recipients import NODE, deliver, pages, rule, went_off
from .test_setups import setup

DOOR: dict[str, Any] = {
    "name": "door-opened", "match": "sigint.*.alert.opened", "when": {"data.record": "front-door"}, "to": "on-call",
    "quiet": True,
    "title": "{data[summary]} opened", "message": "At {site}",
}  # fmt: skip
ASKED: dict[str, Any] = {
    "name": "to-approve", "match": "sigint.*.alert.opened", "answered_by": ["sigint.*.alert.closed"], "ref": "data.alert_id",
    "to": "on-call", "title": "Approve", "when": {"data.record": "ask"},
}  # fmt: skip


def with_rules(*rules: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return NODE | {"paging": NODE["paging"] | {"events": list(rules)}} | kw


async def node(db: Database | None = None, *rules: dict[str, Any], **kw: Any) -> DispatchService:
    cfg = Config.model_validate(with_rules(*(rules or (DOOR, ASKED)), **kw))
    svc = DispatchService(cfg, db or Database("memory"), MemoryBus("dispatch", "lake"))
    await svc.connect()
    return svc


def change(**kw: Any) -> RuleChange:
    return RuleChange.model_validate(kw)


async def told(svc: DispatchService) -> list[tuple[Any, ...]]:
    svc.page(datetime.now(UTC) + timedelta(minutes=1))
    return [(p["title"], p["to"], p["quiet"]) for p in await pages(svc)]


def door(i: str) -> Any:
    return went_off(i, **{"class": "event", "summary": "Front door"})


async def test_every_rule_is_listed_with_where_it_comes_from() -> None:
    svc = await node()
    await svc.set_up("hewie", setup(paging={"events": [DOOR | {"name": "hewie-door"}]}, on_call={}, roles={}), "adam")
    rows = {r.id: r for r in svc.standing_rules()}
    assert {i: r.site for i, r in rows.items()} == {
        "page:door-opened": None, "page:to-approve": None, "page:hewie-door": "hewie",
        "trigger:sigint-alarms": None, "trigger:hewie-alarms": "hewie",
    }  # fmt: skip
    one = rows["page:door-opened"]
    assert (one.on, one.to, one.quiet, one.version, one.change, one.match) == (True, "on-call", True, 0, None, [DOOR["match"]])
    assert one.can == ["on", "to", "title", "message"] and rows["trigger:sigint-alarms"].can == ["on"]
    assert (rows["trigger:sigint-alarms"].to, rows["trigger:sigint-alarms"].process) == ("on-call", "alarm")


async def test_a_page_rule_that_is_off_tells_nobody_until_it_is_on_again() -> None:
    svc = await node()
    await deliver(svc, door("a-1"))
    assert await told(svc) == [("Front door opened", ["adam"], True)]
    plan = await svc.change_rule("page:door-opened", change(on=False), "adam", version=0)
    assert plan.changed and not plan.rule.on and (plan.rule.version, plan.rule.by) == (1, "adam")
    await deliver(svc, door("a-2"))
    assert len(await told(svc)) == 1
    back = await svc.restore_rule("page:door-opened", "adam", version=1)
    assert back.changed and back.rule.on and (back.rule.version, back.rule.change) == (2, None)
    await deliver(svc, door("a-3"))
    assert len(await told(svc)) == 2
    events = [(e.kind, e.data["rule"], e.data["on"]) for e in svc.bus.published if ".rule." in e.kind]  # type: ignore[attr-defined]
    assert events == [("work.rule.changed", "page:door-opened", False), ("work.rule.restored", "page:door-opened", True)]


async def test_a_page_rule_goes_to_someone_else_in_other_words() -> None:
    svc = await node()
    await svc.change_rule("page:door-opened", change(to="owner", title="Someone is at {site}"), "adam", version=0)
    await deliver(svc, door("a-1"))
    assert await told(svc) == [("Someone is at hewie", ["sam"], True)]
    row = svc.standing_rule("page:door-opened")
    assert row.own["title"] == DOOR["title"] and (row.to, row.own["to"]) == ("owner", "on-call")


async def test_what_was_asked_before_a_rule_went_off_is_still_answered() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1", "ask", **{"class": "event"}))
    await told(svc)
    await svc.change_rule("page:to-approve", change(on=False), "adam", version=0)
    await deliver(svc, went_off("a-1", "ask", "closed"))
    assert [r["state"] for r in svc.db.query("SELECT state FROM dispatch_pages")] == ["answered"]


async def test_a_trigger_that_is_off_opens_nothing_and_still_clears() -> None:
    svc = await node()
    await deliver(svc, went_off("a-1", "freezer"))
    await svc.set_recipient("front-door", rule(), "adam")
    plan = await svc.change_rule("trigger:sigint-alarms", change(on=False), "adam", version=0, dry_run=True)
    assert plan.warnings[1].endswith("recipient rule: front-door") and svc.standing_rule("trigger:sigint-alarms").on
    await svc.change_rule("trigger:sigint-alarms", change(on=False), "adam", version=0)
    await deliver(svc, went_off("a-2", "freezer"), went_off("a-3"), went_off("a-1", "freezer", "closed"))
    assert [c.state for c in svc.cases()] == [CaseState.CLOSED]
    with pytest.raises(ValueError, match="turned off"):
        await svc.set_recipient("window", rule(), "adam")


async def test_what_a_change_cant_say() -> None:
    svc = await node()
    for of, said, why in (
        ("page:door-opened", {"to": "nobody"}, "nobody holds 'nobody'"),
        ("page:door-opened", {"quiet": False}, "can't take another quiet"),
        ("page:to-approve", {"quiet": True}, "can't take another quiet"),
        ("trigger:sigint-alarms", {"to": "owner"}, "can't take another to"),
    ):
        with pytest.raises(ValueError, match=why):
            await svc.change_rule(of, change(**said), "adam", version=0)
    for words in ("{", "{}", "{data.__class__}", "{data[a].b}", "{title:>999999}", "{title!r}", "{other}"):
        with pytest.raises(ValueError, match="template|can't say"):
            change(title=words)
    change(title="{{ {data[new_state][name]} at {site}, {time}")
    with pytest.raises(ValueError, match="not an agent"):
        change(to="agent:seer")
    with pytest.raises(WorkError, match="is an agent"):
        await svc.change_rule("page:door-opened", change(on=False), "agent:seer", version=0)
    assert all(r.version == 0 for r in svc.standing_rules())


async def test_nobodys_change_is_lost_unseen_and_the_same_one_changes_nothing() -> None:
    svc = await node()
    await svc.change_rule("page:door-opened", change(on=False), "adam", version=0)
    with pytest.raises(WorkError, match="at version 1, not 0"):
        await svc.change_rule("page:door-opened", change(to="owner"), "sam", version=0)
    assert not (await svc.change_rule("page:door-opened", change(on=False), "sam", version=0)).changed
    same = await svc.change_rule("page:door-opened", change(to="on-call", title=DOOR["title"]), "adam", version=1)
    assert same.changed and same.rule.change is None  # what the site says too isn't a change


async def test_a_change_to_a_role_nobody_holds_any_more_goes_where_the_site_says(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path}/d.db"
    svc = await node(Database(url))
    await svc.change_rule("page:door-opened", change(to="owner"), "adam", version=0)
    await svc.stop()
    svc = await node(Database(url), roles={"adam": ["on-call", "ops"]})
    assert "nobody holds 'owner'" in str(svc.standing_rule("page:door-opened").note)
    await deliver(svc, door("a-1"))
    assert await told(svc) == [("Front door opened", ["adam"], True)]
    await svc.stop()


async def test_a_change_outlives_the_same_setup_and_goes_with_the_rule() -> None:
    svc = await node()
    theirs = setup(paging={"events": [DOOR | {"name": "hewie-door"}]}, on_call={}, roles={})
    await svc.set_up("hewie", theirs, "adam")
    await svc.change_rule("page:hewie-door", change(on=False), "adam", version=0)
    await svc.set_up("hewie", theirs.model_copy(update={"roles": {"kim": ["owner"]}}), "adam")
    assert not svc.standing_rule("page:hewie-door").on
    gone = setup(on_call={}, roles={}, paging={})
    assert "goes with it" in str((await svc.set_up("hewie", gone, "adam", dry_run=True)).warnings)
    await svc.set_up("hewie", gone, "adam")
    await svc.set_up("hewie", theirs, "adam")
    assert svc.standing_rule("page:hewie-door").on and svc.standing_rule("page:hewie-door").version == 2


async def test_rules_that_share_a_name_go_off_together() -> None:
    svc = await node(None, DOOR, DOOR | {"when": {"data.record": "back-door"}})
    assert [(r.id, len(r.match), r.can) for r in svc.standing_rules()][0] == ("page:door-opened", 2, ["on", "to"])
    await svc.change_rule("page:door-opened", change(on=False), "adam", version=0)
    await deliver(svc, door("a-1"), went_off("a-2", "back-door", **{"class": "event"}))
    assert await told(svc) == []


def test_the_api() -> None:
    with TestClient(create_app(Config.model_validate(with_rules(DOOR)))) as c:
        at = "/api/standing-rules/page:door-opened"
        assert [r["id"] for r in c.get("/api/standing-rules").json()] == ["page:door-opened", "trigger:sigint-alarms"]
        assert c.put(at, json={"on": False}).status_code == 422  # which version?
        assert c.put(at + "?version=0&dry_run=true", json={"on": False}).json()["rule"]["on"] is False
        assert c.get(at).json()["on"] is True
        assert c.put(at + "?version=0&by=adam", json={"on": False}).json()["rule"]["version"] == 1
        assert c.put(at + "?version=0", json={"to": "owner"}).status_code == 409
        assert c.put(at + "?version=1", json={"to": "nobody"}).status_code == 422
        assert c.get("/api/standing-rules/page:other").status_code == 404
        assert c.delete(at + "?version=1&by=agent:seer").status_code == 409
        assert c.delete(at + "?version=1&by=adam").json()["rule"]["on"] is True


async def test_an_alarm_soon_after_a_trigger_is_on_again_gets_a_case_that_stays_open() -> None:
    plain = {k: v for k, v in NODE["triggers"][0].items() if k not in ("feedback", "key")}  # keyed on the thing, as by default
    svc = await node(triggers=[plain])
    await svc.change_rule("trigger:sigint-alarms", change(on=False), "adam", version=0)
    await deliver(svc, went_off("a-1"), went_off("a-1", kind="closed"))
    await svc.restore_rule("trigger:sigint-alarms", "adam", version=1)
    await deliver(svc, went_off("a-2"))
    assert [c.state for c in svc.cases()] == [CaseState.OPEN]


async def test_a_change_to_the_files_rule_isnt_one_to_a_sites_of_the_same_name(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path}/d.db"
    svc = await node(Database(url))
    await svc.change_rule("page:door-opened", change(on=False), "adam", version=0)
    await svc.stop()
    svc = await node(Database(url), ASKED)  # the file doesn't have it any more
    await svc.set_up("hewie", setup(paging={"events": [DOOR]}, on_call={}, roles={}), "adam")
    row = svc.standing_rule("page:door-opened")
    assert (row.on, row.site, row.change, row.version) == (True, "hewie", None, 1)
    await deliver(svc, door("a-1"))
    assert ("Front door opened", ["adam"], True) in await told(svc)
    await svc.stop()


async def test_a_rule_made_quiet_stays_quiet_when_the_first_level_has_nobody() -> None:
    levels = {"on-call": [{"to": "day"}, {"to": "owner", "after": "5m"}]}
    loud = {k: v for k, v in DOOR.items() if k != "quiet"}
    cfg = with_rules(loud, paging={"batch": "0s", "escalation": levels, "events": [loud]})
    day = (datetime.now(UTC) + timedelta(days=3)).strftime("%a").lower()
    rotas = {"timezone": "UTC", "rotas": {"day": [{"people": ["kim"], "days": [day]}]}}
    svc = DispatchService(Config.model_validate(cfg | {"on_call": rotas}), Database("memory"), MemoryBus("dispatch", "lake"))
    await svc.connect()
    await svc.change_rule("page:door-opened", change(quiet=True), "adam", version=0)
    await deliver(svc, door("a-1"))
    assert await told(svc) == [("Front door opened", ["sam"], True)]


async def test_a_change_another_release_kept_is_left_alone_and_said() -> None:
    svc = await node()
    await svc.change_rule("page:door-opened", change(on=False), "adam", version=0)
    svc.db.execute("UPDATE dispatch_rule_changes SET body = ?", ('{"on": false, "later": 1}',))
    row = svc.standing_rule("page:door-opened")
    assert row.on and "another release" in str(row.note) and row.version == 1
    await deliver(svc, door("a-1"))
    assert len(await told(svc)) == 1
    back = await svc.restore_rule("page:door-opened", "adam", version=1)
    assert back.changed and back.rule.note is None and not svc._lost_words()


async def test_a_setup_that_takes_a_changes_role_away_says_so() -> None:
    svc = await node()
    await svc.set_up("hewie", setup(roles={"kim": ["porch"]}, on_call={}, paging={}), "adam")
    await svc.change_rule("page:door-opened", change(to="porch"), "adam", version=0)
    plan = await svc.set_up("hewie", setup(roles={}, on_call={}, paging={}), "adam", dry_run=True)
    assert "nobody holds 'porch'" in str(plan.warnings)


async def test_a_quiet_page_isnt_sent_to_a_role_that_is_paged_too_late(tmp_path: Path) -> None:
    loud = {k: v for k, v in DOOR.items() if k != "quiet"}
    url = f"sqlite:///{tmp_path}/d.db"
    svc = await node(Database(url), loud)
    await svc.change_rule("page:door-opened", change(to="owner", quiet=True), "adam", version=0)
    await svc.stop()
    levels = {"on-call": [{"to": "on-call"}], "owner": [{"to": "owner", "after": "15m"}]}
    svc = await node(Database(url), paging={"batch": "0s", "escalation": levels, "events": [loud]})
    await deliver(svc, door("a-1"))
    assert await told(svc) == [("Front door opened", ["adam"], True)]
    await svc.stop()
