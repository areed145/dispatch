"""Handovers: open work moves to the next person once they accept it (areed145/relay#50, areed145/relay#51).

A handover goes from one person to another, or to whoever holds a role. It has a scope (cases, steps and the commands in
Helm that wait on the person leaving) and a written note, and it is *offered* until someone accepts or declines it. Until
then everything still belongs to the person who offered it, so nothing is ever without an owner.

    handover:
      accept_within: 15m          # an offer nobody answered by then is escalated, once
      escalate_to: supervisor     # the role that hears of it, besides the person who offered it

Handing one step to a person is a handover of one. A whole shift's is everything its person has, unless they pick.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from relay import new_id

from .db import dumps, iso, loads, now, parse_time
from .errors import WorkError
from .helm import HelmDown, HelmRefused, HelmSilent
from .models import ActorKind, Case, CaseState, Offer, Task, TaskState
from .paging import site_of
from .settings import Model, parse_duration

if TYPE_CHECKING:
    from .service import DispatchService

log = logging.getLogger("dispatch.handover")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_handovers (
  id          TEXT PRIMARY KEY,
  state       TEXT NOT NULL,
  from_person TEXT NOT NULL,
  to_person   TEXT,
  to_role     TEXT,
  task_id     TEXT,
  body        TEXT NOT NULL,
  moving      INTEGER NOT NULL DEFAULT 0,
  escalated   INTEGER NOT NULL DEFAULT 0,
  offered     TEXT NOT NULL,
  due         TEXT NOT NULL,
  settled     TEXT,
  settled_by  TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_handovers_state ON dispatch_handovers (state, moving)
"""


class HandoverConfig(Model):
    accept_within: str = "15m"
    escalate_to: str | None = None

    @field_validator("accept_within")
    @classmethod
    def _within(cls, v: str) -> str:
        parse_duration(v)
        return v


class HandoverState(StrEnum):
    OFFERED = "offered"  # waiting for the next person; the work is still the first one's
    ACCEPTED = "accepted"
    DECLINED = "declined"
    WITHDRAWN = "withdrawn"  # the person who offered it took it back
    LAPSED = "lapsed"  # the one step it offered was finished, or went to someone else


class Note(BaseModel):
    """The written part of a handover: what the next person has to know before they take it."""

    model_config = ConfigDict(extra="forbid")

    summary: str = ""
    watch: str = Field("", description="What to keep an eye on")
    unusual: str = Field("", description="Anything out of the ordinary: a bypass, a workaround, someone on site")


class Scope(BaseModel):
    """What a handover is about. Left out, it is everything its person has."""

    model_config = ConfigDict(extra="forbid")

    cases: list[str] = Field(default_factory=list)
    tasks: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)


class HandedCase(BaseModel):
    id: str
    title: str
    priority: str
    site: str


class HandedTask(BaseModel):
    id: str
    case_id: str
    title: str
    case_title: str
    due: datetime | None = None
    holder: str | None = Field(None, description="Who had it when it was offered; None when it was in a queue")
    queue: str | None = Field(None, description="The queue it was in then")


class HandedCommand(BaseModel):
    id: str
    action: str
    target: str
    reason: str = ""
    expires: datetime | None = None
    state: str = Field("waiting", description="waiting to move, moved, or refused by Helm")
    detail: str = ""


class HandedAside(BaseModel):
    """An alarm that is shelved or a repair that is deferred, whoever did it: whoever comes on has to know what won't ring."""

    kind: Literal["shelved", "deferred"]
    id: str
    title: str
    reason: str
    by: str
    until: datetime
    limits: list[str] = Field(default_factory=list)
    still_ring: list[str] = Field(default_factory=list, description="A deferral's alarms that ring all the same")
    case_id: str | None = None
    site: str | None = None


class HandedNote(BaseModel):
    """A note of the person leaving, which is the next person's once they accept, with its reminder."""

    id: str
    text: str
    by: str
    at: datetime
    remind: datetime | None = None
    case_id: str | None = None
    case_title: str | None = None
    entity: str | None = None
    entity_name: str | None = None


class Handover(BaseModel):
    id: str
    state: HandoverState = HandoverState.OFFERED
    by: str = Field(description="Who offered it")
    person: str | None = Field(None, description="Who it is for, or")
    role: str | None = Field(None, description="the role whose holder it is for")
    task_id: str | None = Field(None, description="The one step it hands off; None for a shift's handover")
    note: Note = Field(default_factory=Note)
    cases: list[HandedCase] = Field(default_factory=list)
    tasks: list[HandedTask] = Field(default_factory=list)
    commands: list[HandedCommand] = Field(default_factory=list)
    aside: list[HandedAside] = Field(default_factory=list, description="What was shelved or deferred when it was offered")
    notes: list[HandedNote] = Field(default_factory=list, description="What the person leaving noted and isn't done yet")
    problems: list[str] = Field(default_factory=list, description="What it could not list, for the next person to check")
    skipped: list[str] = Field(default_factory=list, description="What had already ended or gone elsewhere when accepted")
    reason: str = Field("", description="Why it was declined")
    offered: datetime
    due: datetime = Field(description="When an unanswered offer is escalated")
    escalated: bool = False
    settled: datetime | None = None
    settled_by: str | None = None
    whole: bool = Field(False, description="Whether it is everything the person had, and not a part that they picked")
    written: bool = Field(False, description="Whether a person put something in the note, beside the first draft of it")

    @property
    def to(self) -> str:
        return self.person or f"whoever is {self.role}"

    @property
    def open(self) -> bool:
        return self.state is HandoverState.OFFERED

    def items(self) -> list[str]:
        """The id of everything in its scope."""
        return [*(c.id for c in self.cases), *(t.id for t in self.tasks), *(c.id for c in self.commands)]

    def size(self) -> str:
        """Its scope in a few words, such as ``2 cases, 1 step and 1 command``."""
        n = [(len(self.cases), "case"), (len(self.tasks), "step"), (len(self.commands), "command")]
        n.append((len(self.notes), "note"))
        parts = [f"{i} {what}{'s' if i > 1 else ''}" for i, what in n if i]
        return " and ".join(x for x in (", ".join(parts[:-1]), *parts[-1:]) if x) or "nothing open"


def drafted(h: Handover) -> str:
    """A first draft of the note, for the person leaving to put right."""
    by_case: dict[str, list[HandedTask]] = {}
    for t in h.tasks:
        by_case.setdefault(t.case_id, []).append(t)
    lines = [
        f"{c.title} ({c.priority}): " + ("; ".join(t.title for t in by_case.pop(c.id, [])) or "no step of mine open")
        for c in h.cases
    ]
    lines += [f"{ts[0].case_title}: " + "; ".join(t.title for t in ts) for ts in by_case.values()]
    lines += [f"Waiting for approval: {c.action}" + (f" ({c.reason})" if c.reason else "") for c in h.commands]
    return "\n".join(lines) or ("Nothing open but my notes." if h.notes else "Nothing open.")


# Columns of their own; everything else is in ``body``.
_COLUMNS = {"id", "state", "by", "person", "role", "task_id", "offered", "due", "escalated", "settled", "settled_by"}


def _readable(rows: Iterable[dict[str, Any]]) -> list[Handover]:
    """These rows' handovers. One that can't be read is logged and left out, so it can't hold up everything else."""
    out = []
    for r in rows:
        try:
            out.append(_handover(r))
        except (ValueError, TypeError):
            log.exception("handover %s can't be read", r["id"])
    return out


def _handover(r: dict[str, Any]) -> Handover:
    return Handover(
        id=r["id"],
        state=HandoverState(r["state"]),
        by=r["from_person"],
        person=r["to_person"],
        role=r["to_role"],
        task_id=r["task_id"],
        offered=parse_time(r["offered"]) or now(),
        due=parse_time(r["due"]) or now(),
        escalated=bool(r["escalated"]),
        settled=parse_time(r["settled"]),
        settled_by=r["settled_by"],
        **loads(r["body"]),
    )


def _a_person(name: str, what: str) -> None:
    if not name.strip():
        raise WorkError(f"a person's name is needed to {what} a handover")
    if ActorKind.of(name) is not ActorKind.PERSON:
        raise WorkError(f"{name} isn't a person, and only a person can {what} a handover")


class Handovers:
    """Offers, and what happens to them, over the service's own tables. Commands are Helm's: an accepted handover's are
    moved after its transaction, and asked again by the sweep while Helm doesn't answer."""

    def __init__(self, svc: DispatchService, cfg: HandoverConfig) -> None:
        self.svc = svc
        self.cfg = cfg
        self.db = svc.db
        svc.db.script(DDL)

    # -- reads -------------------------------------------------------------------------------------------------
    def get(self, handover_id: str) -> Handover:
        r = self.db.one("SELECT * FROM dispatch_handovers WHERE id = ?", (handover_id,))
        if r is None:
            raise LookupError(f"no handover {handover_id!r}")
        return _handover(r)

    def find(
        self, person: str | None = None, state: HandoverState | None = None, limit: int = 100, roles: Iterable[str] | None = None
    ) -> list[Handover]:
        """Handovers, newest first: with ``person``, those they offered, those offered to them or to a role they hold,
        and those they accepted."""
        sql, args = "SELECT * FROM dispatch_handovers WHERE 1=1", []
        if state:
            sql += " AND state = ?"
            args.append(state.value)
        if person:
            held = list(roles if roles is not None else self.svc.roles_of(person))
            marks = ",".join("?" for _ in held)
            role = f" OR (state = 'offered' AND to_role IN ({marks}))" if held else ""
            sql += f" AND (from_person = ? OR to_person = ? OR settled_by = ?{role})"
            args += [person, person, person, *held]
        rows = self.db.query(sql + " ORDER BY offered DESC, id DESC LIMIT ?", [*args, limit])
        return _readable(rows)

    def shifts(self, since: datetime) -> list[Handover]:
        """Every shift's handover offered since then. One that hands off a single step isn't one."""
        return _readable(self.db.query("SELECT * FROM dispatch_handovers WHERE task_id IS NULL AND offered >= ?", (iso(since),)))

    def _offered(self) -> list[Handover]:
        return _readable(self.db.query("SELECT * FROM dispatch_handovers WHERE state = 'offered' ORDER BY offered"))

    def offers(self) -> dict[str, Offer]:
        """The steps that are offered to someone who hasn't answered yet."""
        return {t.id: Offer(handover_id=h.id, by=h.by, person=h.person, role=h.role) for h in self._offered() for t in h.tasks}

    def claimed(self, task_id: str, person: str) -> bool:
        """Accept the offer of just this step to just this person, if there is one that still holds."""
        rows = self.db.query(
            "SELECT * FROM dispatch_handovers WHERE state = 'offered' AND task_id = ? AND to_person = ?", (task_id, person)
        )
        for offer in _readable(rows):
            h = self._open(offer.id)
            if self._stale(h):
                self._settle(h, HandoverState.LAPSED, "sla")  # it is somewhere else now: claimed like any other
                continue
            self.take(h, person)
            return True
        return False

    def _stale(self, h: Handover) -> bool:
        """Whether the one step it offers has ended, or isn't where it was."""
        if h.task_id is None:
            return False
        task, was = self.svc.task(h.task_id), h.tasks[0]
        return not task.open or task.assignee != was.holder or (was.holder is None and task.queue != was.queue)

    def _held(self, person: str) -> tuple[list[Case], list[Task]]:
        """What is someone's: the open cases they answer for, and the open steps assigned to them."""
        rows = self.db.query("SELECT id, data FROM dispatch_cases WHERE state = 'open' ORDER BY opened")
        cases = [self.svc.case(r["id"]) for r in rows if loads(r["data"]).get("assignee") == person]
        rows = self.db.query("SELECT id FROM dispatch_tasks WHERE assignee = ? AND state IN ('ready', 'claimed')", (person,))
        tasks = [self.svc.task(r["id"]) for r in rows]
        return cases, sorted(tasks, key=lambda t: (t.priority.rank, t.created))

    def _next(self, person: str) -> list[str]:
        """Who comes on after someone: the next on the rota where they are on now, else whoever holds their role now."""
        out: list[str] = []
        for role in self.svc.rota_roles(person):
            on = self.svc.on_call(role)
            out += on.next if person in on.people and on.source != "role" else on.people
        return [p for p in dict.fromkeys(out) if p != person]

    async def _commands(self, person: str) -> tuple[list[HandedCommand], list[str]]:
        # some may still be on their way to this person from the handover before, and Helm doesn't list those as theirs
        moving = self.db.query("SELECT * FROM dispatch_handovers WHERE moving = 1 AND settled_by = ?", (person,))
        late = [c.action for h in _readable(moving) for c in h.commands if c.state == "waiting"]
        problems = [f"{a} is still on its way to {person} from the last handover: check it in Helm" for a in late]
        try:
            got = await self.svc.helm.waiting_on(person)
        except (HelmDown, HelmRefused) as e:
            return [], [*problems, f"commands waiting in Helm aren't listed: {e}"]
        commands = []
        for c in got:
            have = {k: c.get(k) or "" for k in ("id", "action", "target", "reason")}
            commands.append(HandedCommand.model_validate(have | {"expires": c.get("expires")}))
        return commands, problems

    async def draft(self, person: str) -> dict[str, Any]:
        """What someone would hand over now, as an offer they can edit: everything they have, a first note, who comes
        on next, and what waits in their roles' queues (which needs no handing over: it is whoever is on call's)."""
        commands, problems = await self._commands(person)
        with self.db.transaction():
            h = self._scoped(person, None, commands, problems)
            waiting = [t for t in self.svc.work_for(person, copies=False) if t.assignee is None]
            queued = [self._item(t).model_dump(mode="json") | {"queue": t.queue} for t in waiting]
            to = self._next(person)
        h.note.summary = drafted(h)
        out = h.model_dump(mode="json", include={"by", "note", "cases", "tasks", "commands", "aside", "notes", "problems"})
        return out | {"next": to, "queued": queued}

    # -- offering ----------------------------------------------------------------------------------------------
    def _item(self, t: Task) -> HandedTask:
        title = self.svc.case(t.case_id).title
        return HandedTask(
            id=t.id, case_id=t.case_id, title=t.title, case_title=title, due=t.due, holder=t.assignee, queue=t.queue
        )

    def _scoped(self, by: str, scope: Scope | None, commands: list[HandedCommand], problems: list[str]) -> Handover:
        """A handover of what ``by`` has: all of it, or the part in ``scope``. Something already on offer stays out."""
        cases, tasks = self._held(by)
        offered = {i: h for h in self._offered() for i in h.items()}
        if scope is not None:
            for what, ids, have in (
                ("case", scope.cases, {c.id for c in cases}),
                ("step", scope.tasks, {t.id for t in tasks}),
                ("command", scope.commands, {c.id for c in commands}),
            ):
                if missing := [i for i in ids if i not in have]:
                    why = f" ({'; '.join(problems)})" if problems and what == "command" else ""
                    raise WorkError(f"{by} has no open {what} {', '.join(missing)} to hand over{why}")
                if taken := [i for i in ids if i in offered]:
                    raise WorkError(f"{what} {taken[0]} is already offered to {offered[taken[0]].to}")
            # a case's steps go with it
            tasks = [t for t in tasks if t.id in scope.tasks or t.case_id in scope.cases]
            cases = [c for c in cases if c.id in scope.cases]
            commands = [c for c in commands if c.id in scope.commands]
        names = {c.id: c.title for c in cases} | {x.id: x.title for x in tasks} | {c.id: c.action for c in commands}
        already = [(name, offered[i]) for i, name in names.items() if i in offered]
        t = now()
        return Handover(
            id=f"handover_{new_id()}",
            by=by,
            cases=[
                HandedCase(id=c.id, title=c.title, priority=c.priority.value, site=c.site) for c in cases if c.id not in offered
            ],
            tasks=[self._item(x) for x in tasks if x.id not in offered],
            commands=[c for c in commands if c.id not in offered],
            aside=self._aside(),
            notes=self._notes(by, scope),
            whole=scope is None,
            problems=problems + [f"{what} isn't included: it is already offered to {h.to}" for what, h in already],
            offered=t,
            due=t + parse_duration(self.cfg.accept_within),
        )

    def _notes(self, by: str, scope: Scope | None) -> list[HandedNote]:
        """What ``by`` noted: all of it, or what is about the cases in ``scope``."""
        kept = self.svc.notes.held(by)
        fields = set(HandedNote.model_fields)
        return [HandedNote(**n.model_dump(include=fields)) for n in kept if scope is None or n.case_id in scope.cases]

    def _aside(self) -> list[HandedAside]:
        """What won't ring for the next person: every deferral, and every shelved alarm that isn't part of one."""
        said = {"id", "title", "reason", "by", "case_id", "site"}
        put_off = [
            HandedAside(kind="deferred", until=d.due, limits=d.limits, still_ring=d.still_ring, **d.model_dump(include=said))
            for d in self.svc.shelf.deferrals()
        ]
        shelved = [
            HandedAside(kind="shelved", until=s.until, **s.model_dump(include=said))
            for s in self.svc.shelf.shelved()
            if s.deferral_id is None
        ]
        return put_off + shelved

    async def offer(
        self,
        by: str,
        *,
        person: str | None = None,
        role: str | None = None,
        note: Note | None = None,
        scope: Scope | None = None,
    ) -> Handover:
        """Offer what ``by`` has to the next person, or to whoever holds a role. Nothing moves until they accept."""
        _a_person(by, "offer")
        if (person is None) == (role is None):
            raise WorkError("a handover is to one person, or to whoever holds one role")
        if person is not None:
            _a_person(person, "accept")
            if person == by:
                raise WorkError("a handover goes to someone else")
        elif role not in self.svc.roles():
            raise LookupError(f"no role {role!r} (have: {', '.join(self.svc.roles())})")
        commands, problems = await self._commands(by)
        with self.db.transaction():
            if person is not None:
                self.svc.known(person)
            for h in self._offered():
                if h.by == by and h.task_id is None:
                    raise WorkError(f"{by} already has a handover offered to {h.to}: {h.id}")
            h = self._scoped(by, scope, commands, problems)
            h.person, h.role, h.note = person, role, note or Note()
            if not h.note.summary.strip():
                h.note.summary = drafted(h)
            first = {*drafted(h).splitlines(), *drafted(self._scoped(by, None, commands, problems)).splitlines()}
            if person is not None:
                self._apart(h, person)
            h.written = any(x.strip() and x not in first for x in (*h.note.summary.splitlines(), h.note.watch, h.note.unusual))
            self._offer(h)
        self.svc.page()
        return h

    def offer_step(self, task: Task, by: str, person: str, note: str = "") -> Handover:
        """A handover of one step. Whoever has it keeps it until ``person`` accepts."""
        _a_person(by, "offer")
        _a_person(person, "accept")
        self.svc.known(person, site_of(self.svc.case(task.case_id)))
        if task.assignee not in (None, by):
            raise WorkError(f"task {task.id} is {task.assignee}'s to hand over")
        if person == by:
            raise WorkError(f"{person} can claim it: a hand-off goes to someone else")
        if offer := self.offers().get(task.id):
            to = offer.person or f"whoever is {offer.role}"
            raise WorkError(f"task {task.id} is already offered to {to}; withdraw {offer.handover_id} first")
        t = now()
        h = Handover(
            id=f"handover_{new_id()}",
            by=by,
            person=person,
            task_id=task.id,
            note=Note(summary=note),
            tasks=[self._item(task)],
            offered=t,
            due=t + parse_duration(self.cfg.accept_within),
        )
        self._apart(h, person)
        self._offer(h)
        return h

    def _offer(self, h: Handover) -> None:
        self.db.execute(
            "INSERT INTO dispatch_handovers (id, state, from_person, to_person, to_role, task_id, body, offered, due) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (h.id, h.state.value, h.by, h.person, h.role, h.task_id, self._body(h), iso(h.offered), iso(h.due)),
        )
        self._record("offered", h, h.by)
        what = f"'{h.tasks[0].title}'" if h.task_id else "a shift"
        self._page(
            h, f"{h.by} hands over {what}", f"{h.size().capitalize()}. {h.note.summary}".strip(), person=h.person, queue=h.role
        )

    # -- answering ---------------------------------------------------------------------------------------------
    def _open(self, handover_id: str) -> Handover:
        """An offer that is still open, held until the transaction ends."""
        held = self.db.execute("UPDATE dispatch_handovers SET state = state WHERE id = ? AND state = 'offered'", (handover_id,))
        h = self.get(handover_id)
        if not held:
            raise WorkError(
                f"handover {handover_id} is already {h.state.value}" + (f" by {h.settled_by}" if h.settled_by else "")
            )
        return h

    def _apart(self, h: Handover, person: str) -> None:
        """Refuse a handover of anything real to somebody who is made up for an exercise."""
        ids = dict.fromkeys([*(c.id for c in h.cases), *(t.case_id for t in h.tasks), *(n.case_id for n in h.notes if n.case_id)])
        self.svc.theirs_too(person, *(self.svc.case(i) for i in ids))

    def _for(self, h: Handover, by: str, what: str, roles: Iterable[str] | None) -> None:
        _a_person(by, what)
        if h.person is not None and by != h.person:
            raise WorkError(f"handover {h.id} is offered to {h.person}, not {by}")
        if h.role is not None:
            if by == h.by:
                raise WorkError(f"{by} offered this handover, so someone else has to {what} it")
            if h.role not in (roles if roles is not None else self.svc.roles_of(by)):
                raise WorkError(f"handover {h.id} is offered to whoever is {h.role}, and {by} isn't now")

    async def accept(self, handover_id: str, by: str, roles: Iterable[str] | None = None) -> Handover:
        """Take it: its cases and steps are ``by``'s from now, and Helm is asked to move its commands."""
        with self.db.transaction():
            h = self._open(handover_id)
            self._for(h, by, "accept", roles)
            self._apart(h, by)
            self.take(h, by)
        self.svc.page()
        await self.move_commands(h.id, within=self.svc.cfg.helm.timeout)  # whoever accepts is waiting for the answer
        return self.get(h.id)

    def take(self, h: Handover, by: str) -> None:
        """Move an open offer's cases and steps to ``by``, in the caller's transaction."""
        t = iso(now())
        moved_cases = []
        for x in h.cases:
            case = self.svc.case(x.id)
            if case.state is CaseState.OPEN and case.data.get("assignee") == h.by:
                moved_cases.append(case)
        # a step that opened in one of its cases since the offer goes with the case, unless it is offered to someone else
        have, theirs = {x.id for x in h.tasks}, {i for o in self._offered() if o.id != h.id for i in o.items()}
        in_cases = {c.id for c in moved_cases}
        later = [x for x in self._held(h.by)[1] if x.id not in have and x.case_id in in_cases]
        for case in moved_cases:
            case.data["assignee"] = by
            self.db.execute("UPDATE dispatch_cases SET data = ? WHERE id = ?", (dumps(case.data), case.id))
            self.svc.outbox.record(
                "case.updated",
                case.id,
                {"case_id": case.id, "assignee": by, "handover_id": h.id},
                entities=case.entities,
                correlation=case.correlation,
                actor=by,
            )
        taken = set(in_cases)
        for step in [*h.tasks, *(self._item(task) for task in later if task.id not in theirs)]:
            holder, args = ("assignee = ?", [step.holder]) if step.holder else ("assignee IS NULL AND queue = ?", [step.queue])
            moved = self.db.execute(  # only while it is open and still where it was, whoever else is deciding
                f"UPDATE dispatch_tasks SET state = ?, assignee = ?, updated = ? WHERE id = ? AND {holder} "
                "AND state IN ('ready', 'claimed')",
                [TaskState.CLAIMED.value, by, t, step.id, *args],
            )
            if not moved:
                continue
            taken.add(step.id)
            if step.id not in have:
                h.tasks.append(step)
            said = f"{h.by} to {by}" + (f": {h.note.summary}" if h.note.summary else "")
            task = self.svc.task(step.id).model_copy(update={"assignee": step.holder})  # who had it until now
            self.svc.handed_off(task, h.by, to_person=by, to_queue=task.queue, handover_id=h.id, summary=said)
        # with what they noted since the offer, on those cases or on the shift when all of it goes
        have = {n.id for n in h.notes}
        for n in self.svc.notes.held(h.by):
            if n.id not in have and n.at >= h.offered and (n.case_id in in_cases if n.case_id else h.whole):
                h.notes.append(HandedNote(**n.model_dump(include=set(HandedNote.model_fields))))
        self.svc.notes.hand_over([n.id for n in h.notes], h.by, by)
        if h.task_id and h.task_id not in taken:
            raise WorkError(f"the step in handover {h.id} is finished, or someone else has it now")
        h.skipped = [i for i in [*(c.id for c in h.cases), *(x.id for x in h.tasks)] if i not in taken]
        self._settle(h, HandoverState.ACCEPTED, by, moving=bool(h.commands))

    async def decline(self, handover_id: str, by: str, reason: str = "", roles: Iterable[str] | None = None) -> Handover:
        """Not taken: everything stays with the person who offered it, and they are told why."""
        with self.db.transaction():
            h = self._open(handover_id)
            self._for(h, by, "decline", roles)
            h.reason = reason
            self._settle(h, HandoverState.DECLINED, by)
            self._page(h, f"{by} declined your handover", reason or "Nothing moved.", person=h.by)
        self.svc.page()
        return h

    async def withdraw(self, handover_id: str, by: str) -> Handover:
        """Taken back by the person who offered it."""
        with self.db.transaction():
            h = self._open(handover_id)
            if by != h.by:
                raise WorkError(f"only {h.by} can withdraw this handover")
            self._settle(h, HandoverState.WITHDRAWN, by)
        return h

    def _settle(self, h: Handover, state: HandoverState, by: str, *, moving: bool = False) -> None:
        h.state, h.settled, h.settled_by = state, now(), by
        self.db.execute(
            "UPDATE dispatch_handovers SET state = ?, body = ?, moving = ?, settled = ?, settled_by = ? WHERE id = ?",
            (state.value, self._body(h), int(moving), iso(h.settled), by, h.id),
        )
        if self.svc.paging:
            self.svc.paging.answer(h.id, by)
        self._record(state.value, h, by)

    async def move_commands(self, handover_id: str | None = None, within: float | None = None) -> None:
        """Ask Helm to move the commands of accepted handovers. What it refuses is kept with its reason; what it couldn't
        answer for, or not ``within`` this many seconds, waits for the next sweep."""
        where, args = (" AND id = ?", [handover_id]) if handover_id else ("", [])
        rows = self.db.query(f"SELECT * FROM dispatch_handovers WHERE moving = 1{where} ORDER BY settled", args)
        silent = ""
        try:
            async with asyncio.timeout(within):
                for h in _readable(rows):
                    silent = await self._move(h)
                    if silent:
                        return  # the others would wait for the same silence
        except TimeoutError:
            log.info("Helm is slow: the rest of the commands move with the next sweep")

    async def _move(self, h: Handover) -> str:
        """Move one handover's commands, and say why Helm is silent if it is. What moved is kept even if this is cut short."""
        assert h.settled_by
        silent = ""
        try:
            waiting = [c for c in h.commands if c.state == "waiting"]
            for c in waiting:
                c.detail = "Helm hasn't answered yet"
            for c in waiting:
                if silent:
                    c.detail = silent
                    continue
                try:
                    await self.svc.helm.reassign(c.id, to=h.settled_by, owner=h.by, handover_id=h.id)
                    c.state, c.detail = "moved", ""
                except HelmRefused as e:
                    c.state, c.detail = "refused", str(e)
                except HelmSilent as e:
                    silent = c.detail = str(e)
                except HelmDown as e:
                    c.detail = str(e)  # about this command: the next one may be fine
        finally:
            left = any(c.state == "waiting" for c in h.commands)
            self.db.execute("UPDATE dispatch_handovers SET body = ?, moving = ? WHERE id = ?", (self._body(h), int(left), h.id))
        return silent

    # -- time --------------------------------------------------------------------------------------------------
    def sweep(self, at: datetime) -> list[str]:
        """Close offers of a step that ended or went elsewhere, and escalate those nobody answered in time, once."""
        late: list[str] = []
        for h in self._offered():
            try:
                with self.db.transaction():  # each on its own: one that fails doesn't hold up the others
                    if self._sweep(h, at):
                        late.append(h.id)
            except Exception:
                log.exception("handover %s couldn't be swept", h.id)
        return late

    def _sweep(self, h: Handover, at: datetime) -> bool:
        if self._stale(h):
            self._settle(self._open(h.id), HandoverState.LAPSED, "sla")
            return False
        if h.due > at or not self.db.execute(
            "UPDATE dispatch_handovers SET escalated = 1 WHERE id = ? AND state = 'offered' AND escalated = 0", (h.id,)
        ):
            return False
        self._record("escalated", h, "sla")
        holder = h.tasks[0].holder if h.task_id else h.by
        still = f"{h.size().capitalize()}: still {holder}'s." if holder else "It is still in its queue."
        self._page(h, f"{h.to} hasn't accepted your handover", still, person=h.by, began=h.offered)
        unreal = self._exercise(h)
        if self.cfg.escalate_to and (unreal is None or self.svc.has_role(unreal, self.cfg.escalate_to)):
            self._page(h, f"{h.to} hasn't accepted {h.by}'s handover", still, queue=self.cfg.escalate_to, began=h.offered)
        return True

    # -- telling -----------------------------------------------------------------------------------------------
    @staticmethod
    def _body(h: Handover) -> str:
        return dumps(h.model_dump(mode="json", exclude=_COLUMNS))

    def _about(self, h: Handover) -> tuple[list[str], str]:
        """The entities a handover is about, and its chain: one step's is its case's, a shift's is its own."""
        ids = dict.fromkeys([*(c.id for c in h.cases), *(t.case_id for t in h.tasks)])
        cases = [self.svc.case(i) for i in ids]
        entities = list(dict.fromkeys([*(e for c in cases for e in c.entities), *(c.target for c in h.commands)]))
        return entities, (cases[0].correlation if h.task_id else None) or h.id

    def _exercise(self, h: Handover) -> str | None:
        """The site of the exercise that a handover is part of. None when any of its work is real. One with no cases or steps
        goes by who offers it."""
        ids = dict.fromkeys([*(c.id for c in h.cases), *(t.case_id for t in h.tasks)])
        sites = [site_of(self.svc.case(i)) for i in ids]
        if not sites:
            return self.svc.exercise_of(h.by)
        return sites[0] if all(self.svc.exercise(s) is not None for s in sites) else None

    def _record(self, event: str, h: Handover, actor: str) -> None:
        entities, correlation = self._about(h)
        data = {
            "handover_id": h.id,
            "by": h.by,
            "person": h.person,
            "role": h.role,
            "note": h.note.model_dump(),
            "cases": [c.id for c in h.cases],
            "tasks": [t.id for t in h.tasks],
            "commands": [c.id for c in h.commands],
            "notes": [n.id for n in h.notes],
            "summary": f"{h.by} to {h.settled_by if h.state is HandoverState.ACCEPTED else h.to}: {h.size()}",
            "accepted_by": h.settled_by if h.state is HandoverState.ACCEPTED else None,
            "reason": h.reason or None,
        }
        for t in h.tasks:  # who a step is offered to is on the step, and isn't kept there
            self.svc.db.execute("UPDATE dispatch_tasks SET state = state WHERE id = ?", (t.id,))
        self.svc.outbox.record(
            f"handover.{event}",
            h.id,
            {k: v for k, v in data.items() if v is not None},
            entities=entities,
            correlation=correlation,
            actor=actor,
        )

    def _page(
        self, h: Handover, title: str, message: str, *, person: str | None = None, queue: str | None = None,
        began: datetime | None = None,
    ) -> None:  # fmt: skip
        if self.svc.paging:
            entities, correlation = self._about(h)
            data: dict[str, Any] = {"handover_id": h.id, "entities": entities, "correlation": correlation}
            if began:
                data |= {"began": iso(began)}
            if (unreal := self._exercise(h)) is not None:
                data["exercise"] = unreal
            self.svc.paging.tell(h.id, "handover", title, message, person=person, queue=queue, data=data)
