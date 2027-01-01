"""After Dispatch was put back from a backup: no late pages about what was answered since (areed145/relay#744).

The store is as old as the backup. A step that somebody did an hour later is open in it, and would ring them again. Nobody can
tell those from the ones that really wait, except a person. So whoever rebuilt it says when the old Dispatch stopped, and for a
while nothing that began before then pages or runs late. They go through the cases and close what is done. Whatever is left
when the time is over pages as it always did, so a case that was forgotten isn't lost.

What began later is news, also when there was no Dispatch to hear it, and pages at once.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from .db import Database, iso, loads, now, parse_time

if TYPE_CHECKING:
    from .models import Case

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

    def quiet(self, case: Case, at: datetime | None = None) -> bool:
        stopped = self.stopped(at)
        return stopped is not None and began(case) <= stopped

    def quiet_page(self, page: dict[str, Any], at: datetime | None = None) -> bool:
        """Whether a page about no case waits: another piece's event that came before the old Dispatch stopped."""
        stopped = self.stopped(at)
        since = parse_time(loads(page["data"]).get("began") or page["created"])
        return stopped is not None and since is not None and since <= stopped
