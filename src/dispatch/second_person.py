"""A second person before something important goes quiet (areed145/relay#748).

The quickest way around a protection is to silence what it says. So a site lists the alarms, and the rules and processes that
tell people about them, that one person can't put out of service, in the node's file or in its setup::

    second_person:
      alarms: [gas-high, "lightning-*"]   # alarms, by the name their trigger's ``record`` gives them
      rules: ["page:gas-alarms"]          # standing rules, by their id; with alarms listed, the site's triggers go along
      processes: [gas-alarm]              # the processes whose steps one person doesn't change
      longest: 24h                        # how long one may be shelved, or a rule off or quiet, before it is agreed again
      role: supervisor                    # who agrees, and is paged when something waits (default: whoever may set a site up)

Nothing is listed unless a site says so. Then shelving a listed alarm or putting its repair off, turning its rule off, making it
quiet or sending it to others, changing a listed process, and a setup that does any of it or takes something off the list, all
wait until two *people* want them. An agent or a service may ask, and then two people agree. Until then nothing changes, and after
24 hours the change lapses.

What was agreed says who, why and until when, and ends by itself. Whoever asked for it may end it sooner. Anyone else says
``override`` and why, and the first person is told.

This is no physical lock, and it never replaces a site's own lockout/tagout. Whoever can edit the node's file or its store isn't
stopped.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, NoReturn

from pydantic import BaseModel, Field, field_validator
from relay import new_id

from .db import dumps, iso, loads, now, parse_time
from .errors import WorkError
from .models import ActorKind
from .settings import Model, parse_duration

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.second_person")

WAITS = timedelta(hours=24)  # a change that nobody answered for this long lapses
SLACK = timedelta(minutes=5)  # the clock of whoever asks may be off
LONG = 500  # characters in a reason

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_waiting_changes (
  id      TEXT PRIMARY KEY,
  what    TEXT NOT NULL,
  target  TEXT NOT NULL,
  title   TEXT NOT NULL,
  args    TEXT NOT NULL,
  alarms  TEXT NOT NULL,
  site    TEXT,
  role    TEXT,
  by      TEXT NOT NULL,
  at      TEXT NOT NULL,
  why     TEXT NOT NULL,
  until   TEXT,
  lapses  TEXT NOT NULL,
  agreed  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatch_weakened (
  ref     TEXT PRIMARY KEY,
  was     TEXT,
  by      TEXT NOT NULL,
  why     TEXT NOT NULL,
  at      TEXT NOT NULL,
  until   TEXT NOT NULL,
  agreed  TEXT NOT NULL
)
"""


class SecondPersonConfig(Model):
    """What it takes two people to put out of service."""

    alarms: list[str] = Field(default_factory=list, description="Alarms by their record, with wildcards")
    rules: list[str] = Field(default_factory=list, description="Standing rules by their id, with wildcards")
    processes: list[str] = Field(default_factory=list, description="Processes by name, with wildcards")
    longest: str = Field("24h", description="How long one may be shelved, off or quiet before it is agreed again")
    role: str | None = Field(None, min_length=1, description="Who agrees; whoever may set a site up, when left out")

    @field_validator("longest")
    @classmethod
    def _some_time(cls, v: str) -> str:
        if parse_duration(v) <= timedelta(0):
            raise ValueError("longest must be longer than zero")
        return v

    @field_validator("rules")
    @classmethod
    def _ids(cls, v: list[str]) -> list[str]:
        for x in v:
            if x.partition(":")[0] not in ("page", "trigger", "*"):
                raise ValueError(f"a rule is page:<name> or trigger:<name>, not {x!r}")
        return v


class WaitingChange(BaseModel):
    """A change that one person can't make alone, until enough people want it."""

    id: str
    what: str = Field(description="shelve, defer, rule, recipient, process or setup")
    target: str
    title: str = Field(description="What it would do, in words")
    alarms: list[dict[str, Any]] = Field(default_factory=list, description="The listed alarms it is about")
    site: str | None = None
    role: str | None = Field(None, description="Who agrees; whoever may set a site up, when null")
    by: str
    at: datetime
    why: str = ""
    until: datetime | None = Field(None, description="When it ends by itself; null for one that is for good")
    lapses: datetime = Field(description="When it is dropped without a yes")
    agreed: list[str] = Field(default_factory=list)
    needs: int = Field(description="How many more people have to agree")


class Weakened(BaseModel):
    """Who turned a listed rule off or made it quiet, why and until when."""

    by: str
    why: str
    at: datetime
    until: datetime
    agreed_by: list[str] = Field(default_factory=list)


class Asked(Exception):
    """Nothing was changed: it waits for a second person. Not a ``WorkError``, since it isn't refused."""

    def __init__(self, waiting: WaitingChange) -> None:
        self.waiting = waiting
        super().__init__(f"it waits: {waiting.needs} more {'person has' if waiting.needs == 1 else 'people have'} to agree")


def person(name: str) -> str | None:
    """A person by the name they are compared by, or None for an agent, a service or nobody in particular."""
    said = name.strip().casefold()
    return said if said not in ("", "api", "sla") and ActorKind.of(name.strip()) is ActorKind.PERSON else None


def not_theirs(first: str, by: str, override: bool, why: str) -> bool:
    """Whether ``by`` takes back what ``first`` did. Refused without saying so, and why."""
    if person(first) == person(by):
        return False
    if not (override and why.strip()):
        raise WorkError(f"{first} did this, and takes it back. To do it for them, say override, and why")
    return True


def loosens(had: dict[str, Any] | None, new: dict[str, Any] | None, file: SecondPersonConfig | None = None) -> list[str]:
    """What a setup, as it is stored, would do to what the one before it listed, or the node's ``file`` does. Nothing when neither
    lists anything."""
    had, new = had or {}, new or {}
    lists, now_ = had.get("second_person") or {}, new.get("second_person") or {}
    keys = ("alarms", "rules", "processes")
    both = [x for x in (SecondPersonConfig.model_validate(lists), file) if x and (x.alarms or x.rules or x.processes)]
    if not both:
        return []
    out = ["all of it an exercise"] if new.get("exercise") and not had.get("exercise") else []
    if any(lists.get(k) for k in keys):
        out += _shorter(lists, now_, keys)
    return out + _rules_gone(both, had, new)


def _shorter(lists: dict[str, Any], now_: dict[str, Any], keys: tuple[str, ...]) -> list[str]:
    cfg = SecondPersonConfig.model_validate(lists)
    try:
        longer = parse_duration(now_.get("longest") or "24h") > parse_duration(cfg.longest)
    except ValueError:
        longer = True
    out = [f"{x!r} off the list" for k in keys for x in lists.get(k) or [] if x not in (now_.get(k) or [])]
    out += ["what is agreed lasts longer"] if longer else []
    return out + (["somebody else agrees"] if now_.get("role") != cfg.role else [])


def _rules_gone(lists: list[SecondPersonConfig], had: dict[str, Any], new: dict[str, Any]) -> list[str]:
    out: list[str] = []

    def named(of: dict[str, Any], *at: str) -> dict[str, list[Any]]:
        found: Any = of
        for k in at:
            found = (found or {}).get(k)
        rows: dict[str, list[Any]] = {}
        for x in found or []:
            rows.setdefault(str(x.get("name")), []).append(x)
        return rows

    for kind, at in (("trigger", ("triggers",)), ("page", ("paging", "events"))):
        was, is_ = named(had, *at), named(new, *at)
        out += [f"{kind} rule {n!r} {'changed' if n in is_ else 'gone'}" for n, x in was.items()
                if x != is_.get(n) and any(has_rule(c, f"{kind}:{n}") for c in lists)]  # fmt: skip
    steps, is_now = had.get("processes") or {}, new.get("processes") or {}
    out += [f"process {n!r} {'changed' if n in is_now else 'gone'}" for n, x in steps.items()
            if x != is_now.get(n) and any(fits(c.processes, n) for c in lists)]  # fmt: skip
    return out


def fits(patterns: list[str], name: str) -> bool:
    return any(fnmatchcase(name, p) for p in patterns)


def has_rule(cfg: SecondPersonConfig, rule: str) -> bool:
    """A trigger opens the cases of every alarm it hears, so it goes along with the alarms of its site."""
    return fits(cfg.rules, rule) or (bool(cfg.alarms) and rule.startswith("trigger:"))


class SecondPeople:
    """What takes two people, what waits for the second, and the rules that are off or quiet until a time."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)
        self._answering = asyncio.Lock()

    # -- what is listed ------------------------------------------------------------------------------------------
    def _lists(self, site: str | None) -> list[SecondPersonConfig]:
        """The lists that count at a site, or at any real one for something that is at every site. The node's file counts for
        every site but those of an exercise. An exercise's own list says nothing about what is real."""
        bodies = [(r["site"], r["body"].get("second_person")) for r in self.svc.setups.rows()]
        out = [self.svc.file.second_person] if site is None or self.svc.exercise(site) is None else []
        out += [
            SecondPersonConfig.model_validate(x)
            for at, x in bodies
            if x and (at == site or site is None and self.svc.exercise(at) is None)
        ]
        return out

    def alarm(self, alarm: str, site: str | None) -> list[SecondPersonConfig]:
        return [x for x in self._lists(site) if fits(x.alarms, alarm)]

    def only_there(self, alarm: str, site: str | None) -> bool:
        """Whether an exercise lists an alarm of its own, which what somebody shelves at every site leaves alone."""
        return site is not None and self.svc.exercise(site) is not None and bool(self.alarm(alarm, site))

    def rule(self, rule: str, site: str | None) -> list[SecondPersonConfig]:
        """``site`` is the one whose setup brings it, None for the node's own file."""
        return [x for x in self._lists(site or self.svc.file.site) if has_rule(x, rule)]

    def longest(self, rule: str, site: str | None) -> str | None:
        return min((x.longest for x in self.rule(rule, site)), key=parse_duration, default=None)

    def rules(self, sites: dict[str, str | None]) -> set[str]:
        """Of the rules by their id, each with the site whose setup brings it, those that take two people."""
        lists = {at: self._lists(at or self.svc.file.site) for at in set(sites.values())}
        return {r for r, at in sites.items() if any(has_rule(x, r) for x in lists[at])}

    def listed_at(self, site: str) -> list[SecondPersonConfig]:
        return self._lists(site)

    def process(self, name: str, site: str | None) -> list[SecondPersonConfig]:
        return [x for x in self._lists(site or self.svc.file.site) if fits(x.processes, name)]

    def end(self, lists: list[SecondPersonConfig], until: datetime | None) -> datetime:
        """When something agreed by ``lists`` is over. As long as it may be, when nobody says."""
        longest = min((x.longest for x in lists), key=parse_duration)
        t = now()
        most = t + parse_duration(longest)
        if until is None:
            return most
        if until.tzinfo is None:
            raise WorkError("until needs its offset, such as 2026-12-24T18:00:00-06:00")
        if until <= t:
            raise WorkError("until is in the past")
        if until > most + SLACK:
            raise WorkError(f"this can be quiet for {longest} at most, and then it is agreed again")
        return until

    # -- what waits ----------------------------------------------------------------------------------------------
    @staticmethod
    def _shown(r: dict[str, Any]) -> WaitingChange:
        agreed = loads(r["agreed"])
        people = {p for p in map(person, [r["by"], *agreed]) if p}
        return WaitingChange.model_validate(
            {k: v for k, v in r.items() if k != "args"}
            | {"alarms": loads(r["alarms"]), "agreed": agreed, "needs": max(2 - len(people), 0)}
        )

    def _rows(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM dispatch_waiting_changes WHERE lapses > ? ORDER BY at, id", (iso(now()),))

    def own(self) -> list[WaitingChange]:
        return [self._shown(r) for r in self._rows()]

    def waiting(self) -> list[WaitingChange]:
        """Here, and at the sites this one has copies from, the oldest first."""
        there = [WaitingChange.model_validate(x) for x in self.svc.sites.aside("changes")]
        return sorted([*self.own(), *there], key=lambda w: w.at)

    def _one(self, change_id: str) -> dict[str, Any]:
        r = next((r for r in self._rows() if r["id"] == change_id), None)
        if r is None:
            raise LookupError(f"no change {change_id!r} is waiting: it was answered, or it lapsed")
        return r

    def ask(
        self,
        what: str,
        target: str,
        title: str,
        args: dict[str, Any],
        by: str,
        why: str,
        lists: list[SecondPersonConfig],
        *,
        until: datetime | None = None,
        site: str | None = None,
        alarms: Iterable[dict[str, Any]] = (),
    ) -> NoReturn:
        """Keep a change until enough people want it, and raise ``Asked``. The same one again is still the one that waits."""
        if not by.strip() or by == "api":
            raise WorkError("this takes two people, so say who asks for it")
        said = why.strip()
        if not said:
            raise WorkError("this takes two people, so say why: whoever agrees has to know")
        if len(said) > LONG:
            raise WorkError(f"why is at most {LONG} characters")
        t = now()
        lapses = min(t + WAITS, until) if until else t + WAITS
        row = {
            "id": f"change_{new_id()}", "what": what, "target": target, "title": title, "args": dumps(args),
            "alarms": dumps(list(alarms)), "site": site, "role": next((x.role for x in lists if x.role), None), "by": by,
            "at": iso(t), "why": said, "until": iso(until) if until else None, "lapses": iso(lapses), "agreed": "[]",
        }  # fmt: skip
        with self.db.transaction():
            had = next((r for r in self._rows() if (r["what"], r["target"]) == (what, target)), None)
            if had and had["by"] != by:
                raise WorkError(f"{had['by']} asked for a change to this already: answer that one first ({had['title']})")
            if had and (had["args"], had["why"]) == (row["args"], said):
                raise Asked(self._shown(had))
            if had:
                self._drop(had["id"], by)
            self.db.execute(
                f"INSERT INTO dispatch_waiting_changes ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                list(row.values()),
            )
            w = self._shown(row)
            self._event("asked", w, by)
            if self.svc.paging and w.role:
                self.svc.paging.second(
                    w.id, f"Agree? {title}", f"{by} asks: {said}", queue=w.role, site=site, entities=_entities(w)
                )
        self.svc.page()
        raise Asked(w)

    @staticmethod
    def only_these(agreed: WaitingChange, now_: list[str], does: Sequence[str]) -> None:
        """Whoever agreed to a setup saw what it does. What it would do since somebody changed the site's was never agreed on."""
        if new := [x for x in now_ if x not in does]:
            raise WorkError(f"{agreed.site}'s setup was changed since, and now this does more ({new[0]}): ask again")

    def _drop(self, change_id: str, by: str) -> None:
        self.db.execute("DELETE FROM dispatch_waiting_changes WHERE id = ?", (change_id,))
        if self.svc.paging:
            self.svc.paging.answer(f"second:{change_id}", by)

    def _may(self, w: WaitingChange, by: str, roles: list[str] | None, setup: bool) -> None:
        self.svc.keep_apart(by, w.site, w.title)
        if person(by) is None:
            raise WorkError(f"{by or 'whoever asks'} isn't a person, and two people have to want this")
        if w.role and w.role not in self.svc.roles_of(by, roles):
            raise WorkError(f"only whoever is {w.role} may answer this, and {by} isn't now")
        if not w.role and not setup:
            raise WorkError(f"only whoever may set a site up may answer this, and {by} may not")

    async def agree(self, change_id: str, by: str, *, roles: list[str] | None = None, setup: bool = True) -> dict[str, Any]:
        """Want it too. It is made once two people do."""
        async with self._answering:
            r = self._one(change_id)
            w = self._shown(r)
            self._may(w, by, roles, setup)
            if person(by) in {person(x) for x in (w.by, *w.agreed)}:
                raise WorkError("somebody else has to agree: you want this already")
            w = self._shown(r | {"agreed": dumps([*w.agreed, by])})
            if w.needs == 0:
                await self._make(w, loads(r["args"]))
            with self.db.transaction():
                if w.needs == 0:
                    self._drop(w.id, by)
                else:
                    self.db.execute("UPDATE dispatch_waiting_changes SET agreed = ? WHERE id = ?", (dumps(w.agreed), w.id))
                self._event("agreed", w, by)
            self.svc.page()
            return {"made": w.needs == 0, "waiting": w.model_dump(mode="json")}

    async def _make(self, w: WaitingChange, args: dict[str, Any]) -> None:
        """Do what was asked for, as whoever asked for it."""
        svc, until = self.svc, w.until
        for k in ("until", "due"):
            if args.get(k):
                args[k] = parse_time(args[k])
        do: dict[str, Any] = {
            "shelve": svc.shelf.shelve,
            "shelve-case": svc.shelf.shelve_case,
            "defer": svc.shelf.defer,
            "rule": svc.agreed_rule,
            "recipient": svc.agreed_recipient,
            "process": svc.agreed_process,
            "setup": svc.agreed_setup,
        }
        log.info("%s, asked by %s and agreed by %s, until %s", w.title, w.by, ", ".join(w.agreed), until)
        await do[w.what](**args, by=w.by, agreed=w)

    async def turn_down(
        self, change_id: str, by: str, why: str = "", *, roles: list[str] | None = None, setup: bool = True
    ) -> WaitingChange:
        """Say no, with why. Whoever asked takes it back without one."""
        async with self._answering:
            w = self._shown(self._one(change_id))
            if by != w.by:
                self._may(w, by, roles, setup)
                if not why.strip():
                    raise WorkError("say why: whoever asked has to know")
            if len(why) > LONG:
                raise WorkError(f"why is at most {LONG} characters")
            with self.db.transaction():
                self._drop(w.id, by)
                self._event("withdrawn" if by == w.by else "turned_down", w, by, answer=why.strip())
                if by != w.by:
                    self.tell(w.by, f"Not agreed: {w.title}", f"{by} turned it down: {why.strip()}", w.site, _entities(w))
            self.svc.page()
            return w

    def tell(self, whom: str, title: str, message: str, site: str | None, entities: list[str]) -> None:
        """A quiet word to one person about what became of their change."""
        if self.svc.paging and person(whom):
            self.svc.paging.second(new_id(), title, message, person=whom, site=site, entities=entities)

    def ended(
        self, whom: str, title: str, by: str, why: str, site: str | None = None, entities: list[str] | None = None
    ) -> None:
        self.tell(whom, title, f"{by} ended what you asked for: {why.strip()}", site, entities or [])

    def _event(self, what: str, w: WaitingChange, by: str, **more: Any) -> None:
        data = w.model_dump(mode="json", include={"what", "target", "title", "site", "why", "until", "lapses", "needs"})
        data |= {"change_id": w.id, "asked_by": w.by, "by": by, "agreed_by": w.agreed, "alarms": w.alarms} | more
        self.svc.outbox.record(
            f"change.{what}", w.id, {k: v for k, v in data.items() if v not in (None, "")}, entities=_entities(w),
            correlation=w.id, actor=by,
        )  # fmt: skip

    # -- what is off or quiet until a time -------------------------------------------------------------------------
    def mark(self, ref: str, was: dict[str, Any] | None, w: WaitingChange) -> None:
        """Keep the tag of a rule (``rule:<id>``) or of who hears about an alarm (``recipient:<alarm>``), with what comes back."""
        self.clear(ref)
        self.db.execute(
            "INSERT INTO dispatch_weakened (ref, was, by, why, at, until, agreed) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ref, dumps(was), w.by, w.why, iso(now()), iso(w.until or now() + WAITS), dumps(w.agreed)),
        )

    def lasting(self, ref: str, was: dict[str, Any]) -> None:
        """Something agreed for good while it was quiet: that is what comes back."""
        self.db.execute("UPDATE dispatch_weakened SET was = ? WHERE ref = ?", (dumps(was), ref))

    def clear(self, ref: str) -> None:
        self.db.execute("DELETE FROM dispatch_weakened WHERE ref = ?", (ref,))

    def was(self, ref: str) -> Any:
        r = self.db.one("SELECT was FROM dispatch_weakened WHERE ref = ?", (ref,))
        return loads(r["was"]) if r else None

    def tag(self, ref: str) -> Weakened | None:
        r = self.db.one("SELECT * FROM dispatch_weakened WHERE ref = ?", (ref,))
        return Weakened.model_validate(r | {"agreed_by": loads(r["agreed"])}) if r else None

    # -- the clock -----------------------------------------------------------------------------------------------
    def sweep(self, at: datetime) -> None:
        """Drop what nobody answered, and bring back what was off or quiet for long enough."""
        for r in self.db.query("SELECT * FROM dispatch_waiting_changes WHERE lapses <= ?", (iso(at),)):
            try:
                with self.db.transaction():
                    w = self._shown(r)
                    self._drop(w.id, "sla")
                    self._event("lapsed", w, "sla")
                    says = "It wasn't changed. Ask again if it is still needed."
                    self.tell(w.by, f"Nobody agreed: {w.title}", says, w.site, _entities(w))
            except Exception:
                log.exception("change %s couldn't be let go", r["id"])
        for r in self.db.query("SELECT * FROM dispatch_weakened WHERE until <= ?", (iso(at),)):
            try:
                with self.db.transaction():
                    self.svc.back_by_itself(r["ref"], loads(r["was"]))
                    self.clear(r["ref"])
            except Exception:
                log.exception("%s couldn't be brought back", r["ref"])


def _entities(w: WaitingChange) -> list[str]:
    return list(dict.fromkeys(str(a["entity"]) for a in w.alarms if a.get("entity")))
