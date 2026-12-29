# Handover

Open work changes hands only when the next person accepts it. Until then it still belongs to the person who offered it,
so nothing is ever without an owner. The shape comes from air traffic control, where a position is handed over with a
briefing and an explicit accept, and from the UK HSE's guidance on
[shift handover](https://www.hse.gov.uk/humanfactors/topics/shift-handover.htm): prepared, written, two-way and accepted.

```mermaid
flowchart LR
  D[Draft] -- offer --> O((Offered))
  O -- accept --> A[Accepted<br/><small>cases, steps and commands move</small>]
  O -- decline --> N[Declined<br/><small>nothing moves</small>]
  O -- withdraw --> W[Withdrawn]
  O -. nobody answers .-> E[Escalated<br/><small>still offered</small>] --> O
```

## What a handover holds

| Part | What it is |
|---|---|
| **From and to** | A person, to another person or to whoever holds a role. The first to accept for a role takes it |
| **Scope** | The open cases they answer for, the steps assigned to them, and the commands in Helm that wait for approval and are theirs. All of it, unless they pick |
| **Note** | `summary`, what to `watch`, and anything `unusual`. The summary is drafted from the scope, to put right |
| **Set aside** | Every alarm that is [shelved and every repair that is deferred](shelving.md) when it is offered, whoever did it, with the reason, the limits and until when. It moves nothing: it says what won't ring |
| **Notes** | What the person leaving [noted](cases.md#notes-and-reminders) on a case or on the shift, and isn't done. The next person has them from then on, with their reminders. With a picked scope, only those on its cases. One written after the offer goes along |

`GET /handovers/draft?for=kim` lists it all before anything is offered, with who comes on next by the rota, and what
waits in kim's roles' queues. Queues need no handing over: they belong to [whoever is on call](paging.md).

## When it is accepted

- Its cases are the next person's, so the steps those cases open later are too.
- Its steps are claimed by them, with their due times unchanged. A step that opened in one of its cases after the offer
  goes along, unless it is offered to someone else. What ended or went elsewhere in the meantime stays out, and is listed as `skipped`.
- Dispatch asks Helm to move each command. Helm keeps who asked for it, so nobody who has had a command can approve it.
  A command Helm won't move says why. While Helm doesn't answer, Dispatch asks again every `sla.sweep`.
- Each case's history gets a `work.task.handed_off` with the note's summary.

A handover doesn't change the rota. Who is on call is the rota's to say, or an override's.

## Handing over one step

`POST /tasks/{id}/handoff` with a `person` is a handover of one step. Both people see it in their work: the task's
`offer` says who it is offered to and by whom, and claiming it accepts it. If the step ends or escalates to someone else
first, the offer lapses. Without sign-in, the next person has to be in `roles` or a rota,
so a misspelled name is refused. Only whoever has a step can offer it to someone, and anyone can offer one that is waiting in a
queue. A hand-off to a queue or an agent happens at once, because nobody in particular has to agree.

## An offer nobody answers

After `handover.accept_within` (15m), Dispatch says so once: `work.handover.escalated`, and with
[paging](paging.md) a page to the person who offered it and to whoever holds `handover.escalate_to`. The offer stays
open, and the work stays where it was.

Offering, accepting and declining are for people. An agent can read a draft, or help write its note.
