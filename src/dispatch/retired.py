"""What cases are about that is gone for good (areed145/relay#381).

A person can retire a thing in Lattice, such as a sensor that was taken down, and a source can stop having it. Lattice says so
on Relay (``lattice.<site>.entity.retired``, one for the thing and one for each of its parts), and when one is back
(``.minted``, with ``returned``). Dispatch remembers which, so that a case about it says so, with who retired it and why, and puts
it in the history of each open one. It keeps the last word on each thing, since Relay may deliver an older one after it.

Nothing is closed for it: the thing may have been retired by mistake, and what is left to do is for whoever has the case to
say. That includes a case that otherwise ends when its alarm does, since Sigint ends the alerts of what it no longer watches.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field
from relay import Envelope

from .bus import caused_by
from .db import dumps, iso

if TYPE_CHECKING:
    from .models import Case
    from .service import DispatchService

log = logging.getLogger("dispatch.retired")

PATTERN = "lattice.*.entity.*"  # all kinds by one consumer
CONSUMER = "dispatch-retired"
RETIRED = "retired"  # what a note on a case says, and why Sigint says it closed an alert

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_retired (
  id    TEXT PRIMARY KEY,
  state TEXT NOT NULL,
  joins TEXT,
  name  TEXT,
  kind  TEXT,
  by    TEXT,
  why   TEXT,
  at    TEXT NOT NULL,
  seq   INTEGER NOT NULL
)
"""
SAYS = {"lattice.entity.retired": RETIRED, "lattice.entity.minted": "returned", "lattice.entity.merged": "merged"}


class Retired(BaseModel):
    """A thing that Lattice no longer has."""

    id: str
    name: str | None = None
    kind: str | None = Field(None, description="What Lattice says it was, such as a device")
    by: str | None = Field(None, description="The person who retired it. None when its sources stopped having it")
    why: str | None = Field(None, description="The reason they gave")
    at: datetime


class RetiredThings:
    def __init__(self, svc: DispatchService) -> None:
        self.svc, self.db = svc, svc.db
        self.db.script(DDL)

    def among(self, entities: list[str]) -> list[Retired]:
        """Which of these things are gone, the first to go first. One that was merged into another is that one now."""
        gone: dict[str, Retired] = {}
        ids, seen = list(dict.fromkeys(entities)), set[str]()
        while ids:
            seen.update(ids)
            rows = [r for i in range(0, len(ids), 500) for r in self._rows("id", ids[i : i + 500])]
            gone |= {r["id"]: Retired.model_validate(r) for r in rows if r["state"] == RETIRED}
            ids = list(dict.fromkeys(r["joins"] for r in rows if r["state"] == "merged" and r["joins"] not in seen))
        return sorted(gone.values(), key=lambda r: (r.at, r.id))

    def _rows(self, column: str, ids: list[str]) -> list[dict[str, Any]]:
        return self.db.query(f"SELECT * FROM dispatch_retired WHERE {column} IN ({', '.join('?' * len(ids))})", ids)

    async def heard(self, env: Envelope) -> None:
        data = env.data if isinstance(env.data, dict) else {}
        entity, state, into = str(data.get("id") or ""), SAYS.get(env.kind), str(data.get("into") or "") or None
        if not entity or not state or (state == "returned" and not data.get("returned")) or (state == "merged" and not into):
            return
        at = env.time.replace(microsecond=env.time.microsecond // 1000 * 1000)  # as precise as what is kept
        cause, seq = data.get("cause") or {}, int(data.get("seq") or 0)
        by = str(cause.get("by") or "") or None
        why = str(cause.get("why") or "") or None
        with caused_by(env.id), self.db.transaction():
            had = next(iter(self._rows("id", [entity])), None)
            if had and (datetime.fromisoformat(had["at"]), had["seq"]) >= (at, seq):
                return  # heard before, or something later was: Relay delivers one that failed again after those behind it
            self.db.execute("DELETE FROM dispatch_retired WHERE id = ?", (entity,))
            self.db.execute(
                "INSERT INTO dispatch_retired (id, state, joins, name, kind, by, why, at, seq) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (entity, state, into, data.get("name"), data.get("kind"), by, why, iso(env.time), seq),
            )
            if (had is not None and had["state"] == RETIRED) == (state == RETIRED):
                return  # it was gone already, or it was never known to be
            message = RETIRED if state == RETIRED else "returned"  # as itself, or as what it was merged into
            note = {"entity": entity, "name": data.get("name"), "by": by, "reason": why}
            cases = {c.id: c for x in self._once(entity) for c in self._open_about(x)}
            for case in cases.values():
                self.svc.note_on(case, message, {k: v for k, v in note.items() if v}, actor=by or f"service:{env.source.service}")
                log.info("case %s is about %s, which Lattice says is %s", case.id, data.get("name") or entity, message)

    def _once(self, entity: str) -> list[str]:
        """A thing's id, and those that were merged into it: a case keeps the id it was opened with."""
        ids, new = [entity], [entity]
        while new:
            new = [r["id"] for r in self._rows("joins", new) if r["state"] == "merged" and r["id"] not in ids]
            ids += new
        return ids

    def _open_about(self, entity: str) -> list[Case]:
        like = f"%{dumps(entity)}%"
        rows = self.db.query(
            "SELECT id FROM dispatch_cases WHERE state = 'open' AND "
            "(entities LIKE ? OR id IN (SELECT case_id FROM dispatch_alerts WHERE entities LIKE ?)) ORDER BY opened",
            (like, like),
        )
        return [self.svc.case(r["id"]) for r in rows]
