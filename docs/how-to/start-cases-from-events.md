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

## 4. Try it without Relay

```bash
dispatch demo
```

A fake Sigint alert opens a case, the alert clearing closes it, and the case's history and events are printed. See
[Triggers](../explanation/triggers.md) for every option.
