"""How well alarms and cases are handled, counted from what Dispatch already keeps (areed145/relay#64).

Only the cases this Dispatch works itself are counted, not a hub's copies of other sites'. Each time comes with how many it
is the median of, so nobody reads much into one of two. What a good number is isn't said here: that is the site's own
alarm philosophy.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from pydantic import BaseModel, Field

from .db import Database, iso, loads, now, parse_time
from .handover import Handover, Handovers, HandoverState
from .models import ActorKind, CaseState, Priority, Triage

MOST_DAYS = 90


class Took(BaseModel):
    """How long something took, of the ones it has happened to."""

    count: int = 0
    median_s: float | None = None
    longest_s: float | None = None


class AlarmsHandled(BaseModel):
    """What became of the cases an alert opened that a person has to accept. Each is one of accepted, declined, merged, passed and
    waiting."""

    opened: int = 0
    accepted: Took = Field(default_factory=Took, description="From opening to accepting")
    declined: int = 0
    merged: int = 0
    passed: int = Field(0, description="Ended before anyone accepted it, such as when its alarm cleared")
    waiting: int = Field(0, description="Open, and not accepted yet")


class Rung(BaseModel):
    person: str
    rings: int


class PagesAnswered(BaseModel):
    rings: int = Field(0, description="Times a page went out with a sound; one can be about several cases")
    busiest: Rung | None = Field(None, description="Who was rung most")
    asked: int = Field(0, description="Pages that asked for an answer, one for each case or event")
    answered: Took = Field(default_factory=Took, description="From the first ring to a person answering")
    passed: int = Field(0, description="Over before anyone answered, such as when the alarm cleared")
    waiting: int = Field(0, description="Unanswered, and still going")
    unrouted: int = Field(0, description="Reached nobody, because nobody held the role")


class HandoversMade(BaseModel):
    """Shifts handed over. Handing one step to somebody isn't counted."""

    offered: int = 0
    accepted: Took = Field(default_factory=Took, description="From offering to accepting")
    written: int = Field(0, description="Those with a note that a person wrote, not only the list Dispatch drafts")
    late: int = Field(0, description="Not answered in time")


class Measures(BaseModel):
    site: str
    days: int
    since: datetime
    until: datetime
    cases: int = Field(description="Every case opened, whatever opened it")
    alarms: AlarmsHandled
    by_priority: dict[Priority, AlarmsHandled] = Field(description="The same for each priority that had one, by the priority now")
    decided: Took = Field(description="From a case opening to its first decision")
    undecided: int = Field(description="Cases that ended and still wait for somebody to say what they decided")
    steps: int = Field(description="Steps with a time they were due by")
    steps_late: int = Field(description="Those that ran past it")
    pages: PagesAnswered
    handovers: HandoversMade


def took(spans: Iterable[tuple[Any, Any]]) -> Took:
    s = [max(0.0, (e - b).total_seconds()) for a, z in spans if (b := parse_time(a)) and (e := parse_time(z))]
    return Took(count=len(s), median_s=median(s), longest_s=max(s)) if s else Took()


def _handled(rows: list[dict[str, Any]]) -> AlarmsHandled:
    def n(triage: Triage) -> int:
        return sum(r["triage"] == triage.value for r in rows)

    waiting = sum(r["triage"] == Triage.PENDING.value and r["state"] == CaseState.OPEN.value for r in rows)
    return AlarmsHandled(
        opened=len(rows),
        accepted=took((r["opened"], r["accepted"]) for r in rows if r["triage"] == Triage.ACCEPTED.value),
        declined=n(Triage.DECLINED),
        merged=n(Triage.MERGED),
        passed=n(Triage.PENDING) - waiting,
        waiting=waiting,
    )


def _pages(db: Database, since: str) -> PagesAnswered:
    rings, heard = 0, dict[str, int]()
    for r in db.query("SELECT data FROM dispatch_events WHERE kind = 'work.page.requested' AND at >= ?", (since,)):
        said = loads(r["data"])
        if not said.get("quiet"):
            rings += 1
            for person in said.get("to") or []:
                heard[person] = heard.get(person, 0) + 1
    rows = db.query(  # one that was only told asks for no answer
        "SELECT state, sent, settled, by FROM dispatch_pages WHERE created >= ? AND "
        "((sent IS NOT NULL AND state != 'told') OR state = 'unrouted')",
        (since,),
    )
    asked = [r for r in rows if r["state"] != "unrouted"]
    answered = [r for r in asked if r["state"] == "answered" and ActorKind.of(r["by"] or "service:") is ActorKind.PERSON]
    waiting = sum(r["state"] in ("sent", "waiting") for r in asked)
    top = min(heard, key=lambda p: (-heard[p], p), default=None)
    return PagesAnswered(
        rings=rings,
        busiest=Rung(person=top, rings=heard[top]) if top else None,
        asked=len(asked),
        answered=took((r["sent"], r["settled"]) for r in answered),
        passed=len(asked) - len(answered) - waiting,
        waiting=waiting,
        unrouted=len(rows) - len(asked),
    )


def _handovers(made: list[Handover]) -> HandoversMade:
    return HandoversMade(
        offered=len(made),
        accepted=took((h.offered, h.settled) for h in made if h.state is HandoverState.ACCEPTED),
        written=sum(h.written for h in made),
        late=sum(h.escalated for h in made),
    )


def measure(db: Database, handovers: Handovers, site: str, days: int, at: datetime | None = None) -> Measures:
    """The last ``days``: what opened, was sent or was offered in them, and what became of it by now."""
    until = at or now()
    start = until - timedelta(days=days)
    since = str(iso(start))
    cases = db.query(
        "SELECT state, priority, triage, opened, accepted, decision_owed_by FROM dispatch_cases WHERE opened >= ?", (since,)
    )
    alarms = [r for r in cases if r["triage"]]
    decided = db.query(
        "SELECT c.opened AS opened, MIN(d.at) AS at FROM dispatch_decisions d JOIN dispatch_cases c ON c.id = d.case_id "
        "WHERE c.opened >= ? GROUP BY c.id, c.opened",
        (since,),
    )
    steps = db.query(
        "SELECT due, escalated FROM dispatch_tasks WHERE created >= ? AND (due IS NOT NULL OR escalated = 1)", (since,)
    )
    return Measures(
        site=site,
        days=days,
        since=start,
        until=until,
        cases=len(cases),
        alarms=_handled(alarms),
        by_priority={
            p: _handled(of)
            for p in sorted(Priority, key=lambda p: p.rank)
            if (of := [r for r in alarms if r["priority"] == p.value])
        },
        decided=took((r["opened"], r["at"]) for r in decided),
        undecided=sum(r["decision_owed_by"] is not None for r in cases),
        steps=len(steps),
        steps_late=sum(bool(r["escalated"]) for r in steps),
        pages=_pages(db, since),
        handovers=_handovers(handovers.shifts(start)),
    )
