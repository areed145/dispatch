"""What Dispatch asks Sigint: which of the things that some trouble reached are back to how they were before.

Sigint owns how things behave. Dispatch only asks, for a case that waits until they are back (:mod:`dispatch.recovery`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
from pydantic import BaseModel, Field, field_validator

from .settings import KEPT, Model, env

MOST = 1000  # things Sigint takes at once


class SigintLink(Model):
    """Where Sigint is. Without a url, a case closes when its alarm clears, whatever its trigger says."""

    url: str | None = None
    token: str | None = Field(None, description="Dispatch's own token there, normally ${ENV_VAR}. It only reads")
    timeout: float = Field(20.0, gt=0, description="Seconds to wait: Sigint reads the historian first")

    @field_validator("token")
    @classmethod
    def _token(cls, v: str | None) -> str | None:
        return env(v) or None


class SigintDown(RuntimeError):
    """Sigint can't say now. Worth asking again."""


class Seen(BaseModel):
    """How a thing is now, as Sigint judges it by the thing's own limits."""

    entity: str
    name: str | None = None
    state: str  # down, silent or fine
    before: bool = False  # it was like that before the trouble too

    @property
    def missing(self) -> bool:
        return self.state != "fine" and not self.before


class Sigint:
    def __init__(self, link: SigintLink, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.link = link
        self._transport = transport
        self._http: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return self.link.url is not None

    async def recovery(self, entities: list[str], since: datetime) -> list[Seen]:
        """How each thing is that a limit watches. One that none does isn't in the answer."""
        if self._http is None:
            headers = {"Authorization": f"Bearer {self.link.token}"} if self.link.token else {}
            url = (self.link.url or "").rstrip("/")
            self._http = httpx.AsyncClient(
                base_url=url, headers=headers, timeout=self.link.timeout, transport=self._transport, limits=KEPT
            )
        out: list[Seen] = []
        for i in range(0, len(entities), MOST):
            asked: dict[str, Any] = {"entities": entities[i : i + MOST], "since": since.isoformat()}
            try:
                r = await self._http.post("/ops/recovery", json=asked)
                r.raise_for_status()
                out += [Seen.model_validate(x) for x in r.json()["things"]]
            except httpx.HTTPStatusError as e:
                raise SigintDown(f"Sigint answered {e.response.status_code}") from e
            except httpx.HTTPError as e:
                raise SigintDown(f"Sigint did not answer ({type(e).__name__})") from e
            except (ValueError, KeyError, TypeError) as e:
                raise SigintDown("Sigint's answer can't be read") from e
        return out

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
