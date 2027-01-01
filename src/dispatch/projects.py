"""The project picker: one key, the same in every piece's terminal console, that shows one project at a time.

A project is a namespace in Lattice and the sites whose things are in it (decision 22 in Relay's docs). A console that extends
:class:`Picking` instead of :class:`~.switcher.Switching` has the picker once its piece says there is more than one. It opens on
the node's own project, and says when another one that is real has something open, so trouble is never out of sight.

The console calls :meth:`Picking.projects_read` with the piece's ``GET /api/projects`` before it reads its lists, asks for those
with :attr:`Picking.of_project`, and has a ``Static`` of the class ``choices`` wherever the line should be.

Nothing here knows which piece it is in, so every piece carries the same file (``tools/sync_devkit.py`` in Relay).
"""

from __future__ import annotations

from typing import Any, ClassVar, TypeVar

from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from .switcher import Switching

T = TypeVar("T")
Row = dict[str, Any]
ALL = "*"  # every project together; no namespace can have this name


class ProjectList(ModalScreen[str | None]):
    """The projects to show, and all of them together. Gives the one picked, by Enter or a tap, or None."""

    DEFAULT_CSS = """
    ProjectList { align: center middle; background: $background 60%; }
    ProjectList > Vertical { width: 64; max-width: 96%; height: auto; max-height: 90%; padding: 1 2; background: $panel;
                             border: round $accent; }
    ProjectList OptionList { height: auto; max-height: 100%; margin: 1 0; padding: 0; border: none; background: $panel; }
    ProjectList OptionList:focus { border: none; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,q,N", "leave", "close")]

    def __init__(self, rows: list[Row], here: str) -> None:
        super().__init__()
        self.rows, self.here = rows, here

    def compose(self) -> ComposeResult:
        accent = self.app.theme_variables.get("accent", "")
        with Vertical():
            yield Static(Text("Show the project", style=f"bold {accent}"))
            yield OptionList(*(self._row(r, accent) for r in self.rows), self._row({"name": ALL}, accent))
            yield Static(Text("enter or a tap; esc stays here", style="dim"))

    def _row(self, r: Row, accent: str) -> Option:
        says = [", ".join(r.get("sites") or [])] if r["name"] != ALL else ["every project together"]
        says += ["exercise"] if r.get("exercise") else []
        says += [f"{r['open']:,} open"] if r.get("open") else []
        return Option(
            Text.assemble(
                ("● " if r["name"] == self.here else "  ", accent),
                (named(r), "bold"),
                ("  " + " · ".join(x for x in says if x), "dim"),
            ),
            id=r["name"],
        )

    def on_mount(self) -> None:
        names = [*(r["name"] for r in self.rows), ALL]
        rows = self.query_one(OptionList)
        rows.highlighted = names.index(self.here) if self.here in names else 0
        rows.focus()

    @on(OptionList.OptionSelected)
    def _picked(self, ev: OptionList.OptionSelected) -> None:
        self._leave(ev.option.id)

    def action_leave(self) -> None:
        self._leave(None)

    def _leave(self, name: str | None) -> None:
        if self.is_current:  # a second key can be waiting behind the one that closed it
            self.dismiss(name)


def named(r: Row) -> str:
    """What a person calls a project: its label in Lattice, where the piece gives it, or the name it is asked by."""
    return "all" if r["name"] == ALL else str(r.get("label") or r["name"])


class Picking(Switching[T]):
    """An app with the project picker's key, and the switcher's. One with its own ``check_action`` ends it with this one's."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("N", "projects", "project", show=False)]  # it is on the line of choices
    DEFAULT_CSS = """
    .choices { height: auto; padding: 0 1; background: $panel; display: none; }
    """
    OPEN_SAYS: ClassVar[tuple[str, str]] = ("is open", "are open")  # what a project's ``open`` counts: of one, and of more

    projects: list[Row] = []  # noqa: RUF012 (replaced, never changed)
    project: str = ""  # the one shown, ALL, or "" until the piece has said which there are

    def project_changed(self) -> None:
        """Another project was picked: forget the rows of the one before, and read this one's."""
        raise NotImplementedError

    @property
    def of_project(self) -> dict[str, str]:
        """What to ask the piece's lists with, so that they are this project's."""
        return {"project": self.project} if len(self.projects) > 1 and self.project not in ("", ALL) else {}

    def projects_read(self, rows: list[Row]) -> None:
        """What the piece says of its projects. The node's own is shown first, and again when the one shown is gone."""
        self.projects = rows
        if self.project != ALL and self.project not in [r["name"] for r in rows]:
            self.project = next((r["name"] for r in rows if r.get("own")), rows[0]["name"] if rows else "")
        self.draw_choices()

    def elsewhere(self) -> list[Row]:
        """The other projects that have something open. An exercise isn't one: nothing there is real."""
        return [r for r in self.projects if self.project not in (r["name"], ALL) and r.get("open") and not r.get("exercise")]

    def draw_choices(self) -> None:
        """The line that says which project is shown, with its key, and what is open in another."""
        look = self.theme_variables
        lines: list[Text] = []
        if len(self.projects) > 1:
            pick = Style.parse(f"bold {look['accent']}") + Style(meta={"@click": "app.projects"})
            line = Text.assemble((" N ", f"bold {look['background']} on {look['accent']}"), (" Project  ", "dim"))
            shown = next((r for r in self.projects if r["name"] == self.project), {"name": self.project})
            line.append(f"{named(shown)} ▾", style=pick)
            lines.append(line)
        for r in self.elsewhere():
            color = look["error" if r.get("urgent") else "warning"]
            go = Style(meta={"@click": f"app.show_project({r['name']!r})"})  # drawn in a link's color: the dot has its own
            note = Text.assemble(("● ", color), (f"{named(r)}: {r['open']:,} {self.OPEN_SAYS[r['open'] != 1]}", go))
            if lines[-1].cell_len + 3 + note.cell_len <= self.size.width - 2:
                lines[-1] = Text.assemble(lines[-1], "   ", note)
            else:
                lines.append(note)
        base = self.screen_stack[:1]  # none, as the console closes
        for w in (w for screen in base for w in screen.query(".choices").results(Static)):
            w.display = bool(lines)
            w.update(Text("\n").join(lines))

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return len(self.projects) > 1 if action == "projects" else super().check_action(action, parameters)

    def action_projects(self) -> None:
        if len(self.screen_stack) == 1:  # a tap comes here without check_action
            self.push_screen(ProjectList(self.projects, self.project), self._project_picked)

    def action_show_project(self, name: str) -> None:
        if len(self.screen_stack) == 1:
            self._project_picked(name)

    def _project_picked(self, name: str | None) -> None:
        self.refresh_bindings()  # check_action put the footer's keys to sleep
        if name is not None and name != self.project:
            self.project = name
            self.draw_choices()
            self.project_changed()
