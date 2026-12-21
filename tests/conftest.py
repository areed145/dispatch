from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from dispatch.bus import MemoryBus
from dispatch.config import Config
from dispatch.db import Database
from dispatch.service import DispatchService

TRIAGE: dict[str, Any] = {
    "close_on": ["cleared"],
    "steps": [
        {"name": "look", "title": "Look", "role": "ops", "sla": "4h", "escalate_to": "eng"},
        {"name": "fix", "title": "Fix", "role": "eng",
         "form": {"type": "object", "required": ["note"], "properties": {"note": {"type": "string"}}}},
    ],
}

ALERTS: dict[str, Any] = {"name": "alerts", "open": "sigint.*.alert.opened", "close": "sigint.*.alert.closed",
                          "process": "triage", "key": ["data.alert_id"], "title": "Triage {data[monitor]}",
                          "priority": {"field": "data.severity", "map": {"critical": "urgent"}}}


def config(**kw: Any) -> Config:
    raw: dict[str, Any] = {"site": "lake", "store": "memory", "processes": {"triage": TRIAGE},
                           "triggers": [ALERTS], "roles": {"adam": ["ops"]}}
    raw.update(kw)
    return Config.model_validate(raw)


@pytest.fixture
async def svc() -> AsyncIterator[DispatchService]:
    s = DispatchService(config(), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    yield s
    await s.outbox.stop()
