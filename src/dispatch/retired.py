"""What cases are about that is gone for good (areed145/relay#381).

A person can retire a thing in Lattice, such as a sensor that was taken down, and a source can stop having it. Lattice says so
on Relay (``lattice.<site>.entity.retired``, one for the thing and one for each of its parts), and when one is back
(``.minted``, with ``returned``). Dispatch remembers which, so that a case about it says so, with who retired it and why, and puts
it in the history of each open one.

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

PATTERN = "lattice.*.entity.*"  # both kinds by one consumer, so that they are heard in the order they were said
CONSUMER = "dispatch-retired"
RETIRED = "retired"  # what a note on a case says, and why Sigint says it closed an alert

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_retired (
  id   TEXT PRIMARY KEY,
  name TEXT,
  kind TEXT,
  by   TEXT,
  why  TEXT,
  at   TEXT NOT NULL
)
"""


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
        """Which of these things are gone, the first to go first."""
        ids = list(dict.fromkeys(entities))
        rows: list[dict[str, Any]] = []
        for i in range(0, len(ids), 500):
            some = ids[i : i + 500]
            rows += self.db.query(f"SELECT * FROM dispatch_retired WHERE id IN ({', '.join('?' * len(some))})", some)
        return sorted((Retired.model_validate(r) for r in rows), key=lambda r: (r.at, r.id))

    async def heard(self, env: Envelope) -> None:
        data = env.data if isinstance(env.data, dict) else {}
        entity = str(data.get("id") or "")
        if not entity:
            return
        if env.kind == "lattice.entity.minted" and data.get("returned"):
            message = "returned"
        elif env.kind == "lattice.entity.retired":
            message = RETIRED
        else:
            return
        cause = data.get("cause") or {}
        by = str(cause.get("by") or "") or None
        why = str(cause.get("why") or "") or None
        said = {"entity": entity, "name": data.get("name"), "by": by, "reason": why}
        with caused_by(env.id), self.db.transaction():
            had = self.db.execute("DELETE FROM dispatch_retired WHERE id = ?", (entity,))
            if message == RETIRED:
                self.db.execute(
                    "INSERT INTO dispatch_retired (id, name, kind, by, why, at) VALUES (?, ?, ?, ?, ?, ?)",
                    (entity, data.get("name"), data.get("kind"), by, why, iso(env.time)),
                )
            if bool(had) == (message == RETIRED):  # said before, or it was never known to be gone
                return
            for case in self._open_about(entity):
                self.svc.note_on(case, message, {k: v for k, v in said.items() if v}, actor=by or f"service:{env.source.service}")
                log.info("case %s is about %s, which Lattice says is %s", case.id, data.get("name") or entity, message)

    def _open_about(self, entity: str) -> list[Case]:
        like = f"%{dumps(entity)}%"
        rows = self.db.query(
            "SELECT id FROM dispatch_cases WHERE state = 'open' AND "
            "(entities LIKE ? OR id IN (SELECT case_id FROM dispatch_alerts WHERE entities LIKE ?)) ORDER BY opened",
            (like, like),
        )
        return [self.svc.case(r["id"]) for r in rows]
