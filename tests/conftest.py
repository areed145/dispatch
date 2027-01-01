from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from relay import Envelope

from dispatch.bus import MemoryBus, own_registry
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
                           "triggers": [ALERTS], "roles": {"adam": ["ops"], "kim": []}}
    raw.update(kw)
    return Config.model_validate(raw)


@pytest.fixture(autouse=True)
def kinds_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every event any test publishes has a kind in the file Dispatch ships, and fits its schema."""
    registry, deliver = own_registry(), MemoryBus.deliver

    async def checked(self: MemoryBus, env: Envelope) -> None:
        if env.source.service == "dispatch":
            registry.check(env)
        await deliver(self, env)

    monkeypatch.setattr(MemoryBus, "deliver", checked)


@pytest.fixture
async def svc() -> AsyncIterator[DispatchService]:
    s = DispatchService(config(), Database("memory"), MemoryBus("dispatch", "lake"))
    await s.connect()
    yield s
    await s.outbox.stop()
