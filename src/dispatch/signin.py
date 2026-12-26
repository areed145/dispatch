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

import asyncio
import hmac
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any

import httpx
import jwt
from fastapi import Depends, HTTPException, Request
from pydantic import Field, field_validator, model_validator

from .models import ActorKind
from .settings import Model, env

log = logging.getLogger("dispatch.signin")

# Signatures made with a private key only: an HMAC "signed" with a public key must never pass.
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]
LEEWAY = 30  # seconds of clock difference allowed between the provider and this host
REFETCH = 60  # seconds between two looks at the provider's keys for a key id nobody has seen
RETRY = 5  # seconds to leave a provider alone after it failed to answer
FRESH = 3600  # seconds after which the keys are read again, so one the provider withdrew stops counting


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

    @property
    def kind(self) -> ActorKind:
        return ActorKind.of(self.name)

    def actor(self, roles: list[str]) -> Actor:
        return Actor(self.name, self.kind, roles, frozenset([May.WORK] if self.may is None else self.may))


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


class SignInError(ValueError):
    """A token that doesn't prove who someone is."""


class SignIn:
    """Checks people's tokens against their provider's published keys, which it fetches once and keeps."""

    def __init__(self, cfg: SignInConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        self._transport = transport
        self._keys: dict[str | None, jwt.PyJWK] = {}
        self._read = self._next = float("-inf")
        self._failed = False
        self._lock = asyncio.Lock()

    async def _fetch(self) -> None:
        base = self.cfg.issuer.rstrip("/")
        async with httpx.AsyncClient(timeout=self.cfg.timeout, transport=self._transport) as http:
            found = await http.get(f"{base}/.well-known/openid-configuration")
            found.raise_for_status()
            doc = found.json()
            if str(doc.get("issuer", "")).rstrip("/") != base:
                raise ValueError(f"it calls itself {doc.get('issuer')!r}")
            got = await http.get(doc["jwks_uri"])
            got.raise_for_status()
        keys: dict[str | None, jwt.PyJWK] = {}
        for raw in got.json()["keys"]:
            try:
                keys[raw.get("kid")] = jwt.PyJWK(raw)
            except jwt.PyJWTError:  # a kind of key this library doesn't know; the others still work
                log.info("skipped the sign-in key %s", raw.get("kid"))
        self._keys = keys

    async def _key(self, kid: str | None) -> jwt.PyJWK:
        def known() -> jwt.PyJWK | None:
            return self._keys.get(kid)

        # A key already here never waits for a provider that is slow or down.
        if (key := known()) and (self._lock.locked() or time.monotonic() - self._read < FRESH):
            return key
        async with self._lock:
            now = time.monotonic()
            if now >= self._next and (known() is None or now - self._read >= FRESH):
                try:
                    await self._fetch()
                    self._read = time.monotonic()
                    self._next, self._failed = self._read + REFETCH, False
                except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
                    self._next, self._failed = time.monotonic() + RETRY, True
                    log.warning("can't read the sign-in keys of %s: %s", self.cfg.issuer, e)
        if key := known():
            return key
        if self._failed:
            raise HTTPException(503, f"can't check a sign-in: {self.cfg.issuer} did not give its keys")
        raise SignInError("it is signed with a key the provider doesn't have")

    async def person(self, token: str) -> Actor:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            key = await self._key(kid)
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=self.cfg.audience,
                leeway=LEEWAY,
                options={"require": ["exp", "iat", "iss", "aud", "sub"], "verify_iss": False},
            )
        except jwt.PyJWTError as e:
            raise SignInError(str(e)) from e
        if str(claims["iss"]).rstrip("/") != self.cfg.issuer.rstrip("/"):
            raise SignInError("another provider issued it")
        # A token an app got for itself, not for a person, names no one.
        name = claims.get(self.cfg.name_claim)
        if not isinstance(name, str) or not name.strip():
            raise SignInError(f"it has no {self.cfg.name_claim}, so it isn't a person's")
        if ActorKind.of(name) is not ActorKind.PERSON:
            raise SignInError(f"{name!r} is not a name a person can have here")
        groups = claims.get(self.cfg.roles_claim) or []
        if not isinstance(groups, list):
            groups = [groups]
        roles = sorted({r for g in groups for r in self.cfg.roles.get(str(g), [str(g)])})
        may = [May.WORK, May.SETUP] if set(roles) & set(self.cfg.setup) else [May.WORK]
        return Actor(name.strip(), ActorKind.PERSON, roles, frozenset(may))


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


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
            if c.token and _same(got, c.token):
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
        if got and self.token and _same(got, self.token):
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
