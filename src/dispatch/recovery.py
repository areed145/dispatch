"""A case isn't over until what it took down is back (areed145/relay#578).

An alarm that clears says that its own cause is over: a pad has its power again, and its wells are still shut. With ``back_for``
on its trigger, a case stays open until everything it took down has been back for that long. Sigint says what is down
(:mod:`dispatch.sigint`), of what the case is about, what Lattice says that reaches, and what its alarms are about.

- When the last alarm clears, or the last step is done, the case waits instead of closing. It closes by itself.
- An alarm about something the case waits for joins it.
- A person can close it sooner, and says why (``close_anyway``).
- When nobody has a step of it any more and something is still missing after ``back_within``, a step opens to see why.
- While Sigint can't say, the case waits: not knowing isn't the same as being back.

Something that was down before the trouble isn't waited for, and nor is something that no limit watches.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from .db import dumps, iso, loads, now, parse_time
from .errors import WorkError
from .models import ActorKind, Case, CaseState, Step
from .settings import parse_duration
from .sigint import Seen, SigintDown
from .triggers import Group, RuleTrigger

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.recovery")

STEP = "not-back"
LONG = 500  # characters in a reason
SHOWN = 3  # names in a sentence
LASTED = timedelta(minutes=10)  # that Sigint can't say, before Dispatch isn't healthy
DDL = """
CREATE TABLE IF NOT EXISTS dispatch_recovery (
  case_id TEXT PRIMARY KEY,
  things  TEXT NOT NULL DEFAULT '{}',
  others  INTEGER NOT NULL DEFAULT 1,
  checked TEXT,
  steady  TEXT,
  trouble TEXT,
  waits   TEXT,
  since   TEXT,
  asked   TEXT
)
"""
# things: what was down since the case opened: {id: {name, state, since, back}}, with back None while it still is.
# others: whether Sigint watches anything besides what the alarms are about. waits: what closes the case once all are back.


class NotBack(BaseModel):
    """Something that isn't as it was before."""

    id: str
    name: str | None = None
    state: str  # down, or silent when nothing is heard from it
    since: datetime


class Recovery(BaseModel):
    """How far what a case took down is back."""

    of: int  # how many things went down
    back: int
    missing: list[NotBack]
    waiting: bool  # its alarm cleared or its steps are done, and it is open only for this
    closes: datetime | None = None  # when it closes by itself, if nothing goes down again
    back_for_s: float
    checked: datetime | None = None
    trouble: str | None = None  # why Sigint can't say now


def names(missing: list[NotBack]) -> str:
    some = ", ".join(m.name or m.id for m in missing[:SHOWN])
    return some + (f" and {len(missing) - SHOWN} more" if len(missing) > SHOWN else "")


class Recoveries:
    def __init__(self, svc: DispatchService) -> None:
        self.svc = svc
        self.db = svc.db
        self.db.script(DDL)
        self._said: str | None = None
        self._down: datetime | None = None  # since when Sigint can't say
        self._slow: set[str] = set()  # the cases that it didn't answer about in time, which are asked about last

    # -- which cases ---------------------------------------------------------------------------------------------
    def _trigger(self, case: Case) -> RuleTrigger | None:
        """The trigger that opened a case, if its cases wait."""
        name = (case.data.get("_source") or {}).get("trigger")
        found = next((t for t in self.svc.triggers if t.name == name), None) if name else None
        waits = isinstance(found, RuleTrigger) and found.cfg.back_for and self.svc.sigint.configured
        return found if waits and isinstance(found, RuleTrigger) else None

    def _back_for(self, case: Case) -> timedelta | None:
        t = self._trigger(case)
        return parse_duration(t.cfg.back_for) if t and t.cfg.back_for else None

    def _row(self, case_id: str) -> dict[str, Any] | None:
        r = self.db.one("SELECT * FROM dispatch_recovery WHERE case_id = ?", (case_id,))
        return r and r | {"things": loads(r["things"]), "waits": loads(r["waits"]) if r["waits"] else None}

    def _begin(self, case_id: str) -> dict[str, Any]:
        self.db.execute("INSERT INTO dispatch_recovery (case_id) VALUES (?) ON CONFLICT (case_id) DO NOTHING", (case_id,))
        row = self._row(case_id)
        assert row is not None
        return row

    def _about(self, case: Case) -> list[str]:
        """What the case itself and its alarms are about."""
        return list(dict.fromkeys([*case.entities, *(e for a in self.svc.alerts_of(case) for e in a["entities"])]))

    def _reached(self, case: Case) -> list[str]:
        """All that the trouble may have taken down, with what the cases that were merged into this one reach."""
        merged = self.db.query("SELECT data FROM dispatch_cases WHERE triage = 'merged' AND data LIKE ?", (f'%"{case.id}"%',))
        kept = [case.data, *(d for r in merged if (d := loads(r["data"])).get("_merged_into") == case.id)]
        return list(dict.fromkeys([*self._about(case), *(x["id"] for d in kept for x in d.get("_impact") or [])]))

    @staticmethod
    def _began(case: Case) -> datetime:
        return min(case.opened, parse_time((case.data.get("_source") or {}).get("time")) or case.opened)

    # -- what is said about a case ---------------------------------------------------------------------------------
    @staticmethod
    def _missing(row: dict[str, Any] | None) -> list[NotBack]:
        things = (row or {}).get("things") or {}
        return [NotBack(id=i, **{k: x[k] for k in ("name", "state", "since")}) for i, x in things.items() if not x["back"]]

    def of(self, case: Case) -> Recovery | None:
        """None for a case that waits for nothing."""
        if case.state is not CaseState.OPEN or (back_for := self._back_for(case)) is None:
            return None
        row = self._row(case.id) or {"things": {}, "waits": None, "checked": None, "trouble": None}
        missing = self._missing(row)
        waiting = row["waits"] is not None and self._may_close(case, row)
        return Recovery(
            of=len(row["things"]),
            back=len(row["things"]) - len(missing),
            missing=missing,
            waiting=waiting,
            closes=self._closes(row, back_for)
            if waiting and not missing and not row["trouble"] and not self._news(case, row)
            else None,
            back_for_s=back_for.total_seconds(),
            checked=parse_time(row["checked"]),
            trouble=row["trouble"],
        )

    @staticmethod
    def _closes(row: dict[str, Any], back_for: timedelta) -> datetime | None:
        since, steady = parse_time(row["since"]), parse_time(row["steady"])
        return max(since, steady) + back_for if since and steady else None

    def quiet(self, case: Case) -> bool:
        """Whether a case is open only to see that everything stays back, so that nobody needs to be paged about it. Not when an
        alarm of it is on, or when Sigint hasn't said how things are: then nobody knows that they are well."""
        row = self._row(case.id)
        if not row or not row["waits"] or not row["checked"] or row["trouble"] or self._missing(row):
            return False
        on = "open" in (case.data.get("_alerts") or {}).values()
        return not on and self._trigger(case) is not None and self._may_close(case, row)

    def wrong(self) -> list[str]:
        """What keeps cases waiting, once that has lasted."""
        if self._down is None or now() - self._down < LASTED:
            return []
        return [f"can't tell whether things are back, so cases that wait for them stay open: {self._said}"]

    def waits_for(self, group: Group) -> Case | None:
        """The open case of a trigger that waits for something an alert of it is about. A thing that has been back for less
        than ``back_for`` still counts: its alarm can be told minutes after it began, and it can go down again."""
        for r in self.db.query("SELECT case_id, things FROM dispatch_recovery ORDER BY case_id DESC"):
            if not (its := [x for e, x in loads(r["things"]).items() if e in group.about]):
                continue
            case = self.svc.case(r["case_id"])
            mine, back_for = self._trigger(case), self._back_for(case)
            if case.state is not CaseState.OPEN or mine is None or back_for is None or mine.name != group.trigger:
                continue
            if any(not x["back"] or now() - datetime.fromisoformat(x["back"]) < back_for for x in its):
                return case if self.svc.shelf.due_in(case.id) is None else None  # as for a knock-on
        return None

    # -- waiting instead of closing --------------------------------------------------------------------------------
    def _wait(self, case: Case, how: dict[str, Any]) -> None:
        self._begin(case.id)
        how = how | {"known": self._on(case)}  # alarms that go on, as whoever did the last step knew
        self.db.execute(
            "UPDATE dispatch_recovery SET waits = ?, since = ?, asked = NULL WHERE case_id = ?", (dumps(how), iso(now()), case.id)
        )

    def cleared(self, case: Case, name: str, data: dict[str, Any], actor: str) -> bool:
        """The last alarm of a case cleared, and that would close it. True when it waits instead. It doesn't when Sigint
        watches nothing but what its alarms are about: that they cleared is all there is to know."""
        if self._back_for(case) is None:
            return False
        row = self._row(case.id)
        if row and row["checked"] and not row["others"] and not self._missing(row):
            return False
        self._wait(case, {"message": name, "data": data, "actor": actor})
        return True

    def done(self, case: Case, outcome: str, actor: str) -> bool:
        """The last step of a case is done. True when it waits instead of closing: something isn't back, nobody knows yet, or its
        alarm cleared only a moment ago."""
        if self._back_for(case) is None:
            return False
        row = self._row(case.id)
        known = row is not None and row["checked"] and not row["trouble"]
        if row and known and not self._missing(row) and not (row["waits"] and self._may_close(case, row)):
            return False
        self._wait(case, {"close": outcome, "actor": actor})
        return True

    def anyway(self, case: Case, why: str | None, by: str) -> dict[str, Any] | None:
        """What is kept of closing a case with something missing. A refusal when nobody said why."""
        missing = self._missing(self._row(case.id)) if self._back_for(case) is not None else []
        if why is None and not missing:
            return None
        if why is not None and ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError(f"that a case closes before everything is back is a person's to say, and {by} isn't one")
        if why is not None and not (why := why.strip()):
            raise WorkError("say why the case closes though something isn't back")
        if why is None:
            raise WorkError(
                f"{names(missing)} {'is' if len(missing) == 1 else 'are'}n't back yet. The case closes by itself once "
                f"{'it is' if len(missing) == 1 else 'they are'}. To close it now, say why (close_anyway)"
            )
        if len(why) > LONG:
            raise WorkError(f"a reason is at most {LONG} characters")
        return {"by": by, "reason": why, "missing": [m.model_dump(mode="json") for m in missing]} if missing else None

    def put_off(self, case_id: str) -> None:
        """Its repair was put off, so a person has it: it doesn't close by itself when that is over."""
        self.db.execute("UPDATE dispatch_recovery SET waits = NULL WHERE case_id = ?", (case_id,))

    def closed(self, case_id: str) -> None:
        self.db.execute("DELETE FROM dispatch_recovery WHERE case_id = ?", (case_id,))

    # -- asking Sigint ---------------------------------------------------------------------------------------------
    async def look(self, at: datetime | None = None) -> int:
        """Ask how things are for every open case that will wait for them, and close those that are over; how many."""
        if not self.svc.sigint.configured or not any(isinstance(t, RuleTrigger) and t.cfg.back_for for t in self.svc.triggers):
            return 0
        over, late = 0, None
        ids = [r["id"] for r in self.db.query("SELECT id FROM dispatch_cases WHERE state = 'open' ORDER BY opened")]
        for case in map(self.svc.case, sorted(ids, key=lambda i: i in self._slow)):
            if self._trigger(case) is None:
                continue
            try:
                if late:  # nor would it answer about the others, and what they looked like before doesn't count
                    raise SigintDown(late)
                seen, trouble = await self.svc.sigint.recovery(self._reached(case), self._began(case)), None
                self._said = self._down = None
                self._slow.discard(case.id)
            except SigintDown as e:
                self._down = self._down or now()
                seen, trouble = [], str(e)
                if self._said != trouble:
                    log.warning("can't tell whether things are back, asking again: %s", trouble)
                self._said = trouble
            try:
                over += self._judge(case.id, seen, trouble, at or now())
            except Exception:
                log.exception("case %s couldn't be judged by what is back", case.id)
            if trouble and not late and "did not answer" in trouble:
                late = trouble
                self._slow.add(case.id)
        self._slow &= set(ids)
        if over:
            self.svc.page()
        return over

    def _judge(self, case_id: str, seen: list[Seen], trouble: str | None, at: datetime) -> bool:
        """Keep what Sigint said, and close the case if all has been back for long enough. True when it closed."""
        with self.db.transaction():
            case = self.svc.case(case_id)
            if case.state is not CaseState.OPEN or (back_for := self._back_for(case)) is None:  # it ended while Sigint was asked
                return False
            row = self._begin(case.id)
            if trouble:
                self.db.execute("UPDATE dispatch_recovery SET trouble = ?, steady = NULL WHERE case_id = ?", (trouble, case.id))
                if trouble != row["trouble"]:
                    self.svc.touch(case.id)
                if row["waits"] and self._may_close(case, row):
                    self._ask_why(case, row, at)
                return False
            things = self._now(row["things"], seen, at)
            looked = parse_time(row["checked"])
            steady = row["steady"] if looked and at - looked <= 2 * back_for else None  # nobody looked in between
            steady = None if any(not x["back"] for x in things.values()) else steady or iso(at)
            # once there were others there are, though their own alarms joined the case since
            others = int(bool({x.entity for x in seen} - set(self._about(case)) or row["checked"] and row["others"]))
            self.db.execute(
                "UPDATE dispatch_recovery SET things = ?, others = ?, checked = ?, steady = ?, trouble = NULL WHERE case_id = ?",
                (dumps(things), others, iso(at), steady, case.id),
            )
            if (things, steady, None) != (row["things"], row["steady"], row["trouble"]):
                self.svc.touch(case.id)  # a hub has a copy of the case, and hears of this
            row |= {"things": things, "steady": steady}
            if row["waits"] and (known := [m for m in row["waits"]["known"] if m in self._on(case)]) != row["waits"]["known"]:
                row["waits"] |= {"known": known}  # one that cleared is news when it goes off again
                self.db.execute("UPDATE dispatch_recovery SET waits = ? WHERE case_id = ?", (dumps(row["waits"]), case.id))
            if not row["waits"] or not self._may_close(case, row):
                return False
            if steady is None or self._news(case, row):
                self._ask_why(case, row, at)
                return False
            closes = self._closes(row, back_for) if others else at  # that its alarms cleared is all there is to know
            if closes is None or closes > at:
                return False
            how = row["waits"]
            if "close" in how:
                self.svc.end_recovered(case, how["close"], how["actor"])
            else:
                self.svc.send_message(case, how["message"], how["data"], how["actor"])
            return self.svc.case(case.id).state is not CaseState.OPEN

    @staticmethod
    def _now(things: dict[str, Any], seen: list[Seen], at: datetime) -> dict[str, Any]:
        out = dict(things)
        for x in seen:
            had = out.get(x.entity)
            if x.missing:
                since = had["since"] if had and not had["back"] else iso(at)
                out[x.entity] = {"name": x.name, "state": x.state, "since": since, "back": None}
            elif had and not had["back"]:
                out[x.entity] = had | {"back": iso(at)}
        said = {x.entity for x in seen}
        for i, had in out.items():  # nothing watches it any more, as when it was retired or is worked on
            if i not in said and not had["back"]:
                out[i] = had | {"back": iso(at)}
        return out

    def _may_close(self, case: Case, row: dict[str, Any]) -> bool:
        """Whether the case would still close by itself: a person or another alarm can have kept it open since."""
        if row["waits"] and "close" in row["waits"]:
            return True
        return "open" not in (case.data.get("_alerts") or {}).values() and not self.svc.kept_open(case)

    def _news(self, case: Case, row: dict[str, Any]) -> bool:
        """Whether an alarm that went off while the case waits is still on. The case doesn't close over it, though its steps are
        done: whoever did them hadn't heard of it."""
        return bool(row["waits"]) and any(m not in row["waits"]["known"] for m in self._on(case))

    @staticmethod
    def _on(case: Case) -> list[str]:
        return [m for m, state in (case.data.get("_alerts") or {}).items() if state == "open"]

    def _ask_why(self, case: Case, row: dict[str, Any], at: datetime) -> None:
        """Open a step once a case has waited too long with nobody on it."""
        t = self._trigger(case)
        since = parse_time(row["asked"]) or parse_time(row["since"])
        if t is None or t.cfg.back_within is None or since is None or at < since + parse_duration(t.cfg.back_within):
            return
        if self.svc.has_open_step(case):
            return
        self.db.execute("UPDATE dispatch_recovery SET asked = ? WHERE case_id = ?", (iso(at), case.id))
        missing = self._missing(row)
        title = "See whether things are back: Sigint can't say"
        if self._news(case, row):
            title = "See why an alarm of it is still on"
        if missing:
            title = f"See why {names(missing)} {'is' if len(missing) == 1 else 'are'}n't back"
        self.svc.open_named(case, Step(name=STEP, title=title, role=self.svc.last_queue(case)), "service:dispatch")
