# Triggers

A trigger subscribes to subjects on Relay and starts, updates or closes cases. Each one uses a durable consumer, so a
Dispatch that was down catches up on what it missed. Trigger types are plug-ins; Dispatch ships `rule`.

## The `rule` type

```yaml
triggers:
  - name: sigint-alerts
    open: "sigint.*.alert.opened"        # start (or count against) a case
    close: "sigint.*.alert.closed"       # send the message below to the matching open case
    message: cleared
    process: triage
    queue: ops                           # optional: where steps without a role go
    key: [data.alert_id]                 # default: [entities, kind]
    title: "Triage {data[monitor]} ({data[severity]})"
    priority: {field: data.severity, map: {critical: urgent, warning: high}, default: normal}
```

**Deduplication.** The key is built from envelope fields (`kind`, `site`, `entities`, `data.<path>`). The default,
`[entities, kind]`, makes ten alerts on one compressor one case with ten occurrences. `[data.alert_id]` makes one
case per alert. A close event finds its case by the same key, computed with the open pattern's kind.

**Titles** use Python format syntax over `kind`, `site`, `entities` and `data`; a missing field shows as `?`.

## Examples

| Event | Case it starts |
|---|---|
| `sigint.*.alert.opened` | Triage the alert, closed automatically when Sigint closes the alert |
| `lattice.*.review.added` | Settle a suggested match, closed when the review item is decided |
| A Home Assistant event, such as a door open for two hours | Check the door |
| A request from a person or an agent | Any process, through `POST /cases` or the MCP server |
