# Cases and tasks

## Cases

A case is one thing that needs handling. It has a process, a title, a priority (`low`, `normal`, `high`, `urgent`),
the Lattice entities it is about, free-form data, and a state: `open`, `closed` (with an outcome) or `cancelled`.

A case can carry a **key**. Starting a case with the key of an open case doesn't open a second one: the open case's
`occurrences` goes up and a `case.repeated` event is recorded. Triggers set keys; so can any caller.

A case's **history** is every event recorded against it, in order: the same rows the outbox publishes on Relay.

When a thing is **retired** in Lattice, every open case about it says so, with who retired it and why, and so does a case that is read or
opened later. Such a case waits for a person, also when its process closes on `cleared`: Sigint ends the alarms of what is retired, and that
says nothing about what set them off. A sensor that was taken down may be the repair itself, or the reason to look again. If the thing comes back, the case says that too. Dispatch hears of it on Relay (`lattice.*.entity.*`), so a site whose
Relay doesn't carry Lattice's events doesn't have the note, and the hub's copy of its case does.
[Why it doesn't close them](decisions/0005-a-retired-thing-closes-no-case.md).

## Closing a case while its alarm is on

A source says once that an alarm went off. If a person closes the case while it is still on, nothing more would come, however long it
lasts or however much worse it gets. So Dispatch says what is still on before a case closes, and hears that alarm again later:

- `still_on` on an open case, and on the task whose end closes it, lists the alarms that are on, and after how long they open a case again:
  the trigger's [`again`](triggers.md), an hour by default.
- An alarm that is still on by then opens a case as if it had just come in, by the trigger's rules as they are by then, and
  pages. The page says that it was still on after its case was closed. The two cases name each other in `again_of` and `again_as`. A root and
  its knock-ons open one case together.
- One that clears before that opens nothing. One that is shelved by then waits on the shelf. One that is in an open case again stays there.
- A trigger that is turned off, or whose site's setup is left out, keeps the alarm until it is back.
- An alarm that goes to a [quiet recipient](triggers.md#who-hears-about-one-alarm) by then is said once, without a sound, and opens no case.
- It counts however the case ended: closed, cancelled, by its last step, or by a command that Helm did. Closing the next case starts the
  wait again.

There are two ways to say more when closing:

| | What happens |
|---|---|
| [Set it aside](shelving.md) for a time, instead of closing | The case stays open and quiet, and rings again if the alarm is still on at the end |
| `stay_closed`, with a reason | Nobody hears of the alarm until it clears and goes off again. Only a person can say so, and not of an alarm under `shelving.never`: that one comes back until it clears at its source |

A case that was declined stays closed too: a person said that the alarm is wrong. One that was merged isn't over, and its alarms are the other case's.
[Why it works this way](decisions/0006-an-alarm-still-on-is-heard-again.md).

## Until everything is back

An alarm that clears says that its own cause is over. A power dip lasts seconds, and the wells it shut stay shut for hours. With
[`back_for`](triggers.md) on a trigger, and [`sigint.url`](../reference/configuration.md#sigint), a case it opened isn't over until what
it took down is back:

- Dispatch asks Sigint, every `sla.sweep`, about all that the case may have taken down: what it is about, what Lattice says is downstream,
  and what its alarms are about. Sigint says which of these are down or silent now, by their own limits, and which already were before.
- `recovery` on an open case says how many went down, how many are `back`, and names those that are `missing`.
- When the last alarm clears or the last step is done, the case waits. Once everything has been back for `back_for`, it closes by itself.
  Something that goes down again meanwhile starts that time afresh.
- Nobody is paged about it while it waits and everything looks well.
- An alarm of the same trigger about something it waits for joins it, so a well's own alarm an hour later is no second case.
  So does one about something that has been back for less than `back_for`: an alarm can be told minutes after it began.
  The case doesn't close while such an alarm is on, though its steps are done.
- When nobody has a step of it and something is still missing after `back_within` (4h), a step opens in the queue that had the last one:
  "See why Hawk 3 isn't back". It opens once.
- A person can close it sooner and says why: `close_anyway`. Finishing the last step without it leaves the case waiting. Closing it by hand
  without it is refused, and an agent can't say it.

Not waited for: what was down before the trouble, what no limit in Sigint watches, and what is being worked on. If Sigint watches nothing beyond what the
alarms are about, the case closes when they clear, as without the setting. While Sigint can't answer, the case waits, says so, and pages as any open case does. After ten minutes of that Dispatch says that it isn't healthy.
[Why it works this way](decisions/0008-a-case-waits-until-things-are-back.md).

## Notes and reminders

A person writes down what they noticed: on a case ("Unit B sounds rough, look again at 3"), on a thing that has no case ("batteries are
ordered, look again on Friday") or on the shift ("the water is off until the plumber leaves"). It isn't a task: nobody is late with it, and it holds up nothing.

- A note belongs to its `holder`, first whoever wrote it. It is there until somebody says it is done. One on a case shows there, and is over
  with the case. One on a thing shows on every open case about that thing until it is done.
- With `remind`, its holder is paged then, once: after a while (`20m`), at a time on the site's clock (`15:00`), on a day (`tomorrow` or
  `Friday`, at nine, or `Friday 14:00`), or at a date (at nine too) and time. It
  reminds also when the case is over or set aside, and can be asked for again.
- With `notes.night` in the settings, such as `22:00-07:00`, a reminder that would come at night waits for the morning, and the note says so at once.
  It comes at night only when the person chose that time (`3:00`, or a date and time) or said a while of three hours or less. A site where
  people work nights leaves it out.
- A shift's [handover](handover.md) lists its person's notes. Once it is accepted they are the next person's, and so are their reminders.
- Writing them is for people. An agent can read them.

At a hub, a note on another site's case is kept at that site, which does the reminding too. It stays with its holder when the hub's shift changes.
Without [paging](paging.md) nobody's phone rings, and `work.note.reminded` still goes out on Relay.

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

Accepting finishes the triage step, unless that step waits for a [decision](#decisions). Then the case is accepted and the step
stays open with whoever accepted it, who finishes it by saying what they decided. Somebody who had only claimed the step no longer
has it. Somebody the process or the case itself names keeps it.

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
a decision can't be handed to one or claimed by one. A case that is started for an agent (`queue` or `assignee`) puts such a step in
the default queue, and a late one isn't moved to an agent that its `escalate_to` names: it only gets more urgent.

**An alarm that clears closes its case all the same,** when a trigger hears it. The same message sent by hand is refused like any other
close. Kept open, the case would take in the next alarm on its key without a page. If
someone had taken the case and nobody had decided anything, it says who still has to (`decision_owed_by`), and their console asks
them. If nobody had taken it, nothing was decided and nobody is asked. See
[An alarm's case closes before its decision](decisions/0001-closes-before-its-decision.md).

`GET /decisions?entity=<Lattice id>` lists what was decided about a thing before, as does `list_decisions` over
[MCP](../reference/mcp.md). Each one goes out as `work.<site>.decision.made`.

## Retrospectives

Most cases end and that is all. A **big** one asks whoever worked it to look back once it is over, so that the next one like it goes
better. It is short, and about what happened rather than who did what:

| Part | Who writes it |
|---|---|
| What happened: when it started, who took it and how fast, what joined it, what was decided, which steps ran late, which command wasn't seen to work, when it was over | Dispatch, from the case |
| `lesson`: what to do or check first the next time | The person |
| `why` it happened | The person, if anyone knows |
| `follow_ups`: what is left to do | The person. Each opens a case of its own, given to them |

**A small case asks for nothing.** `retrospectives` in the [config file](../reference/configuration.md#retrospectives) says which cases
are big: by priority and how long they lasted, by how many alerts they held, or because Helm never saw one of their commands take
effect. Without it, none are. A person can change that on a screen, for the cases that end from then on. Only a case that an alert
opened can be big, and never one that was declined, merged or cancelled.

The case closes all the same. It names who is asked in `retrospective_owed_by`: whoever last worked it, or, when nobody took it, whoever
was on call for it. Their console lists it until they write a retrospective or say that there is nothing to learn. Nobody is paged about
it. A command that turns out not to have worked after the case is over can still make it big. See
[A big case is asked about once it is over](decisions/0002-big-cases-are-looked-back-on.md).

A person can look back on any other case that has ended, too. Writing one again replaces what counts, and the first is kept. An agent
is refused.

`GET /retrospectives?entity=<Lattice id>` lists them, as does `list_retrospectives` over [MCP](../reference/mcp.md). Seer reads them there,
remembers each lesson, and shows it on the next case like it.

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

A step that names no role is whoever accepted the case's. When they release it, or put it in the queue `default`, and nobody holds that role, it goes to a
role that somebody holds and pages them: first one that the case's steps went to before, then one of its process. The same goes for such a step when it opens and nobody has the case, as when triage was finished without accepting it. When no step of a
process names a role, there is nobody to choose, so say who has a case like that when you start it.

Anyone may finish a step that someone else has, or hand it to a queue or an agent, so that work goes on while its holder is
away. The case's history then says who had it. Only a person may finish a person's step: an agent or a service finishes its
own, and those nobody has. An agent can put a person's step back in a queue when they are away, and the history says that too.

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
