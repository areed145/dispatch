# Events on Relay

Every change is written to the `dispatch_events` table in the same transaction as the change. The outbox publishes
unsent rows in order through Relay, so an event is never lost while NATS is down and never sent for a change that
rolled back. The same rows are each case's history.

Subjects are `work.<site>.<kind>.<event>`, where the site is the one this Dispatch runs at. An event about a case says the `site` the case is at
in its payload, by which Relay shows [one project at a time](https://areed145.github.io/relay/how-to/operate/#more-than-one-project). Every event carries the case's Lattice entities and its correlation id (the
source event's id, when a trigger started it), so an alert, its case and any command it leads to can be followed
together.

Every event also carries its causation, the id of the message that directly caused it (Relay's causation rule). The
first event of a step that handled a message from Relay, such as `work.case.opened` from a Sigint alert or
`work.case.message` from a clearing alert, names that message. The events after it in the same step, such as the
first `work.task.created`, name that first event. A step a person or a timer started (a claim, a triage decision, an
SLA breach) has no message cause, so its first event has none. The envelope's id is the outbox row's id, so a re-send
is stored once and causation can name it.

| Kind | When |
|---|---|
| `work.case.opened` | A case started, with its `impact` when Lattice was asked, and `impact_truncated` when there is more than that. `again_of` is the case that [its alarm was closed as](../explanation/cases.md#closing-a-case-while-its-alarm-is-on) while it was still on |
| `work.case.repeated` | An alert was counted against an open case: it matched the case's key, was merged by a person, or was grouped under its root or with one that is the same alarm (`joined: grouped`, with the `alert` and its `title`) |
| `work.case.updated` | Priority changed, or the case is someone else's since a handover (`assignee`, `handover_id`) |
| `work.case.message` | A named message reached the case; for a trigger's case, `alerts` holds each alert's state. `retired` and `returned` say that something it is about is gone from Lattice, or back, with its `entity`, `name`, `by` and `reason` in `data` |
| `work.case.triaged` | A person accepted, declined or merged a case in triage, with the `label` for its source (`true`, `false`, `consequential`) and the `source` it came from |
| `work.note.written`, `work.note.reminded`, `work.note.done` | A [note](../explanation/cases.md#notes-and-reminders) on a case, on a thing or on the shift: written, or its reminder changed; its holder was reminded; it is done. `note_id`, `text`, `by`, `at`, `holder`, and `case_id`, `entity`, `entity_name`, `remind`, `reminded`, `done` and `done_by` when it has them |
| `work.case.closed`, `work.case.cancelled` | The case ended, with its outcome and, for a trigger's case, `alerts`: each alert's state (`open` or `cleared`). With an alarm still on, `opens_again` says when that opens a case again, or `stay_closed` why it doesn't. `close_anyway` is why a person closed it before everything was back |
| `work.task.created` | A step opened as a task, with the case's title and priority (so a pager can say what it is) |
| `work.task.claimed`, `.released`, `.handed_off` | Who has it changed. A hand-off from a handover has its `handover_id` and the note as `summary`. When someone else handed it off, `assignee` says who had it |
| `work.task.completed` | Finished, with its result. For a step that asked Helm for a command, that is the `command_id` and what became of it (`command`), and Dispatch finished it. When someone else finished it, `assignee` says who had it |
| `work.task.cancelled` | Its case ended first, by closing, or by being cancelled, declined or merged. One for each step still open, after the case's own event: the `step`, the `assignee` and `queue` that had it, and the case's outcome as the `reason`. Also a step whose [command](../explanation/processes.md#asking-helm-for-a-command) wasn't done, when its case goes another way: the `reason` is why |
| `work.task.escalated` | It ran past its SLA, with the case's `title`, its `step` and `priority`, and the `queue` or `assignee` that has it now |
| `work.task.marked` | Something its holder should know was put on it (`mark`), such as a command that wasn't approved in time |
| `work.page.requested` | Someone has to be told. `to` is people, already resolved from the rota, and `title` and `message` are written. Relay's `notify` bridge delivers it |
| `work.page.updated` | An unanswered page says something new, such as more knock-ons (`quiet`). With `withdraw`, take the page away: another has its place, or the step it told someone about isn't theirs to do any more |
| `work.page.cleared` | The alarm cleared before anyone answered (`quiet`, `final`; with `withdraw`, take the page away) |
| `work.page.unrouted` | Nobody holds any role the page could go to |
| `work.handover.offered`, `.accepted`, `.declined`, `.withdrawn` | A [handover](../explanation/handover.md), with its `note` and the ids of its `cases`, `tasks` and `commands`. One step's is in its case's chain; a shift's starts its own |
| `work.handover.lapsed` | The one step it offered ended or went elsewhere first |
| `work.handover.escalated` | Nobody answered it in time |
| `work.alarm.shelved` | A person [shelved](../explanation/shelving.md) an alarm, or changed until when: the `alarm`, its `title`, the `entity` if it is only on that, `reason`, `until`, `by`, and the `case_id` or `deferral_id` it is for |
| `work.alarm.returned` | It is back in service: `why` (`expired`, `returned`, `due`, `resumed` or `closed`), how many `times` it went off meanwhile, and how many of those are still `on` |
| `work.change.asked`, `.agreed`, `.turned_down`, `.withdrawn`, `.lapsed` | A change that [takes two people](../explanation/shelving.md#a-second-person): its `title` and `alarms`, who asked (`asked_by`), `why` and `until`, and how many more people it `needs`. Agreed with `needs` 0, it was made |
| `work.case.deferred` | A person put a case's repair off: `due`, the `reason`, the `limits`, `by`, and the `alarms` out of service for it |
| `work.case.resumed` | That ended: `why` is `due`, `resumed` or `closed` |
| `work.visit.started`, `.checked_in`, `.ended` | A person said that they, or somebody else, are [out at a place](../explanation/visits.md), were heard from, or are out of there (`why`: `out` or `moved`): the `person`, the `place` and its name, `until`, when they were last `heard`, when they are `due` to check in, and who said it (`by`) |
| `work.visit.missed` | Nobody heard from them in time, and a case opened (`case_id`) |
| `work.rota.overridden`, `.restored` | Someone was put on call for a while, or taken off again |
| `work.setup.changed`, `.removed` | What a [site adds](../how-to/set-up-a-site.md) to this node was changed or taken away: the `site`, who did it (`by`) and the names of its processes, triggers and the rest |
| `work.recipient.changed`, `.removed` | A person said [who hears about one alarm](../explanation/triggers.md#who-hears-about-one-alarm), or took that back: the `alarm`, the rule's `trigger`, the role it goes `to`, whether it is `quiet`, and who did it (`by`) |
| `work.rule.changed`, `.restored` | A person [changed a page rule or trigger](../explanation/triggers.md#changing-a-rule-from-a-file-or-a-setup) that the config file or a setup brings, or put it back: the `rule` (`page:<name>` or `trigger:<name>`), whether it is `on`, the role it goes `to`, whether it is `quiet`, the `site` whose setup brings it, and who did it (`by`). A change that goes because its setup no longer has the rule sends only `work.setup.changed` or `.removed` |
| `work.decision.made` | A person said what was [decided](../explanation/cases.md#decisions) on a case: `decided`, `why`, `by`, the `options`, the `evidence` (each with its `source` and `ref`), and the playbook `rule` it came under, if any |
| `work.retrospective.asked` | A [big case](../explanation/cases.md#retrospectives) ended: the `person` asked to look back on it, and why it is big (`because`) |
| `work.retrospective.written` | A person looked back on a case: the `lesson`, `why` it happened, its `alarm`, and the `follow_ups` with their cases |
| `work.retrospective.skipped` | A person said that a big case has nothing to teach |
| `work.retrospective.rule_changed` | A person said which cases are big, or went back to the config file |
| `work.process.changed`, `.restored` | A person [changed a process's steps](../explanation/processes.md#changing-one-on-a-screen), or put the site's back: the `process`, the names of its `steps` now, and who did it (`by`). A draft sends nothing |

Schemas for all of them are in `src/dispatch/kinds/work.yaml`; register them at the hub. Dispatch checks each event
against that file, which ships with it, before sending.

An event refused by that check is parked so the rest keep moving. `GET /api/info` counts it as `refused_events`,
`/healthz` says `"ok": false`, and Dispatch tries it again at the next start; a page rings again only if nobody has answered it since.

## Requests between sites

A hub asks a site's Dispatch two things over Relay's request and reply. They are never stored. See [Several
sites](../explanation/sites.md).

| Kind | Asks |
|---|---|
| `work.copy.read` | For the cases that changed since the version the hub has. It carries who the hub put on call |
| `work.answer.pass` | To do what someone at the hub asked for on one of the site's cases |
