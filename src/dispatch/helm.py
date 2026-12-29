"""What Dispatch asks of Helm: the commands that wait on someone, moved to whoever accepts their handover, and the commands
that steps ask for (:mod:`dispatch.commands`).

Helm owns commands. Dispatch asks which ones wait on the person who is leaving, and asks Helm to give them to the person
who accepted. Helm decides, and keeps who asked for each one: a handover never lets anyone approve their own command.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx
from pydantic import Field, field_validator

from .settings import KEPT, Model, env


class HelmLink(Model):
    """Where Helm is. Without a url, a handover holds no commands."""

    url: str | None = None
    token: str | None = Field(None, description="Dispatch's own token there, normally ${ENV_VAR}")
    name: str = Field("service:dispatch", description="What Helm calls Dispatch: the name of its caller there")
    timeout: float = 2.0  # shorter than Conn waits for Dispatch

    @field_validator("token")
    @classmethod
    def _token(cls, v: str | None) -> str | None:
        return env(v) or None


class HelmRefused(ValueError):
    """Helm understood and won't: the command is over, or isn't that person's any more."""

    def __init__(self, why: str, status: int = 409) -> None:
        super().__init__(why)
        self.status = status


class HelmDown(RuntimeError):
    """Helm didn't answer, or didn't let Dispatch in. Worth asking again."""


class HelmSilent(HelmDown):
    """No answer at all, or none for Dispatch: whatever is asked next would go the same way."""


# What Helm answers when it won't do it, whoever asks again. A 401 or a 5xx may be put right.
REFUSALS = {400, 403, 404, 409, 422}


class Helm:
    def __init__(self, link: HelmLink, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.link = link
        self.transport = transport
        self._http: httpx.AsyncClient | None = None
        self._fields: set[str] = set()  # what its requests may say

    @property
    def configured(self) -> bool:
        return self.link.url is not None

    async def _call(self, method: str, path: str, **kw: Any) -> Any:
        if self._http is None:
            headers = {"Authorization": f"Bearer {self.link.token}"} if self.link.token else {}
            self._http = httpx.AsyncClient(
                base_url=(self.link.url or "").rstrip("/"), headers=headers, timeout=self.link.timeout, transport=self.transport,
                limits=KEPT,
            )
        try:
            r = await self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise HelmSilent(f"Helm did not answer ({type(e).__name__})") from e
        if r.status_code in (502, 503, 504):
            raise HelmSilent(f"Helm answered {r.status_code}")  # a proxy, with no Helm behind it
        try:
            body = r.json()
        except ValueError as e:
            raise HelmDown(f"Helm answered {r.status_code}, and not in JSON") from e
        if r.status_code in REFUSALS:
            raise HelmRefused(str(body.get("detail") if isinstance(body, dict) else body), r.status_code)
        if r.status_code == 401:
            raise HelmSilent("Helm answered 401: check Dispatch's token there")
        if r.status_code >= 400:
            raise HelmDown(f"Helm answered {r.status_code}")
        return body

    async def waiting_on(self, person: str) -> list[dict[str, Any]]:
        """The commands still waiting for approval that are this person's to follow."""
        if not self.configured:
            return []
        return list(await self._call("GET", "/commands", params={"state": "pending", "owner": person, "limit": 1000}))

    async def takes(self, *fields: str) -> bool:
        """Whether this Helm knows all of these fields of a request: ``key``, which makes one command of asking twice, and
        ``exercise``, which refuses a thing that is real. An older one takes no notice of what it doesn't know."""
        if not self._fields.issuperset(fields):
            schemas = ((await self._call("GET", "/openapi.json")).get("components") or {}).get("schemas") or {}
            self._fields = set((schemas.get("CommandIn") or {}).get("properties") or {})
        return self._fields.issuperset(fields)

    async def request(self, **asked: Any) -> dict[str, Any]:
        """Ask for a command, or get the one already asked for with the same ``key``."""
        return dict(await self._call("POST", "/commands", json=asked | {"requested_by": self.link.name}))

    async def command(self, command_id: str) -> dict[str, Any]:
        return dict(await self._call("GET", f"/commands/{quote(command_id, safe='')}"))

    async def asked_for(self, key: str) -> dict[str, Any] | None:
        """The command Dispatch asked for with a key, if Helm heard it. The key is looked at here too: a Helm from before keys
        answers with every command there is."""
        got = list(await self._call("GET", "/commands", params={"key": key, "limit": 1000}))
        mine = (key, self.link.name)
        return next((dict(c) for c in got if (c.get("key"), c.get("requested_by")) == mine), None)

    async def cancel(self, command_id: str) -> dict[str, Any]:
        return dict(await self._call("POST", f"/commands/{quote(command_id, safe='')}/cancel", json={"by": self.link.name}))

    async def reassign(self, command_id: str, *, to: str, owner: str, handover_id: str) -> None:
        """Give a waiting command to ``to``, if it is still ``owner``'s."""
        path, body = f"/commands/{quote(command_id, safe='')}", {"by": self.link.name, "to": to, "from": owner}
        try:
            await self._call("POST", f"{path}/reassign", json=body | {"handover_id": handover_id})
        except HelmRefused:
            # it may have moved already, with the answer lost, and have ended since
            if (await self._call("GET", path)).get("owner") != to:
                raise

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
