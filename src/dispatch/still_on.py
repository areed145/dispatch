"""Alarms that are still on when their case is closed: each opens a case again after a while (#153).

A source says once that an alarm went off. When a person closes the case while it is still on, nothing more comes, however
long it lasts or however much worse it gets. So Dispatch keeps the event, and ``again`` after the close (set on the trigger):

- when the alarm cleared meanwhile, nothing opens;
- when it is in an open case again, that case has it;
- when it is still on, its trigger hears it as if it had just come in, and the case that opens says which one it was closed as.

A person who closes a case can say that it is meant to stay closed, and why. Then nobody hears of those alarms until they go
off again. An alarm under ``shelving.never`` can't be left alone that way. A case that is declined or merged was judged
already, so nothing waits for it.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from relay import Envelope

from .db import iso, loads, now, parse_time
from .errors import WorkError
from .models import ActorKind, Case, StillOn, StillOnAlarm
from .settings import parse_duration
from .triggers import RuleTrigger

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.still_on")

GIVING, OVER = 1, 2  # its case is opening just now; and it cleared while that was so
LONG = 500  # characters in a reason
DDL = """
CREATE TABLE IF NOT EXISTS dispatch_still_on (
  source  TEXT NOT NULL,
  member  TEXT NOT NULL,
  case_id TEXT NOT NULL,
  joined  TEXT NOT NULL,
  until   TEXT NOT NULL,
  giving  INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL,
  PRIMARY KEY (source, member)
);
CREATE INDEX IF NOT EXISTS dispatch_still_on_case ON dispatch_still_on (case_id)
"""


class StillOnAlarms:
    def __init__(self, svc: DispatchService) -> None:
        self.svc = svc
        self.db = svc.db
        self.db.script(DDL)
        self._giving = asyncio.Lock()

    # -- what closing a case leaves ------------------------------------------------------------------------------
    def _open(self, case: Case) -> list[dict[str, Any]]:
        """The alerts of a case that are still on, in the order they joined it."""
        states = case.data.get("_alerts") or {}
        if "open" not in states.values():
            return []
        rows = self.db.query("SELECT * FROM dispatch_alerts WHERE case_id = ? ORDER BY at, member", (case.id,))
        return [r for r in rows if states.get(r["member"]) == "open"]

    def _trigger(self, r: dict[str, Any]) -> RuleTrigger | None:
        """The trigger an alert came by, if it opens a case again for what is still on."""
        for t in self.svc.triggers:
            if isinstance(t, RuleTrigger) and (r["key"] or "").startswith(f"{t.name}:"):
                return t if t.cfg.again and t.cfg.close else None  # without a close nobody hears that it cleared
        return None

    def left(self, case: Case) -> StillOn | None:
        """What closing a case now would leave on, or None when nothing is."""
        if not (rows := self._open(case)):
            return None
        heard = [r for r in rows if self._heard(case, r)]  # one from before the event was kept may not be
        waits = [parse_duration(t.cfg.again) for r in heard if (t := self._trigger(r)) and t.cfg.again]
        if missing := self.svc.visits.asked_again(case.id):
            waits.append(missing)
        return StillOn(
            alarms=[StillOnAlarm(id=r["member"], title=r["title"], alarm=self.svc.shelf.name_of(r, case)) for r in rows],
            again_after_s=min(waits).total_seconds() if waits else None,
            may_stay_closed=not self._never(case, rows),
        )

    def _never(self, case: Case, rows: list[dict[str, Any]]) -> list[str]:
        if self.svc.visits.asked_again(case.id):  # somebody is still out there
            return [r["title"] for r in rows]
        return [r["title"] for r in rows if self.svc.shelf.name_of(r, case) in self.svc.cfg.shelving.never]

    def may_stay(self, case: Case, by: str, why: str) -> str:
        """The reason a case is to stay closed, or a refusal."""
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError(f"that a case stays closed while its alarm is on is a person's to say, and {by} isn't one")
        if not (why := why.strip()):
            raise WorkError("say why the case is to stay closed")
        if len(why) > LONG:
            raise WorkError(f"a reason is at most {LONG} characters")
        if never := self._never(case, self._open(case)):
            raise WorkError(f"{never[0]} is still on, and this site never leaves that alarm alone: close the case without it")
        return why

    # -- waiting ---------------------------------------------------------------------------------------------------
    def closed(self, case: Case, at: datetime) -> datetime | None:
        """A case ended with alarms on, in the caller's transaction. The first time one of them opens a case again."""
        first = None
        for r in self._open(case):
            if (t := self._trigger(r)) is None or t.cfg.again is None:
                continue
            if (env := self._heard(case, r)) is None:
                log.warning("%s is still on, and what it said wasn't kept: no case opens for it again", r["title"])
                continue
            until = at + parse_duration(t.cfg.again)
            self.db.execute(
                "INSERT INTO dispatch_still_on (source, member, case_id, joined, until, message) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (source, member) DO UPDATE SET case_id = excluded.case_id, joined = excluded.joined, "
                "until = excluded.until, giving = 0, message = excluded.message",
                (t.name, r["member"], case.id, r["at"], iso(until), env.model_dump_json()),
            )
            first = min(first or until, until)
        return first

    def forget(self, case: Case, only: set[str] | None = None) -> None:
        """A person judged a case's alarms that are on, or ``only`` some: nothing opens for them, whichever case it waits from."""
        for r in self._open(case):
            if (t := self._trigger(r)) and (only is None or r["member"] in only):
                self.db.execute("DELETE FROM dispatch_still_on WHERE source = ? AND member = ?", (t.name, r["member"]))

    @staticmethod
    def _heard(case: Case, r: dict[str, Any]) -> Envelope | None:
        """The event an alert came with. One from before it was kept is made again from what its case has."""
        if r["event"]:
            return Envelope.model_validate_json(r["event"])
        start = loads(r["start"]) if r["start"] else None
        if start is None and r["joined"] != "opened":
            return None
        data = start["data"] if start else case.data
        source = (start["source"] if start else case.data.get("_source")) or {}
        try:
            return Envelope.model_validate(
                {
                    "id": source["id"],
                    "kind": source["kind"],
                    "source": {"service": source["service"], "site": source["site"]},
                    "time": source["time"],
                    "sent": source.get("sent"),
                    "entities": loads(r["entities"]),
                    "correlation": case.correlation,
                    "data": {k: v for k, v in data.items() if not k.startswith("_") and k != "assignee"},
                }
            )
        except (KeyError, ValidationError):
            return None

    def opens_again(self, case_id: str) -> datetime | None:
        """When what a case left on opens one again, if it still is."""
        r = self.db.one("SELECT MIN(until) AS until FROM dispatch_still_on WHERE case_id = ?", (case_id,))
        return parse_time(r["until"]) if r else None

    def cleared(self, source: str, member: str) -> bool:
        """An alert cleared, so nothing opens for it. True when its case is opening just now, and needs this close."""
        mine = (source, member)
        self.db.execute("DELETE FROM dispatch_still_on WHERE source = ? AND member = ? AND giving = 0", mine)
        return bool(self.db.execute(f"UPDATE dispatch_still_on SET giving = {OVER} WHERE source = ? AND member = ?", mine))

    async def give_back(self, at: datetime | None = None) -> int:
        """Handle every alarm that is still on when its time is up; how many. One that fails is tried again with the next
        sweep."""
        due = iso(at or now())
        async with self._giving:
            rows = self.db.query(  # one that is ``giving`` was left so by a stop
                "SELECT * FROM dispatch_still_on WHERE giving != 0 OR until <= ? ORDER BY until, joined, member", (due,)
            )
            return sum([await self._give(r) for r in rows])

    async def _give(self, r: dict[str, Any]) -> bool:
        mine = (r["source"], r["member"])
        env = Envelope.model_validate_json(r["message"])
        trigger = next((t for t in self.svc.triggers if t.name == r["source"]), None)
        if not isinstance(trigger, RuleTrigger) or not trigger.takes(env, self.svc):
            return False  # turned off, or its site's setup is left out for now: it is heard once that is back
        key = trigger.key(env, env.kind)
        moot = r["giving"] == OVER or self.svc.has_open(key, r["member"])
        if not moot:
            if not self.db.execute(f"UPDATE dispatch_still_on SET giving = {GIVING} WHERE source = ? AND member = ?", mine):
                return False  # it cleared while the ones before it were given back
            try:
                await self.svc.hear_again(r["source"], env, r["case_id"], settled=True)
            except Exception:
                log.exception("%s of %s couldn't open a case again yet", r["member"], r["source"])
                if self.db.execute(f"DELETE FROM dispatch_still_on WHERE source = ? AND member = ? AND giving = {OVER}", mine):
                    self.svc.drop_held(key, r["member"])  # no case opens for its close to find
                else:
                    self.db.execute("UPDATE dispatch_still_on SET giving = 0 WHERE source = ? AND member = ?", mine)
                return False
        self.db.execute("DELETE FROM dispatch_still_on WHERE source = ? AND member = ?", mine)
        self.svc.touch(r["case_id"])
        return not moot
