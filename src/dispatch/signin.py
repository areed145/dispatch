"""Who is calling: every request to the HTTP API becomes an :class:`Actor`, a person, an agent or a service.

Three ways to say so, all as ``Authorization: Bearer ...``:

- **A caller's own token** (``http.callers``): a service or an agent, known by the token it was given.
- **A signed-in person's token** (``sign_in``): issued by an OpenID Connect provider, such as Pocket ID at home or
  Microsoft at work, and checked here against the provider's published keys. Conn passes it on with each action.
- **The shared token** (``http.token``), which says nothing about who is calling. The request then names its actor in
  its body and Dispatch takes its word for it. Once ``sign_in`` is on, a shared token may only read.

With none of the three configured, everything is open and names are taken as given.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any

import httpx
from fastapi import Depends, HTTPException, Request
from pydantic import Field, field_validator, model_validator

from .id_token import Provider, ProviderDown, SignInError, roles_in, same
from .models import ActorKind
from .settings import Model, env
from .sight import Sight, fence, reads_cases

log = logging.getLogger("dispatch.signin")


class May(StrEnum):
    """What a caller may do. Anyone who gets in may read."""

    WORK = "work"  # start and change cases, take and finish tasks; triage and the rota stay a person's
    SETUP = "setup"  # change what a site adds: its processes, triggers, people and rotas


class Caller(Model):
    """One caller with its own token. The name's prefix says what it is: ``agent:seer``, ``service:conn``, or a
    person's plain name."""

    name: str
    token: str | None = Field(None, description="Its token, normally ${ENV_VAR}; a caller without one can't get in")
    may: list[May] | None = Field(None, description="Default: [work]. [] may only read; setup is only ever given by name")
    exercises: list[str] | None = Field(None, min_length=1, description="The sites of exercises it is for, and the only ones "
                                              "it may see or do anything at. Default: any site, real ones too")
    cases_of: str | None = Field(None, description="A project, by its namespace in Lattice. It may read that project's cases and "
                                 "what was decided on them, and nothing else")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("a caller needs a name")
        return v.strip()

    @field_validator("token")
    @classmethod
    def _token(cls, v: str | None) -> str | None:
        return env(v) or None

    @model_validator(mode="after")
    def _agents_dont_set_up(self) -> Caller:
        if self.may and May.SETUP in self.may and self.kind is ActorKind.AGENT:
            raise ValueError(f"{self.name} is an agent, and an agent may not change who hears about what")
        return self

    @model_validator(mode="after")
    def _limited_as_it_says(self) -> Caller:
        for limit in ("exercises", "cases_of"):  # with nothing after it, it would be no limit at all
            if limit in self.model_fields_set and getattr(self, limit) is None:
                raise ValueError(f"{limit} of {self.name} is empty: say what it is for, or leave it out")
        if self.cases_of is None:
            return self
        if not self.cases_of.strip():
            raise ValueError(f"cases_of of {self.name} needs a project")
        if self.may or self.exercises:
            raise ValueError(f"{self.name} has cases_of, so it only reads: leave out exercises, and may or give it []")
        return self

    @property
    def kind(self) -> ActorKind:
        return ActorKind.of(self.name)

    def actor(self, roles: list[str]) -> Actor:
        may = [] if self.cases_of else [May.WORK] if self.may is None else self.may
        return Actor(self.name, self.kind, roles, frozenset(may), self.exercises, self.cases_of)


class SignInConfig(Model):
    """The OpenID Connect provider people sign in with, and how its tokens name them."""

    issuer: str = Field(examples=["https://id.example.net"])
    audience: list[str] = Field(min_length=1, description="Whose tokens to accept: the client id of Conn, and of any console")
    name_claim: str = "preferred_username"
    roles_claim: str = "groups"
    roles: dict[str, list[str]] = Field(
        default_factory=dict, description="Group -> the roles it gives; a group not listed is a role of the same name"
    )
    setup: list[str] = Field(default_factory=list, description="The roles whose people may also change a site's setup")
    timeout: float = 5.0


@dataclass(frozen=True)
class Actor:
    """Who a request is from. ``name`` is None when only the shared token (or nothing) vouches for it."""

    name: str | None
    kind: ActorKind | None
    roles: list[str] | None
    may: frozenset[May]
    exercises: list[str] | None = None  # the only sites it may see or do anything at
    cases_of: str | None = None  # the project whose cases it may read, and nothing else

    def named(self, given: str | None, field: str, default: str = "") -> str:
        """The name to record. A verified caller is itself and can't act as anyone else."""
        given = (given or "").strip()
        if self.name is None:
            given = given or default
            if not given:
                raise HTTPException(422, f"{field} is needed: the request doesn't say who it is from")
            return given
        if given and given != self.name:
            raise HTTPException(403, f"this token is {self.name}'s, so it can't act as {given}")
        return self.name


ANYONE = Actor(None, None, None, frozenset(May))
READER = Actor(None, None, None, frozenset())


class SignIn:
    """Who a person's token says they are, and what that lets them do here."""

    def __init__(self, cfg: SignInConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        self._transport = transport
        self.provider = Provider(cfg.issuer, cfg.audience, cfg.name_claim, self._get)

    async def _get(self, url: str) -> Any:
        async with httpx.AsyncClient(timeout=self.cfg.timeout, transport=self._transport) as http:
            try:
                return (await http.get(url)).raise_for_status().json()
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                raise ConnectionError(str(e)) from e

    async def person(self, token: str) -> Actor:
        try:
            name, claims = await self.provider.person(token)
        except ProviderDown as e:
            raise HTTPException(503, f"can't check a sign-in: {e}") from e
        roles = roles_in(claims, self.cfg.roles_claim, self.cfg.roles)
        may = [May.WORK, May.SETUP] if set(roles) & set(self.cfg.setup) else [May.WORK]
        return Actor(name, ActorKind.PERSON, roles, frozenset(may))


class Door:
    """Lets a request in and says who it is from."""

    def __init__(
        self,
        token: str | None,
        callers: list[Caller],
        sign_in: SignInConfig | None,
        roles: Callable[[str], list[str]],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.token = token
        self.callers = callers
        self.sign_in = SignIn(sign_in, transport) if sign_in else None
        self.roles = roles
        self.vouched: dict[str, Actor] = {}  # a key used once, for a request that the hub passed on
        for c in callers:
            if not c.token:
                log.warning("%s has no token set, so it can't get in", c.name)

    def caller(self, got: str) -> Actor | None:
        """The caller whose own token this is."""
        for c in self.callers:
            if c.token and same(got, c.token):
                return c.actor(self.roles(c.name))
        return None

    async def who(self, authorization: str) -> Actor:
        if known := self.vouched.get(authorization.removeprefix("Bearer ").strip()):
            return known
        if not (self.token or self.callers or self.sign_in):
            return ANYONE
        got = authorization.removeprefix("Bearer ").strip()
        if got and (known := self.caller(got)):
            return known
        if got and self.token and same(got, self.token):
            return READER if self.sign_in else ANYONE
        if got and self.sign_in:
            try:
                return await self.sign_in.person(got)
            except SignInError as e:
                raise HTTPException(401, f"this sign-in was not accepted: {e}") from e
        raise HTTPException(401, "a valid bearer token is required")


def sent_on(door: Door, who: Actor, authorization: str) -> dict[str, Any]:
    """What the hub says of whoever asked, for the site that works the case. Only a person's own sign-in goes along: a
    token for this Dispatch is nobody else's business."""
    got = authorization.removeprefix("Bearer ").strip()
    signed_in = door.sign_in is not None and who.name is not None and door.caller(got) is None
    return {"name": who.name} | ({"token": got} if signed_in else {})


async def sent_by_hub(door: Door, said: dict[str, Any]) -> Actor:
    """Who a request that the hub passed on is from. Where people sign in here, a person is only who their own sign-in says."""
    name = said.get("name")
    if door.sign_in and (name is None or ActorKind.of(name) is ActorKind.PERSON):
        try:
            return await door.sign_in.person(str(said.get("token") or ""))
        except SignInError as e:
            raise HTTPException(401, f"this sign-in was not accepted at this site: {e}") from e
    return Actor(name, ActorKind.of(name) if name else None, None, frozenset([May.WORK]))


NO_SETUP = "{} may not change a site's setup: that takes a caller with may: [setup], or a role in sign_in.setup"


def may_change(who: Actor, draft: bool) -> None:
    """Changing how a case is worked takes ``setup``. An agent that may work can keep a draft, for a person to turn on."""
    if May.SETUP in who.may or (draft and who.name and ActorKind.of(who.name) is ActorKind.AGENT):
        return
    if who.name and ActorKind.of(who.name) is ActorKind.AGENT:
        raise HTTPException(403, f"{who.name} is an agent, so it may keep a draft and a person turns it on")
    raise HTTPException(403, NO_SETUP.format(who.name))


def _needs(may: May | None = None) -> Callable[[Request], Awaitable[Actor]]:
    async def actor(request: Request) -> Actor:
        door: Door = request.app.state.door
        who = await door.who(request.headers.get("authorization", ""))
        if who.exercises is not None:
            fence(request, who.name, Sight(request.app.state.service, who.exercises))
        if who.cases_of is not None:
            reads_cases(request, who.name, Sight(request.app.state.service, None, who.cases_of))
        if may is not None and may not in who.may:
            if who.name is None:
                raise HTTPException(403, "the shared token may only read once sign-in is on: sign in, or use your own token")
            if may is May.SETUP:
                raise HTTPException(403, NO_SETUP.format(who.name))
            raise HTTPException(403, f"{who.name} may only read")
        return who

    return actor


# What a route asks for: anyone let in, someone who may change work, or someone who may change a site's setup.
Reader = Annotated[Actor, Depends(_needs())]
Worker = Annotated[Actor, Depends(_needs(May.WORK))]
Installer = Annotated[Actor, Depends(_needs(May.SETUP))]
