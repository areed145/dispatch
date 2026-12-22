# Getting started

Dispatch runs alone on a laptop with SQLite and no NATS, and joins [Relay](https://areed145.github.io/relay/) when
you point it at one.

## Install

```bash
pip install "dispatch-work[all] @ git+https://github.com/areed145/dispatch"
```

Python 3.11 or later. `[all]` adds the MCP server and Postgres support.

## Try it in memory

```bash
dispatch demo
```

A fake Sigint alert opens a case, the alert clearing closes it, and the case's history and events are printed.

## Run a node

```bash
dispatch -c examples/dispatch.local.yaml check     # load the config, list processes and triggers
dispatch -c examples/dispatch.local.yaml serve     # terminal console on http://localhost:8100
```

Then start a case and look at someone's work:

```bash
curl -X POST localhost:8100/cases -H 'content-type: application/json' \
     -d '{"process": "triage", "title": "Boiler pressure high", "entities": ["ent_01JBOILER"]}'
curl 'localhost:8100/work?for=adam'
```

## Join Relay

1. Register Dispatch's kinds at the hub: copy `src/dispatch/kinds/work.yaml` into Relay's registry paths, and add `work`
   to Relay's `topology.domains` so a stream stores `work.>`.
2. Set `relay.enabled: true` and `nats.servers` in Dispatch's config, or just `DISPATCH_NATS_URL`.
3. Restart. Triggers subscribe with durable consumers, so Dispatch picks up where it left off after a restart, and
   the outbox publishes anything written while NATS was away.

## Connect an agent

```bash
claude mcp add dispatch -- dispatch mcp -c /etc/dispatch/dispatch.yaml
```
