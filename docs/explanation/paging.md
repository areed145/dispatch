# On call and paging

Dispatch decides who is told that work waits, when, in what words and in how many pages. Relay's `notify` bridge only
delivers: it knows each person's phone and nothing else. Why the line is there is in
[Relay's decision record 3](https://areed145.github.io/relay/explanation/decisions/0003-dispatch-pages/).

## Who is on call

`roles` says who may hold a role. A **rota** says who holds it now, by the site's clock: shifts, a rotation, or both.
An **override** puts someone else on for a while, over `POST /api/on-call/overrides`. `GET /api/on-call` answers for
every role: the people, why (`override`, `rota` or `role`), until when, and who is next.

- A role with a rota belongs to whoever is on call: the role's queue is in their work, and nobody else's.
- A role without a rota, or a time no shift covers, falls back to everyone who holds the role. A gap in a rota pages
  too many people rather than nobody.
- A timed shift stays with one person to its end. An all-day rotation passes on at the hour of its `since`, and keeps
  that hour when the clocks change.

## What pages

| Reason | When | Who |
|---|---|---|
| `new` | A task waits in a queue that has an `escalation` | The first level's role |
| `new` | A step opens as one person's: it names them, or the case is theirs. Not when what they just did opened it | That person (once) |
| `unanswered` | Nobody claimed, completed or triaged it within the next level's `after` | That level's role |
| `overdue` | A task ran past its SLA | The queue it moved to, or the person who has it (once) |
| `event` | Another piece's event a rule names, such as a command waiting for approval, or one that expired | The person the event names, if the rule says which field does. Else the rule's `to`, or whoever has the case's open step |

Dispatch looks up who holds the role as each page goes out, so a page at 05:59 and its next level at 06:04 reach two
shifts. If nobody at all holds the roles left, it says so with `work.page.unrouted`.

## A person the event names

Some events are about one person: someone lifted the hold they had on a compressor they are working on. A rule with
`person: data.placed_by` pages whoever that field names, once. It has a `to` as well, for when the field names nobody here.
With sign-in, Dispatch can't know every name, so it takes a person's as it is.

A page can go out and not be seen. When it matters that much, add a second rule for the same event with `to` alone, so
that someone on call hears too and can go and look.

## Somebody who can't answer

Nobody approves their own command, so a page asking for that approval shouldn't ring whoever asked for it. A rule with
`not_to: {person: data.requested_by}` leaves them out, and pages the first of these that there is:

1. Whoever else is on call for the level's role, or for the next level's, at once.
2. Everyone who has one of those roles and is off now. Waking somebody is better than equipment that waits for an approval
   nobody can give.
3. The person themselves, once, as *Nobody else to answer*, so that they know no approval is coming.

`unless: {data.own_approval: true}` pages them after all where Helm's policy lets them approve their own. Helm says who asked
since its #99; with an older one the page goes to whoever is on call, as without `not_to`.

## Quiet pages

Some things are worth knowing and need no answer, such as a door that opened. A rule with `quiet: true` sends one page
for each, without a sound, to whoever is first on call. It opens no case, climbs no levels, and a tap opens Conn's home
page. Old news isn't sent: after a restart or a lost link, whatever happened more than 10 minutes ago is dropped.

Match both sides of a change (`data.old_state.state` and `data.new_state.state`), so a sensor that drops out and comes
back, or only updates its battery, says nothing. A door left open is a different thing: that is Sigint's to judge, and
a case.

## One page per case

- **Knock-ons** that join a case don't page. They update the page its root sent, without a sound: *with 24 knock-on
  alarms*.
- **A knock-on more urgent than its case** rings at once, with a page of its own that names the alarm. It goes to whoever
  has the case's open step, and while [several teams](processes.md#several-teams-at-once) have one, to each of them and whoever accepted the case. If nobody does, it goes to everyone paged about the case who hasn't answered, or else to a
  role that someone holds now, and climbs that role's levels: the one the step waits for, the alarm's own, then those of
  the process. If it clears before its page goes out, nothing is sent. One only *as* urgent as the case
  doesn't ring: an alarm that must never wait on another's case, such as gas, goes under the trigger's
  [`apart`](triggers.md).
- **A burst** of separate cases rings once. After a page, further ones to the same person for the same reason wait
  until `batch` is over and go as one that counts them and opens the triage queue. A more urgent one doesn't wait.
- **A step that is one person's** has a page of its own, which opens its case. It is taken off their phone, without a sound,
  once the step isn't theirs to do: it is done, released, handed on, or its case is over. Claiming it leaves the page.
- **Several teams' steps on one case** each have a page of their own, which says which part is theirs. Taking one leaves the others ringing. Somebody
  who has several of those roles gets one page with all the parts.
- **The next level** and an **overdue** page replace the page before them on a phone.
- **A page about several cases** drops the ones someone took or that cleared, without a sound.

## An alarm that clears first

When an alarm clears and nobody has answered, the people paged get a short note, *Cleared: Freezer warm. At hewie,
from 00:12 to 00:31*, which replaces the page without a sound. The same goes for an alarm that cleared before its page
went out. With `cleared: drop`, a page that never left is not sent and one that did is taken off the phone. Someone who
already accepted the case isn't told, but a page about their step goes away.

News that arrives late, as when a site's link comes back with hours of alarms, waits for `settle` first, because its
close may be right behind it. So does whatever came due while Dispatch was down. After Dispatch was put back from a backup, old
pages wait [longer](../reference/cli.md#after-a-backup-was-put-back).

## What it doesn't do

- After the last level, the page isn't repeated. The task's SLA is what moves it on.
- Whether a phone received the page isn't known here. A page nobody answers climbs, whatever the reason.
