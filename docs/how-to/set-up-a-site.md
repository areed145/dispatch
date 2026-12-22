# Set up a site

A node can start with nothing about any site in its config file and be given each site over the API. A setup holds
what the site adds, in the same shape as the [config file](../reference/configuration.md), and it works from the moment
it is sent: no restart. To onboard a site to every piece of Ops OS at once, use Relay's
[onboarding tool](https://areed145.github.io/relay/how-to/onboard-a-site/), which sends this for you.

```yaml
# hewie.yaml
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
