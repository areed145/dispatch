"""The terminal console: Dispatch's main interface for a person, opened by ``dispatch`` with no command and served in the
browser at ``/`` by ``dispatch serve`` (:mod:`dispatch.terminal`).

It reads a running Dispatch over its HTTP API. ``1`` to ``5`` switch between Home, My work, Cases, On call
and Processes; the highlighted row is shown in full below its table. The keys act on that row, for the
person the console is opened as, and Dispatch decides. Built on `Textual <https://textual.textualize.io>`_, and laid out
for a phone as well as a wide terminal.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, TypeVar

from rich.console import RenderableType
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Button, DataTable, Footer, Header, Input, Label, Static, TabbedContent, TabPane

from . import console as C
from .console import (
    ACCENT,
    ACCENT_SOFT,
    BAD,
    CANVAS,
    DIM,
    GOOD,
    INK,
    LINE,
    NARROW,
    PANEL,
    WARN,
    Refused,
    Row,
    Server,
    Unreachable,
)
from .projects import Picking
from .settings import parse_duration

THEME = Theme(
    name="areed145-dark",
    dark=True,
    primary=ACCENT,
    secondary=ACCENT,
    accent=ACCENT,
    foreground=INK,
    background=CANVAS,
    surface=PANEL,
    panel=PANEL,
    success=GOOD,
    warning=WARN,
    error=BAD,
    variables={
        "block-cursor-background": ACCENT_SOFT,
        "block-cursor-foreground": INK,
        "block-cursor-text-style": "none",
        "footer-key-foreground": ACCENT,
        "border": LINE,
        "border-blurred": LINE,
    },
)
W = TypeVar("W", bound=Widget)
HOME = "home"
TO_TRIAGE = "to triage"
LOOK_BACK = "look back"


@dataclass(frozen=True)
class Field:
    """Something a person types for an action."""

    name: str
    hint: str
    needed: bool = False


@dataclass(frozen=True)
class Action:
    """One thing a key does to the highlighted row: the request it sends, with the person under ``who``."""

    key: str
    name: str
    says: str
    question: str
    path: str
    who: str
    fields: tuple[Field, ...] = ()
    method: str = "POST"
    body: Callable[[dict[str, str]], Row] = dict
    step: bool = False  # on a case: it is for one of the case's open steps, not the case
    facts: bool = False  # on a case that is over: ask with what happened in view


def _handoff(got: dict[str, str]) -> Row:
    """``kate``, ``queue:ops`` or ``agent:seer``, as the field Dispatch wants it in."""
    kind, _, name = got["to"].partition(":")
    to = {kind: name.strip()} if kind in ("queue", "agent") and name.strip() else {"person": got["to"]}
    return to | {"note": got.get("note", "")}


def _offer(got: dict[str, str]) -> Row:
    kind, _, name = got.pop("to").partition(":")
    to = {"role": name.strip()} if kind == "role" and name.strip() else {"person": f"{kind}:{name}" if name else kind}
    return to | {"note": got}


DECIDED, WHY = "what_was_decided", "why_it_was_decided"  # names no step's form has


def _decision_fields(decision: Row | None) -> list[Field]:
    """What to ask of a person who decides: one of the step's options, by its number, or words of their own."""
    options = (decision or {}).get("options") or []
    say = "why it isn't one of those, if it isn't" if options else "what made you choose that"
    hint = f"1 to {len(options)}, or your own words" if options else "what you chose to do, or that nothing was needed"
    return [Field(DECIDED, hint, True), Field(WHY, say, not options)]


def _decision(decision: Row | None, got: dict[str, str]) -> Row:
    """The typed decision, taken out of the rest of what was typed."""
    options = {str(i): o for i, o in enumerate((decision or {}).get("options") or [], 1)}
    said = got.pop(DECIDED)
    return {"decided": options.get(said, said), "why": got.pop(WHY, "")}


def _follow_ups(got: dict[str, str]) -> Row:
    """What is left to do, apart by semicolons."""
    return got | {"follow_ups": [x.strip() for x in got.pop("left_to_do", "").split(";") if x.strip()]}


ASIDE, STAYS = "set_aside_for", "or_stays_closed_because"  # names no step's form has
ANYWAY = "close_anyway_because"
SET_ASIDE = Action("", "shelve", "set aside", "", "/cases/{id}/shelve", "by")


def _left_on(left: Row | None, *, aside: bool) -> list[Field]:
    """What to ask of a person who closes a case with an alarm still on: whether to set it aside instead, or leave it closed."""
    if not left:
        return []
    out = [Field(ASIDE, "to keep it open and quiet instead, such as 4h")] if aside else []
    asks = left.get("may_stay_closed") and left.get("again_after_s")  # there is nothing to call off when none opens again
    return out + ([Field(STAYS, "only if nobody is to hear of it again")] if asks else [])


REASON = Field("reason", "what was it? the source learns from this")
TRIAGE = (
    Action("a", "accept", "accept", "Accept this case: you're on it?", "/cases/{id}/accept", "person"),
    Action("x", "decline", "false alarm", "Decline this case as a false alarm?", "/cases/{id}/decline", "by", (REASON,)),
    Action("m", "merge", "part of another", "Which case is this one part of?", "/cases/{id}/merge", "by",
           (Field("into", "the other case's id", True),)),
)  # fmt: skip
HANDOFF = Action(
    "o", "handoff", "hand off", "Hand this task to whom?", "/tasks/{id}/handoff", "by",
    (Field("to", "a person, queue:NAME or agent:NAME", True), Field("note", "what they should know")), body=_handoff,
)  # fmt: skip
CASE = (
    *TRIAGE,
    replace(HANDOFF, question="Hand this case's step to whom?", step=True),
    Action("p", "priority", "priority", "Change this case's priority?", "/cases/{id}", "actor",
           (Field("priority", "low, normal, high or urgent", True),), "PATCH", lambda got: {"priority": got["priority"].lower()}),
    Action("v", "decide", "decide", "What was decided on this case?", "/cases/{id}/decisions", "by",
           tuple(_decision_fields(None)), body=lambda got: _decision(None, got)),
    Action("b", "look_back", "look back", "What did you learn from this case?", "/cases/{id}/retrospective", "by",
           (Field("lesson", "what to do or check first next time", True), Field("why", "what made it happen, if you know"),
            Field("left_to_do", "each becomes a case of yours; put ; between them")), body=_follow_ups, facts=True),
    Action("n", "skip", "nothing to learn", "Nothing to learn from this case?", "/cases/{id}/retrospective/skip", "by",
           (Field("reason", "why not, if you like"),)),
    Action("e", "close", "close", "Close this case?", "/cases/{id}", "actor", (Field("close", "how it ended", True),), "PATCH"),
)  # fmt: skip
TASK = (
    Action("c", "claim", "claim", "Claim this task?", "/tasks/{id}/claim", "person"),
    Action("d", "complete", "done", "Complete this task?", "/tasks/{id}/complete", "by"),
    Action("l", "release", "release", "Put this task back in its queue?", "/tasks/{id}/release", "person"),
    HANDOFF,
)
NOTE = Action(".", "note", "note", "Write a note?", "/notes", "by",
              (Field("text", "what you noticed", True), Field("remind", "when to remind you: 20m, 15:00 or Friday")))  # fmt: skip
HANDOVER = (
    Action("a", "take", "accept", "Accept this handover: its work becomes yours?", "/handovers/{id}/accept", "person"),
    Action("x", "refuse", "decline", "Decline this handover?", "/handovers/{id}/decline", "by", (Field("reason", "why"),)),
    Action("w", "withdraw", "withdraw", "Take your own offer back?", "/handovers/{id}/withdraw", "person"),
    Action("o", "offer", "offer mine", "Offer everything you have to whom?", "/handovers", "by",
           (Field("to", "a person, or role:NAME", True), Field("summary", "written from your work when left out"),
            Field("watch", "what to keep an eye on"), Field("unusual", "anything out of the ordinary")), body=_offer),
)  # fmt: skip


def _on_call_view(r: Row) -> RenderableType:
    """A row of the On call tab in full: a handover, or a role."""
    return C.handover_view(r["handover"]) if "handover" in r else C.row_view(r["role"])


def takes(tid: str, name: str, row: Row, person: str | None) -> bool:
    """Whether a row is in a state that an action of this person is for. Dispatch still decides: it can have changed since it
    was read, and whether they hold a role isn't known here."""
    if tid == "on_call":
        if row.get("state") != "offered" or name == "withdraw":
            return row.get("state") == "offered" and row.get("by") == person
        return row.get("by") != person and row.get("person") in (None, person)
    if tid == "cases" and name == "decide":  # also on one that has ended
        return bool(row["state"] != TO_TRIAGE)
    if tid == "cases" and name in ("look_back", "skip"):
        owed = bool(row.get("retrospective_owed_by"))
        return owed or (name == "look_back" and row["state"] not in (TO_TRIAGE, "open") and row.get("triage") != "merged")
    if tid == "cases":
        return row["state"] == TO_TRIAGE if name in {a.name for a in TRIAGE} else row["state"] in (TO_TRIAGE, "open")
    if name == "claim":  # one that someone hands to them is still that person's: claiming it accepts it
        return row.get("state") != "claimed" or (row.get("offer") or {}).get("person") == person
    return name != "release" or (bool(row.get("assignee")) and row["assignee"] == person)


def _cases(pending: list[Row], newest: list[Row], owed: list[Row], big: list[Row]) -> list[Row]:
    """Every case once: those waiting for triage, those that closed before this person said what they decided, the big ones they
    haven't looked back on, then the open ones, then the closed, each as Dispatch orders them."""
    waiting = [c | {"state": TO_TRIAGE} for c in pending] + [c | {"state": "undecided"} for c in owed]
    ids = {c["id"] for c in waiting}
    waiting += [c | {"state": LOOK_BACK} for c in big if c["id"] not in ids]
    ids |= {c["id"] for c in big}
    rest = [c for c in newest if c["id"] not in ids]
    return waiting + [c for c in rest if c["state"] == "open"] + [c for c in rest if c["state"] != "open"]


def _on_call(roles: list[Row], handovers: list[Row]) -> list[Row]:
    """Who has the work: handovers waiting for an answer, then who holds each role, then the handovers already answered."""
    given = [
        {"what": f"handover from {h['by']}", "who": h.get("person") or f"whoever holds {h.get('role')}"}
        | {"until": h.get("due") if h["state"] == "offered" else None, "handover": h, "id": h["id"], "state": h["state"]}
        for h in handovers
    ]
    held = [
        {"what": r["role"], "who": r.get("people"), "state": "on call" if r.get("people") else "nobody"}
        | {"until": r.get("until"), "next": r.get("next"), "role": r, "id": f"role:{r['role']}"}
        for r in roles
    ]
    return [g for g in given if g["state"] == "offered"] + held + [g for g in given if g["state"] != "offered"]


@dataclass(frozen=True)
class List:
    """One tab: what it reads, its columns (a narrow screen shows only ``narrow``), its row's detail and its actions."""

    label: str
    path: str
    columns: tuple[str, ...]
    narrow: tuple[str, ...]
    key: str
    empty: str
    params: tuple[tuple[str, Any], ...] = ()
    actions: tuple[Action, ...] = ()
    case: str | None = None  # the row's field with the case to show below
    detail: Callable[[Row], RenderableType] = C.row_view


LISTS: dict[str, List] = {
    "work": List(
        "My work",
        "/work",
        ("case", "step", "priority", "due", "state", "queue", "assignee", "mark"),
        ("case", "due", "state"),
        "id",
        "nothing is waiting on you",
        actions=TASK,
        case="case_id",
    ),
    "cases": List(
        "Cases",
        "/cases",
        ("title", "state", "priority", "site", "process", "opened", "due", "occurrences", "outcome"),
        ("title", "state"),
        "id",
        "no cases yet",
        (("limit", 200),),
        CASE,
        "id",
    ),
    "on_call": List(
        "On call",
        "/api/on-call",
        ("what", "who", "state", "until", "next"),
        ("what", "who", "state"),
        "id",
        "nobody holds a role",
        actions=HANDOVER,
        detail=_on_call_view,
    ),
    "processes": List(
        "Processes",
        "/api/processes",
        ("name", "description"),
        ("name", "description"),
        "name",
        "no processes",
        detail=C.process_view,
    ),
}
TABS = [HOME, *LISTS]
MOVED = {"triage": "cases", "handovers": "on_call", "queues": HOME}  # tabs there used to be, and what has their rows now

# What Home reads. The Cases and On call tabs put some of these together.
AT_HOME: dict[str, List] = {
    "work": LISTS["work"],
    "triage": List(
        "To triage",
        "/cases",
        ("title", "priority", "site", "opened", "due", "occurrences"),
        ("title", "priority"),
        "id",
        "nothing to triage",
        (("triage", "pending"), ("state", "open"), ("limit", 200)),
    ),
    "handovers": List(
        "Handovers",
        "/handovers",
        ("by", "person", "role", "state", "offered", "due"),
        ("by", "person", "state"),
        "id",
        "no handovers yet",
    ),
    "queues": List("Queues", "/queues", ("queue", "waiting", "escalated"), ("queue", "waiting"), "queue", "every queue is empty"),
    "roles": List(
        "On call",
        "/api/on-call",
        ("role", "people", "source", "until", "next"),
        ("role", "people", "until"),
        "role",
        "nobody holds a role",
    ),
}

HELP = f"""[b {ACCENT}]Keys[/]

[b]1-5[/]    a tab, by its number
[b]\\[ ][/]    the tab before, the tab after
[b]↑ ↓[/]    move; the row is in full below
[b]tab[/]    to the detail below, and back
[b]/[/]      filter this tab
[b]t[/]      on Cases: only those to triage,
         and all again
[b]esc[/]    clear the filter
[b]r[/]      refresh now
[b].[/]      a note, on the highlighted case or
         on the shift, with a reminder
[b]N[/]      another project, or all of them,
         when there are several
[b]0[/]      go to another piece, when it is set up
[b]q[/]      quit
"""
ACTS = f"""
[b {ACCENT}]On the highlighted row[/]
[b]My work[/]
       [b]c[/] claim, [b]d[/] done, [b]l[/] release,
       [b]o[/] hand off
[b]Cases[/]
       [b]a[/] accept, [b]x[/] false alarm,
       [b]m[/] part of another case
       [b]o[/] hand off its step, whoever has it,
       [b]v[/] say what was decided,
       [b]b[/] look back on one that is over,
       [b]n[/] nothing to learn from it,
       [b]p[/] priority, [b]e[/] close
[b]On call, a handover[/]
       [b]a[/] accept, [b]x[/] decline,
       [b]w[/] withdraw, [b]o[/] offer yours
"""
PHONE = """
On a phone, tap a tab, a row or a key,
and swipe to scroll.

[dim]any key closes this[/]"""


class Splash(ModalScreen[None]):
    DEFAULT_CSS = f"""
    Splash {{ align: center middle; background: {CANVAS}; }}
    Splash > Static {{ width: auto; height: auto; }}
    """

    def compose(self) -> ComposeResult:
        yield Static(C.banner(self.app.size.width))

    def on_mount(self) -> None:
        self.set_timer(1.5, self.close)

    def close(self) -> None:
        if self.is_current:
            self.dismiss()

    def on_key(self, event: Any) -> None:
        event.stop()
        self.close()

    def on_click(self) -> None:
        self.close()


class Help(ModalScreen[None]):
    DEFAULT_CSS = f"""
    Help {{ align: center middle; background: {CANVAS} 60%; }}
    Help > VerticalScroll {{ width: 60; max-width: 96%; height: auto; max-height: 96%; padding: 1 2; background: {PANEL};
                             border: round {ACCENT}; }}
    """

    def __init__(self, read_only: bool = False) -> None:
        super().__init__()
        self.says = HELP + ("" if read_only else ACTS) + PHONE

    def compose(self) -> ComposeResult:
        yield VerticalScroll(Static(self.says))

    def close(self) -> None:
        if self.is_current:  # a second key can be waiting behind the one that closed it
            self.dismiss()

    def on_key(self, event: Any) -> None:
        event.stop()
        self.close()

    def on_click(self) -> None:
        self.close()


class Ask(ModalScreen["dict[str, str] | None"]):
    """A question before anything is sent: what will happen to what, and what the owner needs to know. Gives the typed
    fields, or None when the person thinks better of it."""

    DEFAULT_CSS = f"""
    Ask {{ align: center middle; background: {CANVAS} 60%; }}
    Ask > VerticalScroll {{ width: 64; max-width: 96%; height: auto; max-height: 96%; padding: 1 2; background: {PANEL};
                            border: round {ACCENT}; }}
    Ask Input {{ border: round {LINE}; background: {CANVAS}; }}
    Ask Input:focus {{ border: round {ACCENT}; }}
    Ask #what {{ color: {DIM}; margin-bottom: 1; }}
    Ask #missing {{ color: {BAD}; height: auto; }}
    Ask Horizontal {{ height: auto; margin-top: 1; }}
    Ask Button {{ margin-right: 2; min-width: 12; }}
    """
    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, question: str, about: str, send: str, fields: list[Field]) -> None:
        super().__init__()
        self.question, self.about, self.send = question, about, send
        self.fields = fields

    def compose(self) -> ComposeResult:
        with VerticalScroll(can_focus=False):
            yield Static(Text(self.question, style=f"bold {INK}"))
            yield Static(Text(self.about), id="what")
            for i, f in enumerate(self.fields):
                yield Label(Text(f.name.replace("_", " "), style=DIM))
                yield Input(placeholder=f.hint, id=f"field-{i}")
            yield Static(id="missing")
            with Horizontal():
                yield Button(Text(self.send.capitalize()), variant="primary", id="send")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query(Input if self.fields else Button).first().focus()

    @on(Input.Submitted)
    @on(Button.Pressed, "#send")
    def _send(self) -> None:
        if not self.is_current:  # a second Enter, waiting behind the one that sent it
            return
        got = {f.name: self.query_one(f"#field-{i}", Input).value.strip() for i, f in enumerate(self.fields)}
        missing = [f.name for f in self.fields if f.needed and not got[f.name]]
        if missing:
            self.query_one("#missing", Static).update(Text(f"fill in: {', '.join(missing)}"))
            return
        self.dismiss({k: v for k, v in got.items() if v})

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        if self.is_current:
            self.dismiss(None)


class Rows(DataTable[Any]):
    """A panel's table."""

    @property
    def key(self) -> str | None:
        """The highlighted row's key. The message that says it moved can still be on its way."""
        rows = self.ordered_rows
        return rows[self.cursor_row].key.value if 0 <= self.cursor_row < len(rows) else None


def pane_for(title: str, tid: str, read_only: bool) -> TabPane:
    """A list's tab: its table over the highlighted row in full. Its actions are keys in both, and come first in the
    footer, because a phone's footer shows only a few."""
    keys = [Binding(a.key, f"app.act('{a.name}')", a.says) for a in LISTS[tid].actions if not read_only]
    keys += [Binding("t", "app.triage", "to triage")] if tid == "cases" else []
    keys += [Binding("slash", "app.filter", "filter"), Binding("escape", "app.unfilter", "clear", show=False)]
    kind: type[TabPane] = type("ListPane", (TabPane,), {"BINDINGS": keys})
    table = Rows(id=f"{tid}-rows", cursor_type="row", cursor_foreground_priority="renderable")
    return kind(
        title, Static(classes="choices"), Vertical(table, VerticalScroll(Static(id=f"{tid}-detail"), classes="page")), id=tid
    )


class DispatchConsole(Picking[None]):
    TITLE = "dispatch"
    OPEN_SAYS = ("case is open", "cases are open")
    ENABLE_COMMAND_PALETTE = False
    CSS = f"""
    Screen {{ background: {CANVAS}; }}
    * {{ scrollbar-background: {CANVAS}; scrollbar-background-hover: {CANVAS}; scrollbar-corner-color: {CANVAS};
         scrollbar-color: {LINE}; }}
    Header {{ background: {PANEL}; color: {ACCENT}; }}
    Footer {{ background: {PANEL}; }}
    TabbedContent {{ height: 1fr; }}
    Tabs {{ background: {PANEL}; }}
    TabPane {{ padding: 0; }}
    DataTable {{ height: 1fr; background: {CANVAS}; border: round {LINE}; scrollbar-size: 1 1; }}
    DataTable:focus {{ border: round {ACCENT}; }}
    DataTable > .datatable--header {{ background: {PANEL}; color: {INK}; text-style: bold; }}
    DataTable > .datatable--cursor {{ background: {ACCENT_SOFT}; }}
    .page {{ height: 1fr; border: round {LINE}; padding: 0 1; scrollbar-size: 1 1; }}
    .page:focus {{ border: round {ACCENT}; }}
    #filter {{ display: none; height: 3; border: round {ACCENT}; background: {CANVAS}; }}
    #filter.open {{ display: block; }}
    #status {{ height: 1; padding: 0 1; background: {PANEL}; color: {DIM}; }}
    """
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("question_mark", "help", "keys"),
        *(Binding(str(i), f"tab_at({i})", f"tab {i}", show=False) for i in range(1, 10)),
        Binding("left_square_bracket", "step(-1)", "tab before", show=False),
        Binding("right_square_bracket", "step(1)", "tab after", show=False),
        Binding("r", "refresh", "refresh"),
        Binding("full_stop", "note", "note"),
    ]

    def __init__(
        self, server: Server, *, person: str | None = None, tab: str = HOME, splash: bool = True, read_only: bool = False,
        refresh: float = 5.0
    ) -> None:
        super().__init__()
        self.register_theme(THEME)
        self.theme = THEME.name
        self.server = server
        self.person = person
        self.first_tab = MOVED.get(tab, tab)
        self.only_triage = tab == "triage"
        self.splash = splash
        self.read_only = read_only
        self.every = refresh
        self.where = self.switch_base = server.url
        self.info: Row = {}
        self.home: Row = {}  # what Dispatch said about itself, for Home
        self.rows: dict[str, list[Row]] = {t: [] for t in LISTS}
        self.at_home: dict[str, list[Row]] = {t: [] for t in AT_HOME}
        self.filters: dict[str, str] = {}
        self.shown: dict[str, str] = {}  # the row each detail shows, by its key

    # -- layout --
    def compose(self) -> ComposeResult:
        yield Header(icon="")
        with TabbedContent(initial=self.first_tab, id="tabs"):
            with TabPane("1 Home", id=HOME):
                yield Static(classes="choices")
                with VerticalScroll(classes="page", id="home-page"):
                    yield Static(C.dim("asking Dispatch"), id="home-view")
            for i, (tid, spec) in enumerate(LISTS.items(), 2):
                yield pane_for(f"{i} {spec.label}", tid, self.read_only)
        yield Input(id="filter", placeholder="words to look for")
        yield Static(id="status")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.say("connecting")
        self._focus()
        if self.splash:
            self.push_screen(Splash(), lambda _: self.refresh_bindings())
        if self.is_web:  # a page starts without the focus, and the footer would hide the row's keys until a tap
            self.call_after_refresh(setattr, self, "app_focus", True)
        self.poll()

    async def on_unmount(self) -> None:
        await self.server.close()

    @property
    def tab(self) -> str:
        return self._base("#tabs", TabbedContent).active or self.first_tab

    def _table(self, tid: str) -> Rows:
        return self._base(f"#{tid}-rows", Rows)

    def _base(self, selector: str, kind: type[W]) -> W:
        """A widget of the main screen, also while the splash, the keys or a question cover it."""
        return self.screen_stack[0].query_one(selector, kind)

    def say(self, what: str, style: str = "") -> None:
        line = Text.assemble(
            (self.where, f"bold {ACCENT}"), ("  ·  ", DIM), (what, style or DIM), no_wrap=True, overflow="ellipsis"
        )
        self._base("#status", Static).update(line)

    def on_resize(self) -> None:
        self.call_after_refresh(self._redraw)

    def project_changed(self) -> None:
        self.rows = {t: [] for t in LISTS}  # the other project's
        self.home = {}
        self.poll()

    def _redraw(self) -> None:
        self.draw_choices()
        if self.tab == HOME:
            self._draw_home()
        else:
            self._draw(self.tab)

    # -- reading --
    @work(exclusive=True, group="poll")
    async def poll(self) -> None:
        """Read the current tab now and then every few seconds."""
        with contextlib.suppress(NoMatches):  # the console closed before the answer came
            while True:
                await self._read(self.tab)
                await asyncio.sleep(self.every)

    async def _read(self, tid: str) -> None:
        try:
            if not self.info:
                await self._read_who()
            self.projects_read(await self.server.get("/api/projects"))
            if tid == HOME:
                info, owed, big, *lists = await asyncio.gather(
                    self.server.get("/api/info"), self._owed(), self._owed("retrospective"), *map(self._ask, AT_HOME.values())
                )
                self.at_home = dict(zip(AT_HOME, lists, strict=True))
                self.home = info | {"owed": len(owed), "look_back": len(big)}
                self._draw_home()
            else:
                self.rows[tid] = await self._list(tid)
                self._draw(tid)
            self._summary(tid)
        except Unreachable as e:
            self.say(str(e), BAD)
        except (KeyError, TypeError, AttributeError):
            self.say(f"{self.server.url} answers, but not as Dispatch does", BAD)

    async def _read_who(self) -> None:
        """Who is at the console: whoever the token says, else whoever it was opened as."""
        info, me = await asyncio.gather(self.server.get("/api/info"), self.server.get("/api/me"))
        self.person = me["name"] or self.person
        self.where = self.sub_title = f"{info['site']} · {self.person or 'nobody'}" + (" (read only)" if self.read_only else "")
        self.info = info

    async def _list(self, tid: str) -> list[Row]:
        if tid == "cases":
            lists = (self._ask(AT_HOME["triage"]), self._ask(LISTS["cases"]), self._owed(), self._owed("retrospective"))
            return _cases(*await asyncio.gather(*lists))
        if tid == "on_call":
            return _on_call(*await asyncio.gather(self._ask(AT_HOME["roles"]), self._ask(AT_HOME["handovers"])))
        return await self._ask(LISTS[tid])

    async def _owed(self, what: str = "decision") -> list[Row]:
        """The cases that closed by themselves before this person said what they decided, or the big ones they haven't looked
        back on (``retrospective``)."""
        if not self.person:
            return []
        rows = await self.server.get("/cases", **{f"{what}_owed_by": self.person, "limit": 200}, **self.of_project)
        return [c for c in rows if c.get(f"{what}_owed_by") == self.person]  # an older Dispatch gives them all

    async def _ask(self, spec: List) -> list[Row]:
        if spec is LISTS["work"]:
            if not self.person:
                return []
            tasks, cases = await asyncio.gather(
                self.server.get(spec.path, **{"for": self.person}, **self.of_project),
                self.server.get("/cases", state="open", limit=1000, **self.of_project),
            )
            about = {c["id"]: c["title"] for c in cases}  # a task's own title is its step's, the same in every case
            return [t | {"case": about.get(t["case_id"], ""), "step": t["title"]} for t in tasks]
        return list(await self.server.get(spec.path, **dict(spec.params), **self.of_project))

    # -- drawing --
    def _draw_home(self) -> None:
        if self.home:
            narrow = self.size.width < NARROW
            lists = [(t, spec.label, spec.narrow if narrow else spec.columns) for t, spec in AT_HOME.items()]
            view = C.home_view(self.home, self.at_home, lists)
            self._base("#home-view", Static).update(view)

    def _visible(self, tid: str) -> dict[str, Row]:
        want = self.filters.get(tid, "").lower().split()
        key = LISTS[tid].key
        rows = self.rows[tid]
        if tid == "cases" and self.only_triage:
            rows = [r for r in rows if r["state"] == TO_TRIAGE]
        return {str(r[key]): r for r in rows if all(w in C.compact(r).lower() for w in want)}

    def _draw(self, tid: str) -> None:
        """Fill the list's table, staying on the selected row, and show that row in full."""
        spec, rows = LISTS[tid], self._visible(tid)
        t = self._table(tid)
        columns = C.with_something(spec.narrow if self.size.width < NARROW else spec.columns, rows.values())
        keys = list(rows)
        held = t.key or self.shown.get(tid)
        at = keys.index(held) if held in rows else min(t.cursor_row, len(keys) - 1) if held else 0
        top = t.scroll_y
        with self.batch_update(), t.prevent(DataTable.RowHighlighted):
            t.clear(columns=True)
            t.add_columns(*(C.label(c) for c in columns))
            for k, r in rows.items():
                t.add_row(*(C.cell(c, r.get(c)) for c in columns), key=k)
            if rows:
                t.move_cursor(row=at, animate=False, scroll=False)
                t.scroll_to(y=top if at else 0, animate=False)
        self._detail(tid, keys[at] if rows else None)

    def _detail(self, tid: str, key: str | None) -> None:
        """Show a row in full: the row itself at once, then the case it is about."""
        spec, view = LISTS[tid], self._base(f"#{tid}-detail", Static)
        self.refresh_bindings()  # which keys show depends on the row
        if key is None:
            self.shown.pop(tid, None)
            self.workers.cancel_group(self, "detail")
            nobody = tid == "work" and not self.person
            empty = "say who you are to see your work: dispatch --person NAME" if nobody else spec.empty
            if tid == "cases" and self.only_triage:
                empty = "nothing to triage: t shows every case"
            view.update(C.dim("nothing matches the filter" if self.filters.get(tid) else empty))
            return
        row = self._visible(tid)[key]
        if self.shown.get(tid) != key:
            self.shown[tid] = key
            view.update(spec.detail(row))
            if isinstance(view.parent, VerticalScroll):
                view.parent.scroll_home(animate=False)
        elif not spec.case:
            view.update(spec.detail(row))
        if spec.case:
            self._fetch(tid, key, str(row[spec.case]))

    @work(exclusive=True, group="detail")
    async def _fetch(self, tid: str, key: str, case_id: str) -> None:
        await asyncio.sleep(0.15)  # rows passed on the way to another aren't read
        with contextlib.suppress(NoMatches):  # the console closed before the answer came
            try:
                got = await self.server.get(f"/cases/{case_id}")
            except Unreachable as e:
                self.say(str(e), BAD)
                return
            if self.shown.get(tid) == key:
                self._base(f"#{tid}-detail", Static).update(C.case_view(got))

    @on(DataTable.RowHighlighted)
    def _moved(self, ev: DataTable.RowHighlighted) -> None:
        tid = (ev.data_table.id or "").removesuffix("-rows")
        key = self._table(tid).key  # where it is now, not where it was when this was sent
        if key and key != self.shown.get(tid) and key in self._visible(tid):
            self._detail(tid, key)

    def _summary(self, tid: str) -> None:
        if tid == HOME:
            if not self.home:
                return self.say("asking Dispatch")
            n = len(C.attention(self.home, self.at_home))
            return self.say(f"{n} thing{'s' if n > 1 else ''} to look at" if n else "nothing needs you")
        total, words = len(self.rows[tid]), self.filters.get(tid)
        what = f"{len(self._visible(tid)):,} of {total:,} match {words!r}" if words else f"{total:,}"
        if tid == "cases" and self.only_triage:
            match = f" match {words!r}" if words else ""
            what = f"{len(self._visible(tid)):,} to triage{match}, of {total:,}: t shows all"
        self.say(f"{LISTS[tid].label.lower()}: {what}")

    # -- acting --
    def _act_on(self, name: str) -> tuple[Action, Row] | None:
        """The action of this name on this tab, and the row it is for. None when the highlighted row doesn't take it."""
        tid = self.tab
        action = next((a for a in LISTS[tid].actions if a.name == name), None) if tid in LISTS else None
        if action is None or self.read_only:
            return None
        if "{id}" not in action.path:
            return action, {"title": "They get it once they accept; until then it stays yours."}
        row = self._visible(tid).get(self._table(tid).key or "")
        if tid == "on_call" and row is not None:  # a role takes none of them
            row = row.get("handover")
        return (action, row) if row is not None and takes(tid, name, row, self.person) else None

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Show and take only the keys that do something to the highlighted row."""
        if action == "act":
            return self._act_on(str(parameters[0])) is not None
        return super().check_action(action, parameters)

    def action_note(self) -> None:
        """Keep what a person noticed: on the highlighted case, or on the shift."""
        if self.read_only:
            return
        if not self.person:
            return self.notify("say who you are first: dispatch --person NAME", severity="warning")
        tid = self.tab
        row = (self._visible(tid).get(self._table(tid).key or "") if tid in ("cases", "work") else None) or {}
        case = row.get("id") if tid == "cases" else row.get("case_id")
        path = f"/cases/{case}/notes" if case else NOTE.path
        about = f"On the case: {row.get('title') if tid == 'cases' else row.get('case')}" if case else "On the shift."

        def answered(got: dict[str, str] | None) -> None:
            if got is not None:
                self._send(NOTE, path, dict(got))

        self.push_screen(Ask(NOTE.question, about, "keep it", list(NOTE.fields)), answered)

    def action_act(self, name: str) -> None:
        """Ask before sending: which row, and what Dispatch needs to know."""
        tid, found = self.tab, self._act_on(name)
        if found is None:
            return
        if not self.person:
            return self.notify("say who you are first: dispatch --person NAME", severity="warning")
        action, row = found
        if action.step:
            self._ask_step(action, tid, str(row["id"]))
            return
        if name == "close":
            self._ask_close(action, tid, str(row["id"]))
            return
        if action.facts:
            self._ask_back(action, tid, str(row["id"]))
            return
        fields = _form(row) if name == "complete" else list(action.fields)
        asked = row.get("decision") if name == "complete" else None
        if asked:
            fields = _decision_fields(asked) + fields
        left = row.get("still_on") if name == "complete" else None
        fields += _left_on(left, aside=False)
        missing = row.get("not_back") if name == "complete" else None
        if missing:
            fields.append(Field(ANYWAY, "leave empty to keep it open until they are back"))
        path = action.path.format(id=row.get("id"))

        def answered(got: dict[str, str] | None) -> None:
            if got is None:
                return
            made: Row = {"decision": _decision(asked, got)} if asked else {}
            if why := got.pop(STAYS, None):
                made["stay_closed"] = why
            if why := got.pop(ANYWAY, None):
                made["close_anyway"] = why
            self._send(action, path, {"result": _typed(row, got)} | made if name == "complete" else action.body(got))

        about = str(row.get("title") or "") or f"from {row.get('by')} to {row.get('person') or row.get('role')}"
        if row.get("case"):
            about = f"{row['case']}: {about}"
        options = [f"{i} {o}" for i, o in enumerate((asked or {}).get("options") or [], 1)]  # a line each: a phone is narrow
        about = "\n".join([about, *C.leaves_on(left), *C.not_back(missing), *options])
        self.push_screen(Ask(action.question, about, action.says, fields), answered)

    @work(group="act")
    async def _ask_step(self, action: Action, tid: str, case_id: str) -> None:
        """Ask about an open step of a case, whoever has it. The list has only the case, so its steps are read first."""
        try:
            case, held = await asyncio.gather(self.server.get(f"/cases/{case_id}"), self.server.get("/api/on-call"))
        except Unreachable as e:
            return self.notify(str(e), severity="warning", markup=False)
        if len(self.screen_stack) > 1 or self.tab != tid:  # they went on to something else meanwhile
            return
        steps = [t for t in case.get("tasks") or [] if t.get("state") in ("ready", "claimed")]
        if not steps:
            return self.notify("this case has no open step", severity="warning")
        which = {str(i): t for i, t in enumerate(steps, 1)}
        fields = list(action.fields)
        if queues := [f"queue:{r['role']}" for r in held if r.get("people")]:  # those somebody looks at
            fields[0] = replace(fields[0], hint=", ".join([*queues[:4], "agent:NAME or a person"]))
        about = f"{case.get('title')}: " + ", ".join(
            (f"{i} " if len(steps) > 1 else "") + f"{t.get('title')} ({C.holder(t)})" for i, t in which.items()
        )
        if len(steps) > 1:
            fields.insert(0, Field("step", f"its number, 1 to {len(steps)}", True))

        def answered(got: dict[str, str] | None) -> None:
            if got is None:
                return
            step = which.get(got.pop("step", "1"))
            if step is None:
                return self.notify(f"there is no such step: say 1 to {len(steps)}", severity="warning")
            self._send(action, action.path.format(id=step["id"]), action.body(got), step)

        self.push_screen(Ask(action.question, about, action.says, fields), answered)

    @work(group="act")
    async def _ask_close(self, action: Action, tid: str, case_id: str) -> None:
        """Ask how a case ended. When an alarm of it is still on, say so first, and offer to set it aside instead."""
        try:
            case = await self.server.get(f"/cases/{case_id}")
        except Unreachable as e:
            return self.notify(str(e), severity="warning", markup=False)
        if len(self.screen_stack) > 1 or self.tab != tid:  # they went on to something else meanwhile
            return
        left = case.get("still_on")
        back = case.get("recovery") or {}
        missing = [Field(ANYWAY, "it isn't all back, so say why it closes")] if back.get("missing") else []

        def answered(got: dict[str, str] | None) -> None:
            if got is None:
                return
            anyway = {"close_anyway": got.pop(ANYWAY)} if ANYWAY in got else {}
            if (time := got.pop(ASIDE, None)) is None:
                stay = ({"stay_closed": got.pop(STAYS)} if STAYS in got else {}) | anyway
                self._send(action, action.path.format(id=case_id), action.body(got) | stay)
                return
            try:
                until = datetime.now(UTC) + parse_duration(time)
            except ValueError as e:
                return self.notify(str(e), severity="warning", markup=False)
            self._send(SET_ASIDE, SET_ASIDE.path.format(id=case_id), {"until": until.isoformat(), "reason": got["close"]})

        about = "\n".join([str(case.get("title")), *C.leaves_on(left), *C.how_far_back(back)])
        fields = [*action.fields, *_left_on(left, aside=True), *missing]
        self.push_screen(Ask(action.question, about, action.says, fields), answered)

    @work(group="act")
    async def _ask_back(self, action: Action, tid: str, case_id: str) -> None:
        """Ask what a case taught, under what happened in it. The list has only the case, so that is read first."""
        try:
            case = await self.server.get(f"/cases/{case_id}")
        except Unreachable as e:
            return self.notify(str(e), severity="warning", markup=False)
        if len(self.screen_stack) > 1 or self.tab != tid:  # they went on to something else meanwhile
            return
        facts = [f"{C.clock(f['at'])}  {f['text']}".strip() for f in case.get("facts") or []]

        def answered(got: dict[str, str] | None) -> None:
            if got is not None:
                self._send(action, action.path.format(id=case_id), action.body(got))

        about = "\n".join(facts or [str(case.get("title"))])
        self.push_screen(Ask(action.question, about, action.says, list(action.fields)), answered)

    @work(group="act")
    async def _send(self, action: Action, path: str, body: Row, step: Row | None = None) -> None:
        """Send it, unless the ``step`` it is about changed hands while the question was open."""
        try:
            if step:
                tasks = (await self.server.get(f"/cases/{step['case_id']}")).get("tasks") or []
                now: Row = next((t for t in tasks if t["id"] == step["id"]), {})
                if any(now.get(k) != step.get(k) for k in ("state", "assignee", "queue")):
                    who = C.holder(now) if now.get("state") in ("ready", "claimed") else str(now.get("state"))
                    text = f"it changed while you were asked: now {who}. Look before you try again."
                    return self.notify(text, title=f"not done: {action.says}", severity="warning", timeout=12, markup=False)
            got = await self.server.send(action.method, path, body | {action.who: self.person})
        except Refused as e:  # in Dispatch's own words
            self.notify(str(e), title=f"not done: {action.says}", severity="error", timeout=12, markup=False)
        except Unreachable as e:
            text = f"{e}. It may have been done all the same: look before you try again."
            self.notify(text, title=f"no answer: {action.says}", severity="warning", timeout=20, markup=False)
        else:
            if isinstance(got, dict) and got.get("asked"):
                self.notify(str(got.get("says")), title=f"not done yet: {action.says}", timeout=12, markup=False)
            else:
                self.notify(f"done: {action.says}", timeout=5)
        self.poll()

    # -- keys --
    def _focus(self) -> None:
        self._base("#home-page" if self.tab == HOME else f"#{self.tab}-rows", Widget).focus()

    def action_tab(self, name: str) -> None:
        self._base("#tabs", TabbedContent).active = name
        self._focus()

    def action_look(self, name: str) -> None:
        """Open the tab that has the rows a line on Home is about."""
        if name == "triage":
            self.only_triage = True
        self.filters.pop(tid := MOVED.get(name, name), None)  # it could hide the very rows the line is about
        self.action_tab(tid)

    def action_tab_at(self, i: int) -> None:
        if i <= len(TABS):
            self.action_tab(TABS[i - 1])

    def action_step(self, by: int) -> None:
        self.action_tab(TABS[(TABS.index(self.tab) + by) % len(TABS)])

    @on(TabbedContent.TabActivated)
    def _tab_changed(self) -> None:
        self._close_filter()
        self._focus()  # also after a tap on the tab, so that the row's keys work and show
        if self.is_web:
            self.open_url(f"#{self.tab}", new_tab=False)  # the page puts it in its address (static/terminal.html)
        self._redraw()
        self._summary(self.tab)
        self.poll()

    def action_triage(self) -> None:
        """Show only the cases waiting for triage, or all of them again."""
        self.only_triage = not self.only_triage
        self._draw("cases")
        self._summary("cases")

    def action_refresh(self) -> None:
        self.say("refreshing")
        self.poll()

    def action_help(self) -> None:
        self.push_screen(Help(self.read_only))

    def action_filter(self) -> None:
        box = self._base("#filter", Input)
        box.value = self.filters.get(self.tab, "")
        box.add_class("open")
        box.focus()

    def _close_filter(self) -> None:
        box = self._base("#filter", Input)
        if box.has_class("open"):
            box.remove_class("open")
            self._focus()

    @on(Input.Submitted, "#filter")
    def _filtered(self, ev: Input.Submitted) -> None:
        self._apply(ev.value.strip())
        self._close_filter()

    def action_unfilter(self) -> None:
        self._apply("")

    def _apply(self, words: str) -> None:
        if self.tab in LISTS:
            self.filters[self.tab] = words
            self._draw(self.tab)
            self._summary(self.tab)

    def on_key(self, event: Any) -> None:
        if event.key == "escape" and self._base("#filter", Input).has_class("open"):
            event.stop()
            self._close_filter()


def _form(task: Row) -> list[Field]:
    """The fields a task's form asks for, from its JSON Schema."""
    form = task.get("form") or {}
    needed = form.get("required") or []
    out = []
    for name, p in _properties(task).items():
        choices = " or ".join(map(str, p.get("enum") or []))
        out.append(Field(name, str(p.get("description") or p.get("title") or choices or p.get("type") or ""), name in needed))
    return out


def _properties(task: Row) -> dict[str, Row]:
    """A form's fields by name, each with its schema. A schema can be just ``true``: anything goes."""
    properties = (task.get("form") or {}).get("properties") or {}
    return {name: p if isinstance(p, dict) else {} for name, p in properties.items()}


def _typed(task: Row, got: dict[str, str]) -> Row:
    """What was typed, as the types the form's schema names. What doesn't fit goes as it is: Dispatch says what's wrong."""
    properties = _properties(task)
    out: Row = {}
    for k, v in got.items():
        out[k] = v
        schema = properties.get(k, {})
        choices = {str(c): c for c in schema.get("enum") or []}
        types = schema.get("type") or "string"
        if v in choices:
            out[k] = choices[v]
        elif "string" not in types:  # one type's name, or a list of them
            with contextlib.suppress(ValueError):
                typed = json.loads(v.lower() if v.lower() in ("true", "false") else v)
                json.dumps(typed, allow_nan=False)  # refuses NaN and 1e999, which couldn't be sent
                out[k] = typed
    return out
