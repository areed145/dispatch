"""Configuration: one YAML file per node, then ``DISPATCH_*`` environment variables, then keyword overrides.

Every deployment defines its own sites and everything domain-specific here, never in code.
"""

from __future__ import annotations

import os
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

_DURATION = re.compile(r"^(\d+)([smhdw])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
TOKEN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

# What a client of another piece keeps open. An idle connection goes before the 5 seconds a piece keeps its end (uvicorn's
# default), or a request can go out as the piece hangs up, and is lost.
KEPT = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=2.0)


def parse_duration(text: str | int | float) -> timedelta:
    """``30s``, ``15m``, ``12h``, ``7d``, ``2w``, or a number of seconds."""
    if isinstance(text, int | float):
        return timedelta(seconds=text)
    m = _DURATION.match(text.strip())
    if not m:
        raise ValueError(f"duration {text!r} must look like 30s, 15m, 12h, 7d or 2w")
    try:
        return timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})
    except OverflowError as e:
        raise ValueError(f"duration {text!r} is too long") from e


_REF = re.compile(r"\$\{(\w+)\}")


def env(value: str | None) -> str | None:
    """``${NAME}`` reads the environment, so secrets stay out of the file.

    It has to be the whole value. With anything around it, the text itself would be the secret.
    """
    if value and (ref := _REF.fullmatch(value)):
        return os.environ.get(ref[1])
    if value and "${" in value:
        raise ValueError('a variable has to be the whole value, as in "${NAME}", with nothing around it and no default')
    return value


def named(value: str | None) -> str | None:
    """As ``env``, but a variable that is unset or empty is an error."""
    got = env(value)
    if value and not got:
        raise ValueError(f"it is {value}, and that variable isn't set")
    return got


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)  # a value in an error can be a secret


class NatsConfig(Model):
    servers: list[str] = Field(default_factory=lambda: ["nats://127.0.0.1:4222"])
    creds: str | None = None
    user: str | None = None
    password: str | None = None
    token: str | None = None

    @field_validator("password", "token")
    @classmethod
    def _env(cls, v: str | None) -> str | None:
        return named(v)

    def options(self) -> dict[str, Any]:
        return {k: v for k, v in {"user_credentials": self.creds, "user": self.user, "password": self.password,
                                  "token": self.token}.items() if v}


class RelayConfig(Model):
    """How this node reaches Relay. ``enabled: false`` runs alone with an in-process bus."""

    enabled: bool = False
    kinds: list[str] = Field(default_factory=list)


class HttpConfig(Model):
    host: str = "0.0.0.0"
    port: int = 8100
    token: str | None = None
    console: bool = Field(True, description="Serve the terminal console at /; when false, / is the web page")
    console_sign_in: bool = Field(True, description="A browser gives the token once to open the terminal console")
    console_person: str | None = Field(None, description="Who the served console works as, when the token doesn't say")
    console_act: bool = Field(False, description="Whether a console opened without a sign-in may change things")
    consoles: int = Field(8, ge=1, description="How many terminal consoles can be open at once, about 80 MB each")

    @field_validator("console_sign_in", mode="before")
    @classmethod
    def _blank(cls, v: Any) -> Any:
        """Left empty in an env file means not set, and not set asks for the token."""
        return True if v == "" else v

    @field_validator("token")
    @classmethod
    def _env(cls, v: str | None) -> str | None:
        """Unset is an error, not "no token": that would leave the API open to anyone."""
        return named(v) or None


class NodeConfig(Model):
    """What every piece's node has. Each piece's ``Config`` adds its own sections."""

    site: str = "local"
    service: str = "dispatch"
    store: str = "sqlite:///dispatch.db"
    nats: NatsConfig = Field(default_factory=NatsConfig)
    relay: RelayConfig = Field(default_factory=RelayConfig)
    http: HttpConfig = Field(default_factory=HttpConfig)

    @field_validator("site", "service")
    @classmethod
    def _token(cls, v: str) -> str:
        if not TOKEN.match(v):
            raise ValueError(f"{v!r} must be lowercase letters, digits, '-' or '_'")
        return v


C = TypeVar("C", bound=NodeConfig)

ENV = {
    "DISPATCH_SITE": ("site",),
    "DISPATCH_STORE": ("store",),
    "DISPATCH_TOKEN": ("http", "token"),
    "DISPATCH_PORT": ("http", "port"),
    "DISPATCH_CONSOLE_SIGN_IN": ("http", "console_sign_in"),
    "DISPATCH_CONSOLE_PERSON": ("http", "console_person"),
    "DISPATCH_NATS_USER": ("nats", "user"),
    "DISPATCH_NATS_PASSWORD": ("nats", "password"),
    "DISPATCH_NATS_CREDS": ("nats", "creds"),
}


def load(cls: type[C], path: str | Path | None = None, **overrides: Any) -> C:
    """Read ``path`` (or ``$DISPATCH_CONFIG``), then ``DISPATCH_*`` variables, then ``overrides``."""
    named = "--config" if path else "$DISPATCH_CONFIG"
    path = path or os.environ.get("DISPATCH_CONFIG")
    raw: dict[str, Any] = {}
    if path:
        if not Path(path).exists() or Path(path).is_dir():  # on its defaults it would run without the token the file asks for
            raise ValueError(
                f"{named} names a config file that isn't there: {path}. Correct the path, or leave {named} empty "
                "to run without a file"
            )
        raw = yaml.safe_load(Path(path).read_text()) or {}
    for var, keys in ENV.items():
        if var in os.environ:
            if keys == ("http", "token") and not os.environ[var]:
                continue  # empty is the same as unset: it must not turn off the token the file asks for
            node = raw
            for k in keys[:-1]:
                node = node.setdefault(k, {})
            node[keys[-1]] = os.environ[var]
    if "DISPATCH_NATS_URL" in os.environ:
        raw.setdefault("nats", {})["servers"] = os.environ["DISPATCH_NATS_URL"].split(",")
        raw.setdefault("relay", {})["enabled"] = True
    raw.update({k: v for k, v in overrides.items() if v is not None})
    return cls.model_validate(raw)
