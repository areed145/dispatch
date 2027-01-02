"""Living with a known fault: an alarm shelved for a while, and a repair that is deferred (areed145/relay#54, areed145/relay#68).

A person *shelves* one alarm until a time, with a reason. While it is shelved it opens no case and pages nobody, and a case
that is only about shelved alarms neither pages nor runs late. Its source goes on judging it, and every time it goes off is
kept here. When the time is up, or a person returns it sooner, an alarm that is still on opens its case as if it had just
come in.

A person *defers* a case whose fault can't be repaired now: until a due date, with a reason and the limits that hold
meanwhile. Its alarms are shelved for as long, and its steps are due when the deferral is. On that day they escalate.

    shelving:
      longest: 24h             # an alarm can't be shelved for longer than this; a repair that takes longer is deferred, and
                               # an alarm of one thing that has no case is put off, as a deferral would be
      never: [gas-high]        # alarms, by the name their trigger's ``record`` gives them, that can't be shelved at all
    deferral:
      longest: 90d
      approve_by: supervisor   # only whoever holds this role may defer (default: any person)

Both always end. Nothing here hides an alarm until somebody remembers it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, field_validator
from relay import Envelope, new_id

from .db import dumps, iso, loads, now, parse_time
from .errors import WorkError
from .models import ActorKind, Aside, Case, CaseState, Triage
from .second_person import SecondPersonConfig, WaitingChange, not_theirs
from .settings import Model, parse_duration

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.shelf")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_shelved (
  id          TEXT PRIMARY KEY,
  alarm       TEXT NOT NULL,
  entity      TEXT,
  site        TEXT,
  title       TEXT NOT NULL,
  case_id     TEXT,
  deferral_id TEXT,
  members     TEXT NOT NULL,
  reason      TEXT NOT NULL,
  by          TEXT NOT NULL,
  at          TEXT NOT NULL,
  said        TEXT NOT NULL,
  until       TEXT NOT NULL,
  ended       TEXT,
  ended_by    TEXT,
  why         TEXT,
  agreed      TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_shelved_ended ON dispatch_shelved (ended);
CREATE TABLE IF NOT EXISTS dispatch_shelved_alerts (
  shelved_id TEXT NOT NULL REFERENCES dispatch_shelved (id),
  source     TEXT NOT NULL,
  member     TEXT NOT NULL,
  state      TEXT NOT NULL,
  times      INTEGER NOT NULL,
  into_case  TEXT,
  at         TEXT NOT NULL,
  message    TEXT NOT NULL,
  PRIMARY KEY (shelved_id, source, member)
);
CREATE INDEX IF NOT EXISTS dispatch_shelved_alerts_state ON dispatch_shelved_alerts (state, source, member);
CREATE TABLE IF NOT EXISTS dispatch_deferrals (
  id       TEXT PRIMARY KEY,
  case_id  TEXT NOT NULL REFERENCES dispatch_cases (id),
  title    TEXT NOT NULL,
  reason   TEXT NOT NULL,
  limits   TEXT NOT NULL,
  members  TEXT NOT NULL,
  dues     TEXT NOT NULL,
  by       TEXT NOT NULL,
  at       TEXT NOT NULL,
  due      TEXT NOT NULL,
  ended    TEXT,
  ended_by TEXT,
  why      TEXT,
  agreed   TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_deferrals_case ON dispatch_deferrals (case_id, ended)
"""

MOST_LIMITS, LONG = 10, 500  # limits a deferral may have, and characters in one or in a reason


class ShelvingConfig(Model):
    longest: str = "24h"
    never: list[str] = Field(default_factory=list)

    @field_validator("longest")
    @classmethod
    def _longest(cls, v: str) -> str:
        return _some_time(v)


class DeferralConfig(Model):
    longest: str = "90d"
    approve_by: str | None = None

    @field_validator("longest")
    @classmethod
    def _longest(cls, v: str) -> str:
        return _some_time(v)


def _some_time(v: str) -> str:
    if parse_duration(v) <= timedelta(0):
        raise ValueError("longest must be longer than zero")
    return v


class Shelved(BaseModel):
    """One alarm that a person shelved."""

    id: str
    alarm: str = Field(description="The alarm's name: its record")
    entity: str | None = Field(
        None, description="Only when it is about this thing, or about none when empty; None is wherever it goes off"
    )
    title: str
    case_id: str | None = Field(None, description="The case it was shelved from")
    deferral_id: str | None = Field(None, description="The deferral it is out of service for")
    reason: str
    by: str
    at: datetime
    until: datetime
    ended: datetime | None = None
    ended_by: str | None = None
    why: str | None = Field(
        None,
        description="How it ended: expired, returned, resumed, due, closed, or never: it may not be shelved any more",
    )
    times: int = Field(0, description="How often it went off while shelved")
    on: int = Field(0, description="How many of those are still on")
    site: str | None = Field(None, description="Only when it is judged at this site; None is at every site worked here")
    agreed_by: list[str] = Field(default_factory=list, description="Who agreed, for one that takes two people")


class Deferral(BaseModel):
    """A repair that a person put off."""

    id: str
    case_id: str
    title: str
    reason: str
    limits: list[str] = Field(default_factory=list, description="What must or must not be done meanwhile")
    by: str
    at: datetime
    due: datetime
    ended: datetime | None = None
    ended_by: str | None = None
    why: str | None = Field(None, description="How it ended: due, resumed, closed or replaced")
    alarms: list[str] = Field(default_factory=list, description="The alarms out of service for it")
    still_ring: list[str] = Field(
        default_factory=list,
        description="The case's alarms that still ring: never shelved here, or without a name to shelve them by",
    )
    site: str | None = Field(None, description="The site whose Dispatch has it, when that isn't this one")
    agreed_by: list[str] = Field(default_factory=list, description="Who agreed, when it takes two people")


def _said(what: str, text: str, need: str) -> str:
    text = text.strip()
    if not text:
        raise WorkError(need)
    if len(text) > LONG:
        raise WorkError(f"{what} is at most {LONG} characters")
    return text


def _until(at: datetime, longest: str, what: str, instead: str) -> datetime:
    if at.tzinfo is None:
        raise WorkError("a time needs its offset, such as 2026-12-24T18:00:00-06:00")
    t = now()
    if at <= t:
        raise WorkError(f"{what} ends in the future")
    if at > t + parse_duration(longest) + timedelta(minutes=5):  # it may be a phone that says until when, and its clock
        raise WorkError(f"{what} is for at most {longest}{instead}")
    return at


def _covers(s: dict[str, Any], alarm: Any, entities: list[str], site: str | None) -> bool:
    """Whether what is shelved is this alarm, about these things at this site."""
    if s["alarm"] != alarm or s["site"] not in (None, site):
        return False
    return s["entity"] is None or (s["entity"] in entities if s["entity"] else not entities)


def _holds(s: dict[str, Any], case: Case, member: str) -> bool:
    """Whether an alert was set aside with what is shelved, from its case, or in another one as ``<case>/<alert>``."""
    return (member if s["case_id"] == case.id else f"{case.id}/{member}") in loads(s["members"])


class Shelf:
    """What is shelved and deferred, over the service's own tables."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)
        self._giving = asyncio.Lock()

    # -- reads -------------------------------------------------------------------------------------------------
    def _shelved(self, where: str = "1=1", args: Iterable[Any] = ()) -> list[Shelved]:
        rows = self.db.query(f"SELECT * FROM dispatch_shelved WHERE {where} ORDER BY until, id", list(args))
        out = []
        for r in rows:
            n = self.db.query(  # a trigger and a page rule can both have heard it
                "SELECT source, SUM(times) AS n, SUM(CASE WHEN state = 'open' THEN 1 ELSE 0 END) AS still "
                "FROM dispatch_shelved_alerts WHERE shelved_id = ? GROUP BY source",
                (r["id"],),
            )
            times, on = (max((int(x[k]) for x in n), default=0) for k in ("n", "still"))
            out.append(Shelved.model_validate(r | {"times": times, "on": on, "agreed_by": loads(r["agreed"]) or []}))
        return out

    def shelved(self, *, ended: bool = False) -> list[Shelved]:
        """What is shelved now, here and at the sites this one has copies from, the first to come back first. With ``ended``,
        what was shelved here before too."""
        there = [Shelved.model_validate(x) for x in self.svc.sites.aside("shelved")]
        return sorted([*self._shelved("1=1" if ended else "ended IS NULL"), *there], key=lambda s: s.until)

    def _deferrals(self, where: str = "1=1", args: Iterable[Any] = ()) -> list[Deferral]:
        out = []
        for r in self.db.query(f"SELECT * FROM dispatch_deferrals WHERE {where} ORDER BY due, id", list(args)):
            alarms = self.db.query(
                "SELECT DISTINCT alarm FROM dispatch_shelved WHERE deferral_id = ? AND COALESCE(why, '') != 'never' "
                "ORDER BY alarm",
                (r["id"],),
            )
            case = self.svc.case(r["case_id"])
            own = [(self.name_of(x, case), x["title"]) for x in self._own_alerts(case)]
            still = sorted({a or title for a, title in own if a is None or a in self.svc.cfg.shelving.never})
            out.append(
                Deferral.model_validate(
                    r
                    | {
                        "limits": loads(r["limits"]),
                        "agreed_by": loads(r["agreed"]) or [],
                        "alarms": [a["alarm"] for a in alarms if a["alarm"] not in self.svc.cfg.shelving.never],
                        "still_ring": still,
                    }
                )
            )
        return out

    def deferrals(self, *, ended: bool = False) -> list[Deferral]:
        """The repairs that are put off now, here and at the sites this one has copies from, the first due first."""
        there = [Deferral.model_validate(x) for x in self.svc.sites.aside("deferrals")]
        return sorted([*self._deferrals("1=1" if ended else "ended IS NULL"), *there], key=lambda d: d.due)

    def own(self) -> dict[str, list[dict[str, Any]]]:
        """What is set aside at this site, for its hub."""
        shelved, deferrals = self._shelved("ended IS NULL"), self._deferrals("ended IS NULL")
        return {
            "shelved": [s.model_dump(mode="json") for s in shelved],
            "changes": [w.model_dump(mode="json") for w in self.svc.second.own()],
            "deferrals": [d.model_dump(mode="json") for d in deferrals],
        }

    def deferral_of(self, case_id: str) -> Deferral | None:
        return next(iter(self._deferrals("case_id = ? AND ended IS NULL", (case_id,))), None)

    def _own_alerts(self, case: Case) -> list[dict[str, Any]]:
        """The alerts a case is about, with those of a case that a person merged in. Not its knock-ons: each of those is an alarm
        about something else, which may go off for a reason of its own."""
        return self.db.query(
            "SELECT * FROM dispatch_alerts WHERE case_id = ? AND joined IN ('opened', 'repeated', 'merged') ORDER BY at, member",
            (case.id,),
        )

    def _alarms(self, case: Case, members: set[str] | None = None) -> list[tuple[str, str, str, str]]:
        """A case's own alarms, or those of some of its alerts: each one's name, the thing it is about (empty for none), its site
        and its title."""
        out: dict[tuple[str, str, str], str] = {}
        for r in self._own_alerts(case):
            if (members is None or r["member"] in members) and (alarm := self.name_of(r, case)):
                out.setdefault((alarm, next(iter(loads(r["entities"])), ""), self._judged_at(r, case)), r["title"])
        return [(*what, title) for what, title in out.items()]

    @staticmethod
    def _judged_at(r: dict[str, Any], case: Case) -> str:
        """The site an alert came from. One kept before alerts had it goes by its case."""
        return str(r["site"] or (case.data.get("_source") or {}).get("site") or case.site)

    @staticmethod
    def name_of(r: dict[str, Any], case: Case) -> str | None:
        """The name of the alarm an alert is from. One kept before alerts had it goes by what started it."""
        if r["alarm"]:
            return str(r["alarm"])
        if r["site"]:
            return None  # its trigger found no name in it
        started = loads(r["start"])["data"] if r["start"] else case.data if r["joined"] == "opened" else {}
        found = started.get("record")
        return found if isinstance(found, str) and found else None

    def _active(self) -> list[dict[str, Any]]:
        """What is shelved now, the last to come back first. An alarm the site has since made one that is never shelved isn't."""
        rows = self.db.query("SELECT * FROM dispatch_shelved WHERE ended IS NULL ORDER BY until DESC, id")
        return [r for r in rows if r["alarm"] not in self.svc.cfg.shelving.never]

    def _covers(self, s: dict[str, Any], alarm: Any, entities: list[str], site: str | None) -> bool:
        """What is shelved everywhere leaves out what an exercise lists for two people: there it is shelved by naming the site."""
        return _covers(s, alarm, entities, site) and not (s["site"] is None and self.svc.second.only_there(str(alarm), site))

    def covers(self, alarm: Any, entities: list[str], site: str | None) -> bool:
        """Whether an alarm about these things at this site is shelved."""
        return any(self._covers(s, alarm, entities, site) for s in self._active())

    def aside(self, case: Case) -> Aside | None:
        """Why a case is quiet now: it is deferred, or a person shelved every alarm in it that is still on. When none is on, it
        is quiet while the alarms it is about are shelved. An alarm that joins it and isn't makes it loud again. A deferral quiets
        its own case only, and once a case's repair has come due, only what a person shelves after that does."""
        if case.state is not CaseState.OPEN:
            return None
        put_off = self.db.one("SELECT * FROM dispatch_deferrals WHERE case_id = ? AND ended IS NULL", (case.id,))
        shelved = self._on_shelf(case)
        if not shelved and put_off is None:
            return None
        known = set(loads(put_off["members"])) if put_off else set()
        about = self._alerts(case)

        def cover(member: str) -> dict[str, Any] | None:
            r = about.get(member)
            return next((s for s in shelved if _holds(s, case, member) or r and self._names(s, r, case)), None)

        by: list[dict[str, Any]] = []
        for member, state in (case.data.get("_alerts") or {}).items():
            if state != "open" or member in known:
                continue
            if (found := cover(member)) is None:
                return None
            by.append(found)
        if put_off:
            return Aside(
                kind="deferred",
                id=put_off["id"],
                since=put_off["at"],
                until=put_off["due"],
                by=put_off["by"],
                reason=put_off["reason"],
                limits=loads(put_off["limits"]),
                case_id=case.id,
                agreed_by=loads(put_off["agreed"]) or [],
            )
        if not by:
            by = [s for s in shelved if s["case_id"] == case.id]
        if not by:
            own = [cover(r["member"]) for r in self._own_alerts(case)]
            by = [s for s in own if s] if all(own) else []
        if not by:
            return None
        first = min(by, key=lambda s: str(s["until"]))
        since = max(str(s["at"]) for s in by)
        return Aside(
            kind="shelved",
            id=first["id"],
            since=since,
            until=first["until"],
            by=first["by"],
            reason=first["reason"],
            case_id=first["case_id"],
            agreed_by=loads(first["agreed"]) or [],
        )

    def _alerts(self, case: Case) -> dict[str, dict[str, Any]]:
        return {r["member"]: r for r in self.db.query("SELECT * FROM dispatch_alerts WHERE case_id = ?", (case.id,))}

    def _names(self, s: dict[str, Any], r: dict[str, Any], case: Case) -> bool:
        """Whether what is shelved names the alarm that an alert in a case is from."""
        return self._covers(s, self.name_of(r, case), loads(r["entities"]), self._judged_at(r, case))

    def _on_shelf(self, case: Case) -> list[dict[str, Any]]:
        """What a person shelved that counts for a case: not what a deferral did, and once the case's repair has come due, only
        what was shelved after that."""
        shelved = [s for s in self._active() if s["deferral_id"] is None]
        if not shelved:
            return []
        fell = self.db.one("SELECT MAX(ended) AS at FROM dispatch_deferrals WHERE case_id = ? AND why = 'due'", (case.id,))
        return [s for s in shelved if not fell or not fell["at"] or s["said"] > fell["at"]]

    def seen_again(self, case: Case, member: str, alarm: Any, same: str | None) -> bool:
        """An alert joined a case. When it is the same alarm as one that is on there and that a person set aside, it is set
        aside with that one until it clears itself. True when it is, so nobody has to hear of it. It is settled here, once:
        what is shelved later says nothing about the other ways an alarm is seen. ``same`` is the alert it names."""
        if alarm in self.svc.cfg.shelving.never or not self._any():
            return False
        about, states, opened = self._alerts(case), case.data.get("_alerts") or {}, case.data.get("_group") or {}
        links = [(m, (loads(r["start"])["group"] or {}).get("same")) for m, r in about.items() if r["start"] and m != member]
        links += [(member, same)] + ([(opened["member"], opened["same"])] if opened.get("member") not in (None, member) else [])
        ways = [member]
        for one in ways:  # it grows meanwhile: one can name another that names a third
            ways += {b if one == a else a for a, b in links if a and b and one in (a, b)} - set(ways)
        others = [m for m in ways[1:] if m in about and states.get(m) == "open"]
        if not others:
            return False
        known = False
        for d in self.db.query("SELECT id, members FROM dispatch_deferrals WHERE case_id = ? AND ended IS NULL", (case.id,)):
            if any(m in loads(d["members"]) for m in others):
                known = True
                self._with("dispatch_deferrals", d, member)
        for s in self._on_shelf(case):
            if any(_holds(s, case, m) or self._names(s, about[m], case) for m in others):
                known = True
                self._with("dispatch_shelved", s, member if s["case_id"] == case.id else f"{case.id}/{member}")
        return known

    def _with(self, table: str, r: dict[str, Any], member: str) -> None:
        kept = dumps(list(dict.fromkeys([*loads(r["members"]), member])))
        self.db.execute(f"UPDATE {table} SET members = ? WHERE id = ?", (kept, r["id"]))

    # -- shelving ----------------------------------------------------------------------------------------------
    @staticmethod
    def _a_person(by: str, what: str) -> None:
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError(f"{what} is a person's to decide, and {by} isn't one")

    def _put(
        self,
        alarm: str,
        entity: str | None,
        site: str | None,
        title: str,
        by: str,
        until: datetime,
        reason: str,
        *,
        case: Case | None = None,
        members: list[str] | None = None,
        deferral_id: str | None = None,
        replaces: str | None = None,
        agreed: WaitingChange | None = None,
    ) -> str:
        """Shelve one alarm in the caller's transaction, or change how long one that a person shelved already stays so. What is
        shelved for a deferral is that deferral's, or that of the one it ``replaces``: it ends with it, whatever else is."""
        if alarm in self.svc.cfg.shelving.never:
            raise WorkError(f"{alarm} is never shelved at this site")
        same = [s for s in self._active() if (s["alarm"], s["entity"], s["site"]) == (alarm, entity, site)]
        mine = [s for s in same if s["deferral_id"] == replaces and (deferral_id or s["case_id"] == (case.id if case else None))]
        old = mine[0] if mine and (replaces or not deferral_id) else None
        ref = str(old["id"]) if old else f"shelved_{new_id()}"
        case_id = case.id if case else old["case_id"] if old else None
        kept = dumps(
            list(dict.fromkeys([*(loads(old["members"]) if old and old["case_id"] == case_id else []), *(members or [])]))
        )
        t, two = iso(now()), dumps(agreed.agreed if agreed else [])
        if old:
            self.db.execute(
                "UPDATE dispatch_shelved SET case_id = ?, deferral_id = ?, members = ?, reason = ?, by = ?, said = ?, until = ?, "
                "agreed = ? WHERE id = ?",
                (case_id, deferral_id, kept, reason, by, t, iso(until), two, ref),
            )
        else:
            self.db.execute(
                "INSERT INTO dispatch_shelved (id, alarm, entity, site, title, case_id, deferral_id, members, reason, by, "
                "at, said, until, agreed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ref, alarm, entity, site, title, case_id, deferral_id, kept, reason, by, t, t, iso(until), two),
            )
        self._event("shelved", self._one(ref), by)
        return ref

    def _one(self, shelved_id: str) -> Shelved:
        found = self._shelved("id = ?", (shelved_id,))
        if not found:
            if site := self.svc.sites.owner("shelved", shelved_id):
                raise WorkError(f"{shelved_id} is shelved at {site}: use the HTTP API here, which passes it on, or ask there")
            raise LookupError(f"nothing shelved {shelved_id!r}")
        return found[0]

    async def shelve(
        self,
        alarm: str,
        by: str,
        *,
        until: datetime,
        reason: str,
        entity: str | None = None,
        title: str = "",
        entity_name: str = "",
        put_off: bool = False,
        site: str | None = None,
        roles: Iterable[str] | None = None,
        agreed: WaitingChange | None = None,
    ) -> Shelved:
        """Shelve one alarm by its name: everywhere it goes off, or only on ``entity``, and only at ``site`` when that is given.
        A site that another Dispatch works is refused, because that one opens its cases.

        For longer than ``shelving.longest``, or when ``put_off`` says so, it is *put off*, like a repair and by its rules: on
        one thing only, and while no case is open about it. Its reason is a note on that thing, so ``by`` is reminded when it
        is over. An alarm that takes two people waits for the second one (:mod:`dispatch.second_person`)."""
        two = self.svc.second.alarm(alarm.strip(), site or None)
        if not two:
            self._a_person(by, "shelving an alarm")
        if site and self.svc.sites.works(site):
            raise WorkError(f"{site}'s own Dispatch opens its cases: shelve this alarm from one of its cases, or at {site}")
        why = _said("a reason", reason, "say why it is shelved")
        name = _said("an alarm's name", alarm, "say which alarm")
        if put_off and not entity:
            raise WorkError("say which thing: an alarm is put off on one thing only")
        far = bool(entity) and until.tzinfo is not None and until > now() + self._shelf_longest()
        long = put_off or far
        end = self._put_off_end(until, by, roles) if far else self._shelf_end(until)
        where = f"{name} at {site}" if site else f"{name} at every site, with no site named,"
        self.svc.keep_apart(by, site or None, where)
        for s in self._active():
            if s["deferral_id"] and (s["alarm"], s["entity"]) == (name, entity) and site in (None, s["site"]):
                raise WorkError(f"{s['title']} is out of service already, until its deferred repair is due: resume that instead")
        if two and agreed is None:
            self._not_never(name)
            if long and entity:
                self._no_case_about(name, entity)
            if not long:
                end = self._no_longer(two, end)
            args = {"alarm": name, "until": until, "reason": why, "entity": entity, "title": title, "entity_name": entity_name,
                    "put_off": long, "site": site, "roles": list(roles) if roles is not None else None}  # fmt: skip
            called = title.strip()[:LONG] or name
            on = f" on {entity_name.strip()}" if entity_name.strip() else ""
            self.svc.second.ask(
                "shelve", "|".join([name, entity or "", site or ""]), f"{'Put off' if long else 'Shelve'} {called}{on}", args, by,
                why, two, until=end, site=site or None,
                alarms=[{"id": name, "name": called, "entity": entity or None, "site": site or None}],
            )  # fmt: skip
        with self.db.transaction():
            if long and entity:
                self._no_case_about(name, entity)
            before = self._quiet_now()
            ref = self._put(name, entity or None, site or None, title.strip()[:LONG] or name, by, end, why, agreed=agreed)
            self._changed(before)
            if long and entity:
                self.svc.notes.why_put_off(ref, by, why, end, entity, (entity_name or title).strip()[:LONG] or name)
            else:
                self.svc.notes.back(ref, by)  # what it was put off for before
        return self._one(ref)

    def _no_case_about(self, name: str, entity: str) -> None:
        for case in self.svc.cases(state=CaseState.OPEN, entity=entity):
            if any((alarm, thing) == (name, entity) for alarm, thing, *_ in self._alarms(case)):
                raise WorkError(f"a case is open about it: put its repair off there instead ({case.title}, {case.id})")

    def _not_never(self, *alarms: str) -> None:
        for alarm in alarms:
            if alarm in self.svc.cfg.shelving.never:
                raise WorkError(f"{alarm} is never shelved at this site")

    @staticmethod
    def _no_longer(two: list[SecondPersonConfig], end: datetime) -> datetime:
        """Two people agree for a while, and then again. What is put off like a repair is as long as they agree on."""
        longest = min((x.longest for x in two), key=parse_duration)
        if end > now() + parse_duration(longest) + timedelta(minutes=5):
            raise WorkError(f"this alarm is shelved for {longest} at most, and then it is agreed again")
        return end

    def _listed(self, alarms: list[tuple[str, str, str, str]]) -> tuple[list[SecondPersonConfig], list[dict[str, Any]]]:
        """Those of a case's alarms that take two people, and the lists they are on."""
        lists, hit = [], []
        for alarm, entity, site, title in alarms:
            if found := self.svc.second.alarm(alarm, site):
                lists += found
                hit.append({"id": alarm, "name": title, "entity": entity or None, "site": site})
        return lists, hit

    def _goes_quiet(self, case: Case, *, never: bool = True) -> list[tuple[str, str, str, str]]:
        """Every alarm that setting a case aside takes out of service or makes quiet: its own, and its knock-ons that are on.
        ``never`` leaves out its own that are never shelved, which a deferral does too."""
        left = set() if never else set(self.svc.cfg.shelving.never)
        out = {a[:3]: a[3] for a in self._alarms(case) if a[0] not in left}
        on = set(self._open_members(case))
        for member, r in self._alerts(case).items():
            if member in on and (alarm := self.name_of(r, case)):
                out.setdefault((alarm, next(iter(loads(r["entities"])), ""), self._judged_at(r, case)), r["title"])
        return [(*what, title) for what, title in out.items()]

    @staticmethod
    def _as_agreed(agreed: WaitingChange | None, hit: list[dict[str, Any]]) -> None:
        """Whoever agreed saw which alarms it was about. One that joined the case since was never agreed on."""
        seen = [(a["id"], a.get("entity"), a.get("site")) for a in agreed.alarms] if agreed else []
        if agreed and (new := [a for a in hit if (a["id"], a["entity"], a["site"]) not in seen]):
            raise WorkError(f"{new[0]['name']} is in this case since it was asked for, and takes two people too: ask again")

    def _shelf_longest(self) -> timedelta:
        return parse_duration(self.svc.cfg.shelving.longest) + timedelta(minutes=5)  # as _until allows

    def _put_off_end(self, until: datetime, by: str, roles: Iterable[str] | None) -> datetime:
        cfg = self.svc.cfg.deferral
        if not self._may_defer(by, roles):
            raise WorkError(
                f"only whoever is {cfg.approve_by} may put an alarm off for longer than {self.svc.cfg.shelving.longest}"
            )
        return _until(until, cfg.longest, "putting an alarm off", "")

    def _shelf_end(self, until: datetime) -> datetime:
        return _until(until, self.svc.cfg.shelving.longest, "shelving", ". To live with a fault for longer, defer its repair")

    async def shelve_case(
        self, case_id: str, by: str, *, until: datetime, reason: str, agreed: WaitingChange | None = None
    ) -> dict[str, Any]:
        """Shelve a case's own alarms, each only on the thing it is about there. The case itself goes quiet with them, knock-ons
        and all, but a knock-on that goes off again rings."""
        case = self.svc.case(case_id)
        two, hit = self._listed(self._goes_quiet(case))
        self._as_agreed(agreed, hit)
        if not two:
            self._a_person(by, "shelving an alarm")
        why, end = _said("a reason", reason, "say why it is shelved"), self._shelf_end(until)
        if two and agreed is None:
            self.svc.theirs_too(by, case)
            if self.deferral_of(case.id):
                raise WorkError("this case is deferred, so its alarms are out of service already")
            self._not_never(*(a for a, *_ in self._alarms(case)))
            self.svc.second.ask(
                "shelve-case", case.id, f"Shelve {case.title}", {"case_id": case.id, "until": until, "reason": why}, by, why, two,
                until=self._no_longer(two, end), site=hit[0]["site"], alarms=hit,
            )  # fmt: skip
        with self.db.transaction():
            case = self.svc.case(case_id)
            self.svc.theirs_too(by, case)
            if self.deferral_of(case.id):
                raise WorkError("this case is deferred, so its alarms are out of service already")
            if not (alarms := self._alarms(case)):
                raise WorkError("no alarm with a name opened this case, so there is none to shelve")
            before = self._quiet_now()
            members = self._open_members(case)
            for alarm, entity, site, title in alarms:
                self._put(alarm, entity, site, title, by, end, why, case=case, members=members, agreed=agreed)
            self._changed(before, case.id)
        return self.svc.case_detail(case_id)

    @staticmethod
    def _open_members(case: Case) -> list[str]:
        return [m for m, state in (case.data.get("_alerts") or {}).items() if state == "open"]

    async def take_back(self, shelved_id: str, by: str, *, override: bool = False, why: str = "") -> Shelved:
        """Return an alarm to service before its time. One that is on opens its case now. What two people agreed on goes back by
        whoever asked for it; anybody else says ``override`` and ``why``."""
        self._a_person(by, "returning an alarm")
        with self.db.transaction():
            s = self._one(shelved_id)
            self.svc.keep_apart(by, s.site, s.title)
            if s.ended:
                raise WorkError(f"{s.title} is back already")
            if s.deferral_id:
                raise WorkError(f"{s.title} is out of service for a deferred repair: resume that instead")
            self._overrides([s], by, override, why)
            same = "alarm = ? AND COALESCE(entity, '*') = ? AND COALESCE(site, '*') = ? AND deferral_id IS NULL AND ended IS NULL"
            what = (s.alarm, "*" if s.entity is None else s.entity, "*" if s.site is None else s.site)
            back = self._shelved(same, what)  # from every case it was shelved from
            self._end(back, "returned", by, now())
            for x in back:
                self.svc.notes.back(x.id, by)
        await self.give_back()
        self.svc.page()
        return self._one(shelved_id)

    def _overrides(self, agreed: Iterable[Shelved | Deferral], by: str, override: bool, why: str) -> None:
        """Ending what two people agreed on is for whoever asked for it. They are told when somebody else does."""
        for x in agreed:
            if x.agreed_by and not_theirs(x.by, by, override, why):
                about = [x.entity] if isinstance(x, Shelved) and x.entity else []
                self.svc.second.ended(x.by, f"Back in service: {x.title}", by, why, x.site, about)

    # -- deferring ---------------------------------------------------------------------------------------------
    def _may_defer(self, by: str, roles: Iterable[str] | None) -> bool:
        needs = self.svc.cfg.deferral.approve_by
        return not needs or needs in (roles if roles is not None else self.svc.roles_of(by))

    async def defer(
        self,
        case_id: str,
        by: str,
        *,
        due: datetime,
        reason: str,
        limits: list[str] | None = None,
        roles: Iterable[str] | None = None,
        agreed: WaitingChange | None = None,
    ) -> dict[str, Any]:
        """Put a case's repair off until ``due``. Its own alarms are out of service until then, and its open steps are due then
        too, so that they escalate. Deferring it again changes the date, the reason and the limits."""
        case = self.svc.case(case_id)
        two, hit = self._listed(self._goes_quiet(case, never=False))
        self._as_agreed(agreed, hit)
        if not two:
            self._a_person(by, "deferring a repair")
        cfg = self.svc.cfg.deferral
        if not self._may_defer(by, roles) and not (two and ActorKind.of(by) is not ActorKind.PERSON):
            raise WorkError(f"only whoever is {cfg.approve_by} may defer a repair here, and {by} isn't now")
        why = _said("a reason", reason, "say why the repair is deferred")
        kept = [_said("a limit", x, "a limit says something") for x in limits or [] if x.strip()]
        if len(kept) > MOST_LIMITS:
            raise WorkError(f"a deferral has at most {MOST_LIMITS} limits")
        end = _until(due, cfg.longest, "a deferral", "")
        if two and agreed is None:
            self._can_wait(case, by)
            self.svc.second.ask(
                "defer", case.id, f"Put off the repair: {case.title}",
                {"case_id": case.id, "due": due, "reason": why, "limits": kept,
                 "roles": list(roles) if roles is not None else None},
                by, why, two, until=end, site=hit[0]["site"], alarms=hit,
            )  # fmt: skip
        with self.db.transaction():
            case = self.svc.case(case_id)
            self._can_wait(case, by)
            before = self._quiet_now()
            self.svc.recovery.put_off(case.id)
            t, ref = now(), f"deferral_{new_id()}"
            old = self.db.one("SELECT * FROM dispatch_deferrals WHERE case_id = ? AND ended IS NULL", (case.id,))
            steps = self.db.query("SELECT * FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed')", (case.id,))
            was = before.get(case.id)
            dues = {
                x["id"]: [
                    (d - t + (self._quiet_for(x, was, t) if was else timedelta(0))).total_seconds()
                    if (d := parse_time(x["due"]))
                    else None,
                    int(x["escalated"]),
                ]
                for x in steps
            }
            if old:
                dues |= loads(old["dues"])  # what each step had before any of this
                self.db.execute(
                    "UPDATE dispatch_deferrals SET ended = ?, ended_by = ?, why = 'replaced' WHERE id = ?",
                    (iso(t), by, old["id"]),
                )
            members = list(dict.fromkeys([*(loads(old["members"]) if old else []), *self._open_members(case)]))
            self.db.execute(
                "INSERT INTO dispatch_deferrals (id, case_id, title, reason, limits, members, dues, by, at, due, agreed) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ref, case.id, case.title, why, dumps(kept), dumps(members), dumps(dues), by, iso(t), iso(end),
                 dumps(agreed.agreed if agreed else [])),
            )  # fmt: skip
            replaces = str(old["id"]) if old else None
            for alarm, entity, site, title in self._alarms(case):
                if alarm not in self.svc.cfg.shelving.never:
                    self._put(alarm, entity, site, title, by, end, why, case=case, deferral_id=ref, replaces=replaces,
                              agreed=agreed)  # fmt: skip
            for s in self._shelved("deferral_id = ? AND ended IS NULL", (replaces,)) if replaces else []:
                # an alarm the case doesn't name any more, since another came in under the same alert: it goes on waiting too
                self.db.execute(
                    "UPDATE dispatch_shelved SET deferral_id = ?, reason = ?, by = ?, said = ?, until = ? WHERE id = ?",
                    (ref, why, by, iso(t), iso(end), s.id),
                )
                self._event("shelved", self._one(s.id), by)
            self.db.execute(
                "UPDATE dispatch_tasks SET due = ?, escalated = 0, updated = ? WHERE case_id = ? "
                "AND state IN ('ready', 'claimed')",
                (iso(end), iso(t), case.id),
            )
            self.svc.refresh_due(case.id)
            self._deferral_event("deferred", ref, case, by)
            self._changed(before, case.id)
        return self.svc.case_detail(case_id)

    def _can_wait(self, case: Case, by: str) -> None:
        self.svc.theirs_too(by, case)
        if case.state is not CaseState.OPEN:
            raise WorkError(f"case {case.id} is {case.state.value}")
        if self.svc.visits.asked_again(case.id):
            raise WorkError("somebody is still out there and hasn't been heard from, which can't be put off")
        if case.triage is Triage.PENDING:
            raise WorkError("accept the case first: deferring its repair says that the fault is real")

    async def resume(self, case_id: str, by: str, *, override: bool = False, why: str = "") -> dict[str, Any]:
        """Take the repair up again before it is due, or return the alarms a case was shelved with. Its steps have the time
        they had left."""
        self._a_person(by, "taking a case up again")
        with self.db.transaction():
            case, t = self.svc.case(case_id), now()
            self.svc.theirs_too(by, case)
            d = self.deferral_of(case.id)
            if d:
                self._overrides([d], by, override, why)
                self._end_deferral(d, case, "resumed", by, t)
            alarms = {(alarm, entity, site) for alarm, entity, site, _ in self._alarms(case)}
            shelved = [
                s
                for s in self._shelved("deferral_id IS NULL AND ended IS NULL")
                if s.case_id == case.id or s.case_id and (s.alarm, s.entity, s.site) in alarms
            ]
            self._overrides(shelved, by, override, why)
            self._end(shelved, "returned", by, t)
            if not d and not shelved:
                raise WorkError("this case isn't deferred, and nothing was shelved from it. Return the alarm itself instead")
        await self.give_back()
        self.svc.page()
        return self.svc.case_detail(case_id)

    def closed(self, case: Case, by: str) -> None:
        """A case ended, so its repair isn't put off any more: its alarms are back in service."""
        if d := self.deferral_of(case.id):
            self._end_deferral(d, case, "closed", by, now())

    def merged(self, case: Case, into: Case, by: str, roles: Iterable[str] | None = None) -> None:
        """A person merged a case into another: what was shelved from it is that one's now. When that one's repair is put off,
        its alarms wait for the repair too, if ``by`` may defer one. If not, they stay in service. So does one that takes two
        people."""
        self.db.execute(
            "UPDATE dispatch_shelved SET case_id = ? WHERE case_id = ? AND deferral_id IS NULL AND ended IS NULL",
            (into.id, case.id),
        )
        r = self.db.one("SELECT * FROM dispatch_deferrals WHERE case_id = ? AND ended IS NULL", (into.id,))
        if r is None or not self._may_defer(by, roles):
            return
        joined = set(case.data.get("_alerts") or {})
        about = self._alerts(into) | self._alerts(case)

        def for_two(member: str) -> bool:
            a = about.get(member)
            name = self.name_of(a, case) if a else None
            return bool(a and name and self.svc.second.alarm(name, self._judged_at(a, case)))

        quiet = [m for m in self._open_members(case) if not for_two(m)]
        kept = dumps(list(dict.fromkeys([*loads(r["members"]), *quiet])))
        self.db.execute("UPDATE dispatch_deferrals SET members = ? WHERE id = ?", (kept, r["id"]))
        have = {(s["alarm"], s["entity"], s["site"]) for s in self._active() if s["deferral_id"] == r["id"]}
        until = parse_time(r["due"]) or now()
        for alarm, entity, site, title in self._alarms(into, joined):
            if self.svc.second.alarm(alarm, site):
                continue
            if alarm not in self.svc.cfg.shelving.never and (alarm, entity, site) not in have:
                self._put(alarm, entity, site, title, by, until, r["reason"], case=into, deferral_id=r["id"])

    def due_in(self, case_id: str) -> datetime | None:
        """When a step that opens in a case now is due, if the case is deferred."""
        r = self.db.one("SELECT due FROM dispatch_deferrals WHERE case_id = ? AND ended IS NULL", (case_id,))
        return parse_time(r["due"]) if r else None

    def _end_deferral(self, d: Deferral, case: Case, why: str, by: str, t: datetime) -> None:
        before = self._quiet_now()  # while it is still deferred: its steps aren't given the time it was
        self.db.execute("UPDATE dispatch_deferrals SET ended = ?, ended_by = ?, why = ? WHERE id = ?", (iso(t), by, why, d.id))
        if why == "resumed":
            had = loads((self.db.one("SELECT dues FROM dispatch_deferrals WHERE id = ?", (d.id,)) or {})["dues"])
            for r in self.db.query(
                "SELECT * FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed')", (case.id,)
            ):
                step = None if r["id"] in had else self.svc.step_named(case, r["step"])
                left, late = had.get(r["id"]) or [parse_duration(step.sla).total_seconds() if step and step.sla else None, 0]
                due = iso(t + timedelta(seconds=max(left, 0))) if left is not None else None
                self.db.execute("UPDATE dispatch_tasks SET due = ?, escalated = ? WHERE id = ?", (due, late, r["id"]))
            self.svc.refresh_due(case.id)
        self._end(self._shelved("deferral_id = ? AND ended IS NULL", (d.id,)), why, by, t, before)
        self._deferral_event("resumed", d.id, case, by)
        self._touch(case.id)
        if why != "due":
            return
        if task := self.svc.open_step(case):
            before_it = f". {task.mark}" if task.mark else ""  # such as why a command it asked for wasn't done
            self.svc.mark_task(task, case, f"The repair was deferred until now: {d.reason}{before_it}", by)
        elif self.svc.paging:  # an agent has the step, or none is open: no late step rings anybody
            self.svc.paging.fell_due(case, d.id, d.by, d.reason, d.due)

    # -- alarms that go off meanwhile --------------------------------------------------------------------------
    def keep(self, source: str, member: str, alarm: Any, env: Envelope, into: str | None = None) -> bool:
        """An alarm went off. True when it is shelved, and is kept for when it comes back. ``source`` is the trigger that heard
        it, or ``page:`` and the page rule that did, and ``into`` the case it came back for when something else has it shelved."""
        if not isinstance(alarm, str) or not alarm:
            return False
        t = iso(now())
        s = next((r for r in self._active() if r["until"] > t and self._covers(r, alarm, env.entities, env.source.site)), None)
        if s is None:
            return False
        with self.db.transaction():
            had = self.db.one(
                "SELECT message FROM dispatch_shelved_alerts WHERE shelved_id = ? AND source = ? AND member = ?",
                (s["id"], source, member),
            )
            if had and loads(had["message"])["id"] == env.id:
                return True  # the same message again
            self.db.execute(
                "INSERT INTO dispatch_shelved_alerts (shelved_id, source, member, state, times, into_case, at, message) "
                "VALUES (?, ?, ?, 'open', 1, ?, ?, ?) ON CONFLICT (shelved_id, source, member) "
                "DO UPDATE SET times = dispatch_shelved_alerts.times + CASE WHEN dispatch_shelved_alerts.state = 'open' "
                "THEN 0 ELSE 1 END, state = 'open', at = excluded.at, message = excluded.message",
                (s["id"], source, member, into, t, env.model_dump_json()),
            )
        return True

    def cleared(self, source: str, member: str) -> bool:
        """An alert cleared. True when it was on the shelf, so nothing opens for it. One that is just being given back isn't: its
        case is about to open, and needs this close."""
        self.db.execute(
            "UPDATE dispatch_shelved_alerts SET state = 'cleared' WHERE source = ? AND member = ? AND state = 'giving'",
            (source, member),
        )
        return bool(
            self.db.execute(
                "UPDATE dispatch_shelved_alerts SET state = 'cleared' WHERE source = ? AND member = ? "
                "AND state IN ('open', 'declined')",
                (source, member),
            )
        )

    def declined(self, judged: dict[str, set[str]]) -> None:
        """A person said that these alerts of each trigger were no problem. One on the shelf that is the same alarm, seen
        another way, was judged with them, so it doesn't come back. When it goes off again, it is news."""
        for trigger, members in judged.items():
            waiting = {
                r["member"]: self.svc.same_as(trigger, Envelope.model_validate_json(r["message"]))
                for r in self.db.query(
                    "SELECT member, message FROM dispatch_shelved_alerts WHERE source = ? AND state = 'open'", (trigger,)
                )
            }
            known = set(members)
            while more := {m for m, other in waiting.items() if m in known or other in known} - known:
                known |= more
            for m in known & set(waiting):
                self.db.execute(
                    "UPDATE dispatch_shelved_alerts SET state = 'declined' WHERE source = ? AND member = ? AND state = 'open'",
                    (trigger, m),
                )

    def another(self, case: Case, member: str, alarm: Any, *, on: bool) -> bool:
        """Whether an alert that came again in a case is another alarm this time, because its trigger doesn't tell them apart.
        While the first is still ``on``, what a person set aside isn't all that is on: it goes without a name from now on, so
        nothing shelved covers it. When that one had cleared, it goes by the new name."""
        r = self.db.one("SELECT * FROM dispatch_alerts WHERE case_id = ? AND member = ?", (case.id, member))
        if r is None or not isinstance(alarm, str) or alarm == self.name_of(r, case):
            return False
        self.db.execute(
            "UPDATE dispatch_alerts SET alarm = ?, site = ? WHERE case_id = ? AND member = ?",
            (None if on else alarm, self._judged_at(r, case), case.id, member),
        )
        self.forget(case.id, member)
        return True

    def forget(self, case_id: str, member: str) -> None:
        """An alert in a case cleared. When it goes off again, that is news to whoever set the case aside."""
        gone = {member, f"{case_id}/{member}"}
        for table in ("dispatch_shelved", "dispatch_deferrals"):
            for r in self.db.query(
                f"SELECT id, members FROM {table} WHERE ended IS NULL AND (case_id = ? OR members LIKE ?)",
                (case_id, f"%{case_id}/%"),
            ):
                members = loads(r["members"])
                if left := [m for m in members if m in gone]:
                    kept = dumps([m for m in members if m not in left])
                    self.db.execute(f"UPDATE {table} SET members = ? WHERE id = ?", (kept, r["id"]))

    async def give_back(self) -> int:
        """Handle every alert that is still on and whose alarm is back, as if it had just come in; how many. One that fails is
        tried again with the next sweep."""
        async with self._giving:
            rows = self.db.query(  # one that is ``giving`` was left so by a stop
                "SELECT a.*, COALESCE(a.into_case, s.case_id) AS case_id FROM dispatch_shelved_alerts a "
                "JOIN dispatch_shelved s ON s.id = a.shelved_id "
                "WHERE a.state IN ('open', 'giving') AND s.ended IS NOT NULL ORDER BY a.at, a.member"
            )
            return sum([await self._give(r) for r in rows])

    async def _give(self, r: dict[str, Any]) -> bool:
        def now_is(state: str, *was: str) -> int:
            return self.db.execute(
                f"UPDATE dispatch_shelved_alerts SET state = ? WHERE shelved_id = ? AND source = ? AND member = ? "
                f"AND state IN ({','.join('?' for _ in was)})",
                (state, r["shelved_id"], r["source"], r["member"], *was),
            )

        if not now_is("giving", "open", "giving"):
            return False  # it cleared while the ones before it were given back
        try:
            await self.svc.hear_again(r["source"], Envelope.model_validate_json(r["message"]), r["case_id"])
        except Exception:
            log.exception("%s of %s couldn't be given back yet", r["member"], r["source"])
            now_is("open", "giving")
            return False
        now_is("back", "giving")
        return True

    # -- time --------------------------------------------------------------------------------------------------
    def sweep(self, at: datetime) -> None:
        """End what has run out. Each on its own, so that one that fails doesn't keep the others."""
        for r in self.db.query("SELECT id FROM dispatch_deferrals WHERE ended IS NULL AND due <= ?", (iso(at),)):
            try:
                with self.db.transaction():
                    for d in self._deferrals("id = ? AND ended IS NULL", (r["id"],)):
                        self._end_deferral(d, self.svc.case(d.case_id), "due", "sla", at)
            except Exception:
                log.exception("deferral %s couldn't be ended", r["id"])
        for r in self.db.query(
            "SELECT s.id, s.alarm, s.until, d.ended AS over FROM dispatch_shelved s "
            "LEFT JOIN dispatch_deferrals d ON d.id = s.deferral_id WHERE s.ended IS NULL"
        ):
            never = r["alarm"] in self.svc.cfg.shelving.never
            if not never and not r["over"] and r["until"] > iso(at):  # nothing outlives the deferral it waits for
                continue
            try:
                with self.db.transaction():
                    self._end(self._shelved("id = ? AND ended IS NULL", (r["id"],)), "never" if never else "expired", "sla", at)
            except Exception:
                log.exception("shelved alarm %s couldn't be returned", r["id"])

    def _end(self, shelved: list[Shelved], why: str, by: str, t: datetime, before: dict[str, Aside] | None = None) -> None:
        """Return alarms to service. A case that was quiet because of them has the time it was quiet added to its steps, and
        whoever has it hears that it is back. ``before`` is what was quiet, when a deferral ended just now."""
        if not shelved and before is None:
            return
        before = self._quiet_now() if before is None else before
        paging = self.svc.paging
        pages = paging.shelved() if paging else []
        for s in shelved:
            self.db.execute("UPDATE dispatch_shelved SET ended = ?, ended_by = ?, why = ? WHERE id = ?", (iso(t), by, why, s.id))
            self._event("returned", self._one(s.id), by)
        for case_id, was in self._changed(before).items():
            case = self.svc.case(case_id)
            if was is None or case.state is not CaseState.OPEN:
                continue
            if was.kind == "shelved":
                for r in self.db.query(
                    "SELECT * FROM dispatch_tasks WHERE case_id = ? AND state IN ('ready', 'claimed') AND escalated = 0 "
                    "AND due IS NOT NULL",
                    (case_id,),
                ):
                    due = (parse_time(r["due"]) or t) + self._quiet_for(r, was, t)
                    self.db.execute("UPDATE dispatch_tasks SET due = ? WHERE id = ?", (iso(due), r["id"]))
                self.svc.refresh_due(case_id)
            elif why == "due":
                continue  # its steps are late now, and say so
            if paging:
                paging.back(case, was, t, by)
        if paging:
            paging.ring_again(pages, t)

    def _quiet_for(self, task: dict[str, Any], was: Aside, t: datetime) -> timedelta:
        """How long a step's clock stood still because its case was shelved. A deferral since has set the step's time itself."""
        if was.kind != "shelved":
            return timedelta(0)
        r = self.db.one("SELECT MAX(ended) AS at FROM dispatch_deferrals WHERE case_id = ?", (task["case_id"],))
        since = max(was.since, *(x for x in (parse_time(task["created"]), parse_time(r["at"]) if r else None) if x))
        return max(t - since, timedelta(0))

    # -- telling -----------------------------------------------------------------------------------------------
    def _any(self) -> bool:
        """Whether anything is set aside at all."""
        tables = ("dispatch_shelved", "dispatch_deferrals")
        return any(self.db.one(f"SELECT id FROM {t} WHERE ended IS NULL LIMIT 1") for t in tables)

    def _quiet_now(self) -> dict[str, Aside]:
        """The open cases that are quiet, and why."""
        if not self._any():
            return {}
        rows = self.db.query("SELECT id FROM dispatch_cases WHERE state = 'open'")
        return {r["id"]: a for r in rows if (a := self.aside(self.svc.case(r["id"])))}

    def _changed(self, before: dict[str, Aside], *also: str) -> dict[str, Aside | None]:
        """The cases that went quiet or loud, or are quiet for another reason or time, with what they were. Each is noted as
        changed, so that a hub hears of it."""
        after = self._quiet_now()
        ids = [i for i in {**before, **after} if before.get(i) != after.get(i)]
        for i in dict.fromkeys([*ids, *also]):
            self._touch(i)
        return {i: before.get(i) for i in ids if i not in after}

    def _touch(self, case_id: str) -> None:
        self.db.execute("UPDATE dispatch_cases SET state = state WHERE id = ?", (case_id,))

    def _event(self, what: str, s: Shelved, by: str) -> None:
        correlation = self.svc.case(s.case_id).correlation if s.case_id else None
        data = s.model_dump(
            mode="json", include={"alarm", "entity", "site", "title", "reason", "until", "case_id", "deferral_id", "why"}
        )
        data |= {"agreed_by": s.agreed_by} if s.agreed_by else {}
        data |= {"shelved_id": s.id, "by": by} | ({"times": s.times, "on": s.on} if what == "returned" else {})
        self.svc.outbox.record(
            f"alarm.{what}",
            s.id,
            {k: v for k, v in data.items() if v is not None},
            entities=[s.entity] if s.entity else [],
            correlation=correlation or s.id,
            actor=by,
        )

    def _deferral_event(self, what: str, deferral_id: str, case: Case, by: str) -> None:
        [d] = self._deferrals("id = ?", (deferral_id,))
        data = d.model_dump(mode="json", include={"case_id", "title", "reason", "limits", "due", "alarms", "still_ring", "why"})
        self.svc.outbox.record(
            f"case.{what}",
            case.id,
            {k: v for k, v in (data | {"deferral_id": d.id, "by": by}).items() if v is not None},
            entities=case.entities,
            correlation=case.correlation,
            actor=by,
        )
