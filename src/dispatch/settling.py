"""Knock-ons of a failure that is just over: each waits a while before it opens a case (areed145/relay#542).

A unit trips, and the wells it feeds go low, some of them many minutes later. By then the unit may run again and its case may
have closed, so such an alarm finds no case to join and opens its own, with a page for something that is already getting
better. With ``settle`` on a trigger that has ``group_by``, it waits instead, until that long after the root's case closed:

- when it clears in that time, nothing opens;
- when the root fails again, it joins the root's new case;
- when it is still on at the end, it opens a case as if it had just come in.

It is kept here, so a restart doesn't lose it. Off unless a trigger asks, since a page that waits is a page that comes later.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from relay import Envelope

from .db import iso, now
from .triggers import RuleTrigger, lookup

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.settling")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_settling (
  source  TEXT NOT NULL,
  member  TEXT NOT NULL,
  until   TEXT NOT NULL,
  giving  INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL,
  PRIMARY KEY (source, member)
)
"""


class Settling:
    def __init__(self, svc: DispatchService) -> None:
        self.svc = svc
        self.db = svc.db
        self.db.script(DDL)
        self._giving = asyncio.Lock()

    def keep(self, source: str, member: str, until: datetime, env: Envelope) -> None:
        """An alert waits until then. The same one again waits no longer than it did."""
        self.db.execute(
            "INSERT INTO dispatch_settling (source, member, until, message) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (source, member) DO UPDATE SET message = excluded.message",
            (source, member, iso(until), env.model_dump_json()),
        )
        log.info("%s of %s is a knock-on of what is just over: it waits until %s", member, source, iso(until))

    def cleared(self, source: str, member: str) -> bool:
        """An alert cleared. True when it was waiting, so nothing opens for it. One that is just being given back isn't: its case
        is about to open, and needs this close."""
        return bool(
            self.db.execute("DELETE FROM dispatch_settling WHERE source = ? AND member = ? AND giving = 0", (source, member))
        )

    def on(self, alarms: list[str], site: str) -> list[tuple[str, str]]:
        """Those of some alarms that are on at a site while they wait, each with what it is."""
        records = {t.name: t.cfg.record for t in self.svc.triggers if isinstance(t, RuleTrigger)}
        rows = self.db.query("SELECT source, message FROM dispatch_settling")
        envs = [(r["source"], Envelope.model_validate_json(r["message"])) for r in rows]
        found = [(lookup(env, records.get(source, "data.record")), env) for source, env in envs if env.source.site == site]
        return [(a, str(lookup(env, "data.summary") or lookup(env, "data.title") or a)) for a, env in found if a in alarms]

    async def give_back(self, at: datetime | None = None) -> int:
        """Handle every alert whose wait is over, or whose root has a case again; how many. One that fails is tried again with
        the next sweep."""
        due = iso(at or now())
        async with self._giving:
            given = 0
            for r in self.db.query("SELECT * FROM dispatch_settling ORDER BY until, member"):
                env = Envelope.model_validate_json(r["message"])
                if r["giving"] or r["until"] <= due or self.svc.has_a_case(r["source"], env):  # ``giving``: left so by a stop
                    given += await self._give(r, env)
            return given

    async def _give(self, r: dict[str, Any], env: Envelope) -> bool:
        mine = (r["source"], r["member"])
        if not self.db.execute("UPDATE dispatch_settling SET giving = 1 WHERE source = ? AND member = ?", mine):
            return False  # it cleared while the ones before it were given back
        try:
            await self.svc.hear_again(r["source"], env, settled=True)
        except Exception:
            log.exception("%s of %s couldn't open a case yet", r["member"], r["source"])
            self.db.execute("UPDATE dispatch_settling SET giving = 0 WHERE source = ? AND member = ?", mine)
            return False
        self.db.execute("DELETE FROM dispatch_settling WHERE source = ? AND member = ?", mine)
        return True
