# Cases and tasks

## Cases

A case is one thing that needs handling. It has a process, a title, a priority (`low`, `normal`, `high`, `urgent`),
the Lattice entities it is about, free-form data, and a state: `open`, `closed` (with an outcome) or `cancelled`.

A case can carry a **key**. Starting a case with the key of an open case doesn't open a second one: the open case's
`occurrences` goes up and a `case.repeated` event is recorded. Triggers set keys; so can any caller.

A case's **history** is every event recorded against it, in order: the same rows the outbox publishes on Relay.

## Tasks

Each step of a process opens a task. A task is in a **queue** (a role, such as `ops`, or `agent:<name>` for an
agent) and may have an **assignee**.

| State | Meaning |
|---|---|
| `ready` | Waiting in its queue, or for its assignee |
| `claimed` | Someone took it; nobody else can claim it |
| `done` | Finished with a result |
| `cancelled` | Its case closed before it was done |

Claim, release, hand off (to exactly one of a person, a queue or an agent) and complete. A task with a **form** (a
JSON Schema) accepts only a result that fits it.

## My work

`GET /work?for=<person>` lists what waits on someone: tasks assigned to them, then unclaimed tasks in their roles'
queues. Escalated tasks come first, then by priority, then by due time. Roles come from `roles` in the config until
the shared sign-in supplies them; `roles=` on the request overrides both.

## SLAs and escalation

A step's `sla` (such as `4h` or `2d`) sets its task's due time; a case's due time is its earliest open task's. Every
`sla.sweep`, Dispatch escalates each open task past its due time, once: its priority goes up a level, and if the step
has `escalate_to`, it moves to that queue unassigned. A `task.escalated` event records it.
