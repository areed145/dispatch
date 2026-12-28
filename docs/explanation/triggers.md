# Triggers

A trigger subscribes to subjects on Relay and starts, updates or closes cases. Each one reads its open and close
patterns through one durable consumer, `dispatch-<trigger>`, so a Dispatch that was down catches up on what it missed,
and it handles them one at a time in the order Relay stored them. Trigger types are plug-ins; Dispatch ships `rule`.

When `open` or `close` changes in the config file, the trigger reads the new pattern from the next start. What it missed
on subjects both patterns cover is still handled, in order. Subjects it didn't read before start from that restart, as
for a new trigger, so old alarms don't open cases. A pattern moved to another domain counts as new.

Dispatch writes down the consumers it has (`dispatch_consumers` in its store). A trigger or page rule taken out of the
config has its consumer removed at the next start, so one put back later starts with what is new. The triggers of a
site's setup that is left out for now keep theirs, and catch up once it fits again. If the config file has the same
trigger or page rule by then, the file's goes on from the setup's place instead. Each Dispatch needs a store of its
own: two on one store would remove each other's.

## The `rule` type

```yaml
triggers:
  - name: sigint-alerts
    open: "sigint.*.alert.opened"        # start (or count against) a case
    close: "sigint.*.alert.closed"       # send the message below to the matching open case
    message: cleared
    process: triage
    record: data.record                  # names the alarm (this is the default)
    processes: {pump-down: pump-down}    # optional: the alarms worked by a process of their own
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
    group_by: data.root_entity           # optional: a knock-on alert joins the open case about its root
    window: 4h                           # optional: if that case opened at most this long before the alert
    settle: 15m                          # optional: a knock-on waits until this long after the root's case closed
    apart: [gas-high]                    # optional: alarms that always open a case of their own
    again: 1h                            # the default: an alarm still on this long after its case was closed opens one again
    same_as: data.same_as                # the default: where an alert names another one that is the same alarm
    loss: data.loss                      # the default: where an alert says what is lost while it stands
    areas:                               # optional: who hears by where it is (needs lattice.url)
      hierarchy: routes                  # the Lattice hierarchy that says so; may be left out when there is only one
      roles:                             # a place, by its Lattice id or a reference, and the role that has it
        af_element=northfield/north: north-pumper
        af_element=northfield/south: south-pumper
    impact:                              # optional: ask Lattice what the case affects (needs lattice.url)
      depth: 6                           # how many relations away to look (1 to 12)
      priority: {service: high}          # affecting this entity kind makes the case at least this urgent
```

**Filters.** `when` maps envelope paths to the value they must have. Sigint marks each alert's class (`alarm`,
`alert` or `event`); only alarms need a response, so only they open cases.

**An alarm's own process.** A cold house and an open door need different steps. `processes` maps an alarm, by the field that
`record` names, to the process its cases follow, and every other alarm starts `process`. The recipient rule, knock-ons and
clearing work the same for both. A process that isn't here is refused in a site's setup. In the config file it is passed
over, and the alarm starts `process`, so it is never lost; `/healthz` says which is missing. If `sla_from` names its `steps`, name
those of these processes too.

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
if its open arrives in that time, the case opens and clears at once. The close of an alert whose case a person already ended
isn't held: it belongs to that case, so the next alert on the key opens a case that stays. `work.<site>.case.closed` lists the case's alerts
and their state, so a person who closes it by hand records which were still open.

**One failure, one case.** A compressor trips and every well it feeds alarms. Sigint marks each of those alerts as a
knock-on and names the root in `root_entity`. With `group_by`, such an alert joins the open case of the same trigger
about that entity. It becomes one of the case's alerts and has no triage, task or page of its own, so one failure is
one page, and the case stays open until the last alert clears.

- If its root has no open case (it cleared, or never needed one), or that case is older than `window`, the alert opens
  its own, and the next knock-on of the same root joins that one.
- Some knock-ons come late: a well goes low twenty minutes after the unit tripped, when the unit runs again and its case has closed.
  By default that opens a case of its own. With `settle: 15m`, it waits until 15 minutes after the root's case closed. If it clears in
  that time, nothing opens. If the root fails again, it joins the new case. If it is still on at the end, it opens a case as if it had
  just come in, and its time to respond counts from then. A page can so come up to that much later. An alarm that `apart` names, one more
  urgent than the case was, one whose root had no case in the `window`, and one whose root's case a person declined, cancelled, or closed
  while an alarm was still on, never wait.
- A more urgent knock-on raises the case and its open tasks to its priority, and [rings](paging.md#one-page-per-case).
  One only as urgent as the case doesn't.
- An alarm that `apart` names, as `record` finds it, never joins another's case, whatever is failing upstream. Use it where a
  coincidence would cost too much, such as gas at a well during a compressor trip. It can still be the root of others.
- One alarm can be seen two ways, such as by Sigint's limit and by the control system's own alarm, and Sigint then names the first
  alert in the second's `same_as`. The second joins the first one's open case, however old that case is, and also when `apart` lists the
  alarm. It rings nobody and leaves the case's priority as it is, unless it is more urgent than the first one was, and the page
  doesn't count it as a knock-on. If a person declines the
  case, neither of the two in it comes back. One that alerts after the first has cleared opens a case of its own, since Sigint then calls it a new
  alarm, and so does one whose case has ended.
- If a person merges the root's case into another, later knock-ons follow it there.
- If a person declines the root as a false alarm, its knock-ons weren't its consequences: those still open get a new
  case together, back in triage.

`GET /cases/{id}` lists the case's `alerts` with what each is about, its state and how it joined.

**What a case affects.** With `impact` and [`lattice.url`](../reference/configuration.md#lattice), Dispatch asks Lattice what is downstream of the
entities when it opens a case, along the relations the ontology marks with `impact`. The answer is on the case
(`impact`: each entity's id, name, kind and how far away it is) and in `work.<site>.case.opened`. Lattice lists 500 at most for each
entity: `impact_truncated` says that there are more, and `priority` looks only at those listed, which are the nearest. `priority` raises a
case that affects an entity of a given kind: a pump alarm matters because of the house's water. A Lattice that is slow
or down never holds a case back; the case opens without an impact.

**Closed too soon.** A person can close a case while its alarm is still on, and the source says nothing more until it clears. So
`again` after the close (1h), an alarm that is still on opens a case again, and pages as a new one does.
[More about that](cases.md#closing-a-case-while-its-alarm-is-on). It needs `close` on the trigger, since without one nobody hears that an alarm
cleared. `again: null` turns it off.

**Closed before things are back.** An alarm can clear while what it took down is still down: the power is back, and the wells are shut.
With `back_for: 15m` a case stays open until everything has been back that long, and `back_within` (4h; null for never) is when a step opens to see why
something isn't. [More about that](cases.md#until-everything-is-back). It needs `close` on the trigger and
[`sigint.url`](../reference/configuration.md#sigint), and is off unless a trigger asks.

**What a case is losing.** An alarm record in Sigint can say what is lost while its alarm stands, in a unit the site chooses, and the
alert carries it as `loss` (a `value` and a `unit`). A case adds up its open alerts: `loss` on the case is what is being lost now, so it
grows as wells go down and shrinks as they come back. Two alerts about one thing count once, as the larger. A case has one unit, that of its
first open alert with a loss, and one in another unit isn't added. It never changes the priority; Conn puts the largest first among cases of
one priority.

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
| `relay.*.space.low` | Make room at a site whose disk or message store is nearly full, closed on `relay.*.space.ok` |
| `relay.*.piece.stopped` | Get a piece of Ops OS going again, closed when `relay.*.piece.back` says it answers |
| `lattice.*.review.added` | Settle a suggested match, closed when the review item is decided |
| A Home Assistant event, such as a door open for two hours | Check the door |
| A request from a person or an agent | Any process, through `POST /cases` or the MCP server |

## Who hears by where it is

At a house one person is on call for all of it. A field is split into routes, each with its own pumper, and an alarm at a well should
ring the one who has that well. `areas` on a trigger names places in Lattice and the role that has each. When a case is about to
open, Dispatch asks Lattice for the path above the thing the alarm is about, and the first step that people do goes to the role
of the nearest place on it. The later steps go where the process says, so one without a role stays with whoever accepted the case.

```yaml
areas:
  hierarchy: routes
  roles:
    af_element=northfield/north: north-pumper     # everything under it, and what is added there later
    af_element=northfield/GL-12: well-test        # the nearest place wins, and a thing can be its own
```

Someone always hears. The case goes where the process says, as it would without `areas`, when:

- the thing is under none of the places, or Lattice doesn't know it
- Lattice is down, not configured, or takes longer than `lattice.timeout`; Dispatch then leaves it alone for a minute
- nobody holds the area's role, or nobody is on call for it at that hour

`GET /cases/{id}` says which it was in `area`: the place's `id` and `name` and the `role` that has it, or `why` it went elsewhere.

- **Give each area's role an escalation.** Without one its holder is paged and nobody after them. Its rota says which person has the route this week.
- **One failure is still one case.** A knock-on on another route joins its root's case, which stays with whoever has the root.
  If the root is declined, its open knock-ons get one case together, by the area of the first of them.
- **A [recipient rule](#who-hears-about-one-alarm) goes before an area**, since a person said it about that very alarm.
- **A place that was merged into another in Lattice keeps its alarms.** Dispatch asks again every five minutes which thing each
  place is.
- Sending a setup answers with `warnings` about a place or hierarchy Lattice doesn't have, and a role that nobody holds.
  `/healthz` says the same while it runs: Dispatch asks Lattice again every five minutes.

## Who hears about one alarm

A trigger treats every alarm the same way: its process says whose queue a case goes to. A person who makes one alarm on a
screen wants to say who hears about that one, without editing the site's setup. A recipient rule does that:

```bash
curl -X PUT http://dispatch:8093/api/recipients/front-door-open -H "Authorization: Bearer $DISPATCH_TOKEN" \
  -H "Content-Type: application/json" -d '{"trigger": "sigint-alarms", "to": "owner"}'
```

`GET /api/triggers?subject=sigint.lake.alert.opened` lists the triggers that hear a site's alarms, and whose queue each one's
case goes to without a rule.

The path names the alarm by its record in Sigint, which the trigger finds in `data.record` (set `record` on the trigger if
yours is elsewhere).

- **It belongs to a trigger, so there is one case.** The trigger still opens the case, joins a knock-on to its root and
  clears it. A second trigger for the same alarm would open a second case.
- **Only the first step that people do moves**, to the queue of the role in `to`. Whoever holds that role is paged, by its escalation if it
  has one. The later steps go where the process says.
- **`quiet: true` opens no case.** Whoever holds the role gets one page without a sound. Like every quiet page, it isn't sent
  when it is more than 10 minutes old, such as after an outage.
- **A rule wins over the trigger's `when`.** An alert the trigger leaves out is heard when it has a rule.
- **A rule nobody would hear is refused**, such as one to a role that nobody holds. If a later setup takes the role away, the
  setup's `warnings` and `/healthz` say so, and the alarm opens a case where the process says. The same goes for an hour
  when nobody is on call for the role. Dispatch looks again when the step opens, which can be after an agent's brief or once a
  knock-on's root turns out to be a false alarm, and lets the process decide when nobody would hear by then.
  As for every page, the config says who holds a role, not who signs in with it.
- **A knock-on is told with its root.** An alarm that joins its root's case adds to that case, and its own rule isn't used
  unless the root turns out to be a false alarm.
- **A change names the version it changes** (`?version=2`), and is refused when someone changed it first.
- **Rules are kept beside the setups.** Sending a site's setup again leaves them. So does taking the alarm away in Sigint:
  take its rule away too, or the next alarm with that id goes to the same people.

Give the trigger `key: [data.alert_id]`. With the default key, a second alarm about the same thing is counted on the case that
is open, and its rule's role isn't told.

A page rule of a setup or the config file that matches the same event still sends its own page.

## Changing a rule from a file or a setup

The page rules and triggers of the config file and of each site's setup are the *standing rules*. They tell people things
nobody on a screen asked for, so a person has to be able to find the one that told them, and change it:

```bash
curl http://dispatch:8093/api/standing-rules -H "Authorization: Bearer $DISPATCH_TOKEN"
curl -X PUT "http://dispatch:8093/api/standing-rules/page:door-opened?version=0" \
  -H "Authorization: Bearer $DISPATCH_TOKEN" -H "Content-Type: application/json" -d '{"on": false}'
```

- **A page rule** can be turned off, sent `to` another role, made `quiet`, or given another `title` and `message`. **A trigger**
  can be turned off and on, unless it is a plug-in's. Its process says whose queue its cases go to, or a [recipient
  rule](#who-hears-about-one-alarm) does for one alarm.
- **Off means off.** A trigger that is off opens no case, for an alarm with a recipient rule too, and the answer's `warnings` say
  so. A page rule that is off doesn't `mark` a step either.
- **What came before is still finished.** An event that answers a page or clears a case is still read while the rule is off.
  Turning it on again starts from then: what it missed isn't told late.
- **The site's own rule is never written over.** `own` says what it is, what a change leaves out stays the site's, and `DELETE` goes
  back to it. Sending a setup again keeps the change, and a setup without the rule drops it. A rule of the same name that another
  site brings later starts as that site has it.
- **A change nobody would hear is refused**, as for a recipient rule. If a role is taken away later, or nobody has it at that hour,
  the page goes where the site sends it. `note` and `/healthz` say so when nobody holds the role at all.
- **Words are a template** of `{title}`, `{site}`, `{kind}`, `{time}` and `{data[...]}`, and nothing else.
- **Rules that share a name change together**, and keep words of their own.
- **A change names the version it changes** (`version=0` when nobody ever changed the rule). An agent can't make one.
