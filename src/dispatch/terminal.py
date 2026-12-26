"""The terminal console in a browser: a piece's Textual console, served by its own web server.

:func:`mount` adds the console's page at ``/`` and a WebSocket that runs one copy of the console for each open page,
through `textual-serve <https://github.com/Textualize/textual-serve>`_'s process handling and its browser terminal.
textual-serve's own server isn't used: it would need a second port and an address fixed in advance, and it has no
sign-in.

Nothing here knows which piece it serves, so every piece can carry the same file. The console's process gets only the
environment given to it, never the server's own secrets.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import os
import shlex
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import textual_serve
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect
from textual_serve.app_service import AppService
from textual_serve.download_manager import DownloadManager

from .links import LINKS, links

log = logging.getLogger(__name__)

SIGNED_IN_S = 30 * 86400
QUIT_S = 5.0
# What the console's process keeps of the server's environment: enough to run Python, and no secrets.
KEEP = {"PATH", "HOME", "LANG", "LC_ALL", "TZ", "VIRTUAL_ENV", "PYTHONPATH", "PYTHONUNBUFFERED", "SSL_CERT_FILE", LINKS}
SET_BY_TEXTUAL_SERVE = ("TEXTUAL", "TERM_PROGRAM", "COLUMNS", "ROWS")

KEPT = "CONSOLE_KEPT"  # what a browser keeps for the console, in the console's environment
KEPT_MOST = 6000  # characters of it in the socket's address, whose line a server takes up to 8 kB of (static/terminal.html)

# Why the server closed the page's socket (static/terminal.html acts on these)
QUIT, STOPPED, SIGN_IN, ELSEWHERE, FULL = 1000, 4500, 4401, 4403, 4429


class ConsoleProcess(AppService):
    """One running console: textual-serve's process and protocol, with a clean environment and a sure stop."""

    def __init__(self, command: Sequence[str], env: Mapping[str, str], ws: WebSocket) -> None:
        async def write_bytes(data: bytes) -> None:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # the page has gone
                await ws.send_bytes(data)

        async def write_str(data: str) -> None:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await ws.send_text(data)

        async def close() -> None:
            """The console has ended; the page's socket is closed once its process has, with the reason."""

        super().__init__(
            "exec " + shlex.join(command),
            write_bytes=write_bytes,
            write_str=write_str,
            close=close,
            download_manager=DownloadManager(),
        )
        self.env = dict(env)
        self.ended = asyncio.Event()

    def _build_environment(self, width: int = 80, height: int = 24) -> dict[str, str]:
        full = super()._build_environment(width, height)
        return {k: v for k, v in full.items() if k in KEEP or k.startswith(SET_BY_TEXTUAL_SERVE)} | self.env

    @property
    def quit(self) -> bool:
        """Whether the console ended as it should, rather than falling over. Known once it has stopped."""
        return self._process is not None and self._process.returncode == 0

    async def run(self) -> None:
        try:
            await super().run()
        finally:
            self.ended.set()

    async def stop(self) -> None:
        try:
            await asyncio.wait_for(super().stop(), QUIT_S)
        except TimeoutError:
            log.warning("a console did not quit within %.0f s; ending its process", QUIT_S)
        finally:
            if self._process is not None:
                try:
                    await asyncio.wait_for(self._process.wait(), QUIT_S)
                except TimeoutError:
                    self._process.kill()
                    await self._process.wait()


class SignIn:
    """A cookie that says this browser gave the piece's token. It opens the console only, never the HTTP API."""

    def __init__(self, piece: str, token: str | None) -> None:
        self.cookie = f"{piece}_console"  # a cookie is shared by every port of a host, so each piece names its own
        self.token = token

    def _sign(self, until: str) -> str:
        return hmac.new((self.token or "").encode(), f"{self.cookie}:{until}".encode(), hashlib.sha256).hexdigest()

    def check(self, given: str) -> bool:
        return not self.token or hmac.compare_digest(given.encode(), self.token.encode())

    def value(self) -> str:
        until = str(int(time.time()) + SIGNED_IN_S)
        return f"{until}.{self._sign(until)}"

    def ok(self, cookies: Mapping[str, str]) -> bool:
        if not self.token:
            return True
        until, _, sig = cookies.get(self.cookie, "").partition(".")
        good = hmac.compare_digest(sig.encode(), self._sign(until).encode())
        return good and until.isdigit() and int(until) > time.time()


@dataclass(frozen=True)
class Person:
    """Someone a piece's own sign-in vouches for: who, what their console's environment gets, and when that ends (Unix time)."""

    name: str
    env: Mapping[str, str]
    until: float


@dataclass(frozen=True)
class People:
    """How people sign in to a piece themselves, in place of its token. ``who`` says who a browser's cookies prove, or None, and
    ``page`` is where they sign in: it takes the address to come back to as ``?next=``."""

    who: Callable[[Mapping[str, str]], Awaitable[Person | None]]
    page: str = "/login"


def _same_origin(ws: WebSocket) -> bool:
    """Whether the socket was opened by this server's own page. A browser always says; other clients may not."""
    origin = ws.headers.get("origin")
    return origin is None or urlsplit(origin).netloc.lower() == ws.headers.get("host", "").lower()


def _cells(value: Any, default: int) -> int:
    try:
        return min(max(int(value), 10), 500)
    except (TypeError, ValueError):
        return default


def _zone(name: str | None) -> dict[str, str]:
    """The reader's time zone for the console's clock times, if it is a real one."""
    if not name:
        return {}
    try:
        return {"TZ": ZoneInfo(name).key}
    except (ValueError, OSError):  # unknown, or not a zone name at all
        return {}


def _kept(text: str | None) -> dict[str, str]:
    """What the page kept for its console, if it can be put in an environment."""
    return {KEPT: text} if text and len(text) <= KEPT_MOST and text.isprintable() else {}


def mount(
    app: Starlette,
    *,
    piece: str,
    command: Sequence[str],
    env: Mapping[str, str],
    token: str | None = None,
    sign_in: bool = True,
    people: People | None = None,
    tabs: Sequence[str] = (),
    limit: int = 8,
) -> None:
    """Serve ``command``, a Textual console, at ``/``.

    The console is started with ``--no-splash`` when a page reconnects and ``--tab NAME`` when the address names one of
    ``tabs`` (``/#streams``). It must exit with a status other than 0 when it falls over, so the page can say so.
    At most ``limit`` run at once: each is a process of its own.

    With a ``token``, a browser signs in with it first. With ``sign_in`` off, anyone who can reach the server can open
    the console, and read what it shows with the token in its ``env``; the HTTP API still asks for the token.

    With ``people``, each person signs in with the piece's own sign-in instead, whatever ``token`` and ``sign_in`` say. Their
    console runs with what that sign-in gives it, and ends with it: the page then signs in again and carries on in the same tab.
    The page also looks now and then whether they are still the one signed in, so that signing out elsewhere closes it.

    A browser can keep one line of text for its console, such as how a person arranged a screen, because the console's process
    ends with the page and the piece may have nowhere of its own for it. ``app.open_url("#keep:" + quote(text), new_tab=False)``
    keeps it, and the next console that browser opens has it in ``$CONSOLE_KEPT``. It is whatever the browser sends: the console
    checks it, and shows nothing with it that it wouldn't show anyway.

    With ``$OPS_OS_LINKS`` set, the console can go to the other pieces (:mod:`.switcher`), and a phone's keys include that.
    """
    signed = SignIn(piece, token if sign_in else None)
    page = files(__package__).joinpath("static/terminal.html").read_text().replace("{{piece}}", piece)
    page = page.replace("{{switch}}", "" if links(wrong=log.warning) else "hidden")
    running: set[ConsoleProcess] = set()

    async def known(cookies: Mapping[str, str]) -> Person | None:
        person = await people.who(cookies) if people is not None else None
        return person if person is not None and person.until > time.time() else None

    async def index(request: Request) -> Response:
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    async def session(request: Request) -> Response:
        """GET says whether this browser may open the console, and where people sign in if it may not; POST ``{"token": ...}``
        signs it in."""
        if people is not None:
            if request.method == "POST":
                return JSONResponse({"detail": f"people sign in at {people.page}"}, status_code=403)
            person = await known(request.cookies)
            return JSONResponse(
                {"ok": person is not None, "login": people.page, "name": person and person.name},
                status_code=200 if person else 401,
            )
        if request.method == "GET":
            ok = signed.ok(request.cookies)
            return JSONResponse({"ok": ok}, status_code=200 if ok else 401)
        try:
            given = (await request.json())["token"]
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"detail": 'send {"token": "..."}'}, status_code=422)
        if not isinstance(given, str) or not signed.check(given):
            return JSONResponse({"detail": "that is not this node's token"}, status_code=401)
        r = JSONResponse({"ok": True})
        secure = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
        r.set_cookie(signed.cookie, signed.value(), SIGNED_IN_S, httponly=True, samesite="strict", secure=secure)
        return r

    async def socket(ws: WebSocket) -> None:
        await ws.accept()  # first, so that the page can read why it was closed
        if not _same_origin(ws):
            return await ws.close(ELSEWHERE)
        person = await known(ws.cookies)
        if not (person if people is not None else signed.ok(ws.cookies)):
            return await ws.close(SIGN_IN)
        if len(running) >= limit:
            return await ws.close(FULL)
        q = ws.query_params
        args = [*command]
        if q.get("again"):
            args.append("--no-splash")
        if (tab := q.get("tab")) in tabs:
            args += ["--tab", str(tab)]
        theirs = person.env if person else {}
        console = ConsoleProcess(args, {**env, **theirs, **_zone(q.get("tz")), **_kept(q.get("kept"))}, ws)
        running.add(console)
        reading: asyncio.Task[None] | None = None
        ran_out = False
        try:
            await console.start(_cells(q.get("width"), 80), _cells(q.get("height"), 24))
            reading = asyncio.create_task(_read(ws, console))
            ended = asyncio.create_task(console.ended.wait())
            left = max(person.until - time.time(), 0) if person else None
            done, _ = await asyncio.wait({reading, ended}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            ran_out = not done
            ended.cancel()
        finally:
            try:
                if reading is not None:
                    reading.cancel()
                    await asyncio.wait({reading})
                    if not reading.cancelled() and (e := reading.exception()):
                        log.error("reading from a console's page failed", exc_info=e)
            finally:
                try:
                    await console.stop()  # whatever went wrong, or its process and its place would never be freed
                finally:
                    running.discard(console)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # already closed by the page
            await ws.close(SIGN_IN if ran_out else QUIT if console.quit else STOPPED)

    static = Path(os.path.dirname(textual_serve.__file__)) / "static"
    app.router.routes += [
        Route("/", index, include_in_schema=False),
        Route("/terminal/session", session, methods=["GET", "POST"], include_in_schema=False),
        WebSocketRoute("/terminal/ws", socket),
        Mount("/terminal/static", StaticFiles(directory=static)),
    ]


async def _read(ws: WebSocket, console: ConsoleProcess) -> None:
    """Pass what the page sends (keys, clicks, its size) to the console, until the page goes."""
    while True:
        try:
            message = await ws.receive_json()
        except (WebSocketDisconnect, RuntimeError):
            return
        except (ValueError, KeyError):
            continue
        match message:
            case ["stdin", str(keys)]:
                await console.send_bytes(keys.encode(errors="replace"))
            case ["resize", {"width": width, "height": height}]:
                await console.set_terminal_size(_cells(width, 80), _cells(height, 24))
            case ["ping", str(sent)]:
                try:
                    await ws.send_json(["pong", sent])
                except (WebSocketDisconnect, RuntimeError):
                    return
            case ["focus"]:
                await console.focus()
            case ["blur"]:
                await console.blur()
