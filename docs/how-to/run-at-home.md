# Run at home

Dispatch runs on the lake NUC, beside the Relay hub. A Sigint alert at either house opens a triage case, and the
case closes when the alert clears. Everything is in `deploy/`:

| File | For |
|---|---|
| `dispatch.lake.yaml` | The node: site `lake`, the `triage` process and the `sigint-alerts` trigger |
| `docker-compose.lake.yml` | Dispatch in Docker, reaching the hub's NATS on the NUC's port 4222 |
| `lake.env.example` | The secrets it needs |

## Before you start

The Relay hub must already be running (`deploy/docker-compose.hub.yml` in
[areed145/relay](https://github.com/areed145/relay)) with:

- `work` in `topology.domains` of `relay.hub.yaml` and `relay.leaf.yaml`, so a stream stores `work.>`;
- `work.yaml` in its `examples/kinds/`, which the hub mounts as its strict registry, no older than Dispatch's own
  `src/dispatch/kinds/work.yaml`;
- `$JS.ACK.>` in the `lake` user's publish allow list in `nats/hub.conf`, so Dispatch can ack what it consumes.
  Without it every alert is redelivered after 30 seconds and counted again on its case.

## Start it

```bash
cd deploy
cp lake.env.example lake.env    # DISPATCH_NATS_PASSWORD = LAKE_NATS_PASSWORD from the hub's hub.env
docker compose -f docker-compose.lake.yml --env-file lake.env up -d
docker compose -f docker-compose.lake.yml exec dispatch dispatch check
curl localhost:8100/healthz     # {"ok": true, "site": "lake", "relay": true}
```

Dispatch connects as the `lake` user, so it can only publish as site `lake` (`work.lake.*`) and reads Sigint alerts
from both houses.

## Checking it works

Phase 3 is done when a Sigint alert opens a triage case and the case closes when the alert clears, seen in Relay's
console:

1. In Relay's console (`http://<lake NUC>:8096`), follow `work.lake.>`.
2. Let Sigint open an alert, or publish one by hand as the `lake` user with `relay.client`:
   `sigint.alert.opened` with `{"alert_id": "test-1", "monitor": "test", "severity": "warning"}`.
   `work.case.opened` and `work.task.created` appear, and `curl -H "Authorization: Bearer $DISPATCH_TOKEN"
   localhost:8100/cases` shows one open, high-priority case titled "Triage test (warning)".
3. Clear the alert (`sigint.alert.closed` with `{"alert_id": "test-1"}`). `work.case.closed` appears with outcome
   `cleared`.
