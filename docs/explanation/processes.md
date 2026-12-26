# Processes

A process says what happens to a case, step by step. Processes are configuration; **process types** are plug-ins.

## The `steps` type

An ordered list of steps. Each completed task opens the next step; the last one closes the case with outcome `done`
(or the result's `outcome`). A result with `"close": "<outcome>"` closes the case at that step. A message whose name
is in `close_on` closes the case from outside, at whatever step it is.

```yaml
processes:
  triage:
    description: Look at an alert, then close it or hand it to engineering
    close_on: [cleared]
    steps:
      - {name: look, title: Look at the alert, role: ops, sla: 4h, escalate_to: eng}
      - name: fix
        title: Fix the cause
        role: eng
        sla: 2d
        form: {type: object, required: [note], properties: {note: {type: string}}}
```

A step goes to exactly one of `role` (a queue), `person` or `agent` (the `agent:<name>` queue). With none, it goes to
the case's `queue`, or to `default_queue`.

## Asking for a decision

A step where a person makes a choice can ask what they [decided](cases.md#decisions), and list what was agreed to choose from:

```yaml
  kitchen-cold:
    requires_decision: true
    close_on: [cleared]
    steps:
      - {name: triage, title: Accept or decline it, role: on-call}
      - name: go
        title: Decide whether to drive out
        decision: {options: [Drive out, Stay home and watch it]}
      - {name: watch, title: Keep checking until it is warm}
```

`decision: {}` asks in their own words. A step for an agent can't have one. `requires_decision` on the process keeps anyone from
closing a case that has none; its last step asks for it if no earlier one did, so that step can't be an agent's. It is the site's, like
`close_on`: a change on a screen keeps it. A case that was open before it was turned on isn't held to it.

## Changing one on a screen

A person who wants another step, or more time for one, shouldn't have to edit the site's setup. `PUT
/api/processes/{name}` takes the steps on their own, all of them:

```bash
curl -X PUT "http://dispatch:8093/api/processes/alarm?version=0&by=adam" -H "Authorization: Bearer $DISPATCH_TOKEN" \
  -H "Content-Type: application/json" -d '{"stage": "draft", "steps": [
    {"name": "triage", "title": "Accept, decline or merge this alarm", "role": "on-call", "sla": "15m", "escalate_to": "ops"},
    {"name": "check", "title": "Check the house", "role": "ops", "sla": "1h"},
    {"name": "respond", "title": "Do what the alarm says", "sla": "2h"}]}'
```

- **A draft does nothing.** It is kept beside the steps that run, with what is wrong with it. `"stage": "on"` puts steps to
  work, and the draft is gone.
- **The next case follows them. Open ones keep theirs.** Every case holds the steps it opened with, so no change moves a
  case that someone is working on, whether it came from a screen, a setup or the config file. What closes it from outside
  (`close_on`) is always what the process says now. A case of a plug-in's process type follows its process by name.
- **Steps that would strand a case can't be turned on:** a role nobody holds, a person nobody knows, no one named where
  nobody will have accepted the case and nobody holds the queue, no time at all, an agent first where a person accepts the
  case, an agent's step without a time limit of its own and someone it goes to then, or a step missing
  that a trigger gives the alarm's own time to respond.
- **What works and may not be meant is a warning:** someone to go to and no time limit, a queue that pages nobody,
  or a step for one person (who isn't paged). With sign-in, so is a role nobody here is known to hold, because people's own groups give them roles Dispatch can't list. A node that names no
  people at all can't say who is missing.
- **An agent's step in the site's own setup goes on working without them.** Whoever next changes the process on a screen has to
  give them, or go back to the site's steps.
- **What closes the case from outside stays the site's.** `close_on` isn't part of a change.
- **A change goes before the setup's steps,** and is kept when the setup is sent again. If the setup now brings other steps
  than the change began from, the answer says so, and so does `site_moved_on`; turning the same steps on again settles it. `DELETE` goes back to the site's. A setup that no
  longer has the process takes the change with it, and says so.
- **If a later setup takes away a role that a change needs,** `/healthz` says `"ok": false` and which. It does
  too when a change doesn't load, such as one kept by a newer release, and new cases follow the site's steps meanwhile.
- **Only a person changes a process.** With sign-in it takes a role under `sign_in.setup`. An agent, such as Seer, may keep a
  draft for a person to check. It is refused when it tries to turn one on, to go back to the site's steps, or to replace or drop
  a draft a person made or edited. Whoever may ask that agent can so have it write a draft, without `sign_in.setup`; turning it
  on still takes that role.

A process that is built in, or of a plug-in's type, can't be changed this way, and a new one still comes with a setup.

## Built in

| Process | What it is |
|---|---|
| `task` | One step for a person (`assignee`) or a queue (`queue`); closes when it is done |
| `queue_item` | One triage step with a 1-day SLA; closes when handled, or on the message `cleared` |

## Adding a process type

A process type is a plug-in under the `dispatch.processes` entry-point group; see
[Add a process type](../how-to/add-a-process-type.md). The planned second type is BPMN: person, agent and automated
steps, gateways, timers, messages and called processes, designed from what Fuzer's engine taught and tested against
its cases.
