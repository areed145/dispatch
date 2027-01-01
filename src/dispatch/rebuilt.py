"""After Dispatch was put back from a backup: no late pages about what was answered since (areed145/relay#744).

The store is as old as the backup. A step that somebody did an hour later is open in it, and would ring them again. Nobody can
tell those from the ones that really wait, except a person. So whoever rebuilt it says when the old Dispatch stopped, and for a
while nothing that began before then pages or runs late. They go through the cases and close what is done. Whatever is left
when the time is over pages as it always did, so a case that was forgotten isn't lost.

What began later is news, also about an old case and when there was no Dispatch to hear it, and pages at once.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .db import Database, iso, loads, now, parse_time

if TYPE_CHECKING:
    from .models import Case, Task

AT_ONCE = timedelta(seconds=2)  # a case and its first step open together
DDL = """
CREATE TABLE IF NOT EXISTS dispatch_rebuilt (
  id      INTEGER PRIMARY KEY,
  stopped TEXT NOT NULL,
  until   TEXT NOT NULL
)
"""


def began(case: Case) -> datetime:
    """When what a case is about began: its alarm went off, or its round was due. A backlog opens cases long after that."""
    said = [(case.data.get("_source") or {}).get("time"), case.data.get("planned")]
    return min([case.opened, *(t for v in said if (t := parse_time(v)))])


class Rebuilt:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def wait(self, stopped: datetime, until: datetime) -> None:
        """Until then, nothing that began before the old Dispatch stopped is late or pages."""
        with self.db.transaction():
            self.db.execute("DELETE FROM dispatch_rebuilt")
            self.db.execute("INSERT INTO dispatch_rebuilt (id, stopped, until) VALUES (1, ?, ?)", (iso(stopped), iso(until)))

    def over(self) -> None:
        """Everything was looked at."""
        self.db.execute("DELETE FROM dispatch_rebuilt")

    def stopped(self, at: datetime | None = None) -> datetime | None:
        """When the old Dispatch stopped, while what began before that is still being looked at."""
        r = self.db.one("SELECT stopped FROM dispatch_rebuilt WHERE until > ?", (iso(at or now()),))
        return parse_time(r["stopped"]) if r else None

    def _quiet(self, case: Case, since: datetime, stopped: datetime) -> bool:
        """Whether something about a case that came up at ``since`` is from before. A backlog opens its case and the first step
        just now, about an alarm that is as old as it says; any step after that is news. Somebody who isn't heard from is never
        kept quiet: one page too many is the smaller mistake."""
        if "_not_heard" in case.data:
            return False
        backlog = case.opened > stopped >= began(case) and since - case.opened < AT_ONCE
        return since <= stopped or backlog

    def quiet_step(self, case: Case, task: Task, at: datetime | None = None) -> bool:
        """Whether a step isn't late for now: it was there before the old Dispatch stopped."""
        stopped = self.stopped(at)
        return stopped is not None and self._quiet(case, task.created, stopped)

    def quiet_page(self, page: dict[str, Any], case: Case | None, at: datetime | None = None) -> bool:
        """Whether a page waits. It goes by what it is about, so what is new about an old case rings."""
        if (stopped := self.stopped(at)) is None:
            return False
        said, since = loads(page["data"]).get("began"), parse_time(page["created"])
        if said or case is None or since is None:
            return (parse_time(said) or since or stopped) <= stopped
        return self._quiet(case, since, stopped)

    def is_news(self, case: Case, time: str | None) -> bool:
        """Whether an alarm that joins a case has to ring for itself: it is new, the case is from before, so that its own page
        waits, and no other alarm of it rang since. A flood rings once."""
        stopped, since = self.stopped(), parse_time(time)
        if stopped is None or since is None or not began(case) <= stopped < since:
            return False
        rows = self.db.query(
            "SELECT data, created FROM dispatch_pages WHERE case_id = ? AND ref LIKE ? AND created >= ? "
            "AND (sent IS NOT NULL OR state = 'waiting')",
            (case.id, "raised:%", iso(stopped)),
        )
        return not any((parse_time(loads(r["data"]).get("began")) or stopped) > stopped for r in rows)  # the others wait too
