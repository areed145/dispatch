"""Which alarms are on, whatever became of their cases (areed145/relay#671).

An option of a decision can be unsafe while an alarm is on, so Dispatch has to know that also when the alarm's case was closed,
when it is shelved, when it waits to settle, and when it only sends a quiet page or its trigger is turned off. A case can't
say all that, so each trigger's alarms are kept here from their open to their close, with the site they are about.

Not on: one that a person declined, until it goes off again. One whose trigger has no ``close``, or is gone, counts only
while it is in an open case, since nobody hears that it is over.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from relay import Envelope

from .db import iso, loads, now
from .models import Case, StepDecision, Unsafe
from .paging import site_of
from .triggers import RuleTrigger

if TYPE_CHECKING:
    from .service import DispatchService

WAITING = (
    "dispatch_shelved_alerts WHERE state IN ('open', 'giving')",
    "dispatch_settling WHERE 1 = 1",
    "dispatch_still_on WHERE 1 = 1",
)
ROWS = "FROM dispatch_standing WHERE source = ? AND member = ?"
DDL = """
CREATE TABLE IF NOT EXISTS dispatch_standing (
  source TEXT NOT NULL,
  member TEXT NOT NULL,
  alarm  TEXT NOT NULL,
  site   TEXT NOT NULL,
  title  TEXT NOT NULL,
  at     TEXT NOT NULL,
  PRIMARY KEY (source, member, alarm)
);
CREATE INDEX IF NOT EXISTS dispatch_standing_alarm ON dispatch_standing (alarm, site)
"""


class StandingAlarms:
    def __init__(self, svc: DispatchService) -> None:
        self.svc = svc
        self.db = svc.db
        self.db.script(DDL)

    def catch_up(self) -> None:
        """Once, on a database from before this was kept: the alarms that its open cases say are on, and those that wait on the
        shelf, to settle or for their case to open again."""
        if self.db.one("SELECT 1 AS x FROM dispatch_standing LIMIT 1"):
            return
        rows = self.db.query(
            "SELECT a.*, c.id AS cid FROM dispatch_alerts a JOIN dispatch_cases c ON c.id = a.case_id "
            "WHERE c.state = 'open' AND a.alarm IS NOT NULL ORDER BY a.at"
        )
        cases: dict[str, Case] = {}
        for r in rows:
            case = cases.get(r["cid"]) or cases.setdefault(r["cid"], self.svc.case(r["cid"]))
            source = next((t.name for t in self.svc.triggers if (r["key"] or "").startswith(f"{t.name}:")), None)
            if source and (case.data.get("_alerts") or {}).get(r["member"]) == "open":
                self._put(source, r["member"], r["alarm"], site_of(case), r["title"])
        triggers = {t.name: t for t in self.svc.triggers if isinstance(t, RuleTrigger)}
        for waits in WAITING:
            for r in self.db.query(f"SELECT source, message FROM {waits}"):
                if r["source"] in triggers:
                    triggers[r["source"]].stands(Envelope.model_validate_json(r["message"]), self.svc)

    def tidy(self) -> None:
        """The triggers changed. An alarm that nobody would say is over any more counts while it is in an open case, or waits
        for one."""
        deaf = self._deaf()
        for r in self.db.query("SELECT DISTINCT source, member FROM dispatch_standing") if deaf else []:
            if (
                r["source"] in deaf
                and not self._in_a_case(r["source"], r["member"])
                and not self._waits(r["source"], r["member"])
            ):
                self.went_off(r["source"], r["member"])

    def _deaf(self) -> set[str]:
        """The triggers of alarms that are on, and that don't hear a close: they have none, or are gone."""
        hears = {t.name for t in self.svc.triggers if not isinstance(t, RuleTrigger) or t.cfg.close}
        return {r["source"] for r in self.db.query("SELECT DISTINCT source FROM dispatch_standing")} - hears

    def _waits(self, source: str, member: str) -> bool:
        """Whether an alarm is on the shelf, settling, or waiting for its case to open again."""
        return any(self.db.one(f"SELECT 1 AS x FROM {w} AND source = ? AND member = ?", (source, member)) for w in WAITING)

    def _in_a_case(self, source: str, member: str) -> bool:
        rows = self.db.query(
            "SELECT a.key FROM dispatch_alerts a JOIN dispatch_cases c ON c.id = a.case_id "
            "WHERE c.state = 'open' AND a.member = ?",
            (member,),
        )
        return any((r["key"] or "").startswith(f"{source}:") for r in rows)

    def _put(self, source: str, member: str, alarm: str, site: str, title: str) -> bool:
        return bool(
            self.db.execute(
                "INSERT INTO dispatch_standing (source, member, alarm, site, title, at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (source, member, alarm) DO NOTHING",
                (source, member, alarm, site, title, iso(now())),
            )
        )

    def went_on(self, source: str, member: str, alarm: object, site: str, title: str) -> None:
        if isinstance(alarm, str) and alarm:
            with self.db.transaction():
                if self._put(source, member, alarm, site, title):
                    self._changed({alarm})

    def went_off(self, source: str, *members: str, alarm: object = None) -> list[str]:
        """They cleared, or a person said that they were no problem. Only ``alarm``, when that is one that is on: two can share
        an alert. Returns the alarms that were on."""
        gone: list[str] = []
        with self.db.transaction():
            for m in members:
                on = [r["alarm"] for r in self.db.query(f"SELECT alarm {ROWS}", (source, m))]
                over = [a for a in on if a == alarm] or on
                for a in over:
                    self.db.execute(f"DELETE {ROWS} AND alarm = ?", (source, m, a))
                gone += over
            self._changed(set(gone))
        return gone

    def ended(self, case: Case) -> None:
        """A case ended. Nobody would say that an alarm of it is over when its trigger has no close, or is gone."""
        if sources := self._deaf():
            for r in self.db.query("SELECT key, member FROM dispatch_alerts WHERE case_id = ?", (case.id,)):
                for source in sources:
                    if (r["key"] or "").startswith(f"{source}:"):
                        self.went_off(source, r["member"])

    def _changed(self, alarms: set[str]) -> None:
        """Note the cases with an option that one of them makes unsafe as changed, so that a hub hears whether it is now."""
        if not alarms:
            return
        sql = "SELECT id, steps FROM dispatch_cases WHERE state = 'open' AND steps LIKE ?"
        for r in self.db.query(sql, ('%"unsafe_while"%',)):
            rules = [(s.get("decision") or {}).get("unsafe_while") or {} for s in loads(r["steps"])["steps"]]
            if alarms & {a for by_option in rules for whys in by_option.values() for a in whys}:
                self.svc.touch(r["id"])

    def unsafe(self, case: Case, decision: StepDecision | None) -> dict[str, list[Unsafe]]:
        """The options that aren't safe now: an alarm that the step names is on somewhere at the case's site."""
        rules = (decision.unsafe_while if decision else None) or {}
        names = sorted({a for whys in rules.values() for a in whys})
        if not names:
            return {}
        rows = self.db.query(
            f"SELECT DISTINCT alarm, title FROM dispatch_standing WHERE site = ? AND alarm IN ({', '.join('?' * len(names))}) "
            "ORDER BY alarm, title",
            [site_of(case), *names],
        )
        return {
            option: found
            for option, whys in rules.items()
            if (found := [Unsafe(alarm=r["alarm"], title=r["title"], why=whys[r["alarm"]]) for r in rows if r["alarm"] in whys])
        }
