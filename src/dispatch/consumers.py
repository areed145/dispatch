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
  stale   INTEGER NOT NULL,
  lender  TEXT
)
"""
BEGUN = ""  # the row that says the names have been written down once


@dataclass(frozen=True, slots=True)
class Wanted:
    kind: str  # ``trigger``, ``page``, ``command`` or ``thing``
    of: str  # the trigger's or page rule's name
    pattern: str
    name: str  # what to call its consumer, if it needs a new one
    site: str = ""  # whose setup has it; none when the config file does
    twin: str = ""  # the owner in a setup left out for now that takes the same events, so this one goes on for it

    @property
    def owner(self) -> str:
        return owner(self.kind, self.of, self.site)


def owner(kind: str, of: str, site: str = "") -> str:
    """Whose a consumer is. The site is part of it, so another that takes the name can't take the consumer too. A
    site has no ``:`` in it, so a name may have anything."""
    return f"{kind}@{site}:{of}"


def _whose(owned: str) -> tuple[str, str]:
    head, _, of = owned.partition(":")
    return head.partition("@")[0], of


class Consumers:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def assign(self, wanted: list[Wanted], keep: set[str]) -> dict[str, Wanted]:
        """The consumer that reads each wanted pattern, by name. A changed pattern keeps its owner's consumer, and so
        its place, within a domain. A twin's is taken over as it is, and goes back when
        the one that took it goes. What nothing wants is marked stale, except what
        belongs to an owner in ``keep``. Whatever NATS has under a stale name must be removed before the name is used,
        or dropped."""
        with self.db.transaction():
            rows = {r["name"]: r for r in self.db.query("SELECT * FROM dispatch_consumers")}
            first = rows.pop(BEGUN, None) is None
            if first and not keep:  # else what belongs to those owners isn't written down yet, and must not look new
                self._put(BEGUN, "", "", False)
            free = {n: r for n, r in rows.items() if not r["stale"]}
            out: dict[str, Wanted] = {}
            left = list(wanted)
            moved = {n for n, r in free.items() if r["owner"] not in keep | {w.owner for w in wanted}}

            def fits(w: Wanted, n: str, step: int) -> bool:
                r = free[n]
                if step == 0:
                    return bool(r["owner"] == w.owner and r["pattern"] == w.pattern)
                if step == 2:
                    theirs = r["owner"] == w.twin or (n in moved and r["lender"] == w.owner)  # taken over, or back
                    return bool(theirs and r["pattern"] == w.pattern)
                if _domain(r["pattern"]) != _domain(w.pattern):
                    return False
                if step == 1:
                    return bool(r["owner"] == w.owner)
                return n in moved and _whose(r["owner"]) == (w.kind, w.of)  # from a setup to the file, say

            for step in range(3 if first else 4):  # the first time, a setup's own may not be written down yet
                for w in list(left):
                    found = next((n for n in free if fits(w, n, step)), None)
                    if found is not None:
                        out[found] = w
                        if step > 1:
                            lender = w.twin if step == 2 and free[found]["owner"] == w.twin else None
                            self.db.execute("UPDATE dispatch_consumers SET lender = ? WHERE name = ?", (lender, found))
                        del free[found]
                        left.remove(w)
            for w in reversed(left):  # of two that want one name, the last had it before names were written down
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
            for name, w in out.items():
                self.db.execute("UPDATE dispatch_consumers SET owner = ? WHERE name = ?", (w.owner, name))
            for n, r in free.items():
                if r["lender"] in keep and r["owner"] not in keep:
                    self.db.execute("UPDATE dispatch_consumers SET owner = lender, lender = NULL WHERE name = ?", (n,))
                elif r["owner"] not in keep:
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


def _domain(pattern: str) -> str:
    return pattern.split(".", 1)[0]
