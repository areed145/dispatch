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

## Built in

| Process | What it is |
|---|---|
| `task` | One step for a person (`assignee`) or a queue (`queue`); closes when it is done |
| `queue_item` | One triage step with a 1-day SLA; closes when handled, or on the message `cleared` |

## Adding a process type

A process type is a class with `start`, `advance`, `message` and `describe`, registered under the
`dispatch.processes` entry point. The planned second type is BPMN: person, agent and automated steps, gateways,
timers, messages and called processes, designed from what Fuzer's engine taught and tested against its cases.

```toml
[project.entry-points."dispatch.processes"]
bpmn = "dispatch_bpmn:BpmnProcess"
```
