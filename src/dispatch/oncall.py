"""On call: who holds a role right now (areed145/relay#49).

``roles`` in the configuration says who *may* hold a role. A rota says who holds it *now*: shifts by the clock, a
rotation from one person to the next, or both. An override puts someone else on for a while.

    on_call:
      timezone: America/Chicago
      rotas:
        operator:                                  # two shifts, by the site's clock
          - {people: [kim], starts: "18:00", ends: "06:00"}
          - {people: [lee], starts: "06:00", ends: "18:00"}
        on-call:                                   # one person at a time, a week each
          - {people: [adam, kate], every: 7d, since: 2026-12-21T09:00:00}

Everyone whose shift covers the moment is on call. A role with no rota, or a moment no shift covers, falls back to
everyone who holds the role in ``roles``: a gap in a rota pages too many people rather than nobody.
"""

from __future__ import annotations

import re
from collections.abc import Container
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from .settings import Model, parse_duration

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
LOOK_AHEAD = 8  # days searched for the next change; a longer rotation's own hand-on is added to them


def known_zone(v: str) -> str:
    try:
        ZoneInfo(v)
    except Exception as e:
        raise ValueError(f"unknown timezone {v!r}") from e
    return v


def clock_time(v: Any) -> str:
    """A time of day like 18:00."""
    if isinstance(v, int):  # YAML 1.1 reads an unquoted 18:00 as the number 1080
        v = f"{v // 60:02d}:{v % 60:02d}"
    if not _CLOCK.match(str(v)):
        raise ValueError(f"{v!r} must be a time of day like 18:00")
    return str(v)


def known_days(v: list[str]) -> list[str]:
    if bad := [d for d in v if d not in DAYS]:
        raise ValueError(f"days {bad} must be among {DAYS}")
    return v


class Shift(Model):
    """One line of a rota: who, between which times, on which days, and how often it passes to the next person.

    ``ends`` at or before ``starts`` is the next morning, and equal times are the whole day. ``days`` are the days the
    shift starts on. With ``every``, one of ``people`` is on at a time, counted from ``since`` in local time."""

    people: list[str] = Field(min_length=1)
    starts: str = "00:00"
    ends: str = "00:00"
    days: list[str] = Field(default_factory=list)
    every: str | None = None
    since: datetime | None = None
    timezone: str | None = Field(None, description="The clock it goes by; the rota's own when left out")

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str | None) -> str | None:
        return known_zone(v) if v is not None else None

    @field_validator("starts", "ends", mode="before")
    @classmethod
    def _clock(cls, v: Any) -> str:
        return clock_time(v)

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[str]) -> list[str]:
        return known_days(v)

    @model_validator(mode="after")
    def _rotation(self) -> Shift:
        if self.every is not None:
            if parse_duration(self.every) <= timedelta(0):
                raise ValueError("every must be longer than zero")
            if self.since is None:
                raise ValueError("a rotation (every) needs since: when the first person starts")
        return self

    @property
    def all_day(self) -> bool:
        return self.starts == self.ends

    def _span(self, day: date) -> tuple[datetime, datetime]:
        starts, ends = (time.fromisoformat(c.zfill(5)) for c in (self.starts, self.ends))
        return datetime.combine(day, starts), datetime.combine(day + timedelta(days=1 if ends <= starts else 0), ends)

    def _since(self, tz: ZoneInfo) -> datetime:
        """When the first turn starts: ``since``, or for a timed shift the start of the shift it falls in or before."""
        assert self.since is not None
        since = self.since.astimezone(tz).replace(tzinfo=None) if self.since.tzinfo else self.since
        if self.all_day:
            return since
        start, end = self._span(since.date() - timedelta(days=1))
        return start if since < end else self._span(since.date())[0]

    def clock(self, tz: ZoneInfo) -> ZoneInfo:
        """The clock it goes by: its own, else the rota's ``tz``."""
        return ZoneInfo(self.timezone) if self.timezone else tz

    def on(self, at: datetime, tz: ZoneInfo) -> list[str]:
        """Who this shift puts on at ``at``."""
        tz = self.clock(tz)
        local = at.astimezone(tz).replace(tzinfo=None)
        for day in (local.date(), local.date() - timedelta(days=1)):
            start, end = self._span(day)
            if start <= local < end and (not self.days or DAYS[day.weekday()] in self.days):
                if self.every is None:
                    return list(self.people)
                # a timed shift belongs to one person to its end; an all-day one passes on at the rotation's own hour
                counted = local if self.all_day else start
                turn = (counted - self._since(tz)) // parse_duration(self.every)
                return [self.people[turn % len(self.people)]]
        return []

    def edges(self, at: datetime, tz: ZoneInfo) -> list[datetime]:
        """Times after ``at`` when who is on may change."""
        tz = self.clock(tz)
        local = at.astimezone(tz).replace(tzinfo=None)
        out = [e for d in range(-1, LOOK_AHEAD) for e in self._span(local.date() + timedelta(days=d))]
        if self.every is not None:
            every, since = parse_duration(self.every), self._since(tz)
            turn = (local - since) // every
            out += [since + every * (turn + i) for i in range(1, len(self.people) + 1)]
        return [e.replace(tzinfo=tz).astimezone(UTC) for e in out if e > local]


class OnCallConfig(Model):
    timezone: str = "UTC"
    rotas: dict[str, list[Shift]] = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str) -> str:
        return known_zone(v)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


class Override(BaseModel):
    """Someone put on call for a role for a while, in place of whoever its rota says."""

    id: str
    role: str
    person: str
    starts: datetime
    ends: datetime
    by: str
    origin: str | None = None  # the hub it was made at, when it wasn't made here


class OnCall(BaseModel):
    """Who holds a role at a moment, why (``override``, ``rota`` or ``role``), and who is next and when."""

    role: str
    people: list[str]
    source: str
    until: datetime | None = None
    next: list[str] = Field(default_factory=list)


def holders(
    role: str,
    at: datetime,
    cfg: OnCallConfig,
    roles: dict[str, list[str]],
    overrides: list[Override],
    off: Container[str] = (),
) -> tuple[list[str], str]:
    """Who holds ``role`` at ``at``, and which of an override, the rota or the plain role says so. Whoever is ``off`` counts for
    nobody, so a role goes to the next of those that has somebody."""
    if on := [o.person for o in overrides if o.role == role and o.starts <= at < o.ends and o.person not in off]:
        return list(dict.fromkeys(on)), "override"
    if people := [p for s in cfg.rotas.get(role, []) for p in s.on(at, cfg.tz) if p not in off]:
        return list(dict.fromkeys(people)), "rota"
    return [p for p, held in roles.items() if role in held and p not in off], "role"


def on_call(
    role: str,
    at: datetime,
    cfg: OnCallConfig,
    roles: dict[str, list[str]],
    overrides: list[Override],
    off: Container[str] = (),
) -> OnCall:
    """:func:`holders`, with when it next changes and to whom."""
    people, source = holders(role, at, cfg, roles, overrides, off)
    out = OnCall(role=role, people=people, source=source)
    edges = {e for s in cfg.rotas.get(role, []) for e in s.edges(at, cfg.tz)}
    edges |= {t for o in overrides if o.role == role for t in (o.starts, o.ends)}
    for t in sorted(e for e in edges if e > at):
        after, _ = holders(role, t, cfg, roles, overrides, off)
        if after != people:
            out.until, out.next = t, after
            break
    return out
