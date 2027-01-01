"""Routines: work that starts by the clock instead of from an event (areed145/relay#524).

A routine opens a case at a set time, by the clock of the site whose setup brings it::

    routines:
      morning-round:
        title: Morning round
        at: ["06:00", "18:00"]     # one time of day, or several
        days: [mon, tue, wed]      # every day when left out
        process: round             # its steps and forms; `task`, one step for the queue, when left out
        queue: operator            # for a step that names nobody
        within: 4h                 # every step is due this long after the case opened
      furnace-filter:
        title: Replace the furnace filter
        at: "09:00"
        every: 90d                 # days, weeks (w), months (mo) or years (y), counted from `since`
        since: 2027-01-09
        entities: [lt-furnace]     # by Lattice's id, or a reference such as `element=home/furnace`

What it holds to:

- Nothing starts by the clock unless a routine says so.
- A routine that is new, or whose time was changed, counts from now. Sending a setup opens nothing by itself.
- Each time opens one case, once. After Dispatch was down, the last time that was missed opens late, and any before it
  are passed over: one round that is late is work, and a week of them is noise.
- While the case of the last time is still open, no second one opens. The open one is counted again. With ``each: true`` every
  time has a case of its own, as for a report: also those missed, up to a week back. ``{date}`` in a title is the day it is for.
- A time that the clock skips in spring opens an hour later, and one that it has twice in autumn opens the first time.
"""

from __future__ import annotations

import logging
import re
from calendar import monthrange
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from .db import dumps, iso, now, parse_time
from .models import CaseState, Priority
from .oncall import DAYS, clock_time, known_days, known_zone
from .settings import Model, parse_duration

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.routines")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_routines (
  name     TEXT PRIMARY KEY,
  site     TEXT NOT NULL,
  schedule TEXT NOT NULL,
  seen     TEXT NOT NULL,
  last     TEXT,
  case_id  TEXT
)
"""

_EVERY = re.compile(r"^([1-9]\d{0,3})(d|w|mo|y)$")
LONGEST = 3660  # days between two times: ten years
BACK = timedelta(days=7)  # how long ago a missed time may be that still gets a case of its own


class Routine(Model):
    """When it opens a case, and which."""

    title: str = Field(min_length=1, description="What the case is called; `{date}` is the day it is for")
    at: Annotated[list[str], Field(min_length=1)] = Field(description="The times of day, such as 06:00")
    days: list[str] = Field(default_factory=list, description="The days of the week; every day when left out")
    every: str | None = Field(None, description="Days, weeks, months or years apart instead, such as 90d, 2w, 1mo or 1y")
    since: date | None = Field(None, description="The first day, from which `every` counts")
    timezone: str | None = Field(None, description="The clock it goes by; its site's when left out")
    each: bool = Field(False, description="Every time has a case of its own, also while the last one is open")
    site: str | None = Field(None, description="In a config file: the site it is for, when that isn't the node's own")
    process: str = "task"
    queue: str | None = Field(None, min_length=1, description="Who has a step that names nobody")
    priority: Priority = Priority.NORMAL
    entities: list[str] = Field(default_factory=list, description="The things it is about, by Lattice id or reference")
    within: str | None = Field(None, description="Each step is due this long after the case opened, whatever its own time limit")

    @field_validator("at", mode="before")
    @classmethod
    def _at(cls, v: Any) -> list[str]:
        times = [clock_time(x) for x in (v if isinstance(v, list) else [v])]
        return sorted({x.zfill(5) for x in times})

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[str]) -> list[str]:
        return known_days(v)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str | None) -> str | None:
        return known_zone(v) if v is not None else None

    @field_validator("within")
    @classmethod
    def _within(cls, v: str | None) -> str | None:
        if v is not None and parse_duration(v) <= timedelta(0):
            raise ValueError("within must be longer than zero")
        return v

    @model_validator(mode="after")
    def _apart(self) -> Routine:
        if self.every is None:
            if self.since is not None:
                raise ValueError("since is the day that `every` counts from, and there is no `every`")
            return self
        if self.since is None:
            raise ValueError("every needs since: the first day")
        if self.days:
            raise ValueError("say either days of the week or every, not both")
        if not (m := _EVERY.match(self.every)):
            raise ValueError(f"every is a number of days, weeks, months or years, such as 90d, 2w, 1mo or 1y, not {self.every!r}")
        if int(m[1]) * {"d": 1, "w": 7, "mo": 30, "y": 365}[m[2]] > LONGEST:
            raise ValueError("every is ten years at most")
        return self

    def schedule(self) -> dict[str, Any]:
        """What says when. Changing anything else keeps its place."""
        return self.model_dump(mode="json", include={"at", "days", "every", "since", "timezone"})

    def _days_near(self, day: date) -> Iterator[date]:
        """Its days from before ``day`` until after it: at least one of each, where there is one."""
        if self.every is None:
            near = (day + timedelta(days=n) for n in range(-8, 9))
            yield from (d for d in near if not self.days or DAYS[d.weekday()] in self.days)
            return
        m = _EVERY.match(self.every)
        assert m and self.since
        n, unit, first = int(m[1]), m[2], self.since
        if unit in ("d", "w"):
            step = timedelta(days=n * (7 if unit == "w" else 1))
            i = (day - first) // step
            yield from (first + step * k for k in range(i - 1, i + 3) if k >= 0)
            if i < -2:
                yield first
            return
        months = n * (12 if unit == "y" else 1)
        i = ((day.year - first.year) * 12 + day.month - first.month) // months
        for k in range(max(0, i - 1), max(0, i) + 3):  # each counted from the first, so the 31st doesn't wear down to the 28th
            y, mo = divmod(first.year * 12 + first.month - 1 + k * months, 12)
            yield date(y, mo + 1, min(first.day, monthrange(y, mo + 1)[1]))

    def _times(self, near: datetime, tz: ZoneInfo) -> list[datetime]:
        tz = ZoneInfo(self.timezone) if self.timezone else tz
        days = self._days_near(near.astimezone(tz).date())
        return sorted(datetime.combine(d, time.fromisoformat(t), tzinfo=tz).astimezone(UTC) for d in days for t in self.at)

    def last(self, at: datetime, tz: ZoneInfo) -> datetime | None:
        """Its newest time that has come by ``at``."""
        return max((t for t in self._times(at, tz) if t <= at), default=None)

    def missed(self, seen: datetime, at: datetime, tz: ZoneInfo) -> list[datetime]:
        """The times to open a case for, of those after ``seen`` and up to ``at``, in order: the newest, or all with ``each``."""
        last = self.last(at, tz)
        if last is None or last <= seen:
            return []
        if not self.each:
            return [last]
        out, t = [], self.next(max(seen, at - BACK), tz)
        while t is not None and t <= at:
            out.append(t)
            t = self.next(t, tz)
        return out or [last]

    def called(self, due: datetime, tz: ZoneInfo) -> str:
        return self.title.replace("{date}", due.astimezone(tz).date().isoformat())

    def next(self, at: datetime, tz: ZoneInfo) -> datetime | None:
        """Its first time after ``at``."""
        return min((t for t in self._times(at, tz) if t > at), default=None)


class SeenRoutine(BaseModel):
    """A routine as a person or a program sees it."""

    name: str
    site: str
    title: str
    at: list[str] = Field(description="The times of day, by `timezone`")
    days: list[str] = Field(description="The days of the week; empty is every day, unless `every` says otherwise")
    every: str | None
    since: date | None
    timezone: str
    process: str
    queue: str | None
    priority: Priority
    entities: list[str]
    within: str | None
    each: bool
    next: datetime | None = Field(description="When it opens a case next; null where the site's own Dispatch does")
    last: datetime | None = Field(description="The last time it came due, whenever the case was opened")
    case_id: str | None = Field(description="The case of that time")
    open: bool = Field(description="That case is still open, so the next time opens no other, but with `each`")
    exercise: bool = Field(description="The site isn't real")


class Routines:
    """What starts by the clock, over the service's own tables."""

    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)
        self.sites: dict[str, str] = {}  # whose each is

    def use(self, rows: list[dict[str, Any]]) -> None:
        """Go by what the service runs now. ``rows`` are the stored setups, also those left out for now, whose routines keep
        their place until that is put right."""
        theirs = {str(name): str(r["site"]) for r in rows for name in r["body"].get("routines") or {}}
        had = {r["name"]: r for r in self.db.query("SELECT * FROM dispatch_routines")}
        t = iso(now())
        own = self.svc.file.site
        self.sites = {name: theirs.get(name) or r.site or own for name, r in self.svc.cfg.routines.items()}
        with self.db.transaction():
            for name, routine in self.svc.cfg.routines.items():
                site, schedule = self.sites[name], dumps(routine.schedule() | {"clock": str(self._zone(routine))})
                row = had.get(name)
                if row is None or row["site"] != site:
                    self.db.execute("DELETE FROM dispatch_routines WHERE name = ?", (name,))
                    self.db.execute(
                        "INSERT INTO dispatch_routines (name, site, schedule, seen) VALUES (?, ?, ?, ?)",
                        (name, site, schedule, t),
                    )
                elif row["schedule"] != schedule:
                    self.db.execute("UPDATE dispatch_routines SET schedule = ?, seen = ? WHERE name = ?", (schedule, t, name))
            for name in set(had) - set(self.svc.cfg.routines) - set(theirs):
                self.db.execute("DELETE FROM dispatch_routines WHERE name = ?", (name,))

    def _zone(self, routine: Routine) -> ZoneInfo:
        return ZoneInfo(routine.timezone) if routine.timezone else self.svc.cfg.on_call.tz

    async def sweep(self, at: datetime | None = None) -> list[str]:
        """Open the case of every routine whose time has come; which cases. Each on its own, so that one that fails doesn't keep
        the others, and is tried again."""
        at, out = at or now(), []
        rows = {r["name"]: r for r in self.db.query("SELECT * FROM dispatch_routines")}
        for name, routine in self.svc.cfg.routines.items():
            row = rows.get(name)
            if row is None or self.svc.sites.works(self.sites[name]):
                continue
            seen = row["seen"]
            for due in routine.missed(parse_time(seen) or at, at, self._zone(routine)):
                try:
                    out.append(await self._open(name, routine, due, seen))
                except Exception:
                    log.exception("routine %s couldn't open its case of %s yet", name, iso(due))
                    break  # the later ones wait for it, or it would be passed over
                seen = iso(due)
        return [c for c in out if c]

    async def _open(self, name: str, routine: Routine, due: datetime, seen: str | None) -> str | None:
        things, lost = await self.svc.lattice.ids(routine.entities, namespace=self.svc.project(self.sites[name]))
        if lost:
            log.warning("routine %s opens without %s, which Lattice doesn't say", name, ", ".join(lost))
        with self.db.transaction():
            if not self.db.execute(  # another process on the same store may have been first
                "UPDATE dispatch_routines SET seen = ?, last = ? WHERE name = ? AND seen = ?", (iso(due), iso(due), name, seen)
            ):
                return None
            case = await self.svc.start_case(
                routine.process,
                routine.called(due, self._zone(routine)),
                entities=things,
                data={"routine": name, "planned": iso(due)},
                priority=routine.priority,
                key=None if routine.each else f"routine:{name}",
                queue=routine.queue,
                respond_within=parse_duration(routine.within) if routine.within else None,
                actor=f"routine:{name}",
                source={
                    "kind": "routine.due", "id": f"{name}:{iso(due)}", "service": "dispatch", "site": self.sites[name],
                    "time": iso(due),
                },
            )  # fmt: skip
            self.db.execute("UPDATE dispatch_routines SET case_id = ? WHERE name = ?", (case.id, name))
        return case.id

    def find(self, *, project: str | None = None, site: str | None = None, at: datetime | None = None) -> list[SeenRoutine]:
        """Every routine, the one that comes due first before the others."""
        at = at or now()
        rows = {r["name"]: r for r in self.db.query("SELECT * FROM dispatch_routines")}
        out = []
        for name, routine in self.svc.cfg.routines.items():
            where, row = self.sites[name], rows.get(name) or {}
            if site not in (None, where) or (project is not None and self.svc.project(where) != project):
                continue
            tz, case_id = self._zone(routine), row.get("case_id")
            out.append(
                SeenRoutine.model_validate(
                    routine.model_dump(exclude={"timezone", "site"})
                    | {
                        "name": name,
                        "site": where,
                        "timezone": str(tz),
                        "next": None if self.svc.sites.works(where) else routine.next(at, tz),
                        "last": row.get("last"),
                        "case_id": case_id,
                        "open": case_id is not None and self.svc.case(case_id).state is CaseState.OPEN,
                        "exercise": self.svc.exercise(where) is not None,
                    }
                )
            )
        return sorted(out, key=lambda r: (r.next is None, r.next or at, r.name))

    def wrong(self) -> list[str]:
        """What keeps a routine from opening its cases."""
        out = [
            f"routine {name!r} starts process {r.process!r}, which isn't here"
            for name, r in self.svc.cfg.routines.items()
            if r.process not in self.svc.processes
        ]
        return out + [
            f"routine {name!r} is for {site}, whose own Dispatch works there: give it to that one"
            for name, site in self.sites.items()
            if self.svc.sites.works(site)
        ]
