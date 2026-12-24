# Start cases from events

A trigger subscribes to subjects on Relay and starts, updates or closes cases. This guide adds one that opens a
triage case when Sigint raises an alert and closes it when the alert clears.

## 1. Have a process for the case

```yaml
processes:
  triage:
    description: Look at an alert, then close it or hand it to engineering
    close_on: [cleared]
    steps:
      - {name: look, title: Look at the alert, role: ops, sla: 4h, escalate_to: eng}
```

`close_on` names the messages that close the case from outside, at whatever step it is.

## 2. Add the trigger

```yaml
triggers:
  - name: sigint-alerts
    open: "sigint.*.alert.opened"
    close: "sigint.*.alert.closed"
    message: cleared
    process: triage
    title: "Triage {data[monitor]} ({data[severity]})"
    priority: {field: data.severity, map: {critical: urgent, warning: high}, default: normal}
```

- `key` decides which events share a case. The default, `[entities, kind]`, makes ten alerts on one compressor one
  case with ten occurrences; `[data.alert_id]` makes one case per alert.
- `title` uses Python format syntax over `kind`, `site`, `entities` and `data`; a missing field shows as `?`.

## 3. Check and connect

```bash
dispatch -c dispatch.yaml check     # lists the processes and triggers it loaded
```

Turn Relay on (`relay.enabled: true` and `nats.servers`, or just `DISPATCH_NATS_URL`) and restart. Each trigger uses a
durable consumer, so a Dispatch that was down catches up on what it missed.

## 4. Open a case when a site goes quiet or runs out of room

Silence from a site is an alarm of its own: its alarms can't reach anyone. Relay's hub publishes `relay.<hub>.site.quiet`
when a site's heartbeats stop and `relay.<hub>.site.back` when they return, so the same rule turns it into a case:

```yaml
  - name: quiet-sites
    open: "relay.*.site.quiet"
    close: "relay.*.site.back"
    process: triage
    key: [data.site]                 # one case per site, not per hub
    hold: 1s                         # Relay says these in order: a "back" without a case isn't one for the next quiet
    title: "{data[site]} went quiet"
    priority: high
```

A site running out of disk ends the same way, because Relay then refuses new messages, alarms among them. The hub says so
while there is still room, with `relay.<hub>.space.low`, and says `relay.<hub>.space.ok` once there is enough:

```yaml
  - name: low-space
    open: "relay.*.space.low"
    close: "relay.*.space.ok"
    process: triage
    key: [data.site]
    hold: 1s
    title: "{data[summary]}"         # lake is running out of room: has 1.4 GB of disk left (warns under 2.0 GB)
    priority: high
```

A piece of Ops OS that stops, such as Sigint, is said the same way, with `relay.<hub>.piece.stopped` and `relay.<hub>.piece.back`.
When Dispatch itself or NATS stops there is no case, and Relay pages people itself:

```yaml
  - name: stopped-pieces
    open: "relay.*.piece.stopped"
    close: "relay.*.piece.back"
    process: triage
    key: [data.site, data.piece]
    hold: 1s                         # Relay says these in order: a "back" without a case isn't one for the next stop
    title: "{data[summary]}"         # Sigint stopped: no alarm can go off until it is back
    priority: high
```

Dispatch needs a `relay-bus` that knows these four kinds (areed145/relay#235, areed145/relay#37): an older one sends them to
dead letters.

These events are stored only at a hub, so these triggers belong to the Dispatch that runs there.

## 5. Try it without Relay

```bash
dispatch demo
```

A fake Sigint alert opens a case, the alert clearing closes it, and the case's history and events are printed. See
[Triggers](../explanation/triggers.md) for every option.
