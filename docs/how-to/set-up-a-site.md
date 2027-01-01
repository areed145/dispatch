# Set up a site

A node can start with nothing about any site in its config file and be given each site over the API. A setup holds
what the site adds, in the same shape as the [config file](../reference/configuration.md), and it works from the moment
it is sent: no restart. To onboard a site to every piece of Ops OS at once, use Relay's
[onboarding tool](https://areed145.github.io/relay/how-to/onboard-a-site/), which sends this for you.

```yaml
# hewie.yaml
namespace: home                       # the Lattice namespace with its things; the node's when left out
processes:
  house-alarm:
    close_on: [cleared]
    steps:
      - {name: triage, title: "Accept, decline or merge this alarm", role: on-call, sla: 15m}
      - {name: respond, title: Do what the alarm's response says, sla: 2h}
triggers:
  - name: hewie-alarms
    open: "sigint.hewie.alert.opened"
    close: "sigint.hewie.alert.closed"
    when: {data.class: alarm}
    process: house-alarm
    key: [data.alert_id]
    title: "{data[summary]}"
roles: {adam: [on-call]}
on_call:
  timezone: America/New_York          # this site's shifts go by this clock; the node's when left out
  rotas: {on-call: [{people: [adam]}]}
paging:                               # only escalation and events: how pages are batched is the node's
  escalation: {on-call: [{to: on-call}, {to: on-call, after: 5m}]}
```

1. If the API asks for a token, give the caller one that may do this. It is never part of the default:

    ```yaml
    http:
      callers:
        - {name: "service:onboard", token: "${ONBOARD_DISPATCH_TOKEN}", may: [setup]}
    ```

2. Check it. Nothing changes, and `warnings` name anything that would reach nobody, such as a step for a role that no
   one holds:

    ```bash
    yq -o json hewie.yaml | curl -sX PUT "$DISPATCH_URL/api/setups/hewie?dry_run=true" \
      -H "Authorization: Bearer $ONBOARD_DISPATCH_TOKEN" -H "Content-Type: application/json" -d @-
    ```

3. Send it again without `dry_run`.

To change the site, send the whole setup again: it replaces the old one, so what you left out is gone. A trigger that
still reads the same events keeps its place in them. One that is new, or reads other events, starts with what happens
from now on.

## Several projects on one node

A project is a Lattice namespace and the sites whose things are in it. A setup's `namespace` says which project its site is
part of. One that says none, a site with no setup, and the config file itself are in the node's own project,
`lattice.namespace`.

A trigger or page rule hears only events about a site of its own project, even one whose pattern is as wide as
`sigint.*.alert.opened`. Two houses in the namespace `home` hear each other as before; a site in the namespace `field` opens
no case and pages nobody there. The site an event is about is `data.site` when it says one, else the site that the case it
belongs to is about, else the site that published it. Triggers ask Lattice about areas and impact in the project's own namespace.

This keeps rules apart, not people: a person who holds roles in two projects is paged for both, and everyone who may read
this node reads all of its cases. Names are still taken once for the whole node.

Send a site's setup before its events start, and stop the events before you take the setup away. Without a setup, a site is
in the node's own project, and that project's rules hear it.

### A project that isn't real

`exercise: true` in a setup says that its project is made up, for practice or for testing. It needs a `namespace` that neither the
node nor a real site's setup has. Then

- its cases have `exercise: true`,
- every page about it begins with "Exercise:" and says `exercise: true`, so that Relay sends it to nobody it doesn't name,
- its pages make no sound, except for people in `taking_part: [nora]`, who hear them as they would real ones, and for whoever puts
  themselves on call for a role that only it has (`POST /api/on-call/overrides`), for as long as that lasts, and
- they never share a page with something real, and never make one wait.

A page to several people makes a sound only when all of them are taking part.

The people it names are made up too, so they do nothing to what is real: Dispatch refuses them (`409`, with why) any case, step,
handover, shelving, on-call override, rule or process of a real project, and nobody can hand them a real step. A case they start by
hand would be the node's own, so that is refused as well. Somebody is real, and may do both, when the config file or a real site's
setup names them, or when nothing here does, as when their roles come only from their sign-in. `taking_part` makes nobody real: a
simulator's crew is listed there too, so that its phones ring. So before an exercise gives a real person a role, give them one in the
config file. What such a site says on Relay about another project opens, clears and pages nothing. What follows from an exercise's case, such as a follow-up in its retrospective, is part of the exercise.

Give the token of a simulator's crew, and the token that onboards such sites, `exercises` with the sites it is for:

```yaml
http:
  callers:
    - {name: pat, token: "${PAT_TOKEN}", exercises: [northfield]}
    - {name: "service:onboard", token: "${ONBOARD_TOKEN}", may: [setup], exercises: [northfield, harbor]}
```

Such a caller sees the cases, steps, handovers, visits, routines and setups of those sites and nothing else, may end an on-call override
of a role that only they have, and gets `404` for the id of
anything else. A route that isn't about one of these is `403`, and so is the MCP server. With `setup` it may only add, change and
remove those sites, each with `exercise: true` and a namespace of its own, naming only people, roles and queues that nothing else here uses. When something else is refused, the answer says only that Dispatch's
log has the reason, as the reason can name what is real.

An exercise can't be taken away while cases of it are open, as they would be taken for real.

## What it refuses

- **A name that is taken.** A process, a trigger, a role's rota or escalation, and a page rule each belong to the config
  file or to one site. A person's roles add up across sites.
- **Dropping what is in use.** A process that open cases are running, or that another site's trigger starts, stays until
  they are done with it.
- **Paging on a node that pages nobody.** Give the node's file a `paging` section first; `paging: {}` is enough.

If a later change to the config file takes a name that a stored setup uses, the file wins. Dispatch starts without that
setup, and `/healthz` says `"ok": false` and why.

The node's own settings (store, tokens, sign-in, neighbors, batching) stay in its file. There is no MCP tool for this:
who gets paged is for a person to change. An MCP server started on its own (`dispatch mcp`) reads the setups when it
starts.
