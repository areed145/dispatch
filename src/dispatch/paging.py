"""Paging: who is told that work is waiting, in what order, and in how many pages (areed145/relay#121).

Dispatch decides and Relay delivers. Every page is addressed to people: a queue or a level names a role, and Dispatch
resolves it to whoever holds the role when the page goes out (:mod:`dispatch.oncall`). It leaves as
``work.<site>.page.*`` with its words already written; Relay's notify bridge only knows each person's phone.

    paging:
      escalation:                       # the queues that page, and who is paged next while nobody answers
        on-call:
          - {to: on-call}               # at once
          - {to: on-call, after: 5m}    # then again
          - {to: owner, after: 10m}     # then someone else
      batch: 30s                        # more pages to the same person within this go as one
      settle: 10s                       # news that comes late (a link was down) waits this long to be overtaken
      cleared: note                     # an alarm that cleared before anyone answered: a short note, or ``drop``
      events:                           # other pieces' events that need a person
        - name: approvals
          match: control.*.command.requested
          when: {data.state: pending}
          answered_by: [control.*.command.approved, control.*.command.rejected, control.*.command.expired]
          ref: data.command_id
          to: supervisor
          not_to: {person: data.requested_by, unless: {data.own_approval: true}}  # nobody approves their own
          about: command
          title: "Approve {data[action]}"
          message: "{thing}: {data[reason]}"  # what Lattice calls it, or its id while Lattice can't say
        - name: expired
          match: control.*.command.expired
          ref: data.command_id          # no ``to``: whoever has the case's open step
          title: "Not approved in time: {data[action]}"
          mark: "{data[action]} was not approved in time"
        - name: door-opened             # something to know, not to answer
          match: ha.*.state.changed
          when: {data.component: door, data.old_state.state: "off", data.new_state.state: "on"}
          to: on-call
          quiet: true                   # once, without a sound, and not at all when it is old news
          title: "{data[new_state][attributes][friendly_name]} opened"

One page row is one thing somebody has to answer: a task waiting in a queue, a task that ran late, or an event. It
climbs its levels until someone answers (claims, completes or triages it), and one case has one page: a knock-on that
joins it quietly updates the page its root sent. One that is more urgent than the case rings.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, field_validator, model_validator
from relay import Envelope, matches, new_id
from relay.subjects import check_pattern

from .db import dumps, iso, loads, now, parse_time
from .models import ActorKind, Aside, Case, CaseState, Priority, Task, TaskState
from .settings import Model, parse_duration
from .triggers import _Safe, fits, lookup

if TYPE_CHECKING:
    from .notes import ShiftNote
    from .service import DispatchService

log = logging.getLogger("dispatch.paging")

DDL = """
CREATE TABLE IF NOT EXISTS dispatch_pages (
  id        TEXT PRIMARY KEY,
  ref       TEXT NOT NULL,
  case_id   TEXT,
  task_id   TEXT,
  reason    TEXT NOT NULL,
  queue     TEXT,
  person    TEXT,
  about     TEXT NOT NULL,
  title     TEXT,
  message   TEXT,
  data      TEXT NOT NULL,
  cause     TEXT,
  priority  TEXT NOT NULL,
  state     TEXT NOT NULL,
  level     INTEGER NOT NULL DEFAULT 0,
  next_at   TEXT,
  update_at TEXT,
  tag       TEXT,
  paged     TEXT NOT NULL DEFAULT '[]',
  created   TEXT NOT NULL,
  sent      TEXT,
  settled   TEXT,
  by        TEXT
);
CREATE INDEX IF NOT EXISTS dispatch_pages_ref ON dispatch_pages (ref);
CREATE INDEX IF NOT EXISTS dispatch_pages_case ON dispatch_pages (case_id, state);
CREATE INDEX IF NOT EXISTS dispatch_pages_state ON dispatch_pages (state);
CREATE INDEX IF NOT EXISTS dispatch_pages_task ON dispatch_pages (task_id);
CREATE INDEX IF NOT EXISTS dispatch_pages_tag ON dispatch_pages (tag);
CREATE INDEX IF NOT EXISTS dispatch_pages_update ON dispatch_pages (update_at);
CREATE TABLE IF NOT EXISTS dispatch_rings (
  person TEXT NOT NULL,
  reason TEXT NOT NULL,
  at     TEXT NOT NULL,
  rank   INTEGER NOT NULL,
  PRIMARY KEY (person, reason)
)
"""

# A page's states: waiting to go out, sent and unanswered, clearing (its alarm cleared; the note is still to go), told (it
# asks for no answer), over (the step it told someone about isn't theirs to do any more), then how it ended.
OPEN = ("waiting", "sent")
OPEN_STATES = "('waiting', 'sent')"
RAISED = "raised_"  # starts the id of a page about a knock-on more urgent than its case, which no rule can name

TEMPLATES: dict[str, dict[str, str]] = {
    "new": {"title": "{title}", "message": "{part}{urgency}{situation}. Tap to respond."},
    "new_many": {"title": "{count} new cases at {site}", "message": "{titles}"},
    "step": {"title": "For you: {task}", "message": "{urgency}{title}. {situation}."},  # a step that is one person's
    "unanswered": {
        "title": "Unanswered: {title}",
        "message": "{part}{urgency}{situation}. Nobody has answered.",
    },
    "unanswered_many": {"title": "{count} unanswered cases at {site}", "message": "{titles}"},
    "overdue": {"title": "Overdue: {title}", "message": "{task} was due at {due}."},
    "overdue_many": {"title": "{count} overdue at {site}", "message": "{titles}"},
    "cleared": {"title": "Cleared: {title}", "message": "At {site}, from {since} to {until}. Nothing to do."},
    "cleared_many": {"title": "{count} cleared at {site}", "message": "{titles}"},
}
NEWS = timedelta(minutes=10)  # a quiet page about something longer ago than this isn't worth sending
FRESH = timedelta(minutes=2)  # a page with a reading older than this says when it was read
LOUD = (Priority.HIGH, Priority.URGENT)  # priorities a page names: "normal" reads as if nothing is wrong
SHORT = 120  # characters of a note that a reminder's title has
LISTED = 3  # titles a page about several cases spells out before it says how many more


def _fill(template: str, values: dict[str, Any], fallback: str) -> str:
    """A deployment's template filled in, or ``fallback``: a page with plainer words beats no page."""
    try:
        return template.format_map(_Safe(values))
    except (KeyError, IndexError, AttributeError, TypeError, ValueError) as e:
        log.warning("page template %r doesn't fit (%s); saying %r", template, e, fallback)
        return fallback


def _site(source: dict[str, Any], case: Case) -> str:
    """The site a page is about: the one the event names, or else the one that said it."""
    return str(source.get("about_site") or source.get("site") or case.site)


def site_of(case: Case) -> str:
    """The site a case is about."""
    return _site(case.data.get("_source") or {}, case)


def _own_step(r: dict[str, Any]) -> bool:
    """Whether a page tells one person that a step opened as theirs."""
    return r["reason"] == "new" and r["person"] is not None


def _to_its_holder(r: dict[str, Any]) -> bool:
    """Whether a page told whoever has a step about it: that it is theirs, or late."""
    return r["reason"] in ("new", "overdue") and r["person"] is not None and r["task_id"] is not None


def _number(v: float, beside: float | None = None) -> str:
    """A reading as a person says it: 57.2 rather than 57.2000003, with more decimals when it needs them to stay on its
    own side of ``beside``, the limit it is past. Three digits when it is small, one decimal when it isn't."""
    if v and not 1e-6 <= abs(v) < 1e12:
        return f"{v:.6g}"
    places = 1 if abs(v) >= 10 or not v else 2 - math.floor(math.log10(abs(v)))
    if beside is not None and v != beside:
        while places < 12 and (round(v, places) == beside or (round(v, places) > beside) != (v > beside)):
            places += 1
    said = f"{v:.{places}f}"
    return said.rstrip("0").rstrip(".") if "." in said else said


def _finite(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    try:
        return float(v) if math.isfinite(v) else None
    except OverflowError:  # a whole number too big for a float
        return None


def _instant(v: Any) -> datetime | None:
    """A time out of someone's payload, in UTC when it names no zone, or None when it isn't one."""
    try:
        t = parse_time(v) if isinstance(v, str) else None
    except ValueError:
        return None
    if t is None or not 1970 <= t.year < 9999:  # a time at the edge of the calendar fits no time zone
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class Level(Model):
    """One rung of a queue's escalation: the role to page, and how long after the rung before it."""

    to: str
    after: str = "0s"

    @field_validator("after")
    @classmethod
    def _after(cls, v: str) -> str:
        parse_duration(v)
        return v


class Template(Model):
    title: str | None = None
    message: str | None = None


class NotTo(Model):
    """The field that names who can't answer an event's page, such as whoever asked for the command to approve."""

    person: str
    unless: dict[str, Any] = Field(default_factory=dict)  # as a rule's ``when``: then they can after all

    def named(self, env: Envelope) -> str | None:
        said = lookup(env, self.person)
        return said if isinstance(said, str) and said and not (self.unless and fits(env, self.unless)) else None


class PageRule(Model):
    """An event of another piece that a person has to hear about, such as a command that waits or expired."""

    name: str
    match: str
    when: dict[str, Any] = Field(default_factory=dict)
    answered_by: list[str] = Field(default_factory=list)
    ref: str = "id"
    to: str | None = None
    person: str | None = None  # the field that names the one person to page, such as data.placed_by
    not_to: NotTo | None = None
    about: Literal["case", "command"] = "case"
    title: str
    message: str = ""
    mark: str | None = None
    quiet: bool = False

    @model_validator(mode="after")
    def _nothing_to_answer(self) -> PageRule:
        if self.quiet and (not self.to or self.answered_by or self.mark):
            raise ValueError(f"page rule {self.name!r} is quiet: it needs a `to`, and takes no answered_by or mark")
        if self.person and not self.to:
            raise ValueError(f"page rule {self.name!r} pages a person the event names: it needs a `to` for when it names nobody")
        if self.not_to and (not self.to or self.person):
            raise ValueError(f"page rule {self.name!r} leaves out somebody (not_to): it needs a `to`, and takes no person")
        return self

    @field_validator("match")
    @classmethod
    def _match(cls, v: str) -> str:
        return str(check_pattern(v))

    def pages_for(self, env: Envelope) -> bool:
        """Whether this event is one it pages for, not one that answers it."""
        return matches(self.match, str(env.subject)) and fits(env, self.when)

    def names_the_thing(self) -> bool:
        """Whether its words say what the event is about, by name."""
        return any("{thing}" in words for words in (self.title, self.message, self.mark or ""))

    @field_validator("answered_by")
    @classmethod
    def _answered(cls, v: list[str]) -> list[str]:
        return [check_pattern(p) for p in v]

    def patterns(self) -> list[str]:
        return [self.match, *self.answered_by]


class PagingConfig(Model):
    escalation: dict[str, list[Level]] = Field(default_factory=dict)
    batch: str = "30s"
    sweep: str = "5s"
    settle: str = "10s"
    cleared: Literal["note", "drop"] = "note"
    templates: dict[str, Template] = Field(default_factory=dict)
    events: list[PageRule] = Field(default_factory=list)

    @field_validator("batch", "sweep", "settle")
    @classmethod
    def _duration(cls, v: str) -> str:
        parse_duration(v)
        return v

    @field_validator("escalation")
    @classmethod
    def _levels(cls, v: dict[str, list[Level]]) -> dict[str, list[Level]]:
        if empty := [q for q, levels in v.items() if not levels]:
            raise ValueError(f"escalation for {empty} needs at least one level")
        return v

    @field_validator("templates")
    @classmethod
    def _known(cls, v: dict[str, Template]) -> dict[str, Template]:
        if bad := sorted(set(v) - set(TEMPLATES)):
            raise ValueError(f"no page template {bad} (have: {sorted(TEMPLATES)})")
        return v


class Paging:
    """The notification policy, run over the service's own tables. What changes a page runs in the caller's
    transaction, beside the change to the work; :meth:`tick` sends each page in one of its own."""

    def __init__(self, svc: DispatchService, cfg: PagingConfig) -> None:
        self.svc = svc
        self.cfg = cfg
        self.db = svc.db
        self.batch = parse_duration(cfg.batch)
        self.settle = parse_duration(cfg.settle)
        svc.db.script(DDL)

    def use(self, cfg: PagingConfig) -> None:
        """Go by another escalation and other page rules, from now on."""
        self.cfg = cfg

    # -- what needs a page -------------------------------------------------------------------------------------
    def levels(self, queue: str) -> list[Level]:
        """A queue's escalation, or just whoever holds the role when it has none."""
        return self.cfg.escalation.get(queue) or [Level(to=queue)]

    def _add(
        self,
        ref: str,
        reason: str,
        *,
        case: Case | None,
        task: Task | None = None,
        queue: str | None = None,
        person: str | None = None,
        about: str = "case",
        title: str | None = None,
        message: str | None = None,
        data: dict[str, Any] | None = None,
        priority: Priority = Priority.NORMAL,
        cause: str | None = None,
        published: datetime | None = None,
        prefix: str = "page_",
    ) -> None:
        t = now()
        first = parse_duration(self.levels(queue)[0].after) if queue else timedelta(0)
        if published and t - published > self.settle:  # a backlog: its close or its answer may be right behind it
            first = max(first, self.settle)
        self.db.execute(
            "INSERT INTO dispatch_pages (id, ref, case_id, task_id, reason, queue, person, about, title, message, data, "
            "cause, priority, state, next_at, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?, ?)",
            (
                f"{prefix}{new_id()}",
                ref,
                case.id if case else None,
                task.id if task else None,
                reason,
                queue,
                person,
                about,
                title,
                message,
                dumps(data or {}),
                cause,
                priority.value,
                iso(t + first),
                iso(t),
            ),
        )

    def given(self, task: Task, case: Case, by: str) -> None:
        """A step opened as one person's: tell them once, unless what they just did opened it."""
        if task.assignee and task.assignee != by and ActorKind.of(task.assignee) is ActorKind.PERSON:
            sent = parse_time((case.data.get("_source") or {}).get("sent"))
            published = sent if sent and case.opened - sent > self.settle else None  # late when it came, not since
            person, priority = task.assignee, task.priority
            self._add(task.id, "new", case=case, task=task, person=person, priority=priority, published=published)

    def waiting(self, task: Task, case: Case, *, ring: bool = False) -> None:
        """A task is waiting in a queue: page it when the queue has an escalation, or a person said that this one goes there, or
        with ``ring``, for a step that Dispatch itself found a role for."""
        asked = ring or task.queue and (task.queue == case.data.get("_to") or "_not_heard" in case.data)
        if task.assignee is None and not str(task.queue).startswith("agent:") and (task.queue in self.cfg.escalation or asked):
            published = parse_time((case.data.get("_source") or {}).get("sent"))
            self._add(task.id, "new", case=case, task=task, queue=task.queue, priority=task.priority, published=published,
                      data=self._cannot(case))  # fmt: skip

    def overdue(self, task: Task, case: Case) -> None:
        """A task ran past its SLA: tell the queue it is in now, or the person who has it."""
        self.answer(task.id, "sla", "escalated")
        if task.assignee is not None:
            if not task.assignee.startswith("agent:"):
                self._add(task.id, "overdue", case=case, task=task, person=task.assignee, priority=task.priority)
        elif task.queue and not task.queue.startswith("agent:"):
            self._add(
                task.id, "overdue", case=case, task=task, queue=task.queue, priority=task.priority, data=self._cannot(case)
            )

    def reaches(self, queue: str, but: str, at: datetime) -> bool:
        """Whether a page to a queue would ring somebody now, other than one person."""
        return any(p != but for level in self.levels(queue) for p in self.svc.on_call(level.to, at).people)

    def about(self, case: Case) -> bool:
        """Whether anybody was or will be told of a case."""
        return self.db.one("SELECT id FROM dispatch_pages WHERE case_id = ?", (case.id,)) is not None

    def missing(self, case: Case, queue: str) -> None:
        """Nobody's step says that somebody is missing, such as while an agent has it: a role hears all the same."""
        message = "Nobody has heard from them. Tap to respond."
        self._add(f"missing:{case.id}", "event", case=case, queue=queue, title=case.title, message=message,
                  data=self._cannot(case), priority=case.priority)  # fmt: skip

    @staticmethod
    def _cannot(case: Case) -> dict[str, Any]:
        """Whoever a case says is missing doesn't answer the page about it, even while they are on call."""
        return {"not_to": who} if (who := case.data.get("_not_heard")) else {}

    def reprioritized(self, case: Case, priority: Priority) -> None:
        """A case's page is as urgent as the case is now."""
        self.db.execute(
            f"UPDATE dispatch_pages SET priority = ? WHERE case_id = ? AND state IN {OPEN_STATES}", (priority.value, case.id)
        )

    def joined(self, case: Case) -> None:
        """A knock-on joined the case: its unanswered page is brought up to date, quietly, once the burst is over."""
        self.db.execute(
            "UPDATE dispatch_pages SET update_at = ? WHERE case_id = ? AND state = 'sent' AND update_at IS NULL "
            "AND reason != 'event'",
            (iso(now() + self.batch), case.id),
        )

    def raised(self, case: Case, alert: str, priority: Priority, start: dict[str, Any]) -> None:
        """A knock-on more urgent than the case it joined rings (relay#340), with a page of its own named for the alarm:
        the root's is answered, or was heard as less urgent. Who it goes to is settled as it goes out (:meth:`_on_it`).
        A case can only be raised a few times, so a flood of knock-ons still rings once."""
        site = _site(start.get("source") or {}, case)
        message = f"{priority.value.capitalize()} priority. At {site}. It joined an open case: {case.title}."
        self._rings(case, alert, start, priority, message)

    def _rings(
        self, case: Case, alert: str, start: dict[str, Any], priority: Priority, message: str, *, afresh: bool = False
    ) -> None:
        self._add(
            f"raised:{case.id}:{alert}",
            "event",
            case=case,
            title=start["title"],
            message=message,
            data={"alert": alert, "queues": [start.get("to"), start.get("queue")], "afresh": afresh,
                  "began": (start.get("source") or {}).get("time")},  # fmt: skip
            priority=priority,
            published=parse_time((start.get("source") or {}).get("sent")),
            prefix=RAISED,
        )

    def _on_it(self, r: dict[str, Any], at: datetime) -> tuple[list[str], str | None]:
        """Who a raised page goes to: whoever has the case's step, or theirs and whoever accepted it while several
        teams have one, else everyone paged about it and not answered yet (not
        when it rings ``afresh``: that was before the case was set aside, maybe weeks ago), else the first role that someone
        holds now, which then climbs its levels like any other: the one the step waits for, where the alarm would have gone
        by itself, then those of the process."""
        case = self.svc.case(r["case_id"])
        steps_now = self.svc.peoples_steps(case)
        task = next(iter(steps_now), None)
        if have := [t.assignee for t in steps_now if t.assignee]:
            owner = case.data.get("assignee") if len(steps_now) > 1 else None
            person = owner and ActorKind.of(owner) is ActorKind.PERSON
            return list(dict.fromkeys([*([str(owner)] if person else []), *have])), None
        if task is None and (has := case.data.get("assignee")):  # an agent has the step
            return [has], None
        asked = self.db.query(
            "SELECT paged FROM dispatch_pages WHERE case_id = ? AND state = 'sent' AND reason != 'event' ORDER BY created, id",
            (case.id,),
        )
        people = list(dict.fromkeys(p for x in asked for p in loads(x["paged"])))
        if people and not loads(r["data"]).get("afresh"):
            return people, None
        known = case.process in self.svc.processes  # a setup may have taken it away since
        steps = self.svc.processes.get(case.process).describe().get("steps") or [] if known else []
        roles = [
            task.queue if task else None,
            *loads(r["data"])["queues"],
            *(x.get(k) for k in ("role", "escalate_to") for x in steps if isinstance(x, dict)),
            self.svc.cfg.default_queue,
        ]
        named = [q for q in dict.fromkeys(roles) if q and not q.startswith("agent:")]
        held = (q for q in named if any(self.svc.on_call(x.to, at).people for x in self.levels(q)))
        return [], next(held, named[0])

    def _over(self, r: dict[str, Any]) -> bool:
        """Whether a raised page has nothing left to say: its alarm cleared, or its case is closed."""
        if not r["id"].startswith(RAISED):
            return False
        case = self.svc.case(r["case_id"])
        alerts = case.data.get("_alerts") or {}
        return case.state is not CaseState.OPEN or alerts.get(loads(r["data"])["alert"]) != "open"

    def _held(self, r: dict[str, Any], at: datetime | None = None) -> bool:
        """Whether a page is about a case whose alarms are shelved or whose repair is deferred, or is a page rule's about an alarm
        that is shelved. What another piece asks about such a case, such as a command to approve, still goes out.
        After Dispatch was put back from a backup, every page about what began before the old one stopped waits a while."""
        if r["state"] == "clearing":
            return False
        if self.svc.rebuilt.quiet_page(r, self.svc.case(r["case_id"]) if r["case_id"] else None, at):
            return True
        if r["reason"] == "event" and not r["id"].startswith(RAISED):
            about = loads(r["data"])
            return "alarm" in about and self.svc.shelf.covers(about["alarm"], about["entities"], about["site"])
        if r["case_id"] is None:
            return False
        case = self.svc.case(r["case_id"])
        return self.svc.shelf.aside(case) is not None or self.svc.recovery.quiet(case)

    def shelved(self) -> list[str]:
        """The unanswered pages of page rules about an alarm that is shelved."""
        rows = self.db.query("SELECT * FROM dispatch_pages WHERE state = 'sent' AND reason = 'event'")
        return [r["id"] for r in rows if not r["id"].startswith(RAISED) and self._held(r)]

    def ring_again(self, pages: list[str], at: datetime) -> None:
        """Ring those of ``pages`` whose alarm isn't shelved any more from their first level."""
        still = set(self.shelved())
        for page in pages:
            if page not in still:
                self.db.execute(
                    "UPDATE dispatch_pages SET state = 'waiting', level = 0, next_at = ? WHERE id = ?", (iso(at), page)
                )

    def back(self, case: Case, was: Aside, at: datetime, by: str) -> None:
        """A case isn't quiet any more and is still open: whoever has its step is told, unless they did it, and a page that
        nobody answered rings from its first level again."""
        steps = self.svc.peoples_steps(case)
        have = [t.assignee for t in steps if t.assignee] if steps else [case.data.get("assignee")]
        people = list(dict.fromkeys(p for p in have if p and ActorKind.of(p) is ActorKind.PERSON))
        for person in people:
            what = "put its repair off" if was.kind == "deferred" else "shelved its alarm"
            ended = f"{by} returned it early. " if ActorKind.of(by) is ActorKind.PERSON else ""
            if person != by:
                self._add(
                    f"back:{was.id}:{case.id}" + (f":{person}" if len(people) > 1 else ""),
                    "event",
                    case=case,
                    person=person,
                    title=f"Still open: {case.title}",
                    message=f"{ended}{was.by} {what} until {self._clock(was.until)}: {was.reason}",
                    data={} if ended else {"began": iso(was.until)},
                    priority=case.priority,
                )
        if people and all(t.assignee for t in steps):
            return
        self.db.execute(
            "UPDATE dispatch_pages SET state = 'waiting', level = 0, next_at = ? WHERE case_id = ? AND state = 'sent' "
            "AND reason != 'event'",
            (iso(at), case.id),
        )

    def broke(self, case: Case, alert: str, start: dict[str, Any], by: str, until: datetime) -> None:
        """An alarm that nobody set aside joined a case that ``by`` did. It rings as a raised one does, until it clears."""
        self._rings(
            case,
            alert,
            start,
            case.priority,
            f"It went off in a case that {by} set aside until {self._clock(until)}: {case.title}",
            afresh=True,
        )

    def after_rebuild(self, case: Case, alert: str, start: dict[str, Any]) -> None:
        """A new alarm joined a case whose own page waits, because Dispatch was put back from a backup. It rings as a raised
        one does."""
        message = f"It went off in a case from before Dispatch was put back from a backup: {case.title}"
        self._rings(case, alert, start, case.priority, message, afresh=True)

    def remind_of(self, note: ShiftNote, case: Case | None) -> None:
        """What its holder wanted to be reminded of, or took over with a shift."""
        whose = "You" if note.by == note.holder else note.by
        what = case.title if case else note.entity_name
        about = f"{what}. " if what else ""
        data = {"note_id": note.id, "site": self.svc.cfg.site, "began": iso(note.remind)}
        if case is None and (site := self.svc.exercise_of(note.holder)) is not None:
            data["exercise"] = site
        self._add(
            f"reminder:{note.id}:{iso(note.remind)}",
            "event",
            case=case,
            person=note.holder,
            about="case" if case else "note",
            title=f"Reminder: {note.text if len(note.text) <= SHORT else note.text[: SHORT - 1].rstrip() + '…'}",
            message=f"{about}{whose} wrote it at {self._clock(note.at)}.",
            data=data,
        )

    def fell_due(self, case: Case, ref: str, by: str, reason: str, due: datetime) -> None:
        """A repair is due and no step is a person's: whoever put it off hears."""
        self._add(
            f"due:{ref}",
            "event",
            case=case,
            person=by,
            title=f"Due now: {case.title}",
            message=f"You put its repair off until today: {reason}",
            data={"began": iso(due)},
            priority=case.priority,
        )

    def taken(self, task: Task, by: str) -> None:
        """A person took the case or its step, so the raised pages that rang a role climb no further. One that hasn't gone
        out yet still does, to them. One that rang another team, which has a step of its own open, still climbs."""
        if ActorKind.of(by) is not ActorKind.PERSON:
            return
        others = {
            t.queue for t in self.svc.peoples_steps(self.svc.case(task.case_id)) if t.id != task.id and t.assignee is None
        } - {task.queue}
        rows = self.db.query(
            "SELECT id, queue FROM dispatch_pages WHERE case_id = ? AND state = 'sent' AND id LIKE ?",
            (task.case_id, f"{RAISED}%"),
        )
        for r in rows:
            if r["queue"] is None or r["queue"] not in others:
                self.db.execute(
                    "UPDATE dispatch_pages SET state = 'answered', by = ?, settled = ?, next_at = NULL WHERE id = ?",
                    (by, iso(now()), r["id"]),
                )

    def remind(self, ref: str, person: str, site: str, title: str, message: str, *, entities: list[str]) -> None:
        """Ask one person to say something, such as that they are safe. It is about a place, not a case."""
        data: dict[str, Any] = {"site": site, "entities": entities}
        if self.svc.exercise(site) is not None:
            data["exercise"] = site
        self._add(
            ref, "event", case=None, person=person, about="visit", title=title, message=message, data=data, priority=Priority.HIGH
        )

    def second(
        self, ref: str, title: str, message: str, *, site: str | None, entities: list[str], queue: str | None = None,
        person: str | None = None,
    ) -> None:  # fmt: skip
        """A change that waits for a second person rings the role that agrees, and what became of it goes to whoever asked."""
        data: dict[str, Any] = {"site": site or self.svc.cfg.site, "entities": entities}
        if self.svc.exercise(site) is not None:
            data["exercise"] = site
        self._add(
            f"second:{ref}", "event", case=None, person=person, queue=queue, about="command", title=title, message=message,
            data=data,
        )  # fmt: skip

    def tell(
        self,
        ref: str,
        about: str,
        title: str,
        message: str,
        *,
        person: str | None,
        queue: str | None,
        data: dict[str, Any],
    ) -> None:
        """Something of Dispatch's own that a person, or whoever holds a role, has to hear about."""
        data = data | {"site": self.svc.cfg.site}
        self._add(ref, "event", case=None, person=person, queue=queue, about=about, title=title, message=message, data=data)

    # -- what ends one -----------------------------------------------------------------------------------------
    def answer(self, ref: str, by: str, state: str = "answered") -> None:
        """Someone took it: no more levels."""
        where = f"(ref = ? OR task_id = ?) AND state IN {OPEN_STATES}"
        rows = self.db.query(f"SELECT * FROM dispatch_pages WHERE {where}", (ref, ref))
        self.db.execute(
            f"UPDATE dispatch_pages SET state = ?, by = ?, settled = ?, next_at = NULL, update_at = NULL WHERE {where}",
            (state, by, iso(now()), ref, ref),
        )
        self._refresh({r["tag"] for r in rows})
        told = self.db.query("SELECT * FROM dispatch_pages WHERE task_id = ? AND state = 'told'", (ref,))
        self._not_theirs(told, by)

    def _not_theirs(self, told: list[dict[str, Any]], by: str) -> None:
        """Those of ``told`` about a step that isn't its holder's to do any more: the next tick takes them off the phone.
        One they only claimed stays, since the step is still theirs."""
        over = [r for r in told if _to_its_holder(r) and not self._has_it(r)]
        t = iso(now())
        for r in over:
            self.db.execute(
                "UPDATE dispatch_pages SET state = 'over', by = ?, settled = ?, update_at = ? WHERE id = ?", (by, t, t, r["id"])
            )

    def _has_it(self, r: dict[str, Any]) -> bool:
        """Whether the person a page told about their step still has it to do."""
        task = self.svc.task(r["task_id"])
        return task.state in (TaskState.READY, TaskState.CLAIMED) and task.assignee == r["person"]

    def case_ended(self, case: Case, by: str, *, cleared: bool) -> None:
        """The case is over. When its alarm cleared with nobody answering, whoever was or would have been paged gets a
        note instead, or nothing when the policy is ``drop`` and the page never left. A page about other cases too
        is brought up to date rather than replaced by a note."""
        rows = self.db.query(  # an event's page to a role, such as a command to approve, outlives the case
            f"SELECT * FROM dispatch_pages WHERE case_id = ? AND (task_id IS NOT NULL OR id LIKE ?) "
            f"AND state IN {OPEN_STATES}",
            (case.id, f"{RAISED}%"),
        )
        t = iso(now())
        for r in rows:
            alone = r["tag"] is None or all(x["case_id"] == case.id for x in self._on(r["tag"]))
            news = r["reason"] != "event" and not _own_step(r)  # whoever has the step isn't told that the alarm cleared
            tell = cleared and alone and news and (r["tag"] is not None or self.cfg.cleared == "note")
            self.db.execute(
                "UPDATE dispatch_pages SET state = ?, by = ?, settled = ?, next_at = ?, update_at = NULL WHERE id = ?",
                ("clearing" if tell else "cleared" if cleared else "answered", by, t, t if tell else None, r["id"]),
            )
        self._refresh({r["tag"] for r in rows})
        told = self.db.query("SELECT * FROM dispatch_pages WHERE case_id = ? AND state = 'told'", (case.id,))
        self._not_theirs(told, by)

    def _on(self, tag: str, *, sent: bool = False) -> list[dict[str, Any]]:
        """What the page under one tag still says: what nobody answered, and the steps it told someone about that are still
        theirs, each once. With ``sent``, only what has gone out."""
        rows = self.db.query(
            "SELECT * FROM dispatch_pages WHERE tag = ? AND state IN ('waiting', 'sent', 'told') ORDER BY created, id", (tag,)
        )
        told = {r["task_id"]: r["id"] for r in rows if r["state"] == "told" and _to_its_holder(r) and self._has_it(r)}
        states = ("sent",) if sent else OPEN
        return [r for r in rows if r["state"] in states or r["id"] in told.values()]

    def _refresh(self, tags: set[str | None], at: datetime | None = None) -> None:
        """Bring the pages under these tags up to date by the tick at ``at``, or the next one, if they still say something."""
        for tag in tags - {None}:
            for r in self._on(str(tag), sent=True):
                if r["reason"] != "event":
                    self.db.execute("UPDATE dispatch_pages SET update_at = ? WHERE id = ?", (iso(at or now()), r["id"]))

    def resume(self) -> None:
        """After a start: whatever came due while Dispatch was down waits for ``settle``, so an answer or a close in the
        backlog is read before anyone is rung."""
        over = iso(now() + self.settle)
        self.db.execute(
            "UPDATE dispatch_pages SET next_at = ? WHERE state IN ('waiting', 'sent', 'clearing') AND next_at < ?", (over, over)
        )

    def resend(self, kind: str, data: dict[str, Any]) -> bool:
        """What to do at a start with an event that was refused, so nobody heard it: whether to send it as it was. A
        page isn't. It rings again in today's words, to whoever is on now, once ``settle`` has let an answer in the
        backlog arrive; one that is over by then doesn't ring at all."""
        tag = data.get("tag")
        if kind == "work.page.updated":
            if data.get("withdraw"):  # unless another page has taken its place on their phone since
                return not {p for r in self._on(str(tag)) for p in loads(r["paged"])} & set(data.get("to") or [])
            self._refresh({tag})
            return False
        if kind != "work.page.requested":
            return True
        over = iso(now() + self.settle)
        for r in self.db.query("SELECT * FROM dispatch_pages WHERE tag = ? AND state IN ('sent', 'told')", (tag,)):
            if data.get("count", 1) == 1 and r["id"] != data.get("page_id") and not str(tag).startswith("pages_"):
                continue  # another page about the same case, which arrived; one about several has a tag of its own
            if r["state"] == "told" and not self._still_theirs(r):
                continue
            self.db.execute(
                "UPDATE dispatch_pages SET state = 'waiting', level = ?, next_at = ? WHERE id = ?",
                (max(int(r["level"]) - 1, 0), over, r["id"]),
            )
        return False

    def _still_theirs(self, r: dict[str, Any]) -> bool:
        """Whether the work someone was told about is still to do."""
        if r["task_id"]:
            task = self.svc.task(r["task_id"])
            if _own_step(r):  # one they have claimed since is one they know of
                return task.state is TaskState.READY and task.assignee == r["person"]
            return task.state in (TaskState.READY, TaskState.CLAIMED)
        return r["case_id"] is None or self.svc.case(r["case_id"]).state is CaseState.OPEN

    # -- other pieces' events ----------------------------------------------------------------------------------
    def event(
        self,
        rule: PageRule,
        env: Envelope,
        key: str | None = None,
        *,
        off: bool = False,
        thing: str | None = None,
        waited: bool = False,
    ) -> None:
        """An event a rule names: page for it, mark the step it is about, or note that it was answered. ``key`` keeps
        the pages of rules that share a name apart. A rule that is ``off`` only notes what was answered.
        ``thing`` is what Lattice calls the thing the event is about; its id says which one it is without that.
        One that ``waited`` here is about something that is still so, however long ago it began."""
        subject = str(env.subject)
        ref = f"{key or rule.name}:{lookup(env, rule.ref) or env.id}"
        if not rule.pages_for(env):
            if any(matches(p, subject) for p in rule.answered_by):
                data = env.data if isinstance(env.data, dict) else {}
                self.answer(ref, str(data.get("by") or env.source.service))
            return
        if off or rule.quiet and not waited and now() - env.time > NEWS:
            return
        open_or_same = f"ref = ? AND (cause = ? OR state IN {OPEN_STATES})"
        if self.db.one(f"SELECT id FROM dispatch_pages WHERE {open_or_same}", (ref, env.id)):
            return  # the same message again, or more of what someone was already told
        case = self.svc.case_by_correlation(env.correlation)
        # of several teams' steps, the one whose command it is, or that of whoever asked for it
        asked, command = (str(x) if (x := lookup(env, f"data.{k}")) else None for k in ("requested_by", "command_id"))
        task = self.svc.open_step(case, asked, command) if case else None
        words = _Safe(
            site=self.svc.site_about(env),
            kind=env.kind,
            title=case.title if case else "",
            time=self._clock(env.time),
            thing=thing or next(iter(env.entities), "?"),
            data=_Safe(env.data if isinstance(env.data, dict) else {}),
        )
        if rule.mark and task and case:
            self.svc.mark_task(task, case, _fill(rule.mark, words, rule.name), actor=f"page:{rule.name}")
        queue = rule.to or (task.queue if task and task.assignee is None else None)
        person = None
        if case and not rule.to and queue is None:  # while an agent has the step, whoever accepted the case
            person = task.assignee if task else case.data.get("assignee")
        if rule.person and (named := self._named(rule, env)):
            queue, person = None, named
        priority = case.priority if case else Priority.NORMAL
        about = {"entities": env.entities, "correlation": env.correlation or env.id, "site": env.source.site,
                 "began": iso(env.time)}  # fmt: skip
        if rule.quiet:
            about["quiet"] = True
        if rule.not_to and (cannot := rule.not_to.named(env)):
            about["not_to"] = cannot
        if (site := self.svc.site_about(env)) and self.svc.exercise(site) is not None:
            about["exercise"] = site
        if isinstance(alarm := lookup(env, "data.record"), str) and alarm:
            about["alarm"] = alarm  # a person can shelve it
        there = self.svc.sites.step_of(env.correlation, asked, command) if case is None and not rule.to else None
        if there:  # a site works that case
            step = there["step"] or {}
            words["title"] = there["title"]
            person = step.get("assignee") or (None if step else there["data"].get("assignee"))
            queue = None if person else step.get("queue")
            priority = Priority(there["priority"])
        kept = {k: v for k, v in (env.data if isinstance(env.data, dict) else {}).items() if k.endswith("_id")}
        self._add(
            ref,
            "event",
            case=case,
            task=None if rule.to else task,
            queue=queue,
            person=person,
            about="triage" if rule.quiet and case is None and rule.about == "case" else rule.about,
            title=_fill(rule.title, words, rule.name),
            message=_fill(rule.message, words, ""),
            data=kept | about,
            priority=priority,
            cause=env.id,
            published=env.sent,
        )

    def _named(self, rule: PageRule, env: Envelope) -> str | None:
        """The person an event names. None when that is nobody here, and the rule's role hears instead."""
        said = lookup(env, str(rule.person))
        if not isinstance(said, str) or ActorKind.of(said) is not ActorKind.PERSON:
            return None
        try:
            self.svc.known(said)
        except LookupError as e:
            log.warning("page rule %s goes to %s: %s", rule.name, rule.to, e)
            return None
        return said

    # -- sending -----------------------------------------------------------------------------------------------
    def tick(self, at: datetime | None = None) -> int:
        """Send every page that is due. Pages to the same people for the same reason go as one, and once someone has
        been rung, the next go together when ``batch`` is over, unless one is more urgent."""
        at = at or now()
        rows = self.db.query(
            "SELECT * FROM dispatch_pages WHERE state IN ('waiting', 'sent', 'clearing') AND next_at IS NOT NULL "
            "AND next_at <= ? ORDER BY created, id",
            (iso(at),),
        )
        # first, because a new page can take the place of one that goes
        for r in self.db.query(
            "SELECT DISTINCT tag FROM dispatch_pages WHERE state = 'over' AND update_at <= ?", (iso(at),)
        ):
            self._alone(partial(self._take_off, r["tag"], at))
        steps: list[Callable[[], int]] = []
        groups: dict[tuple[str, bool, tuple[str, ...]], list[dict[str, Any]]] = {}
        for r in rows:
            try:
                if self._held(r, at):  # it goes out when the case isn't quiet any more
                    continue
                over, to = self._over(r), self._recipients(r, at)
            except Exception:  # one that can't be worked out never keeps the others from going
                log.exception("can't tell who page %s goes to", r["ref"])
                continue
            if over:
                steps.append(partial(self._drop, r))
                continue
            if to is None:
                steps.append(partial(self._unrouted, r))
                continue
            r["to"], r["role"], r["rung"] = to
            r["why"] = "cleared" if r["state"] == "clearing" else r["reason"]
            passed_over = not r["sent"] and loads(r["data"]).get("not_to")  # it is the first page, only not to who is missing
            if r["why"] in ("new", "overdue") and r["rung"] > 0 and not passed_over:
                r["why"] = "unanswered"
            # one says one thing, replaces a page, or is somebody's own step, which is in no triage queue
            if r["reason"] == "event" or _own_step(r) or (r["why"] == "cleared" and r["tag"]):
                steps.append(partial(self._send, [r], at))
            else:
                groups.setdefault((r["why"], self._exercise(r) is not None, tuple(r["to"])), []).append(r)
        steps += [partial(self._ring, why, list(people), group, at) for (why, _, people), group in groups.items()]
        sent = sum(self._alone(step) for step in steps)
        for r in self.db.query("SELECT DISTINCT tag FROM dispatch_pages WHERE update_at <= ?", (iso(at),)):
            self._alone(partial(self._update, r["tag"], at))
        return sent

    def _alone(self, step: Callable[[], int]) -> int:
        """One page in its own transaction: one that fails is logged and tried again, and the others still go."""
        try:
            with self.db.transaction():
                return step()
        except Exception:
            log.exception("a page failed")
            return 0

    def _ring(self, why: str, people: list[str], group: list[dict[str, Any]], at: datetime) -> int:
        go = self._not_too_soon(why, people, group, at)
        return self._send(go, at) if go else 0

    def _recipients(self, r: dict[str, Any], at: datetime) -> tuple[list[str], str | None, int] | None:
        """Who this page goes to now, under which role, and the level that is: the next level someone holds."""
        if r["state"] == "clearing" and loads(r["paged"]):
            return loads(r["paged"]), None, 0
        if r["person"] and r["person"] not in self.svc.off:
            return [r["person"]], None, 0
        if r["id"].startswith(RAISED) and not r["queue"]:
            people, r["queue"] = self._on_it(r, at)
            if people:
                return people, None, 0
        if r["queue"]:
            levels, cannot = self.levels(r["queue"]), loads(r["data"]).get("not_to")
            for i in range(int(r["level"]), len(levels)):
                if people := [p for p in self.svc.on_call(levels[i].to, at).people if p != cannot]:
                    return people, levels[i].to, i
            if cannot:
                return self._instead(r, levels, cannot)
        return None

    def _instead(self, r: dict[str, Any], levels: list[Level], cannot: str) -> tuple[list[str], str | None, int] | None:
        """Who hears when nobody on call but ``cannot`` could answer (#146): those who have the role and are off now, or else
        ``cannot``, to know that nobody will. None once the last level has rung."""
        last = len(levels) - 1
        if int(r["level"]) > last:
            return None
        for level in levels:
            if people := [p for p, held in self.svc.cfg.roles.items() if level.to in held and p not in {cannot, *self.svc.off}]:
                return people, level.to, last
        return None if loads(r["paged"]) else ([cannot], None, last)

    def _drop(self, r: dict[str, Any]) -> int:
        self.db.execute("UPDATE dispatch_pages SET state = 'cleared', next_at = NULL WHERE id = ?", (r["id"],))
        return 0

    def _unrouted(self, r: dict[str, Any]) -> int:
        """Nobody holds any role left to page: say so on Relay and in the log rather than lose it."""
        if r["state"] == "clearing":
            self.db.execute("UPDATE dispatch_pages SET state = 'cleared', next_at = NULL WHERE id = ?", (r["id"],))
            return 0
        log.error("nobody to page about %s: no one holds %s", r["ref"], r["queue"] or "the step")
        state = r["state"] if r["sent"] else "unrouted"
        self.db.execute("UPDATE dispatch_pages SET state = ?, next_at = NULL WHERE id = ?", (state, r["id"]))
        self._record("page.unrouted", [r], {"page_id": r["id"], "queue": r["queue"], "reason": r["reason"]})
        return 0

    def _not_too_soon(self, why: str, people: list[str], group: list[dict[str, Any]], at: datetime) -> list[dict[str, Any]]:
        marks = ",".join("?" for _ in people)
        clearing = why == "cleared"
        if self._exercise(group[0]) is not None:  # what isn't real never holds up a page about something that is
            why = f"exercise {why}"
        rings = self.db.query(
            f"SELECT * FROM dispatch_rings WHERE reason = ? AND at > ? AND person IN ({marks})",
            (why, iso(at - self.batch), *people),
        )
        go = group
        if rings:
            rank = min(int(x["rank"]) for x in rings)
            go = [r for r in group if not clearing and Priority(r["priority"]).rank < rank]
            over = max(parse_time(x["at"]) or at for x in rings) + self.batch
            for r in group:
                if r not in go:
                    self.db.execute("UPDATE dispatch_pages SET next_at = ? WHERE id = ?", (iso(over), r["id"]))
        if go:
            top = min(Priority(r["priority"]).rank for r in go)
            for p in people:
                self.db.execute(
                    "INSERT INTO dispatch_rings (person, reason, at, rank) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (person, reason) DO UPDATE SET at = excluded.at, rank = excluded.rank",
                    (p, why, iso(at), top),
                )
        return go

    def _send(self, rows: list[dict[str, Any]], at: datetime) -> int:
        """One page for ``rows``, which share who it goes to and why."""
        first = rows[0]
        clearing = first["why"] == "cleared"
        quiet = bool(loads(first["data"]).get("quiet"))  # an event's, so it is alone
        if quiet and at - (parse_time(first["created"]) or at) > NEWS:  # Dispatch was down, or nobody could be reached
            self.db.execute("UPDATE dispatch_pages SET state = 'cleared', next_at = NULL WHERE id = ?", (first["id"],))
            return 0
        tag = self._tag(rows)
        left = {r["tag"]: loads(r["paged"]) for r in rows if r["tag"] and r["tag"] != tag}
        for r in rows:
            r["tag"] = tag
            paged = list(dict.fromkeys([*loads(r["paged"]), *first["to"]]))
            levels = self.levels(r["queue"]) if r["queue"] else []
            rung = int(r["rung"]) + 1
            more = not clearing and not quiet and rung < len(levels)
            asks = r["queue"] and not quiet  # who has it already isn't asked twice
            state = "cleared" if clearing else "sent" if asks else "told"
            self.db.execute(
                "UPDATE dispatch_pages SET state = ?, level = ?, next_at = ?, update_at = NULL, tag = ?, paged = ?, queue = ?, "
                "sent = COALESCE(sent, ?) WHERE id = ?",
                (
                    state,
                    rung,
                    iso(at + parse_duration(levels[rung].after)) if more else None,
                    tag,
                    dumps(paged),
                    r["queue"],
                    iso(at),
                    r["id"],
                ),
            )
        withdraw = clearing and self.cfg.cleared == "drop"
        body = self._body(rows, first["why"], first["to"], at) | {"role": first["role"], "level": int(first["rung"])}
        kind = "page.cleared" if clearing else "page.requested"
        self._record(kind, rows, body | {"quiet": clearing or quiet, "withdraw": withdraw, "final": clearing or quiet})
        for old, paged in left.items():  # these cases moved to another page: the one they were on goes, or says less
            if not self._on(old):
                gone = body | {"tag": old, "to": paged, "quiet": True, "withdraw": True, "final": True}
                self._record("page.updated", rows, gone)
        self._refresh(set(left))
        return 1

    def _tag(self, rows: list[dict[str, Any]]) -> str:
        """What the page replaces on a phone: the one page these cases are on already, when they are all of it, so the
        next level takes its place. Otherwise a new one, so it can't replace a page that still says something else."""
        tags = {r["tag"] for r in rows}
        if len(tags) == 1 and (tag := tags.pop()):
            if {x["id"] for x in self._on(tag)} <= {r["id"] for r in rows}:
                return str(tag)
        if len(rows) > 1:
            return f"pages_{new_id()}"
        r = rows[0]
        if r["reason"] == "event":
            return str(r["ref"])
        if any(x["task_id"] != r["task_id"] for x in self._on(str(r["case_id"]))):  # another team's page about this case
            return str(r["task_id"])
        return str(r["case_id"])

    def _take_off(self, tag: str, at: datetime) -> int:
        """Take a page off the phone of whoever had the step it was about, or say what is left when it was about several."""
        gone = self.db.query(
            "SELECT * FROM dispatch_pages WHERE tag = ? AND state = 'over' AND update_at IS NOT NULL ORDER BY created, id", (tag,)
        )
        for r in gone:
            self.db.execute("UPDATE dispatch_pages SET update_at = NULL WHERE id = ?", (r["id"],))
        had = dict.fromkeys(p for r in gone for p in loads(r["paged"]))
        have = {p for r in self._on(tag, sent=True) for p in loads(r["paged"])}  # it still says something to them
        if have & set(had):
            self._refresh({tag}, at)
        people = [p for p in had if p not in have]
        if not people:
            return 0
        body = self._body(gone[:1], gone[0]["reason"], people, at)
        self._record("page.updated", gone[:1], body | {"quiet": True, "withdraw": True, "final": True})
        return 0

    def _update(self, tag: str, at: datetime) -> int:
        """Say again, without a sound, what an unanswered page is about now."""
        self.db.execute("UPDATE dispatch_pages SET update_at = NULL WHERE tag = ?", (tag,))
        rows = [r for r in self._on(tag, sent=True) if r["reason"] != "event"]
        if rows:
            why = rows[0]["reason"] if int(rows[0]["level"]) <= 1 else "unanswered"
            body = self._body(rows, why, loads(rows[0]["paged"]), at)
            self._record("page.updated", rows, body | {"quiet": True, "withdraw": False, "final": False})
        return len(rows)

    # -- words -------------------------------------------------------------------------------------------------
    def _clock(self, t: datetime | None) -> str:
        """A time as the people on the rota read it, with the day when it isn't today."""
        if t is None:
            return "?"
        tz = self.svc.cfg.on_call.tz
        local = t.astimezone(tz)
        return local.strftime("%H:%M" if local.date() == now().astimezone(tz).date() else "%b %d %H:%M")

    def _situation(self, reading: Any, site: str, since: str, at: datetime) -> str:
        """What is wrong, in the reading's own numbers when the alarm brought one with a unit: ``57 °F at lake, below 60
        since 05:50``. Without a unit a number says little to a person (a door's 1), so only where and since when."""
        r = reading if isinstance(reading, dict) else {}
        value, limit, unit = _finite(r.get("value")), _finite(r.get("limit")), r.get("unit")
        if value is None or not unit or not isinstance(unit, str):
            return f"At {site} since {since}"
        read = _instant(r.get("at"))
        then = f" at {self._clock(read)}" if read and at - read > FRESH else ""
        said = f"{_number(value, limit)}{'' if unit == '%' else ' '}{unit}{then} at {site}"
        if limit is None or r.get("side") not in ("below", "above"):
            return f"{said}, since {since}"
        crossed = _instant(r.get("since"))
        return f"{said}, {r['side']} {limit:.10g} since {self._clock(crossed) if crossed else since}"

    def _words(self, r: dict[str, Any], at: datetime) -> dict[str, Any]:
        case = self.svc.case(r["case_id"])
        task = self.svc.task(r["task_id"])
        source = case.data.get("_source") or {}
        n = self.db.one("SELECT COUNT(*) AS n FROM dispatch_alerts WHERE case_id = ? AND joined = 'grouped'", (case.id,))
        knock_ons = int(n["n"]) if n else 0
        more = f", with {knock_ons} knock-on alarm{'s' if knock_ons > 1 else ''}" if knock_ons else ""
        if case.data.get("_again_of"):
            more = ", still on after its case was closed" + more
        site = _site(source, case)
        since = self._clock(parse_time(source.get("time")) or case.opened)
        return {
            "title": case.title,
            "priority": case.priority.value.capitalize(),
            "urgency": f"{case.priority.value.capitalize()} priority. " if case.priority in LOUD else "",
            "situation": self._situation(case.data.get("reading"), site, since, at) + more,
            "site": site,
            "since": since,
            "until": self._clock(case.closed or at),
            "knock_ons": more,
            "task": task.title,
            "part": f"{task.title}. " if self.svc.has_branch(case, task) else "",  # which team's part of the case it is
            "due": self._clock(task.due),
            "process": case.process,
        }

    def _body(self, rows: list[dict[str, Any]], why: str, to: list[str], at: datetime) -> dict[str, Any]:
        """What the page says, and where a tap on it goes."""
        first = rows[0]
        out: dict[str, Any] = {
            "page_id": first["id"],
            "tag": first["tag"],
            "to": to,
            "reason": why,
            "about": first["about"],
            "at": iso(at),
            "count": len({r["case_id"] or r["id"] for r in rows}),
            "priority": min((Priority(r["priority"]) for r in rows), key=lambda p: p.rank).value,
        }
        if first["reason"] == "event":
            data = loads(first["data"])
            ids = {k: v for k, v in data.items() if k.endswith("_id")}
            nobody = to == [data.get("not_to")]  # who can't answer it is told that nobody else can
            title = f"Nobody else to answer: {first['title']}" if nobody else first["title"]
            return ids | out | {"title": title, "message": first["message"], "case_id": first["case_id"]}
        words = [self._words(r, at) for r in rows]
        values = dict(words[0])
        if len(rows) == 1:
            out |= {"case_id": first["case_id"], "task_id": first["task_id"]}
        elif out["count"] == 1:  # one person has several teams' parts of a case, which is one case to open
            out["case_id"] = first["case_id"]
            values["part"] = "".join(dict.fromkeys(w["part"] for w in words))
            values["task"] = " and ".join(dict.fromkeys(w["task"] for w in words))
        else:
            cases = [r["case_id"] for r in rows]
            words = [w for i, w in enumerate(words) if cases[i] not in cases[:i]]  # each case once
            sites = list(dict.fromkeys(w["site"] for w in words))
            rest = len(words) - LISTED
            values |= {
                "count": len(words),
                "site": " and ".join(sites) if len(sites) < 3 else f"{len(sites)} sites",
                "titles": "; ".join(w["title"] for w in words[:LISTED]) + (f"; and {rest} more" if rest > 0 else ""),
            }
            out |= {"about": "triage", "cases": list(dict.fromkeys(cases))}
        name = "step" if _own_step(first) else why if out["count"] == 1 else f"{why}_many"
        for part in ("title", "message"):
            standard = TEMPLATES[name][part].format_map(_Safe(values))
            template = getattr(self.cfg.templates.get(name), part, None)
            out[part] = _fill(template, values, standard) if template else standard
        return out

    def _exercise(self, r: dict[str, Any]) -> set[str] | None:
        """Who hears a page about an exercise as they would a real one. None when it is about something real."""
        site = site_of(self.svc.case(r["case_id"])) if r["case_id"] else loads(r["data"]).get("exercise")
        if not site or (part := self.svc.exercise(site)) is None:
            return set() if site and not r["case_id"] else None
        return part | self.svc.seated(site)

    def _record(self, kind: str, rows: list[dict[str, Any]], body: dict[str, Any]) -> None:
        if (part := self._exercise(rows[0])) is not None:
            body = body | {"exercise": True}
            if "title" in body:
                body["title"] = f"Exercise: {body['title']}"
            if "quiet" in body and not set(body["to"]) <= part:
                body["quiet"] = True
        cases = [self.svc.case(r["case_id"]) for r in rows if r["case_id"]]
        data = loads(rows[0]["data"])
        entities = [e for c in cases for e in c.entities] or data.get("entities") or []
        self.svc.outbox.record(
            kind,
            cases[0].id if cases else rows[0]["ref"],
            {k: v for k, v in body.items() if v is not None},
            entities=list(dict.fromkeys(entities)),
            correlation=cases[0].correlation if cases else data.get("correlation"),
            actor="paging",
        )

    # -- reads -------------------------------------------------------------------------------------------------
    def of(self, case: Case) -> list[dict[str, Any]]:
        """Every page about a case: why, who it went to, and how it ended."""
        rows = self.db.query("SELECT * FROM dispatch_pages WHERE case_id = ? ORDER BY created, id", (case.id,))
        return [
            {
                "id": r["id"],
                "task_id": r["task_id"],
                "reason": r["reason"],
                "queue": r["queue"],
                "paged": loads(r["paged"]),
                "state": r["state"],
                "level": int(r["level"]),
                "sent": r["sent"],
                "next": r["next_at"] if case.state is CaseState.OPEN else None,
                "by": r["by"],
            }
            for r in rows
        ]
