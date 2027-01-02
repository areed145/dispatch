"""What Dispatch says about one thing, as the cards that every piece offers in one shape (Relay's docs/reference/cards.md): the
cases that are open about it or about what is in it, and the ones before. Whoever shows them, such as Conn, needs to know nothing
about Dispatch."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from .db import loads
from .models import Case, CaseState, Priority, Triage

if TYPE_CHECKING:
    from .service import DispatchService

MOST = 50  # rows in one card
OPEN = 1000  # open cases looked at for one about something in the thing
Row = dict[str, Any]
Cases = Callable[..., list[Case]]  # the caller's: some see only those of one project or exercise


def _card(card: str, title: str, rank: str, rows: list[Row]) -> list[Row]:
    """The card, or none when it has nothing to say."""
    full = [{k: v for k, v in r.items() if v is not None} for r in rows]
    return [{"id": card, "title": title, "rank": rank, "rows": full[:MOST], "total": len(full)}] if full else []


def _about(svc: DispatchService, cases: list[Case]) -> dict[str, set[str]]:
    """What each case is about: its own things, and those of the alerts it holds."""
    out = {c.id: set(c.entities) for c in cases}
    ids = list(out)
    for i in range(0, len(ids), 500):
        some = ids[i : i + 500]
        sql = f"SELECT case_id, entities FROM dispatch_alerts WHERE case_id IN ({', '.join('?' * len(some))})"
        for r in svc.db.query(sql, some):
            out[r["case_id"]] |= set(loads(r["entities"]))
    return out


def _open(c: Case) -> Row:
    who = c.data.get("assignee")
    if c.triage is Triage.PENDING:
        stands = "nobody has answered it"
    elif c.aside:
        stands = f"{'put off' if c.aside.kind == 'deferred' else 'shelved'} by {c.aside.by}"
    else:
        stands = f"{who} has it" if who else "nobody has it"
    loud = c.aside is None and c.priority in (Priority.URGENT, Priority.HIGH)
    return _row(c) | {"note": f"{c.priority.value}, {stands}", "tone": "bad" if loud else "warning"}


def _row(c: Case) -> Row:
    label = "Exercise" if c.exercise else None
    return {"text": c.title, "label": label, "at": c.opened.isoformat(), "to": {"kind": "case", "id": c.id}}


def _past(svc: DispatchService, entity: str, cases: list[Case]) -> list[Row]:
    """The ones that ended, each with what was decided on it, or else how it ended."""
    made = {d.case_id: d.decided for d in reversed(svc.decisions.find(entity=entity, limit=1000))}  # the last one on each
    return [_row(c) | {"note": made.get(c.id) or c.outcome or c.state.value} for c in cases]


def about(svc: DispatchService, cases: Cases, entity: str, inside: Iterable[str] = ()) -> list[Row]:
    """The cards about a thing. ``inside`` has the things in it, for the open cases about those."""
    within = set(inside) - {entity}
    every = cases(limit=OPEN, state=CaseState.OPEN)
    things = _about(svc, every)
    own = [c for c in every if entity in things[c.id]]
    parts = [c for c in every if entity not in things[c.id] and things[c.id] & within]
    ended = [c for c in cases(limit=OPEN, entity=entity) if c.state is not CaseState.OPEN]
    return [
        *_card("open", "Open cases", "act", [_open(c) for c in own]),
        *_card("open-inside", "Open cases about what is in it", "act", [_open(c) for c in parts]),
        *_card("past", "Past cases", "know", _past(svc, entity, ended)),
    ]
