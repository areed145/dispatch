"""Across a real Relay: a Sigint alert on NATS opens a case, and the case's events land in JetStream."""

from __future__ import annotations

from pathlib import Path

from relay import Relay

from dispatch.bus import RelayBus
from dispatch.db import Database
from dispatch.service import DispatchService

from .conftest import config
from .natsutil import apply_streams, eventually, nats_server


async def test_alert_to_case_over_relay(tmp_path: Path) -> None:
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["sigint", "work"], site="lake")
        cfg = config(relay={"enabled": True}, nats={"servers": [url]})
        svc = DispatchService(cfg, Database("memory"), RelayBus("dispatch", "lake", [url]))
        await svc.connect()
        try:
            async with Relay("sigint", "lake", servers=[url]) as sigint:
                await sigint.publish("sigint.alert.opened", {"alert_id": "a-1", "monitor": "boiler", "severity": "warning"},
                                     entities=["ent_BOILER"])
                await eventually(lambda: len(svc.cases()) == 1)
                await sigint.publish("sigint.alert.closed", {"alert_id": "a-1"}, entities=["ent_BOILER"])
                await eventually(lambda: svc.cases()[0].state.value == "closed")
                await eventually(lambda: svc.outbox.unsent() == 0)
                kinds = [e.kind for e in await sigint.replay("work.lake.>", limit=50)]
                assert kinds[0] == "work.case.opened" and kinds[-1] == "work.case.closed"
        finally:
            await svc.stop()
