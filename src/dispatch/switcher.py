"""The switcher: one key, the same in every piece's terminal console, that goes to another piece's console.

A console that extends :class:`Switching` instead of Textual's ``App`` has it, once ``OPS_OS_LINKS`` says where the pieces
are (:mod:`.links`).

Nothing here knows which piece it is in, so every piece carries the same file (``tools/sync_devkit.py`` in Relay).
"""

from __future__ import annotations

from typing import ClassVar, TypeVar

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from .links import SAYS, absolute, links

T = TypeVar("T")


class Switcher(ModalScreen[str | None]):
    """The pieces to go to. Gives the one picked, by its digit, Enter or a tap, or None."""

    DEFAULT_CSS = """
    Switcher { align: center middle; background: $background 60%; }
    Switcher > Vertical { width: 56; max-width: 96%; height: auto; max-height: 96%; padding: 1 2; background: $panel;
                          border: round $accent; }
    Switcher OptionList { height: auto; max-height: 100%; margin: 1 0; padding: 0; border: none; background: $panel; }
    Switcher OptionList:focus { border: none; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,0,f9,q", "close", "close"),
        *(Binding(str(i), f"pick({i})", show=False) for i in range(1, 10)),
    ]

    def __init__(self, pieces: dict[str, str], here: str) -> None:
        super().__init__()
        self.pieces, self.here = pieces, here

    def compose(self) -> ComposeResult:
        accent = self.app.theme_variables.get("accent", "")
        with Vertical():
            yield Static(Text("Go to", style=f"bold {accent}"))
            yield OptionList(*(self._row(i, name) for i, name in enumerate(self.pieces, 1)))
            yield Static(Text("its number, enter or a tap; esc stays here", style="dim"))

    def _row(self, i: int, name: str) -> Option:
        says = "you are here" if name == self.here else SAYS.get(name, "")
        row = Text.assemble((f"{i if i < 10 else ' '}  ", "bold"), f"{name.capitalize():<10}", (says, "dim"), no_wrap=True)
        return Option(row, id=name, disabled=name == self.here)

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    def action_pick(self, i: int) -> None:
        if i <= len(self.pieces) and (name := list(self.pieces)[i - 1]) != self.here:
            self._leave(name)

    @on(OptionList.OptionSelected)
    def _picked(self, ev: OptionList.OptionSelected) -> None:
        self._leave(ev.option.id)

    def action_close(self) -> None:
        self._leave(None)

    def _leave(self, name: str | None) -> None:
        if self.is_current:  # a second key can be waiting behind the one that closed it
            self.dismiss(name)


class Switching(App[T]):
    """An app with the switcher's key. Its ``TITLE`` is its piece's name. One with its own ``check_action`` ends it with
    this one's."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("0", "switch", "switch"),
        Binding("f9", "switch", show=False),  # what the phone's key bar sends: a 0 would be typed into a field
    ]
    # Where a bare port is, for a console opened in a shell. In a browser the page knows better (static/terminal.html).
    switch_base = "http://localhost"

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return bool(links()) if action == "switch" else super().check_action(action, parameters)

    def action_switch(self) -> None:
        self.push_screen(Switcher(links(), self.TITLE or ""), self.go_to)

    def go_to(self, name: str | None) -> None:
        self.refresh_bindings()
        if name is not None:
            self.visit(name, links()[name])

    def visit(self, name: str, url: str) -> None:
        """Open a piece's console: in the same tab of a browser, or in a browser from a shell."""
        self.notify(f"opening {name.capitalize()}")
        self.open_url(url if self.is_web else absolute(url, self.switch_base), new_tab=not self.is_web)
