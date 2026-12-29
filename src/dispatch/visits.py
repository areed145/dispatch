"""Visits: who has said that they are out at a place, and who is late to check in (areed145/relay#577).

A person says where they are going, until when, and how often they will check in; or somebody who heard it over the radio says
it for them. When a check-in is due they are reminded, and when ``grace`` has passed without one, a case opens about the
place they gave, and pages whoever its process names. A check-in, or the end of the visit, clears that case.

    visits:
      process: missed-check-in   # what works a check-in that was missed
      every: 1h                  # the longest between two check-ins; null for only at the end
      grace: 10m                 # from the reminder to the case
      hierarchy: equipment       # the one in Lattice that says what is at a place, where it has several
      keep: 30d                  # how long a visit that ended is kept

A site without this keeps no visits, and nobody can record one there. Dispatch knows only what it was told: it follows nobody, so
that no visit is listed never means that nobody is there. It comes on top of a site's own rules for working alone and for
getting people out, and replaces neither.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, field_validator
from relay import new_id

from .db import dumps, iso, loads, now, parse_time
from .errors import WorkError
from .models import ActorKind, Case, CaseState, Priority
from .settings import Model, parse_duration

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.visits")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_visits (
  id         TEXT PRIMARY KEY,
  person     TEXT NOT NULL,
  site       TEXT NOT NULL,
  place      TEXT NOT NULL,
  place_name TEXT NOT NULL,
  above      TEXT,
  note       TEXT NOT NULL,
  since      TEXT NOT NULL,
  until      TEXT NOT NULL,
  every_s    REAL,
  heard      TEXT NOT NULL,
  heard_by   TEXT NOT NULL,
  due        TEXT NOT NULL,
  n          INTEGER NOT NULL DEFAULT 0,
  reminded   INTEGER NOT NULL DEFAULT 0,
  missed     TEXT,
  case_id    TEXT,
  ended      TEXT,
  ended_by   TEXT,
  why        TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_visits_ended ON dispatch_visits (ended, due)
"""

LONGEST = timedelta(days=14)  # a visit is hours, or a hitch at most: a date mistyped by a year is no visit
LONG = 500  # characters in a note
MOST_THINGS = 20  # of a case that Lattice is asked about, so that a long list doesn't hold up the screen
NOT_HEARD = "_not_heard"  # on a missed check-in's case: who can't answer its page, since they are the one who is missing
AGAIN = timedelta(hours=1)  # after a case was closed with its person still out, where the site gives no ``every``


class VisitsConfig(Model):
    process: str
    every: str | None = "1h"
    grace: str = "10m"
    priority: Priority = Priority.URGENT
    hierarchy: str | None = None
    keep: str = "30d"

    @field_validator("every", "grace", "keep")
    @classmethod
    def _some_time(cls, v: str | None) -> str | None:
        if v is not None and parse_duration(v) <= timedelta(0):
            raise ValueError("a time here is longer than zero")
        return v


class Visit(BaseModel):
    """One person's time at a place, as it was given."""

    id: str
    person: str
    site: str
    place: str = Field(description="The place's id in Lattice")
    place_name: str
    note: str = ""
    since: datetime
    until: datetime = Field(description="When they said they would be out")
    every_s: float | None = Field(None, description="The longest between two check-ins; None is only at the end")
    heard: datetime = Field(description="When they were last heard from")
    heard_by: str = Field(description="Who said so: they, or somebody who heard them")
    due: datetime = Field(description="When they check in next")
    late: bool = Field(False, description="That time has passed, or they missed one and nobody has heard from them since")
    missed: datetime | None = Field(None, description="When they were to check in and didn't, until they are heard from")
    exercise: bool = Field(False, description="The site isn't real")
    can_be_reminded: bool = Field(True, description="Dispatch can page them. It can't when nothing here names them")
    case_id: str | None = Field(None, description="The case about the check-in they missed")
    ended: datetime | None = None
    ended_by: str | None = None
    why: str | None = Field(None, description="How it ended: out, or moved to another place")


class Seen(Visit):
    """A visit beside a case."""

    because: Literal["there", "affected"] = Field(
        description="They are where the case is, or at something that Lattice says it affects"
    )
    near: str | None = Field(None, description="What they and the case are both at, by name")


class AtCase(BaseModel):
    """Who has said that they are where a case is."""

    kept: bool = Field(description="Whether the case's site keeps visits at all")
    visits: list[Seen] = Field(default_factory=list)
    unsure: str | None = Field(None, description="Why there may be more")


Path = list[dict[str, Any]]  # from a thing up to the top of its hierarchy: each one's id and name


def _around(paths: list[Path]) -> dict[str, str]:
    """What a thing is at, nearest first, by id: itself and all above it but the top, which everything there shares."""
    out: dict[str, str] = {}
    for p in paths:
        for x in p[:-1] or p:
            out.setdefault(x["id"], str(x.get("name") or x["id"]))
    return out


def _together(thing: list[Path], place: list[Path]) -> str | None:
    """The nearest thing two others are both at, by name. The top of a hierarchy counts only when it is one of the two."""
    b = _around(place)
    for i, name in _around(thing).items():
        if i in b:
            return name
    for one, other in ((thing, place), (place, thing)):
        tops = {p[0]["id"]: p[0].get("name") or p[0]["id"] for p in one if len(p) == 1}
        for x in (x for p in other for x in p if x["id"] in tops):
            return str(tops[x["id"]])
    return None


class Visits:
    """Who is out, over the service's own tables."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)
        self.rules: dict[str, VisitsConfig] = {}  # by site

    def use(self, rules: dict[str, VisitsConfig]) -> None:
        self.rules = rules

    # -- reads -------------------------------------------------------------------------------------------------
    def _rows(self, where: str = "ended IS NULL", args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return self.db.query(f"SELECT * FROM dispatch_visits WHERE {where} ORDER BY due, id", args)

    def _visit(self, r: dict[str, Any]) -> Visit:
        late = not r["ended"] and (r["missed"] is not None or (parse_time(r["due"]) or now()) < now())
        can = self.svc.paging is not None and r["person"] in self.svc.people()
        return Visit.model_validate(
            r | {"late": late, "can_be_reminded": can, "exercise": self.svc.exercise(r["site"]) is not None}
        )

    def find(self, *, project: str | None = None, site: str | None = None, ended: bool = False) -> list[Visit]:
        """Who is out, the one whose check-in is due first before the others. With ``ended``, past visits that are kept too."""
        rows = self._rows("1=1" if ended else "ended IS NULL")
        return [
            self._visit(r)
            for r in rows
            if site in (None, r["site"]) and (project is None or self.svc.project(r["site"]) == project)
        ]

    def sites(self, project: str | None = None) -> list[dict[str, Any]]:
        """The sites that keep visits, each with the longest between two check-ins and how long after one a case opens."""
        return [
            {"site": s, "every": r.every, "grace": r.grace, "exercise": self.svc.exercise(s) is not None}
            for s, r in sorted(self.rules.items())
            if project is None or self.svc.project(s) == project
        ]

    async def at_case(self, case_id: str) -> AtCase:
        """Who has said that they are where a case is, or at something it affects. ``unsure`` says why somebody may be missing."""
        from .paging import site_of

        found = self.svc.case_detail(case_id)
        case = Case.model_validate({k: v for k, v in found.items() if k in Case.model_fields})
        copied = found.get("copied") or {}
        site = str(copied.get("site") or site_of(case))
        ns = self.svc.project(site)
        if copied:  # who is out there is that site's Dispatch's to know
            return AtCase(
                kept=site in self.rules, unsure=f"{site}'s own Dispatch works this case, and what it knows of visits isn't copied"
            )
        rows = [r for r in self._rows() if self.svc.project(r["site"]) == ns]
        out = AtCase(kept=site in self.rules or bool(rows))
        if not rows:
            return out
        things, reached = case.entities[:MOST_THINGS], [x["id"] for x in found.get("impact") or []]
        doubts = [] if things else ["this case names no thing, so where it is isn't known"]
        if len(case.entities) > MOST_THINGS or len(reached) > MOST_THINGS or found.get("impact_truncated"):
            doubts.append("it is about more things than were looked up")
        reached = reached[:MOST_THINGS]
        rule = self.rules.get(site) or self.rules.get(rows[0]["site"])  # a hub's own alarm can be about what is at a site
        paths, unasked = await self.svc.lattice.above(
            list(dict.fromkeys([*things, *reached, *(r["place"] for r in rows)])), rule.hierarchy if rule else None, namespace=ns
        )
        if unasked:
            doubts.append(unasked)
        placed = set[str]()  # the things that Lattice has in something, or that somebody is in
        for r in rows:  # as it is now: a place may have moved or been merged since they went
            place = paths.get(r["place"]) or loads(r["above"] or "null") or [[{"id": r["place"], "name": r["place_name"]}]]
            near = []
            for e in things:
                if at := _together(paths.get(e) or [[{"id": e}]], place):
                    near.append(at)
                    placed.add(e)
            hit = next((t for e in reached if (t := _together(paths.get(e) or [[{"id": e}]], place))), None)
            if near or hit:
                because = "there" if near else "affected"
                out.visits.append(
                    Seen.model_validate(self._visit(r).model_dump() | {"because": because, "near": near[0] if near else hit})
                )
        out.visits.sort(key=lambda v: (v.because != "there", v.due))
        placed |= {e for e in things if any(len(p) > 1 for p in paths.get(e) or [])}
        if not unasked and (lost := [e for e in things if e not in placed]):
            doubts.append(f"Lattice doesn't say where {', '.join(lost)} is")
        out.unsure = "; ".join(doubts) or None
        return out

    def _open(self, visit_id: str) -> dict[str, Any]:
        r = self.db.one("SELECT * FROM dispatch_visits WHERE id = ?", (visit_id,))
        if r is None:
            raise LookupError(f"no visit {visit_id!r}")
        if r["ended"]:
            raise WorkError(f"{r['person']}'s visit to {r['place_name']} is over already")
        return r

    # -- what people say ---------------------------------------------------------------------------------------
    def _said_by(self, by: str, site: str) -> None:
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError(f"that somebody is safe is a person's to say, and {by} isn't one")
        self.svc.keep_apart(by, site, f"who is out at {site}")

    def _site(self, site: str | None) -> tuple[str, VisitsConfig]:
        if site is None and len(self.rules) == 1:
            site = next(iter(self.rules))
        if site is None and self.rules:
            raise WorkError(f"say which site: {', '.join(sorted(self.rules))}")
        if site is None or site not in self.rules:
            raise WorkError(f"{site or 'this Dispatch'} keeps no visits: its setup has no `visits`")
        if self.svc.sites.works(site):
            raise WorkError(f"{site}'s own Dispatch keeps its visits: say it there")
        return site, self.rules[site]

    def _person(self, name: str) -> str:
        """Somebody as Dispatch knows them, however their name was typed: else their page would ring nobody, or only them."""
        return next((p for p in sorted(self.svc.people()) if p.lower() == name.lower()), name)

    @staticmethod
    def _until(until: datetime) -> datetime:
        if until.tzinfo is None:
            raise WorkError("a time needs its offset, such as 2026-12-24T18:00:00-06:00")
        t = now()
        if until <= t:
            raise WorkError("a visit ends in the future")
        if until > t + LONGEST:
            raise WorkError(f"a visit is for at most {LONGEST.days} days")
        return until

    @staticmethod
    def _next(t: datetime, every_s: float | None, until: datetime) -> datetime:
        return min(until, t + timedelta(seconds=every_s)) if every_s else until

    async def start(
        self,
        by: str,
        place: str,
        *,
        until: datetime,
        person: str | None = None,
        site: str | None = None,
        every: str | None = None,
        note: str = "",
    ) -> Visit:
        """Somebody is out at a place. One who was somewhere else has left it. ``every`` is never longer than the site's."""
        site, rule = self._site(site)
        self._said_by(by, site)
        person = self._person((person or by).strip())
        self._said_by(person, site)
        if by == person:  # somebody else may say it of a contractor, whom nothing here names
            self.svc.known(person)
        elif self.svc.exercise(site) is not None and person in self.svc.people() and self.svc.exercise_of(person) is None:
            raise WorkError(f"{person} is real, and {site} is an exercise: only they can say that they take part")
        end = self._until(until)
        longest = parse_duration(rule.every) if rule.every else None
        try:
            wanted = parse_duration(every) if every else longest
        except ValueError as e:
            raise WorkError(str(e)) from e
        if wanted is not None and wanted <= timedelta(0):
            raise WorkError("the time between two check-ins is longer than zero")
        if wanted and longest and wanted > longest:
            raise WorkError(f"at {site} nobody goes longer than {rule.every} without checking in")
        if len(note := note.strip()) > LONG:
            raise WorkError(f"a note is at most {LONG} characters")
        if not (place := place.strip()):
            raise WorkError("say which place")
        paths, why = await self.svc.lattice.above([place], rule.hierarchy, namespace=self.svc.project(site))
        if why is None and not paths.get(place):
            raise LookupError(f"Lattice knows no place {place!r}")
        found = paths.get(place) or []
        here = found[0][0] if found else {"id": place, "name": place}
        t, every_s = now(), wanted.total_seconds() if wanted else None
        row = {
            "id": f"visit_{new_id()}", "person": person, "site": site, "place": here["id"],
            "place_name": here.get("name") or here["id"], "above": dumps(found) if found else None, "note": note,
            "since": iso(t), "until": iso(end), "every_s": every_s, "heard": iso(t), "heard_by": by,
            "due": iso(self._next(t, every_s, end)),
        }  # fmt: skip
        with self.db.transaction():
            for r in self._rows("ended IS NULL AND person = ?", (person,)):
                if self.svc.project(r["site"]) != self.svc.project(site):
                    continue  # a drill says nothing about where somebody really is
                if person not in self.svc.people():  # there can be two welders
                    raise WorkError(f"{person} is at {r['place_name']} already: end that visit first, or tell the two apart")
                await self._end(r, by, "moved")
            self.db.execute(
                f"INSERT INTO dispatch_visits ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values())
            )
            self._event("started", str(row["id"]), by)
        self.svc.page()
        return self._get(str(row["id"]))

    async def check_in(self, visit_id: str, by: str, *, until: datetime | None = None) -> Visit:
        """They were heard from. Past the time they were to be out, they stay for one more round unless ``until`` says."""
        with self.db.transaction():
            r = self._open(visit_id)
            self._said_by(by, r["site"])
            t, was = now(), parse_time(r["until"]) or now()
            end = self._until(until) if until else was if was > t else t + (self._round(r) or AGAIN)
            self.db.execute(
                "UPDATE dispatch_visits SET heard = ?, heard_by = ?, until = ?, due = ?, n = n + 1, reminded = 0, "
                "case_id = NULL, missed = NULL WHERE id = ?",
                (iso(t), by, iso(end), iso(self._next(t, r["every_s"], end)), r["id"]),
            )
            await self._found(r, by, "checked in")
            self._event("checked_in", r["id"], by)
        self.svc.page()
        return self._get(visit_id)

    async def end(self, visit_id: str, by: str) -> Visit:
        """They are out of there, and safe."""
        with self.db.transaction():
            r = self._open(visit_id)
            self._said_by(by, r["site"])
            await self._end(r, by, "out")
        self.svc.page()
        return self._get(visit_id)

    async def _end(self, r: dict[str, Any], by: str, why: str) -> None:
        self.db.execute(
            "UPDATE dispatch_visits SET ended = ?, ended_by = ?, why = ? WHERE id = ?", (iso(now()), by, why, r["id"])
        )
        await self._found(r, by, why)
        self._event("ended", r["id"], by, why=why)

    async def _found(self, r: dict[str, Any], by: str, how: str) -> None:
        """Whoever was missing isn't: the case about it hears that its cause is over."""
        key = self._key(r)
        if self.svc.paging:
            self.svc.paging.answer(f"visit:{key}", by)  # a reminder that hasn't gone out yet
        if r["case_id"]:
            await self.svc.clear(key, key, "cleared", {"visit_id": r["id"], "how": how, "by": by}, actor=by, hold=None)

    @staticmethod
    def _round(r: dict[str, Any]) -> timedelta | None:
        return timedelta(seconds=r["every_s"]) if r["every_s"] else None

    @staticmethod
    def _key(r: dict[str, Any]) -> str:
        return f"{r['id']}:{r['n']}"  # each missed check-in is news, even while a case about the last one is open

    def _get(self, visit_id: str) -> Visit:
        [r] = self._rows("id = ?", (visit_id,))
        return self._visit(r)

    def _event(self, what: str, visit_id: str, by: str, **more: Any) -> None:
        v = self._get(visit_id)
        body = v.model_dump(mode="json", include={"person", "site", "place", "place_name", "since", "until", "heard", "due"})
        self.svc.outbox.record(f"visit.{what}", v.id, {"visit_id": v.id, "by": by, **body, **more}, entities=[v.place], actor=by)

    # -- time --------------------------------------------------------------------------------------------------
    async def sweep(self, at: datetime | None = None) -> list[str]:
        """Remind whoever is due, and open a case for whoever still wasn't heard from; which cases. Each on its own, so that one
        that fails doesn't keep the others."""
        at, out = at or now(), []
        for r in self._rows("ended IS NULL AND due <= ?", (iso(at),)):
            try:
                with self.db.transaction():
                    if case := await self._late(r, at):
                        out.append(case)
            except Exception:
                log.exception("%s's missed check-in at %s couldn't be handled yet", r["person"], r["place_name"])
        self._forget(at)
        if out:
            self.svc.page()
        return out

    async def _late(self, r: dict[str, Any], at: datetime) -> str | None:
        due, rule = parse_time(r["due"]) or at, self.rules.get(r["site"])
        if r["case_id"]:
            case = self.svc.case(r["case_id"])
            if case.state is CaseState.OPEN:
                return None
            # somebody ended the case and nobody said that they are out: they are asked for again, a round later
            again = (case.closed or at) + (self._round(r) or AGAIN)
            self.db.execute(
                "UPDATE dispatch_visits SET due = ?, n = n + 1, reminded = 0, case_id = NULL WHERE id = ?", (iso(again), r["id"])
            )
            return None
        if at < due + parse_duration(rule.grace if rule else "0s"):
            if not r["reminded"]:
                self._remind(r)
            return None
        process = rule.process if rule and rule.process in self.svc.processes else "queue_item"
        other = self._somebody(r, at)
        words = f"{r['person']} hasn't checked in from {r['place_name']}"
        case = await self.svc.start_case(
            # a site that keeps none any more, or whose setup is left out for now, still has somebody out there
            process,
            words,
            entities=[r["place"]],
            data={
                "visit_id": r["id"], "person": r["person"], "place_name": r["place_name"], "note": r["note"],
                "heard": r["heard"], "heard_by": r["heard_by"], "due": r["due"], "until": r["until"], NOT_HEARD: r["person"],
            },
            priority=rule.priority if rule else Priority.URGENT,
            key=self._key(r),
            member=self._key(r),
            actor="visits",
            to=None if self._hears(process, r["person"], at) else other,
            source={"kind": "visit.missed", "id": r["id"], "service": "dispatch", "site": r["site"], "time": r["due"]},
        )  # fmt: skip
        if self.svc.paging and other and not self.svc.paging.about(case):
            self.svc.paging.missing(case, other)
        self.db.execute("UPDATE dispatch_visits SET case_id = ?, missed = COALESCE(missed, due) WHERE id = ?", (case.id, r["id"]))
        self._event("missed", r["id"], "visits", case_id=case.id)
        return case.id

    def _hears(self, process: str, person: str, at: datetime) -> bool:
        """Whether a process's first step would page somebody other than whoever is missing."""
        first: dict[str, Any] = next(iter(self.svc.processes.get(process).describe().get("steps") or []), {})
        if first.get("person"):
            return bool(first["person"] != person)
        queue = first.get("role") or self.svc.cfg.default_queue
        return self.svc.paging is not None and self.svc.paging.reaches(queue, person, at)

    def _somebody(self, r: dict[str, Any], at: datetime) -> str | None:
        """A role of the site's project that somebody other than whoever is missing holds now, for when the process's own reaches
        nobody. One with an escalation comes first."""
        from .by_project import ByProject

        if self.svc.paging is None:
            return None
        project, by = self.svc.project(r["site"]), ByProject(self.svc)
        roles = [q for q in dict.fromkeys([*self.svc.paging.cfg.escalation, *self.svc.roles()]) if by.has_role(project, q)]
        found = next((q for q in roles if self.svc.paging.reaches(q, r["person"], at)), None)
        if found is None:
            log.error("nobody can be paged that %s is missing at %s", r["person"], r["place_name"])
        return found

    def _remind(self, r: dict[str, Any]) -> None:
        self.db.execute("UPDATE dispatch_visits SET reminded = 1 WHERE id = ?", (r["id"],))
        if self.svc.paging and r["person"] in self.svc.people():
            self.svc.paging.remind(
                f"visit:{self._key(r)}",
                r["person"],
                r["site"],
                f"Check in from {r['place_name']}",
                "Say that you are safe, or that you are out. If nobody hears from you, somebody is sent for.",
                entities=[r["place"]],
            )

    def _forget(self, at: datetime) -> None:
        """Where somebody was is nobody's business for longer than the site says."""
        for r in self._rows("ended IS NOT NULL"):
            rule = self.rules.get(r["site"])
            if (parse_time(r["ended"]) or at) < at - parse_duration(rule.keep if rule else "30d"):
                with self.db.transaction():
                    self.db.execute("DELETE FROM dispatch_visits WHERE id = ?", (r["id"],))
                    self.db.execute("DELETE FROM dispatch_events WHERE ref = ? AND sent IS NOT NULL", (r["id"],))

    def wrong(self) -> list[str]:
        """What keeps a missed check-in from being worked as its site asked."""
        out = [
            f"visits at {s} start process {r.process!r}, which isn't here"
            for s, r in self.rules.items()
            if r.process not in self.svc.processes
        ]
        left = {r["site"] for r in self._rows()} - set(self.rules)
        return out + [f"somebody is out at {s}, which keeps no visits any more" for s in sorted(left)]

    def asked_again(self, case_id: str) -> timedelta | None:
        """How long after somebody ends the case about a missed check-in another opens, unless they are heard from by then."""
        rows = self._rows("ended IS NULL AND case_id = ?", (case_id,))
        if not rows:
            return None
        rule = self.rules.get(rows[0]["site"])
        return (self._round(rows[0]) or AGAIN) + parse_duration(rule.grace if rule else "0s")

    def spare(self, site: str) -> None:
        """Refuse to stop keeping a site's visits while somebody is out there."""
        if site == self.svc.file.site and self.svc.file.visits:  # the file keeps them, whatever the setup says
            return
        if site in self.rules and (who := [r["person"] for r in self._rows() if r["site"] == site]):
            raise WorkError(f"{', '.join(who)} still out at {site}: end that first, or keep `visits`")
