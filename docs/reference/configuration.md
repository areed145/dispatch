# Configuration

One YAML file per node (`-c` or `$DISPATCH_CONFIG`), then `DISPATCH_*` environment variables. Everything about the
domain lives here: processes, triggers, roles and queues. `examples/dispatch.local.yaml` is a complete example. The
processes, triggers, roles, rotas, escalation and page rules can also come over the API, a site at a time, without a
restart: see [Set up a site](../how-to/set-up-a-site.md).

```yaml
site: lake                         # this node's site, as in Relay
store: "postgresql://dispatch@db/dispatch"   # or sqlite:///path, or memory
nats: {servers: ["nats://127.0.0.1:4222"], user: dispatch, password: "..."}
relay: {enabled: true}              # Dispatch's own kinds ship with it; `kinds: [dir/]` adds others to check against
http:
  port: 8100
  token: "${DISPATCH_TOKEN}"
  console: true                     # serve the terminal console at /; when false, / is the web page
  console_sign_in: true             # a browser gives the token once to open it; DISPATCH_CONSOLE_SIGN_IN
  console_person: adam              # who it works as; DISPATCH_CONSOLE_PERSON. Without one it only shows things
  console_act: false                # whether a console opened without a sign-in or a token may change things, as console_person
  consoles: 8                       # how many can be open at once, about 80 MB each
  callers:                          # services and agents, each with its own token
    - {name: "agent:seer", token: "${SEER_DISPATCH_TOKEN}"}
sign_in:                            # optional: people sign in, see Who is calling below
  issuer: https://id.example.net
  audience: ["<client id of Conn>"]
  roles: {house: [ops, eng]}

roles:                              # who is paged, and the roles of people who don't come through sign_in
  adam: [ops, eng]
on_call: {...}                      # who holds a role now: see On call below
paging: {...}                       # who is told work waits: see Paging below. Without it Dispatch pages nobody
default_queue: default
sla: {sweep: 30s}                   # how often late tasks are looked for
sites: {hewie: {every: 2s}}         # at a hub: the sites whose own Dispatch works their cases, see Sites below
hub: {site: lake, roles: [on-call], agents: 2m}   # at such a site instead: its hub
lattice: {url: "http://lattice:8095", namespace: home, token: "...", timeout: 3}   # optional: see Lattice below

processes: {...}                    # see Processes
triggers: [...]                     # see Triggers
routines: {...}                     # see Work by the clock
```

| Variable | Sets |
|---|---|
| `DISPATCH_CONFIG` | The config file. Dispatch doesn't start when it isn't there; leave it empty to run without one |
| `DISPATCH_SITE` | `site` |
| `DISPATCH_STORE` | `store` |
| `DISPATCH_TOKEN` | `http.token`, the bearer token for the API |
| `DISPATCH_PORT` | `http.port` |
| `OPS_OS_LINKS` | Where a person opens each piece's console, for the `0` key: `conn=:8110,relay=:8096`. The same value for every piece |
| `DISPATCH_CONSOLE_SIGN_IN` | `http.console_sign_in`: `false` lets anyone who can reach Dispatch open the [console](console.md#in-the-browser) |
| `DISPATCH_CONSOLE_PERSON` | `http.console_person` |
| `DISPATCH_URL`, `DISPATCH_PERSON` | The Dispatch that `dispatch` with no command opens, and who as |
| `DISPATCH_NATS_URL` | `nats.servers` (comma-separated), and turns `relay.enabled` on |
| `DISPATCH_NATS_USER`, `DISPATCH_NATS_PASSWORD`, `DISPATCH_NATS_CREDS` | NATS credentials |

An empty `DISPATCH_TOKEN` is the same as an unset one: it never turns off the token the file asks for. To run without a token, leave `http.token` out of the file.

`${NAME}` in `http.token`, `nats.password` and `nats.token` reads the environment, and Dispatch won't start if it isn't set.
In the `token` of `lattice`, `helm` and a caller it does too, and a caller whose variable is unset can't get in. A variable
has to be the whole value: with anything around it, or with a default, Dispatch won't start.

## Who is calling

[Know who is calling](../how-to/sign-in.md) sets these up.

`http.callers` gives a service or an agent its own token:

| Key | Sets |
|---|---|
| `name` | Who it is, and by its prefix what: `agent:seer`, `service:conn`, or a person's plain name |
| `token` | Its token |
| `may` | `[work]`, the default, lets it change cases and tasks; `[]` only lets it read. Triage and the rota are a person's either way. `setup` lets it change [what a site adds](../how-to/set-up-a-site.md) and [who hears about one alarm](../explanation/triggers.md#who-hears-about-one-alarm), is never given unless named, and an agent can't have it. An agent that may `work` can keep a [draft of a process](../explanation/processes.md#changing-one-on-a-screen) for a person to turn on |
| `exercises` | The sites of [exercises](../how-to/set-up-a-site.md#a-project-that-isnt-real) it is for, and the only ones it may see or do anything at. Default: any site, real ones too. Refused for the node's own site, and for a name that the config file gives a role |
| `cases_of` | A [project](api.md), by its namespace in Lattice, such as `home`. The caller may read that project's cases, what was decided on them and the steps given to it there, over HTTP, and nothing else. It goes with `may: []` or none, and not with `exercises`. A case goes by the site it is about, and a site that no setup names is part of the node's own project. One that names no site goes by its process. Under a name that no project has it sees nothing |

`sign_in` accepts tokens that an OpenID Connect provider issued to a person:

| Key | Sets |
|---|---|
| `issuer` | The provider, whose published keys check every token |
| `audience` | The client ids whose tokens to accept |
| `name_claim` | The claim with the person's name (`preferred_username`). A token without it isn't a person's and is refused |
| `roles_claim` | The claim with their groups (`groups`) |
| `roles` | Group to the roles it gives. A group not listed is a role of the same name |
| `setup` | The roles whose people may also change [what a site adds](../how-to/set-up-a-site.md) and [who hears about one alarm](../explanation/triggers.md#who-hears-about-one-alarm). None unless named |
| `timeout` | Seconds to wait for the provider's keys (5) |

## Lattice

`lattice.url` turns on the questions a trigger asks: what is downstream of this entity (`impact`), and which
[area](../explanation/triggers.md#who-hears-by-where-it-is) is it in (`areas`)? `namespace` is the
Lattice namespace the site's entities are in, and the node's own [project](../how-to/set-up-a-site.md#several-projects-on-one-node); a site's setup can name another. `token` is its bearer token when it has one (one that may only read is enough), and `timeout` the seconds a
case waits for each answer. After a failure Dispatch doesn't ask that question for a minute: cases open without an impact, and go
where their process says.

## Sigint

`sigint.url` lets a case wait [until everything is back](../explanation/cases.md#until-everything-is-back), for the triggers with `back_for`.
`token` is Dispatch's bearer token there (one that may only read is enough), and `timeout` the seconds to wait for an answer (20):
Sigint reads the historian for it. Without the address such a trigger's cases close when their alarms clear, and `/healthz` says so.

## Badge

`badge` has a site go by [Badge](https://github.com/areed145/badge)'s list of who acts there
([decision 32](https://github.com/areed145/relay/pull/724)). A site it doesn't name goes by its setup alone, as without Badge.

| Key | Sets |
|---|---|
| `badge.url` | Where Badge is. Off unless set |
| `badge.sites` | The sites that go by its list. Needed with `url` |
| `badge.token` | Dispatch's own token there. One that only reads those sites is enough |
| `badge.every` | How often to ask who is there (`30s`) |
| `badge.timeout` | Seconds to wait for an answer (3) |

At such a site:

- **A setup can't name somebody Badge doesn't have,** unless this node's file or a real site's setup names them too. `dry_run` only warns, because Badge
  may be about to be told. Nor can a step be handed to such a name, or a case started for one, also with `sign_in`.
- **Somebody switched off gets no new work and no pages,** and can do nothing here. The steps they had wait in a queue again, and whoever is on call is
  told. Their part of a rota goes to whoever else has the role.
- **A list that would leave a role with nobody isn't taken.** The last good one stays, and `/healthz` says so.
- **At this node's own `site`,** the list has the real people who can sign in
  ([Badge's how-to](https://github.com/areed145/badge/blob/main/docs/how-to/take-real-people.md)). It counts for `roles` and `on_call` in this file too, and
  for hand-offs at every other real site without a list of its own. It says nothing of agents and services. Names have to be the same in both, so
  after somebody's username changed, change it here.
- **With Badge stopped nothing changes:** Dispatch keeps its copy, also when it starts again. `GET /api/info` has `badge.away` with why Badge doesn't
  answer, and `badge.off` with who counts for nobody.

## Sites

[Several sites](../explanation/sites.md) says how a hub and its sites share the work. Both need `relay.enabled`.

| Key | Sets |
|---|---|
| `sites.<site>` | At a hub: this site's own Dispatch works its cases. The hub opens none for it, keeps copies, and passes answers on |
| `sites.<site>.every` | How often to ask it what changed (`2s`). Longer for a slow link |
| `hub.site` | At a site: the hub that may ask for its cases and pass answers on. Without it the site answers nobody |
| `hub.roles` | The roles that an override made at the hub counts for here too. None unless named |
| `hub.agents` | How long the hub is silent before a step that is an agent's is passed over (`2m`) |

## On call

```yaml
on_call:
  timezone: America/Chicago          # the clock shifts are read on, and pages are written in (default UTC)
  rotas:
    operator:                        # a role
      - {people: [kim], starts: "18:00", ends: "06:00"}
      - {people: [lee], starts: "06:00", ends: "18:00", days: [mon, tue, wed, thu, fri]}
    on-call:
      - {people: [adam, kate], every: 7d, since: 2026-12-21T09:00:00}
```

| Key | Means |
|---|---|
| `people` | Everyone on during the shift, or, with `every`, who takes turns |
| `starts`, `ends` | Times of day. `ends` at or before `starts` is the next morning; the default is the whole day |
| `days` | The days the shift starts on (`mon` to `sun`); every day when left out |
| `every`, `since` | A rotation: how long each turn is, and when the first person's first turn started, in local time |

Everyone whose shift covers the moment is on. `dispatch check` prints who that is now.

## Retrospectives

Which cases are [big](../explanation/cases.md#retrospectives) enough to ask for a retrospective once they are over. Any one of the three
makes a case big. Without this section none are.

```yaml
retrospectives:
  priority: high       # at this priority or above ...
  lasted: 1h           # ... and open for at least this long; however short when left out
  alerts: 3            # or it held at least this many alerts
  unconfirmed: true    # or Helm never saw one of its commands take effect
```

A person can change it on a screen or with `PUT /api/retrospective-rule`, without a restart. That is kept in the store and wins over the
file until it is taken back. With `unconfirmed`, Dispatch reads `control.*.command.unconfirmed` from Relay. It counts
for a case only when the command was requested with the case's `correlation`, which a request made from Conn doesn't carry yet
([conn#127](https://github.com/areed145/conn/issues/127)).

## Handover

| Key | Means |
|---|---|
| `handover.accept_within` | How long an offered [handover](../explanation/handover.md) may wait before it is escalated (15m) |
| `handover.escalate_to` | The role paged then, besides the person who offered it. For an [exercise](../how-to/set-up-a-site.md), only when its own setup has that role |
| `second_person.alarms`, `.rules`, `.processes` | What [takes two people](../explanation/shelving.md#a-second-person) to put out of service: alarms by their record, standing rules by their id and processes by name, with wildcards. Nothing, when left out |
| `second_person.longest` | How long one may be shelved, off or quiet before it is agreed again (24h) |
| `second_person.role` | The role whose holder agrees, and is paged when something waits. Whoever may set a site up, without it |
| `shelving.longest` | How long an alarm may be [shelved](../explanation/shelving.md) (24h). An alarm of one thing that has no case can be [put off](../explanation/shelving.md#putting-an-alarm-off-that-has-no-case) for as long as a repair can |
| `shelving.never` | The alarms, by the name their trigger's `record` reads, that can't be shelved and still ring while a repair is deferred |
| `notes.night` | When a [reminder](../explanation/cases.md#notes-and-reminders) waits for the morning, on the clock of `on_call.timezone`, such as `22:00-07:00`. Not when its person chose the time, or said a while of three hours or less. Without it a reminder is sent at any hour |
| `deferral.longest` | How long a [repair may be put off](../explanation/shelving.md#deferring-a-repair) (90d) |
| `deferral.approve_by` | The role whose holder may do that. Any person, without it |
| `routines.<name>` | A [case that opens by the clock](../explanation/routines.md). Nothing does without one. A site's setup takes the same keys |
| `routines.<name>.title` | What the case is called. `{date}` in it is the day it is for. Needed |
| `routines.<name>.each` | Every time has [a case of its own](../explanation/routines.md#a-report-every-day), also while the last one is open (false) |
| `routines.<name>.at` | The time of day, such as `"06:00"`, or a list of them. Needed |
| `routines.<name>.days` | The days of the week, such as `[mon, fri]` (every day) |
| `routines.<name>.every`, `since` | Instead of `days`: how far apart, as `90d`, `2w`, `1mo` or `1y`, and the first day |
| `routines.<name>.timezone` | The clock it goes by (`on_call.timezone`) |
| `routines.<name>.site` | The site it is for, in the config file of a node that works several (the node's own). Give it a `timezone` too when that site has another clock |
| `routines.<name>.process` | The process it starts (`task`, one step) |
| `routines.<name>.queue` | Who has a step that names nobody (`default_queue`) |
| `routines.<name>.priority`, `entities` | The case's priority (normal), and the things it is about, by Lattice id or by a reference such as `element=northfield/NCS-A` |
| `routines.<name>.within` | Each step is due this long after the case opened, whatever its own `sla` |
| `visits.process` | The process that works a [missed check-in](../explanation/visits.md). A site without `visits` keeps none. A site's setup takes the same keys |
| `visits.every` | The longest between two check-ins (1h). `null` asks only at the end |
| `visits.grace` | How long after a check-in was due, and its reminder, a case opens (10m) |
| `visits.priority` | That case's priority (urgent) |
| `visits.hierarchy` | The hierarchy in Lattice that says what is at a place. Needed where it has several |
| `visits.keep` | How long a visit that ended is kept (30d) |
| `helm.url` | Helm's address, so a handover holds the commands waiting on someone and a step can [ask for a command](../explanation/processes.md#asking-helm-for-a-command). Without it, a handover holds none and such a step is left to a person |
| `helm.token` | Dispatch's own token there, normally `${ENV_VAR}`. It needs to be allowed to request commands, never to approve them |
| `helm.name` | What Helm calls Dispatch (`service:dispatch`): the name of the caller that token belongs to |
| `helm.timeout` | Seconds to wait for Helm (2). Keep it below what Conn waits for Dispatch |

## Paging

```yaml
paging:
  escalation:                        # only the queues named here page when work arrives
    on-call:
      - {to: on-call}
      - {to: on-call, after: 5m}     # counted from the level before
      - {to: owner, after: 10m}
  batch: 30s
  settle: 10s
  cleared: note
  events:
    - name: approvals
      match: control.*.command.requested
      when: {data.state: pending}
      answered_by: [control.*.command.approved, control.*.command.rejected, control.*.command.expired]
      ref: data.command_id
      to: supervisor
      not_to: {person: data.requested_by, unless: {data.own_approval: true}}
      about: command
      title: "Approve {data[action]} at {site}"
      message: "{thing}: {data[reason]}"
    - name: expired
      match: control.*.command.expired
      ref: data.command_id
      title: "Not approved in time: {data[action]}"
      message: "For {title}"
      mark: "{data[action]} was not approved in time ({time})"
    - name: door-opened
      match: ha.*.state.changed
      when: {data.component: door, data.old_state.state: "off", data.new_state.state: "on"}
      to: on-call
      quiet: true
      title: "{data[new_state][attributes][friendly_name]} opened"
      message: "At {site}, {time}"
    - name: hold-overridden            # tell whoever is working on the equipment
      match: control.*.hold.overridden
      person: data.placed_by
      to: supervisor
      title: "{data[by]} lifted your hold"
      message: "On {thing}: {data[reason]}. Don't go back to work on it before you have placed a new one"
```

| Key | Means |
|---|---|
| `escalation.<queue>` | Levels, in order: the role to page and how long `after` the level before |
| `batch` | After a page, how long the next ones to the same person for the same reason wait to go as one (30s) |
| `settle` | How long an alarm that arrived this late or later waits for its own close (10s) |
| `cleared` | `note` (default) or `drop`: what becomes of a page nobody answered whose alarm cleared |
| `sweep` | How often due pages are looked for (5s) |
| `templates` | The words: `new`, `unanswered`, `overdue` and `cleared`, and each with `_many` for a page about several cases, and `step` for a step that opened as one person's. Each has a `title` and a `message`, with `{title}`, `{situation}` (what is wrong: the reading that is past its limit when the alert has one with a unit, else the site and since when), `{urgency}` (`High priority. ` or `Urgent priority. `, empty for the others), `{priority}`, `{site}` (the one the event is about, when a hub says it of another), `{since}`, `{until}`, `{knock_ons}`, `{task}`, `{due}`, `{process}`, and `{count}` and `{titles}` in the `_many` ones |
| `events[].name` | What the rule's consumer and pages are known by. Rules in the config file may share one: each pages for itself |
| `events[].match`, `when` | The event that needs a person, as in a trigger |
| `events[].ref` | What makes two messages the same page (default: the message's id) |
| `events[].answered_by` | Events with the same `ref` that end it. They must be in `match`'s domain, so both are read in order |
| `events[].to` | A role, paged through that queue's levels. Left out: whoever has the open step of the case with the event's correlation |
| `events[].person` | The event's field that names one person to page, such as `data.placed_by`. They get one page, with no more levels. Needs `to`, whose levels are paged when the field names nobody here, or an agent |
| `events[].not_to` | Who can't answer it: `person` is the event's field that names them, such as `data.requested_by`, and `unless`, written like `when`, is when they can after all. [Somebody else is paged](../explanation/paging.md#somebody-who-cant-answer). Needs `to`; takes no `person` beside it |
| `events[].quiet` | `true` for something to know and not to answer: one page to the first level, without a sound, and no more levels. One about something more than 10 minutes ago isn't sent. Needs `to`; takes no `answered_by` or `mark` |
| `events[].about` | `case` or `command`: what a tap opens |
| `events[].title`, `message`, `mark` | Templates with `{site}` (the one the event is about), `{kind}`, `{time}`, `{title}` (the case's), `{thing}` (what Lattice calls the first thing the event is about; its id when Lattice has no name for it or can't be asked) and `{data[...]}`. `mark` is put on the open step |
