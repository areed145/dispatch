# Triggers

A trigger subscribes to subjects on Relay and starts, updates or closes cases. Each one reads its open and close
patterns through one durable consumer, `dispatch-<trigger>`, so a Dispatch that was down catches up on what it missed,
and it handles them one at a time in the order Relay stored them. Trigger types are plug-ins; Dispatch ships `rule`.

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
    when: {data.class: alarm}            # optional: only events whose fields match (a list means any of them)
    triage: true                         # optional: the case starts in triage
    feedback: data.alert_id              # optional: the source's own id for it, sent back with the triage decision
    member: data.alert_id                # optional: names one alert in its open and its close (default: feedback)
    hold: 15m                            # optional: how long a close that beat its open waits for it
    sla_from:                            # optional: the alarm's own time to respond as the steps' time limit
      field: data.respond_within_s       # seconds, on the event that opens the case
      steps: [respond]                   # optional: the steps it times (default: every step)
      scale: 1.0                         # optional: for drills that compress time
```

**Filters.** `when` maps envelope paths to the value they must have. Sigint marks each alert's class (`alarm`,
`alert` or `event`); only alarms need a response, so only they open cases.

**Triage.** With `triage: true` the case waits for a person to accept, decline or merge it; see
[Cases and tasks](cases.md#triage). The trigger keeps what started it on the case (`data._source`: the trigger, the
event's kind and id, and the `feedback` ref) so the decision can be sent back to the source as a label.

**Deduplication.** The key is built from envelope fields (`kind`, `site`, `entities`, `data.<path>`). The default,
`[entities, kind]`, makes ten alerts on one compressor one case with ten occurrences. `[data.alert_id]` makes one
case per alert. A close event finds its case by the same key, computed with the open pattern's kind.

**One ordered life per case.** A case holds the set of its alerts (`data._alerts`, each `open` or `cleared`, named by
`member`): the one that opened it, each repeat on its key, and every alert of a case merged into it. A close marks its
alert cleared and sends the process the `message` only when no alert of the case is still open, never on the first
close. A merged alert's close finds the case it was merged into. With neither `member` nor `feedback`, every event on a
key is the same alert, so the first close clears the case.

Because one consumer reads both patterns in order, a backlog (a site reconnecting, a restart, a replay) can't hand
Dispatch an alert's close before its open. A close that still comes first, with no case to clear, is held for `hold`;
if its open arrives in that time, the case opens and clears at once. `work.<site>.case.closed` lists the case's alerts
and their state, so a person who closes it by hand records which were still open.

**Time to respond.** An alarm record says how long an operator has to respond (ISA-18.2's time to respond; Sigint
sends it as `respond_within_s`). With `sla_from`, the case keeps it (`data._respond`: `within_s`, the time it is
`by`, and the `steps` it times), and each of those steps is due that long after the case opened instead of after its
own `sla`. An event without the field falls back to the steps' own SLAs. Keep a short acknowledgement step, such as
triage, on its own SLA by leaving it out of `steps`.

**Titles** use Python format syntax over `kind`, `site`, `entities` and `data`; a missing field shows as `?`.

## Examples

| Event | Case it starts |
|---|---|
| `sigint.*.alert.opened` | Triage the alert, closed automatically when Sigint closes the alert |
| `relay.*.site.quiet` | Find out why a site went quiet, closed when `relay.*.site.back` says it is back |
| `lattice.*.review.added` | Settle a suggested match, closed when the review item is decided |
| A Home Assistant event, such as a door open for two hours | Check the door |
| A request from a person or an agent | Any process, through `POST /cases` or the MCP server |
