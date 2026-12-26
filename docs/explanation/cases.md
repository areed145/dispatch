# Cases and tasks

## Cases

A case is one thing that needs handling. It has a process, a title, a priority (`low`, `normal`, `high`, `urgent`),
the Lattice entities it is about, free-form data, and a state: `open`, `closed` (with an outcome) or `cancelled`.

A case can carry a **key**. Starting a case with the key of an open case doesn't open a second one: the open case's
`occurrences` goes up and a `case.repeated` event is recorded. Triggers set keys; so can any caller.

A case's **history** is every event recorded against it, in order: the same rows the outbox publishes on Relay.

## Triage

A case a trigger opens with `triage: true` starts in **triage** (the way incident.io treats what an alert opens):
nobody owns it yet, and the person on watch decides what it is.

| Verb | What happens | Label sent back to the source |
|---|---|---|
| **Accept** | It goes live. `accepted` is stamped (time to accept is measured from `opened`, time to respond from here), the first step's task is done, and the next step goes to whoever accepted it unless the step says otherwise. So do the later ones: handing one step on doesn't hand on the case, and they are [paged](paging.md) when a later step opens after someone else's | `true` |
| **Decline** | Not a real problem. The case is cancelled with outcome `declined`, so it leaves the metrics | `false` (a false alarm) |
| **Merge** | The same problem as another open case. It is cancelled into that case, whose `occurrences` go up | `consequential` |

Each decision publishes `work.<site>.case.triaged` with the decision, the label and the case's `source`, carrying
the case's correlation. Sigint listens for it and labels the event that raised the alert, so the alarm's thresholds
and KPIs learn from every triage; Dispatch never calls Sigint. If the source clears the alert while the case is
still in triage, the case closes as `cleared`.

Triage is a person's decision. An agent (`agent:<name>`) can suggest accepting or declining, but the verbs refuse
it until autonomy is earned per decision type.

## Decisions

An outcome says how a case ended. A **decision** says what a person chose to do about it, so that the next time it happens the last
answer is there to read. It keeps:

- what was `decided`, `why`, `by` whom and when
- the `options` there were, from the step and from the person
- the `evidence`: the case's alerts, the reading that set it off and what agents answered on it, which Dispatch adds by itself, and
  anything the person points at, such as a cause Seer found. Each has the piece it is from and the record's id there
- the `rule` it came under, when a step of the playbook offered the options, and whether it was `followed`

Three things make one:

| What | When |
|---|---|
| A step with [`decision`](processes.md#asking-for-a-decision) | It can't be done without one. Choosing one of its options needs no reason, because the playbook has it; anything else does |
| A process with `requires_decision` | Nobody can close or cancel its case, or do its last step, until the case has one |
| Declining or merging a case in triage | It is kept as a decision by itself, with the reason given |

A person can add one at any time, also after the case has ended, with `POST /cases/{id}/decisions`. Decisions are only added: a
change of mind is another one. Only a person makes them. An agent is refused, and so can't close such a case, and a step that waits for
a decision can't be handed to one.

**An alarm that clears closes its case all the same,** when a trigger hears it. The same message sent by hand is refused like any other
close. Kept open, the case would take in the next alarm on its key without a page. If
someone had taken the case and nobody had decided anything, it says who still has to (`decision_owed_by`), and their console asks
them. If nobody had taken it, nothing was decided and nobody is asked. See
[An alarm's case closes before its decision](decisions/0001-closes-before-its-decision.md).

`GET /decisions?entity=<Lattice id>` lists what was decided about a thing before, as does `list_decisions` over
[MCP](../reference/mcp.md). Each one goes out as `work.<site>.decision.made`.

## Tasks

Each step of a process opens a task. A task is in a **queue** (a role, such as `ops`, or `agent:<name>` for an
agent) and may have an **assignee**.

| State | Meaning |
|---|---|
| `ready` | Waiting in its queue, where anyone can claim it, or for its assignee, who alone can |
| `claimed` | Someone took it; nobody else can claim it |
| `done` | Finished with a result |
| `cancelled` | Its case ended before it was done. The case's history says so for each one (`work.task.cancelled`) |

Claim, release, hand off (to exactly one of a person, a queue or an agent) and complete. A person has to accept what is
handed to them; see [Handover](handover.md). When the assignee is away, hand their step to a queue, and it can be
claimed from there: `o` on the case in the [console](../reference/console.md), `hand_off_task` over
[MCP](../reference/mcp.md), or `POST /tasks/{id}/handoff`. A task with a **form** (a JSON Schema) accepts only a result
that fits it.

## My work

`GET /work?for=<person>` lists what waits on someone: tasks assigned to them, then unclaimed tasks in their roles'
queues, and steps [offered](handover.md) to them. Escalated tasks come first, then by priority, then by due time. Roles come from `roles` in the config until
the shared sign-in supplies them, and a role with a rota belongs to [whoever is on call](paging.md); `roles=` on the
request overrides both.

## SLAs and escalation

A step's `sla` (such as `4h` or `2d`) sets its task's due time; a case's due time is its earliest open task's. Every
`sla.sweep`, Dispatch escalates each open task past its due time, once: its priority goes up a level, and if the step
has `escalate_to`, it moves to that queue unassigned. A `task.escalated` event records it, and with a `paging` section
whoever has it now is [paged](paging.md).
