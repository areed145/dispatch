"""What the terminal console draws and where it reads from: the banner, the shared colors, a view of each row, and the
client for a running Dispatch's HTTP API.

The console keeps nothing and works nothing out: every view takes the API's JSON as it comes back. Brand colors appear
only in the banner; everything else uses the shared areed145 dark tokens (Relay's ``docs/conventions.md``), where color
means state.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable
from datetime import UTC, datetime
from typing import Any

import httpx
from rich import box
from rich.console import Group, RenderableType
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from . import __version__

Row = dict[str, Any]

CANVAS, PANEL, LINE = "#111217", "#181b1f", "#2c2f35"
INK, DIM = "#f3f1ee", "#9fa1ab"
ACCENT, ACCENT_SOFT = "#36e8ff", "#163237"
GOOD, WARN, BAD = "#4ade80", "#fbbf24", "#f87171"
STATE = {
    "accepted": GOOD, "done": GOOD, "moved": GOOD, "cleared": GOOD,
    "urgent": BAD, "refused": BAD, "late": BAD,
    "high": WARN, "pending": WARN, "to triage": WARN, "nobody": BAD, "offered": WARN, "declined": WARN, "override": WARN,
    "undecided": WARN, "look back": WARN,
    "claimed": ACCENT,
}  # fmt: skip
NARROW = 70  # columns: below this the tables drop what the detail below them repeats

# -- the banner: a rack of work tags, one of them wanted --
TITLE_RAMP = ["#c4754f", "#bf8047", "#ba8b3e", "#c6833a", "#e3673a", "#ff4b3a"]
MARK_COLORS = {
    "s": "#8a4a2e",
    "c": "#efe6cc",
    "t": "#b8913a",
    "L": "bold #ff4b3a",
    "u": "bold #ff4b3a",
    "o": "#5a5d64",
}
MARK = [
    ("▛▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▜", "sssssssssssssssssss"),
    ("▌ ▀█▀ ▀█▀ ┄┄┄ ▀█▀ ▐", "s ccc ccc ooo ccc s"),
    ("▌ ▀█▀ ▀█▀ ▛▀▜ ▀█▀ ▐", "s ccc ccc uuu ccc s"),
    ("▌ ▀█▀ ▀█▀ ▌!▐ ▀█▀ ▐", "s ccc ccc uuu ccc s"),
    ("▌ ▀█▀ ▀█▀ ▙▄▟ ▀█▀ ▐", "s ccc ccc uuu ccc s"),
    ("▌ ▔▔▔ ▔▔▔ ▔▔▔ ▔●  ▐", "s ttt ttt ttt tL  s"),
    ("▙▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▟", "sssssssssssssssssss"),
]


def banner(width: int = 100) -> Group:
    """The mark beside the name, or above it where both don't fit."""
    import pyfiglet

    mark = Text("\n").join(
        Text.assemble(*((ch, MARK_COLORS.get(p, "")) for ch, p in zip(line, paint, strict=True))) for line, paint in MARK
    )
    font = "ansi_shadow" if width >= 64 else "calvin_s"  # the full name doesn't fit on a phone
    art = [ln.rstrip() for ln in pyfiglet.figlet_format("DISPATCH", font=font, width=200).splitlines() if ln.strip()]
    title = Text("\n").join(Text(ln, style=f"bold {c}") for ln, c in zip(art, TITLE_RAMP, strict=False))
    says = Text.assemble(("Who does what, and by when", f"bold {INK}"), (f"  ·  v{__version__}", DIM))
    words = Text("cases · tasks · queues · handovers", style=DIM)
    if width < 96:
        return Group(mark, Text(""), title, Text(""), says, words)
    head = Table.grid(padding=(0, 3))
    head.add_column(vertical="middle")
    head.add_column(vertical="middle")
    head.add_row(mark, title)
    return Group(head, Text(""), says, words)


# Control characters, apart from tab and newline: in a terminal they are commands, and other people's text has none to give.
CONTROL = dict.fromkeys([*range(9), 11, 12, *range(13, 32), *range(127, 160)])


def clean(v: Any) -> Any:
    """What an API answered, with the control characters taken out of its text."""
    if isinstance(v, str):
        return v.translate(CONTROL)
    if isinstance(v, list):
        return [clean(x) for x in v]
    return {clean(k): clean(x) for k, x in v.items()} if isinstance(v, dict) else v


# -- reading a Dispatch --
class Unreachable(Exception):
    """Dispatch didn't answer, or not as it should; the message is for the reader."""


class Refused(Unreachable):
    """Dispatch understood and said no: nothing was done."""


class Server:
    """A running ``dispatch serve``, over its HTTP API."""

    def __init__(self, url: str, token: str | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = url.rstrip("/")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = httpx.AsyncClient(base_url=self.url, headers=headers, timeout=20, transport=transport)

    async def _call(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise Unreachable(f"no answer from {self.url}: {type(e).__name__}") from e
        self._check(r, r.text)
        try:
            return clean(r.json())
        except ValueError as e:
            raise Unreachable(f"{self.url} answered with something that isn't Dispatch's") from e

    async def get(self, path: str, **params: Any) -> Any:
        return await self._call("GET", path, params={k: v for k, v in params.items() if v is not None})

    async def send(self, method: str, path: str, body: Row) -> Any:
        return await self._call(method, path, json=body)

    def _check(self, r: httpx.Response, body: str) -> None:
        if r.status_code == 401:
            raise Unreachable("this Dispatch needs its token: set DISPATCH_TOKEN")
        if r.is_redirect:
            raise Unreachable(f"{self.url} sends us on to {r.headers.get('location')}: open that instead")
        if r.is_error:
            kind = Refused if r.status_code in (400, 403, 404, 409, 422) else Unreachable
            try:
                detail = clean(json.loads(body)["detail"])
                if isinstance(detail, list):  # what a request got wrong, a line each
                    detail = "; ".join(f"{e['loc'][-1]}: {e['msg']}" for e in detail)
            except (ValueError, LookupError, TypeError):
                detail = clean(body[:200])
            raise kind(detail if isinstance(detail, str) and detail else f"{r.status_code}: {detail or r.reason_phrase}")

    async def close(self) -> None:
        await self.http.aclose()


# -- small parts --
def dim(s: object) -> Text:
    return Text(str(s), style=DIM)


def heading(s: str) -> Text:
    return Text(s, style=f"bold {ACCENT}")


def moment(iso: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    return t.astimezone() if t.tzinfo else t.replace(tzinfo=UTC).astimezone()


def clock(iso: Any) -> str:
    """The time, with the day when it isn't today."""
    t = moment(iso)
    if t is None:
        return ""
    return t.strftime("%H:%M" if t.date() == datetime.now().astimezone().date() else "%b %d %H:%M")


def span(seconds: float) -> str:
    s = max(0, int(seconds))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if s >= size * (2 if unit == "d" else 1):
            return f"{s // size} {unit}"
    return f"{s} s"


def due(iso: Any) -> Text:
    """How long is left, or how late it is."""
    t = moment(iso)
    if t is None:
        return Text("")
    left = (t - datetime.now(UTC)).total_seconds()
    return Text(f"in {span(left)}", style=WARN if left < 900 else "") if left > 0 else Text(f"{span(-left)} late", style=BAD)


def compact(data: Any) -> str:
    return json.dumps(data, default=str, ensure_ascii=False, separators=(", ", ": "))


TIMES = {"at", "opened", "closed", "offered", "until", "created", "updated", "accepted", "sent", "next_at", "answered", "expires"}


def cell(column: str, v: Any) -> Text:
    """One value of a row, by its column's name: a person's words stay plain text, never Rich markup."""
    if v is None or v == "" or v == []:
        return Text("")
    if column == "due":
        return due(v)
    if column in TIMES:
        return dim(clock(v) or v)
    if isinstance(v, bool):
        word = "yes" if v else "no"
        return Text(word, style=BAD if column == "escalated" and v else "")
    if column == "mark":
        return Text(str(v), style=WARN)
    if column in ("state", "source", "priority", "triage"):
        return Text(str(v), style=STATE.get(str(v), DIM))
    if isinstance(v, list) and all(isinstance(x, (str, int)) for x in v):
        return Text(", ".join(map(str, v)))
    return Text(" ".join(v.split()) if isinstance(v, str) else compact(v) if isinstance(v, (dict, list)) else str(v))


def label(column: str) -> str:
    return column.replace("_", " ")


def grid(*rows: tuple[str, RenderableType]) -> Table:
    t = Table.grid(padding=(0, 2))
    t.add_column(style=DIM, no_wrap=True)
    t.add_column(overflow="fold")
    for k, v in rows:
        t.add_row(Text(k), Text(v) if isinstance(v, str) else v)
    return t


def as_json(data: Any) -> Syntax:
    text = json.dumps(data, indent=2, default=str, ensure_ascii=False)
    return Syntax(text, "json", theme="github-dark", background_color=CANVAS, word_wrap=True)


def table(*columns: str) -> Table:
    t = Table(box=box.SIMPLE_HEAD, header_style=f"bold {INK}", border_style=LINE, pad_edge=False)
    for c in columns:
        t.add_column(label(c), overflow="ellipsis", no_wrap=True)
    return t


# -- one view per kind of row --
def row_view(r: Row) -> RenderableType:
    """A row in full: what its table cuts short, and what it has no column for."""
    flat = [(label(k), cell(k, v)) for k, v in r.items() if not isinstance(v, dict) and v not in (None, "", [])]
    out: list[RenderableType] = [grid(*flat)]
    for k, v in r.items():
        if isinstance(v, dict) and v:
            out += [Text(""), heading(label(k)), as_json(v)]
    return Group(*out)


def holder(t: Row) -> str:
    """Who has a task, or whose queue it waits in, and who it is offered to."""
    who = str(t.get("assignee") or f"{t.get('queue') or 'no'} queue")
    offer = t.get("offer") or {}
    return f"{who}, offered to {offer.get('person') or offer.get('role')} by {offer.get('by')}" if offer else who


def _command(c: Row) -> str:
    """What a step asked Helm for, and how far that is."""
    done = {"new": "not asked for yet", "pending": "waits for approval in Helm", "running": "is running"}
    given = ", ".join(f"{k} {v}" for k, v in (c.get("params") or {}).items())
    state = str(c.get("state"))
    return f"{c.get('action')}{f' ({given})' if given else ''} {done.get(state, f'is {state} in Helm')}"


def _area(area: Row) -> str:
    """The place whose role hears of a case, or why its process said who does instead."""
    place = str(area.get("name") or area.get("id") or "none")
    why = area.get("why")
    return f"{place}, to {area.get('role')}" if not why else f"{place}, so its process says who hears: {why}"


def gone(x: Row) -> str:
    """A thing a case is about that Lattice no longer has, by whom and why."""
    by = f" by {x['by']}" if x.get("by") else ""
    return f"{x.get('name') or x.get('id')} was retired in Lattice{by}" + (f": {x['why']}" if x.get("why") else "")


def case_view(c: Row) -> RenderableType:
    """One case: what to do about it, its steps, the alerts it holds, who was told, and what happened."""
    d = c.get("data") or {}
    out: list[RenderableType] = [Text(str(c.get("title")), style=f"bold {INK}")]
    if copied := c.get("copied"):
        out.append(copy_of(copied))
    out += [Text(gone(x), style=WARN) for x in c.get("retired") or []]
    out += [Text(x, style=WARN) for x in [*how_far_back(c.get("recovery")), *closed_too_soon(c)]]
    out += [Text(str(t["mark"]), style=WARN) for t in c.get("tasks") or [] if t.get("mark") and t.get("state") != "done"]
    for t in c.get("tasks") or []:
        if (asked := t.get("command")) and t.get("state") in ("ready", "claimed"):
            out.append(Text(_command(asked), style=WARN))
    respond = d.get("respond_within_s")
    facts = (
        ("do", d.get("response")),
        ("why it matters", d.get("consequence")),
        ("likely cause", d.get("cause")),
        ("respond within", span(float(respond)) if isinstance(respond, (int, float)) and respond else None),
    )
    if any(x for _, x in facts):
        out += [Text(""), grid(*((k, str(x)) for k, x in facts if x))]
    about: list[tuple[str, RenderableType]] = [
        ("state", Text.assemble(cell("state", c.get("state")), "  ", cell("triage", c.get("triage")))),
        ("priority", cell("priority", c.get("priority"))),
        ("process", str(c.get("process"))),
        ("site", str(c.get("site"))),
        ("opened", cell("opened", c.get("opened"))),
        ("id", str(c.get("id"))),
    ]
    if loss := c.get("loss"):
        about.insert(2, ("losing", f"{loss['value']:,.10g} {loss['unit']}"))
    if c.get("outcome"):
        about.insert(1, ("outcome", str(c["outcome"])))
    if c.get("entities"):
        about.append(("about", ", ".join(map(str, c["entities"]))))
    if area := c.get("area"):
        about.append(("area", _area(area)))
    if c.get("impact"):
        names = [str(x.get("name") or x.get("id")) for x in c["impact"]]
        cut = c.get("impact_truncated")  # Lattice stopped counting, so there are more than it lists
        about.append(("affects", (f"{len(names)} or more, such as " if cut else "") + ", ".join(names[:5] if cut else names)))
    out += [Text(""), grid(*about)]
    if c.get("tasks"):
        out += [Text(""), heading("Steps")]
        steps = []
        for t in c["tasks"]:
            when = due(t.get("due")) if t.get("state") in ("ready", "claimed") else cell("updated", t.get("updated"))
            said = Text.assemble((str(t.get("title")), INK), (f"  {holder(t)}  ", DIM), when)
            if t.get("beside"):
                said.append(f"  the case also waits for: {', '.join(t['beside'])}", style=DIM)
            if t.get("result"):
                said.append(f"  {compact(t['result'])}", style=DIM)
            steps.append((str(t.get("state")), said))
        out.append(grid(*steps))
    if c.get("notes"):
        out += [Text(""), heading("Notes"), *noted(c["notes"])]
    if c.get("decisions") or c.get("decision_owed_by"):
        out += [Text(""), heading("Decided"), *decided(c)]
    if c.get("retrospective") or c.get("retrospective_owed_by"):
        out += [Text(""), heading("Retrospective"), *looked_back(c)]
    if c.get("alerts"):
        out += [Text(""), heading(f"Alerts ({len(c['alerts'])})")]
        out.append(grid(*((str(a.get("state")), Text.assemble((str(a.get("title") or a.get("id")), INK),
                           (f"  {a['joined']}" if a.get("joined") else "", DIM))) for a in c["alerts"])))  # fmt: skip
    if c.get("pages"):
        out += [Text(""), heading("Pages")]
        out.append(grid(*((clock(p.get("sent")) or "waiting", Text.assemble((", ".join(p.get("paged") or []) or "nobody", INK),
                           (f"  {p.get('reason')}, {p.get('state')}", DIM))) for p in c["pages"])))  # fmt: skip
    if c.get("history"):
        out += [Text(""), heading("What happened")]
        out.append(grid(*((clock(h.get("at")), Text.assemble((happened(h), INK), (f"  {h.get('actor')}", DIM)))
                          for h in c["history"])))  # fmt: skip
    if d:
        out += [Text(""), heading("Data"), as_json(d)]
    return Group(*out)


def leaves_on(left: Row | None) -> list[str]:
    """What closing a case now leaves on, and what comes of it, for the question whether to close it."""
    if not left:
        return []
    names = [str(a.get("title") or a.get("id")) for a in left.get("alarms") or []]
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    after = left.get("again_after_s")
    then = f"If it still is {span(float(after))} from now, a case opens again." if after else "Nobody hears of it again."
    return [f"Still on: {', '.join(names[:3])}{more}", then]


def _some(names: list[str], shown: int = 3) -> str:
    return ", ".join(names[:shown]) + (f" and {len(names) - shown} more" if len(names) > shown else "")


def not_back(missing: list[str] | None) -> list[str]:
    """What finishing the last step of a case leaves down, and what comes of it."""
    return [f"Not back yet: {_some(missing)}", "The case stays open until they are, unless you say why not."] if missing else []


def how_far_back(r: Row | None) -> list[str]:
    """How much of what a case took down is back, and what isn't."""
    if not r or not (r.get("of") or r.get("waiting") or r.get("trouble")):
        return []
    names = [str(m.get("name") or m["id"]) + (" (silent)" if m["state"] == "silent" else "") for m in r["missing"]]
    out = [f"{r['back']} of {r['of']} back" + (f". Not yet: {_some(names, 8)}" if names else "")] if r.get("of") else []
    if r.get("trouble"):
        out.append(f"Can't tell now what is back: {r['trouble']}")
    elif r.get("closes"):
        out.append(f"It closes by itself at {clock(r['closes'])}, if everything stays back")
    elif r.get("waiting") and names:
        out.append("It stays open until they are back")
    return out


def closed_too_soon(c: Row) -> list[str]:
    """How a case hangs together with one that was closed while its alarm was still on."""
    out = []
    if c.get("again_of"):
        out.append(f"Its alarm was still on after {c['again_of']} was closed")
    if c.get("again_as"):
        out.append(f"Its alarm was still on, so {c['again_as']} opened")
    elif c.get("opens_again"):
        out.append(f"Closed with its alarm on: a case opens again at {clock(c['opens_again'])} if it still is")
    if stays := c.get("stay_closed"):
        out.append(f"{stays['by']} closed it for good with its alarm on: {stays['reason']}")
    if anyway := c.get("close_anyway"):
        names = [str(m.get("name") or m["id"]) for m in anyway["missing"]]
        were = "was" if len(names) == 1 else "were"
        out.append(f"{anyway['by']} closed it before {_some(names)} {were} back: {anyway['reason']}")
    return out


def noted(notes: list[Row]) -> list[RenderableType]:
    """What people wrote down, by whom and when, and when somebody is reminded of it."""
    out: list[RenderableType] = []
    for n in notes:
        said = f"  {n['by']}, {clock(n['at'])}"
        if n.get("done"):
            said += f", done {clock(n['done'])}"
        elif n.get("remind") and not n.get("reminded"):
            said += f", reminds {n.get('holder') or 'whoever takes it'} at {clock(n['remind'])}"
        out.append(Text.assemble((str(n["text"]), DIM if n.get("done") else INK), (said, DIM)))
    return out


def copy_of(copied: Row) -> Text:
    """Whose case this is a copy of, and how old it may be."""
    if copied.get("reachable"):
        return Text(f"Worked at {copied['site']}: what you do here is passed on", style=DIM)
    since = f" since {clock(copied['heard'])}" if copied.get("heard") else ""
    return Text(f"{copied['site']} can't be reached{since}, so this may have changed and can only be answered there", style=WARN)


def decided(c: Row) -> list[RenderableType]:
    """What was decided on a case, by whom and why, with what it rests on; and who still has to say."""
    out: list[RenderableType] = []
    for d in c.get("decisions") or []:
        out.append(Text.assemble((str(d["decided"]), f"bold {INK}"), (f"  {d['by']}, {clock(d['at'])}", DIM)))
        facts = [("why", str(d["why"]))] if d.get("why") else []
        if rule := d.get("rule"):
            how = "followed" if rule["followed"] else "not followed"
            facts.append(("steps", f"{rule['process']}, {rule['title']!r}: {how}"))
        if others := [o for o in d.get("options") or [] if o != d["decided"]]:
            facts.append(("instead of", ", ".join(others)))
        facts += [("going by", f"{e['text']}  ({e['source']})") for e in d.get("evidence") or []]
        out.append(grid(*facts))
    if c.get("decision_owed_by"):
        out.append(Text(f"It closed before {c['decision_owed_by']} said what they decided", style=WARN))
    return out


def looked_back(c: Row) -> list[RenderableType]:
    """What a person learned from a case, and who is still asked to say."""
    out: list[RenderableType] = []
    if r := c.get("retrospective"):
        out.append(Text.assemble((str(r["lesson"]), f"bold {INK}"), (f"  {r['by']}, {clock(r['at'])}", DIM)))
        facts = [("why", str(r["why"]))] if r.get("why") else []
        out.append(grid(*facts, *(("to do", f["title"]) for f in r.get("follow_ups") or [])))
    if who := c.get("retrospective_owed_by"):
        because = ", and ".join(c.get("retrospective_because") or [])
        out.append(Text(f"{who} is asked to look back on it: {because}", style=WARN))
    return out


def happened(h: Row) -> str:
    """One event of a case in words: what it was, and the reason or name it carries."""
    d = h.get("data") or {}
    what = str(h.get("kind") or "").removeprefix("work.").replace(".", " ")
    said = ("reason", "mark", "decision", "decided", "assignee", "step", "outcome")
    more = next((d[k] for k in said if d.get(k)), None)
    if h.get("kind") == "work.case.message" and d.get("message") in ("retired", "returned"):
        now = "was retired" if d["message"] == "retired" else "is back"
        about = d.get("data") or {}
        what, more = f"{about.get('name') or about.get('entity')} {now} in Lattice", about.get("reason")
    elif h.get("kind") == "work.case.message" and (d.get("data") or {}).get("reason") == "retired":
        what = "an alarm ended because what it watched was retired in Lattice"
    if h.get("kind") == "work.task.cancelled":  # which step matters more than why: several can end with one case
        more = f"{d.get('step')} ({d.get('reason')})"
    elif h.get("kind") in ("work.task.completed", "work.task.handed_off") and d.get("assignee"):  # by someone else
        more = f"{d.get('step') or d.get('to_person') or d.get('to_queue')} ({d['assignee']} had it)"
    return f"{what}: {more}" if more else what


def handover_view(h: Row) -> RenderableType:
    note = h.get("note") or {}
    out: list[RenderableType] = [
        grid(
            ("from", str(h.get("by"))),
            ("to", str(h.get("person") or f"whoever holds {h.get('role')}")),
            ("state", cell("state", h.get("state"))),
            ("offered", cell("offered", h.get("offered"))),
            ("answer", due(h.get("due")) if h.get("state") == "offered" else Text(str(h.get("reason") or "-"))),
            ("id", str(h.get("id"))),
        )
    ]
    said = [(k, str(note[k])) for k in ("summary", "watch", "unusual") if note.get(k)]
    if said:
        out += [Text(""), heading("Note"), grid(*said)]
    for name, title in (("cases", "Cases"), ("tasks", "Steps"), ("commands", "Commands")):
        rows = h.get(name) or []
        if rows:
            out += [Text(""), heading(f"{title} ({len(rows)})")]
            out += [Text.assemble(("• ", DIM), (str(r.get("title") or f"{r.get('action')} on {r.get('target')}"), INK),
                                  (f"  {r.get('case_title') or r.get('state') or ''}", DIM)) for r in rows]  # fmt: skip
    if h.get("notes"):
        out += [Text(""), heading(f"Notes ({len(h['notes'])})"), *noted(h["notes"])]
    for name in ("problems", "skipped"):
        out += [Text(f"{name}: {x}", style=WARN) for x in h.get(name) or []]
    return Group(*out)


def expects(decision: Row, option: str) -> str:
    """What the site expects of an option, and the step it opens. Seer works out how the options compare."""
    out = []
    if e := (decision.get("estimates") or {}).get(option):
        money = (decision.get("worth") or {}).get("money", "")
        most = f", {e['at_most']} at most" if e.get("at_most") else ""
        out.append(f"takes {e['takes']}{most}, costs {e['costs']:,.10g} {money}, works {e['works']:.0%} of the time")
        out += [f"else {e['otherwise']}"] if e.get("otherwise") else []
        out += [f"needs {', '.join(e['needs'])}"] if e.get("needs") else []
        out += [f"risk: {e['risk']}"] if e.get("risk") else []
    out += [f"not while {alarm} is on: {why}" for alarm, why in ((decision.get("unsafe_while") or {}).get(option) or {}).items()]
    opens = decision.get("opens") or {}
    if to := opens.get(option, opens.get("*")):
        out.append(f"opens {to}")
    return "; ".join(out)


def process_view(p: Row) -> RenderableType:
    out: list[RenderableType] = [Text(str(p.get("description") or p.get("name")), style=INK)]
    for i, s in enumerate(p.get("steps") or [], 1):
        who = s.get("person") or s.get("agent") or (f"{s['role']} queue" if s.get("role") else "the case's queue")
        rows = [("who", str(who))] + ([("branch", f"{s['branch']}, beside the others")] if s.get("branch") else [])
        rows += [(k, str(s[v])) for k, v in (("time", "sla"), ("then to", "escalate_to")) if s.get(v)]
        if s.get("form"):
            rows.append(("form", ", ".join(s["form"].get("properties") or {})))
        if s.get("decision"):
            rows.append(("decide", ", ".join(s["decision"].get("options") or []) or "in your own words"))
            rows += [(o, expects(s["decision"], o)) for o in s["decision"].get("options") or [] if expects(s["decision"], o)]
        out += [Text(""), heading(f"{i} {s.get('title') or s.get('name')}"), grid(*rows)]
    if p.get("requires_decision"):
        out += [Text(""), dim("someone has to say what was decided before it is closed")]
    if p.get("close_on"):
        out += [Text(""), dim(f"closes on: {', '.join(p['close_on'])}")]
    return Group(*out)


# -- the first page --
def attention(info: Row, rows: dict[str, list[Row]]) -> list[tuple[str, Text]]:
    """What needs a person, worst first, each with the list to open for it, if one has it. Empty when nothing does."""

    def many(n: int, one: str, more: str) -> str:
        return f"{n} {one if n == 1 else more}"

    out: list[tuple[str, Text]] = []
    if info.get("relay") and not info.get("connected"):
        out.append(("", Text("not connected to Relay: no alert can open a case", style=BAD)))
    if n := info.get("refused_events"):
        out.append(("", Text(many(n, "event was refused by its check", "events were refused by their checks"), style=BAD)))
    late = [t for t in rows["work"] if (m := moment(t.get("due"))) and m < datetime.now(UTC)]
    if late:
        out.append(("work", Text(many(len(late), "task for you is late", "tasks for you are late"), style=BAD)))
    if n := sum(q["escalated"] for q in rows["queues"]):
        out.append(("", Text(many(n, "escalated task waits", "escalated tasks wait") + " in a queue", style=BAD)))
    if n := len(rows["triage"]):
        out.append(("triage", Text(many(n, "case waits for triage", "cases wait for triage"), style=WARN)))
    if n := sum(1 for h in rows["handovers"] if h.get("state") == "offered"):
        out.append(("handovers", Text(many(n, "handover waits for an answer", "handovers wait for an answer"), style=WARN)))
    if n := info.get("owed"):
        says = many(n, "case closed before you said what you decided", "cases closed before you said what you decided")
        out.append(("cases", Text(says, style=WARN)))
    if n := info.get("look_back"):
        out.append(("cases", Text(many(n, "big case to look back on", "big cases to look back on"), style=WARN)))
    if n := len(rows["work"]):
        out.append(("work", Text(many(n, "task for you", "tasks for you"), style=WARN)))
    return out


def with_something(columns: Iterable[str], rows: Collection[Row]) -> tuple[str, ...]:
    """The columns that say something in at least one of the rows. All of them when there are no rows."""
    return tuple(c for c in columns if not rows or any(r.get(c) not in (None, "", []) for r in rows))


def looks(todo: Iterable[tuple[str, Text]]) -> list[RenderableType]:
    """What needs a person, a line each. One that a list has is a link to it, in a link's own color."""
    out: list[RenderableType] = []
    for name, says in todo:
        go = Style(meta={"@click": f"app.look({name!r})"}) if name else Style.parse(str(says.style))
        out.append(Text.assemble(("● ", str(says.style)), (says.plain, go)))
    return out or [Text("nothing", style=GOOD)]


def home_view(info: Row, rows: dict[str, list[Row]], lists: list[tuple[str, str, tuple[str, ...]]]) -> RenderableType:
    """What needs a person, then the first rows of ``lists``: each a name, a title and the columns to show."""
    out: list[RenderableType] = [heading("Needs a look"), *looks(attention(info, rows))]
    for name, title, columns in lists:
        out += [Text(""), Text.assemble((title, f"bold {ACCENT}"), (f"  {len(rows[name])}", DIM))]
        if not rows[name]:
            out.append(dim("nothing"))
            continue
        first = rows[name] if name == "queues" else rows[name][:5]  # the queues have no tab with the rest
        columns = with_something(columns, first)
        t = table(*columns)
        for r in first:
            t.add_row(*(cell(c, r.get(c)) for c in columns))
        out.append(t)
        if more := len(rows[name]) - len(first):
            out.append(dim(f"and {more} more"))
    return Group(*out)
