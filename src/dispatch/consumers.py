"""Which durable consumer reads what, remembered across restarts.

NATS keeps a durable consumer, and its place, until someone removes it. So Dispatch writes down the ones it has. When a
trigger or page rule goes, its consumer is removed, even if that happened in the file while Dispatch was stopped. One
that comes back later starts with what is new, instead of with everything stored in between (#33).
"""

from __future__ import annotations

from dataclasses import dataclass

from .db import Database

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_consumers (
  name    TEXT PRIMARY KEY,
  owner   TEXT NOT NULL,
  pattern TEXT NOT NULL,
  stale   INTEGER NOT NULL
)
"""
BEGUN = ""  # the row that says the names have been written down once


@dataclass(frozen=True, slots=True)
class Wanted:
    owner: str  # ``trigger:<name>`` or ``page:<rule>``, with ``@<site>`` when a site's setup has it
    pattern: str
    name: str  # what to call its consumer, if it needs a new one


class Consumers:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def assign(self, wanted: list[Wanted], keep: set[str]) -> dict[str, Wanted]:
        """The consumer that reads each wanted pattern, by name. A changed pattern keeps its owner's consumer, and so
        its place, within a domain. What nothing wants is marked stale, except what belongs to an owner in ``keep``.
        Whatever NATS has under a stale name must be removed before the name is used, or dropped."""
        with self.db.transaction():
            rows = {r["name"]: r for r in self.db.query("SELECT * FROM dispatch_consumers")}
            first = rows.pop(BEGUN, None) is None
            if first and not keep:  # else what belongs to those owners isn't written down yet, and must not look new
                self._put(BEGUN, "", "", False)
            free = {n: r for n, r in rows.items() if not r["stale"]}
            out: dict[str, Wanted] = {}
            left = list(wanted)
            for same in (_pattern, _domain):
                for w in list(left):
                    found = next(
                        (n for n, r in free.items() if r["owner"] == w.owner and same(r["pattern"]) == same(w.pattern)), None
                    )
                    if found is not None:
                        out[found] = w
                        del free[found]
                        left.remove(w)
            for w in left:
                name, n = w.name, 1
                while name in out or (name in rows and not rows[name]["stale"]):
                    n += 1
                    name = f"{w.name}-r{n}"
                if name in rows:  # still to be removed, so it stays stale
                    self.db.execute(
                        "UPDATE dispatch_consumers SET owner = ?, pattern = ? WHERE name = ?", (w.owner, w.pattern, name)
                    )
                else:
                    self._put(name, w.owner, w.pattern, not first)  # the first time, what is there is still in use
                out[name] = w
            for n, r in free.items():
                if r["owner"] not in keep:
                    self.db.execute("UPDATE dispatch_consumers SET stale = 1 WHERE name = ?", (n,))
        return out

    def stale(self) -> set[str]:
        return {r["name"] for r in self.db.query("SELECT name FROM dispatch_consumers WHERE stale = 1")}

    def cleared(self, name: str) -> None:
        self.db.execute("UPDATE dispatch_consumers SET stale = 0 WHERE name = ?", (name,))

    def reads(self, name: str, pattern: str) -> None:
        self.db.execute("UPDATE dispatch_consumers SET pattern = ? WHERE name = ?", (pattern, name))

    def drop(self, name: str) -> None:
        self.db.execute("DELETE FROM dispatch_consumers WHERE name = ?", (name,))

    def _put(self, name: str, owner: str, pattern: str, stale: bool) -> None:
        self.db.execute(
            "INSERT INTO dispatch_consumers (name, owner, pattern, stale) VALUES (?, ?, ?, ?)",
            (name, owner, pattern, int(stale)),
        )


def _pattern(pattern: str) -> str:
    return pattern


def _domain(pattern: str) -> str:
    return pattern.split(".", 1)[0]
