"""Whether a sign-in is good: an OpenID Connect ID token, checked against its provider's published keys, which are fetched
once and kept. It says who someone is. What they may do is each piece's own to say.

Nothing here knows which piece it is in, so every piece that people sign in to carries the same file. Its source is Relay's
``tools/devkit/shared/``, and ``tools/sync_devkit.py`` copies it: change it there, not in a piece.

A piece brings its own way to read an address, ``get``, which returns the parsed JSON and raises ``OSError`` when it can't.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Generator, Mapping
from typing import Any, TypeVar

import jwt

log = logging.getLogger(__name__)

# Signatures made with a private key only: an HMAC "signed" with a public key must never pass.
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]
LEEWAY = 30  # seconds of clock difference allowed between the provider and this host
REFETCH = 60  # seconds between two looks at the provider's keys for a key id nobody has seen
RETRY = 5  # seconds to leave a provider alone after it failed to answer
FRESH = 3600  # seconds after which the keys are read again, so one the provider withdrew stops counting
NOT_READ = (OSError, ValueError, KeyError, TypeError, AttributeError)  # no answer, or one that makes no sense

T = TypeVar("T")


class SignInError(ValueError):
    """A token that doesn't prove who someone is."""


class ProviderDown(ConnectionError):
    """The provider can't be asked, so nobody can say whether a sign-in is good."""


def same(given: str | None, secret: str | None) -> bool:
    """Whether someone gave this secret, in a time that doesn't tell how much of it was right. An empty one is never right."""
    return bool(given and secret) and hmac.compare_digest(str(given).encode(), str(secret).encode())


def roles_in(claims: Mapping[str, Any], claim: str, named: Mapping[str, list[str]]) -> list[str]:
    """The roles a person's groups give: those ``named`` for a group, else one of the group's own name."""
    groups = claims.get(claim) or []
    return sorted({r for g in (groups if isinstance(groups, list) else [groups]) for r in named.get(str(g), [str(g)])})


class _Provider:
    """What is known of the provider, and when to ask it again. What is here already never waits for one that is slow or down."""

    def __init__(self, issuer: str, audience: str | list[str], name_claim: str) -> None:
        self.issuer, self.audience, self.name_claim = issuer.rstrip("/"), audience, name_claim
        self.doc: dict[str, Any] = {}  # its addresses
        self.keys: dict[str | None, jwt.PyJWK] = {}
        self._read = self._next = float("-inf")
        self._failed = False

    def _fresh(self) -> bool:
        return time.monotonic() - self._read < FRESH

    def _due(self, found: object) -> bool:
        return time.monotonic() >= self._next and (found is None or not self._fresh())

    def _reading(self) -> Generator[str, Any, None]:
        """Yields each address to read, and is sent what it said."""
        doc = yield f"{self.issuer}/.well-known/openid-configuration"
        if str(doc.get("issuer", "")).rstrip("/") != self.issuer:
            raise ValueError(f"it calls itself {doc.get('issuer')!r}")
        published = yield doc["jwks_uri"]
        keys: dict[str | None, jwt.PyJWK] = {}
        for raw in published["keys"]:
            try:
                keys[raw.get("kid")] = jwt.PyJWK(raw)
            except jwt.PyJWTError:  # a kind of key this library doesn't know; the others still work
                log.info("skipped the sign-in key %s", raw.get("kid"))
        self.doc, self.keys = doc, keys

    def _worked(self) -> None:
        self._read = time.monotonic()
        self._next, self._failed = self._read + REFETCH, False

    def _broke(self, e: Exception) -> None:
        self._next, self._failed = time.monotonic() + RETRY, True
        log.warning("can't read the sign-in keys of %s: %s", self.issuer, e)

    def _or_down(self, found: T | None) -> T | None:
        if found is None and self._failed:
            raise ProviderDown(f"{self.issuer} did not answer")
        return found

    @staticmethod
    def _kid(token: str) -> str | None:
        try:
            kid: str | None = jwt.get_unverified_header(token).get("kid")
        except jwt.PyJWTError as e:
            raise SignInError(str(e)) from e
        return kid

    def _claims(self, token: str, key: jwt.PyJWK | None) -> tuple[str, dict[str, Any]]:
        if key is None:
            raise SignInError("it is signed with a key the provider doesn't have")
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=self.audience,
                leeway=LEEWAY,
                options={"require": ["exp", "iat", "iss", "aud", "sub"], "verify_iss": False},
            )
        except jwt.PyJWTError as e:
            raise SignInError(str(e)) from e
        if str(claims["iss"]).rstrip("/") != self.issuer:
            raise SignInError("another provider issued it")
        # A token an app got for itself, not for a person, names no one.
        name = claims.get(self.name_claim)
        if not isinstance(name, str) or not name.strip():
            raise SignInError(f"it has no {self.name_claim}, so it isn't a person's")
        if name.strip().lower().partition(":")[0].strip() in ("agent", "service"):
            raise SignInError(f"{name!r} is not a name a person can have here")
        return name.strip(), claims


class Provider(_Provider):
    """For a piece whose routes are async."""

    def __init__(
        self, issuer: str, audience: str | list[str], name_claim: str, get: Callable[[str], Awaitable[Any]]
    ) -> None:
        super().__init__(issuer, audience, name_claim)
        self._get, self._lock = get, asyncio.Lock()

    async def look(self, find: Callable[[], T | None]) -> T | None:
        """What ``find`` finds in the provider's ``doc`` or ``keys``, once it has been asked if need be."""
        if (found := find()) is not None and (self._lock.locked() or self._fresh()):
            return found
        async with self._lock:
            if self._due(find()):
                try:
                    reading = self._reading()
                    url = next(reading)
                    while True:
                        said = await self._get(url)
                        try:
                            url = reading.send(said)
                        except StopIteration:
                            break
                    self._worked()
                except NOT_READ as e:
                    self._broke(e)
            return self._or_down(find())

    async def person(self, token: str) -> tuple[str, dict[str, Any]]:
        """The person an ID token names, and all it says about them."""
        kid = self._kid(token)
        return self._claims(token, await self.look(lambda: self.keys.get(kid)))


class BlockingProvider(_Provider):
    """For a piece whose routes run in threads."""

    def __init__(self, issuer: str, audience: str | list[str], name_claim: str, get: Callable[[str], Any]) -> None:
        super().__init__(issuer, audience, name_claim)
        self._get, self._lock = get, threading.Lock()

    def look(self, find: Callable[[], T | None]) -> T | None:
        """What ``find`` finds in the provider's ``doc`` or ``keys``, once it has been asked if need be."""
        if (found := find()) is not None and (self._lock.locked() or self._fresh()):
            return found
        with self._lock:
            if self._due(find()):
                try:
                    reading = self._reading()
                    url = next(reading)
                    while True:
                        said = self._get(url)
                        try:
                            url = reading.send(said)
                        except StopIteration:
                            break
                    self._worked()
                except NOT_READ as e:
                    self._broke(e)
            return self._or_down(find())

    def person(self, token: str) -> tuple[str, dict[str, Any]]:
        """The person an ID token names, and all it says about them."""
        kid = self._kid(token)
        return self._claims(token, self.look(lambda: self.keys.get(kid)))
