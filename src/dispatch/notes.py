"""Notes and reminders: what somebody noticed, on a case, a thing or the shift (areed145/relay#580).

"Unit B sounds rough, look again at 3", or "the water is off until the plumber leaves": nothing to work through, and
nothing to forget either. A note has whoever keeps it (its ``holder``), first the person who wrote it, and is there until
someone says it is done. One about a case also shows on the case, and is over with it. One about a thing ("batteries are
ordered, look again on Friday") needs no case, and shows on every open case about that thing.

With a time on it, its holder is reminded then, once, by a page. Where the site says when its night is
(``notes: {night: "22:00-07:00"}``), a reminder that nobody chose a time for waits until that is over. A shift's
handover lists its person's notes, and accepting it makes them the next person's, so a reminder reaches whoever is there
by then.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, field_validator
from relay import new_id

from .db import iso, now
from .errors import WorkError
from .models import ActorKind, Case, CaseState
from .settings import Model, parse_duration

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.notes")

LONG = 1000  # characters in one
LONGEST = timedelta(days=90)  # until its reminder
SOON = timedelta(hours=3)  # whoever says a while no longer than this is still up then
LATE = timedelta(minutes=10)  # after its time, a reminder isn't at the time that somebody chose any more
DDL = """
CREATE TABLE IF NOT EXISTS dispatch_notes (
  id       TEXT PRIMARY KEY,
  case_id  TEXT,
  entity   TEXT,
  entity_name TEXT,
  shelved_id  TEXT,
  text     TEXT NOT NULL,
  by       TEXT NOT NULL,
  at       TEXT NOT NULL,
  holder   TEXT NOT NULL,
  remind   TEXT,
  reminded TEXT,
  done     TEXT,
  done_by  TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_notes_case ON dispatch_notes (case_id);
CREATE INDEX IF NOT EXISTS dispatch_notes_entity ON dispatch_notes (entity);
CREATE INDEX IF NOT EXISTS dispatch_notes_holder ON dispatch_notes (holder, done);
CREATE INDEX IF NOT EXISTS dispatch_notes_remind ON dispatch_notes (remind)
"""
CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY = re.compile(rf"(tomorrow|({'|'.join(DAYS)})[a-z]*)(?:\s+(\S+))?", re.IGNORECASE)
DATE = re.compile(r"\d{4}-\d\d-\d\d")
MORNING = "9:00"  # when a day is given without a time
# there until it is done. One about a case that ended is over with it, unless its holder still wants to be reminded
OPEN = (
    "done IS NULL AND (case_id IS NULL OR (remind IS NOT NULL AND reminded IS NULL) "
    "OR EXISTS (SELECT 1 FROM dispatch_cases c WHERE c.id = dispatch_notes.case_id AND c.state = 'open'))"
)


class NotesConfig(Model):
    """How this site keeps notes."""

    night: str | None = Field(None, description="When a reminder that nobody chose a time for waits, such as 22:00-07:00")

    @field_validator("night")
    @classmethod
    def _night(cls, v: str | None) -> str | None:
        if v is not None:
            clocks = [CLOCK.fullmatch(c.strip()) for c in v.split("-")]
            if len(clocks) != 2 or not all(clocks) or len(set(map(_time, v.split("-")))) != 2:
                raise ValueError(f"{v!r} must be two times of day like 22:00-07:00")
        return v

    def morning(self, at: datetime, tz: tzinfo) -> datetime:
        """``at``, or when the night that it is in is over."""
        if self.night is None:
            return at
        starts, ends = map(_time, self.night.split("-"))
        local = at.astimezone(tz)
        clock = local.time().replace(tzinfo=None)
        if not (starts <= clock < ends if starts < ends else clock >= starts or clock < ends):
            return at
        day = local.date() + timedelta(days=1 if clock >= ends else 0)
        return datetime.combine(day, ends, tzinfo=tz)


def _time(clock: str) -> time:
    return time.fromisoformat(clock.strip().zfill(5))


class ShiftNote(BaseModel):
    """Something a person noticed, kept for them and whoever comes on after them."""

    id: str
    text: str
    by: str = Field(description="Who wrote it")
    at: datetime
    holder: str = Field(description="Whose it is now, and who is reminded: its writer, or whoever took their shift over")
    case_id: str | None = Field(None, description="The case it is about; none for one about the shift")
    case_title: str | None = None
    entity: str | None = Field(None, description="The Lattice id of the thing it is about, when it is about one and no case")
    entity_name: str | None = Field(None, description="What its writer calls that thing")
    shelved_id: str | None = Field(None, description="The alarm that is put off until `remind`, when the note is why")
    remind: datetime | None = Field(None, description="When its holder is reminded")
    reminded: datetime | None = Field(None, description="When they were")
    done: datetime | None = None
    done_by: str | None = None


def when(text: str, at: datetime, tz: tzinfo, notes: NotesConfig | None = None) -> datetime:
    """When to remind: after a while (``20m``), when the site's clock next says so (``15:00``), on a
    day (``tomorrow``, ``Friday 14:00``; at nine without a time), or at a time in full. A day without a time, and
    a while of more than :data:`SOON`, don't end in the site's night."""
    text = text.strip()
    chosen = True
    if clock := CLOCK.fullmatch(text):
        local = at.astimezone(tz)
        then = local.replace(hour=int(clock[1]), minute=int(clock[2]), second=0, microsecond=0)
        then = then if then > local else then + timedelta(days=1)
    elif (day := DAY.fullmatch(text)) and (clock := CLOCK.fullmatch(day[3] or MORNING)):
        local = at.astimezone(tz)
        ahead = (DAYS.index(day[2].lower()) - local.weekday()) % 7 if day[2] else 1
        then = (local + timedelta(days=ahead)).replace(hour=int(clock[1]), minute=int(clock[2]), second=0, microsecond=0)
        then = then if then > local else then + timedelta(days=7)
        chosen = day[3] is not None
    else:
        try:
            then = at + (ahead_by := parse_duration(text))
            chosen = ahead_by <= SOON
        except ValueError:
            try:
                then = datetime.fromisoformat(text)
                if DATE.fullmatch(text):
                    then, chosen = datetime.combine(then, _time(MORNING)), False
            except ValueError:
                raise WorkError(f"{text!r} is no time to be reminded: say 20m, 15:00, Friday or a date and time") from None
            then = then if then.tzinfo else then.replace(tzinfo=tz)
    if then <= at:
        raise WorkError("a reminder is for later: that time has passed")
    if then > at + LONGEST:
        raise WorkError(f"a reminder is at most {LONGEST.days} days ahead")
    return then if chosen or notes is None else notes.morning(then, tz)


class Notes:
    def __init__(self, svc: DispatchService) -> None:
        self.svc = svc
        self.db = svc.db
        self.db.script(DDL)

    # -- reads ------------------------------------------------------------------------------------------------------
    def _note(self, r: dict[str, Any]) -> ShiftNote:
        title = self.svc.case(r["case_id"]).title if r["case_id"] else None
        return ShiftNote.model_validate(r | {"case_title": title})

    def get(self, note_id: str) -> ShiftNote:
        if (r := self.db.one("SELECT * FROM dispatch_notes WHERE id = ?", (note_id,))) is None:
            raise LookupError(f"no note {note_id!r}")
        return self._note(r)

    def find(
        self, person: str | None = None, *, entity: str | None = None, ended: bool = False, limit: int = 100
    ) -> list[ShiftNote]:
        """Notes, newest first: all, those someone has, or those about a thing. ``ended`` adds those that are
        done or whose case is over."""
        where, args = ["1=1" if ended else OPEN], []
        if person:
            where.append("holder = ?")
            args.append(person)
        if entity:
            where.append("entity = ?")
            args.append(entity)
        sql = f"SELECT * FROM dispatch_notes WHERE {' AND '.join(where)} ORDER BY at DESC, id DESC LIMIT ?"
        mine = [self._note(r) for r in self.db.query(sql, [*args, limit])]
        have = {n.id for n in mine}
        theirs = [
            n
            for n in self.svc.sites.notes()
            if (ended or n.done is None)
            and n.holder == (person or n.holder)
            and n.entity == (entity or n.entity)
            and n.id not in have
        ]
        return sorted([*mine, *theirs], key=lambda n: n.at, reverse=True)[:limit]

    def held(self, person: str) -> list[ShiftNote]:
        """What someone would hand over: their open notes that this Dispatch keeps, the oldest first."""
        rows = self.db.query(f"SELECT * FROM dispatch_notes WHERE holder = ? AND {OPEN} ORDER BY at, id", (person,))
        return [self._note(r) for r in rows]

    def of(self, case: Case) -> list[ShiftNote]:
        """Every note on a case, and while it is open those on what it is about that aren't done, the oldest first."""
        about = case.entities if case.state is CaseState.OPEN else []
        things = f" OR (entity IN ({', '.join('?' * len(about))}) AND done IS NULL)" if about else ""
        sql = f"SELECT * FROM dispatch_notes WHERE case_id = ?{things} ORDER BY at, id"
        rows = self.db.query(sql, (case.id, *about))
        return [self._note(r) for r in rows]

    # -- changes ----------------------------------------------------------------------------------------------------
    def _when(self, remind: str | None) -> datetime | None:
        return when(remind, now(), self.svc.cfg.on_call.tz, self.svc.cfg.notes) if remind and remind.strip() else None

    def _a_person(self, by: str) -> None:
        if ActorKind.of(by) is not ActorKind.PERSON:
            raise WorkError(f"a note is a person's to keep, and {by} isn't one")

    def _open(self, note_id: str, by: str) -> ShiftNote:
        """A note that isn't done, for ``by`` to change: anybody may, as whoever is on may see that it is over."""
        self._a_person(by)
        note = self.get(note_id)
        if note.case_id:
            self.svc.theirs_too(by, self.svc.case(note.case_id))
        elif self.svc.exercise_of(by) is not None and self.svc.exercise_of(note.holder) is None:
            raise WorkError(f"{by} is made up for an exercise, and this note is about what is real")
        if note.done:
            raise WorkError(f"{note.done_by} said that this note is done")
        return note

    async def write(
        self,
        by: str,
        text: str,
        *,
        remind: str | None = None,
        case_id: str | None = None,
        entity: str | None = None,
        entity_name: str | None = None,
    ) -> ShiftNote:
        """Keep a note on a case, on a thing that needs no case, or on the shift."""
        self._a_person(by)
        self.svc.known(by)  # a reminder to a misspelled name reaches nobody
        if not (text := text.strip()):
            raise WorkError("a note says something")
        if len(text) > LONG:
            raise WorkError(f"a note is at most {LONG} characters")
        with self.db.transaction():
            if case_id is not None:
                self.svc.theirs_too(by, self.svc.case(case_id))
            note = ShiftNote(
                id=f"note_{new_id()}", text=text, by=by, at=now(), holder=by, case_id=case_id, remind=self._when(remind),
                entity=entity or None, entity_name=(entity_name or None) if entity else None,
            )  # fmt: skip
            self._insert(note)
        return self.get(note.id)

    def _insert(self, note: ShiftNote) -> None:
        row = note.model_dump(exclude={"case_title", "reminded", "done", "done_by"}) | {
            "at": iso(note.at),
            "remind": iso(note.remind),
        }
        self.db.execute(
            f"INSERT INTO dispatch_notes ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())
        )
        self._record("written", note, note.by)

    async def remind(self, note_id: str, by: str, remind: str | None) -> ShiftNote:
        """Say when to be reminded of a note, again or after all, or not to be when ``remind`` is empty. It is ``by``'s then."""
        with self.db.transaction():
            note = self._open(note_id, by)
            self.svc.known(by)
            self.db.execute(
                "UPDATE dispatch_notes SET remind = ?, reminded = NULL, holder = ? WHERE id = ? AND done IS NULL",
                (iso(self._when(remind)), by, note.id),
            )
            self._record("written", self.get(note.id), by)
        return self.get(note.id)

    def why_put_off(self, shelved_id: str, by: str, text: str, until: datetime, entity: str, name: str) -> None:
        """Keep why an alarm is put off, in the caller's transaction, and remind ``by`` when it is over. It takes the place of
        what was said before of the same alarm."""
        self.svc.known(by)
        self.back(shelved_id, by)
        note = ShiftNote(
            id=f"note_{new_id()}", text=text, by=by, at=now(), holder=by, entity=entity, entity_name=name, remind=until,
            shelved_id=shelved_id,
        )  # fmt: skip
        self._insert(note)

    def back(self, shelved_id: str, by: str) -> None:
        """An alarm isn't put off any more, so nobody needs a reminder of it."""
        for r in self.db.query("SELECT id FROM dispatch_notes WHERE shelved_id = ? AND done IS NULL", (shelved_id,)):
            self._done(r["id"], by)

    def _done(self, note_id: str, by: str) -> None:
        self.db.execute("UPDATE dispatch_notes SET done = ?, done_by = ? WHERE id = ?", (iso(now()), by, note_id))
        self._record("done", self.get(note_id), by)

    async def finish(self, note_id: str, by: str) -> ShiftNote:
        """Nobody needs it any more."""
        with self.db.transaction():
            note = self._open(note_id, by)
            self._done(note.id, by)
        return self.get(note.id)

    def hand_over(self, notes: list[str], was: str, by: str) -> None:
        """Those of ``was`` that are open still are ``by``'s from now, in the caller's transaction."""
        for i in notes:
            self.db.execute("UPDATE dispatch_notes SET holder = ? WHERE id = ? AND holder = ? AND done IS NULL", (by, i, was))

    def merged(self, case: Case, into: Case) -> None:
        self.db.execute("UPDATE dispatch_notes SET case_id = ? WHERE case_id = ?", (into.id, case.id))

    # -- time -------------------------------------------------------------------------------------------------------
    def sweep(self, at: datetime) -> int:
        """Remind of what is due, each once; of how many. At night one that is late, as Dispatch was down at its time, waits."""
        asleep = self.svc.cfg.notes.morning(at, self.svc.cfg.on_call.tz) > at
        rows = self.db.query(
            "SELECT id FROM dispatch_notes WHERE remind <= ? AND remind >= ? AND reminded IS NULL AND done IS NULL "
            "ORDER BY remind",
            (iso(at), iso(at - LATE) if asleep else ""),
        )
        return sum(self._due(r["id"], at) for r in rows)

    def _due(self, note_id: str, at: datetime) -> bool:
        try:
            with self.db.transaction():
                if not self.db.execute(
                    "UPDATE dispatch_notes SET reminded = ? WHERE id = ? AND reminded IS NULL AND done IS NULL",
                    (iso(at), note_id),
                ):
                    return False
                note = self.get(note_id)
                self._record("reminded", note, "sla")
                if self.svc.paging:
                    self.svc.paging.remind_of(note, self.svc.case(note.case_id) if note.case_id else None)
            return True
        except Exception:
            log.exception("nobody could be reminded of note %s", note_id)
            return False

    def _record(self, event: str, note: ShiftNote, actor: str) -> None:
        if note.entity:  # its open cases show it, and a hub has copies of them
            for about in self.svc.cases(state=CaseState.OPEN, entity=note.entity):
                self.svc.touch(about.id)
        case = self.svc.case(note.case_id) if note.case_id else None
        said = note.model_dump(mode="json", exclude={"id", "case_title"}, exclude_none=True)
        self.svc.outbox.record(
            f"note.{event}",
            case.id if case else note.id,
            {"note_id": note.id, **said},
            entities=case.entities if case else [note.entity] if note.entity else [],
            correlation=case.correlation if case else note.id,
            actor=actor,
        )
