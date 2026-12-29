# Living with a known fault

Some alarms are true and nobody can do anything about them yet: the door is being painted, or the part for a dead sensor comes in ten
days. Turning the alarm off works until somebody forgets to turn it back on. Dispatch has two ways to live with a fault, and both end by
themselves.

| | Shelve | Defer |
|---|---|---|
| What | One alarm, or a case's | The repair a case is about |
| For | Hours: at most `shelving.longest` (24h) | Days or weeks: at most `deferral.longest` (90d) |
| Needs | A reason | A reason, a due date and, when there are any, the *limits* that hold meanwhile |
| Who | Any person | Any person, or only whoever holds `deferral.approve_by` |
| At the end | The alarm is back in service | The same, and the case's open steps escalate |

Neither changes Sigint, or whatever else judges the alarm. It goes on judging, and Dispatch counts how often the alarm went off. An agent
can read both lists and do neither.

## Shelving

`POST /cases/{id}/shelve` shelves the alarms that opened a case, each only on the thing it is about there, and at its site. `POST /shelved`
shelves one alarm by its name: the *record* that the trigger's [`record`](triggers.md) reads. `entity` and `site` narrow that. Without them it
is shelved wherever it goes off, at every site this Dispatch works. Until the time is up:

- It opens no case and pages nobody. A page rule or a quiet recipient rule for it is silent too, and a page that rang already climbs no
  further.
- A case whose alarms are all shelved is quiet: its pages wait, and its steps don't run late. It stays quiet when they clear. An alarm that
  joins it and isn't shelved makes it loud again, and rings.
- A case's knock-ons are quiet with it, but aren't shelved. One that goes off again is about something else, so it rings.
- When [another system sees](triggers.md) an alarm that is on in the case (`same_as`), it is still the one that was set aside. So the case
  stays quiet until both have cleared. The second rings when it is more urgent than the case and than the first was, or when its own name is under `never`.
  Shelving only one of the two by its name leaves the other in service.

When a person declines a shelved case, the same alarm seen another way was judged with it, and doesn't come back when the shelving ends.

When the time is up, or a person returns the alarm sooner, an alarm that is still on opens its case as if it had just come in, or joins the
case it was shelved from. If another open case has the same alarm (`same_as`), it joins that one. A case that is still open rings again from its first level, or tells whoever has its step. Its steps get the time
it was quiet added.

### Putting an alarm off that has no case

A low alarm often opens no case: a sensor's battery is flat, and one quiet page says so. "Batteries are ordered, tell me on Friday" is then
said of the alarm itself. `POST /shelved` with an `entity` takes an `until` past `shelving.longest`, up to `deferral.longest`, from whoever may
defer a repair. Its reason is kept as a [note](cases.md#notes-and-reminders) on that thing, so whoever put it off is reminded when the time is up,
or whoever took their shift over by then. An alarm that is still on then is heard again as if it had just come in, when it went off while it was
put off. Returning the alarm sooner also ends the note. While a case is open about the alarm it is refused: put that case's repair off.

Shelving again changes the time and the reason. Alarms under `shelving.never` can't be shelved at all, and one that is added there later is
back in service at once.

An alarm that gets worse while it is shelved is still shelved. If one can turn into something nobody may miss, give that a name of its own
and put it under `never`.

## Deferring a repair

`POST /cases/{id}/defer` puts a case's repair off until its `due` date, once the case is accepted. It is what airlines do with a minimum
equipment list: fly with a known defect, but only under written limits and a deadline.

- The alarms that opened the case are out of service until then: shelved, for longer than a person could by hand. So are those of a case
  that is merged into it by a person who may defer a repair. Merged by anybody else, they stay in service. When two repairs wait on the same alarm, it is out of service until both are over.
- The case is quiet, and stays open when its alarm clears. A sensor that comes and goes is still broken.
- The case takes in no knock-ons. What goes wrong next is another case, or rings in this one when its trigger's `key` puts it there.
  Each such alarm rings once for as long as it is on, and stops ringing when it clears.
- Every open step is due on that date, and so is one that opens meanwhile.
- A command that a step [asked Helm for](processes.md#asking-helm-for-a-command) still waits there. A person can approve it meanwhile, which
  finishes the step as always.

On the day, the alarms are back and the steps escalate as any late step does, with the reason as their mark, whether the alarm is still on
or not, and whatever else is shelved. While no person has a step to do, whoever deferred the repair is told. `POST /cases/{id}/resume` takes
the repair up sooner, and its steps have the time they had left. Closing the case ends the deferral. Deferring again changes the date, the
reason and the limits, and the one before is kept.

An alarm under `shelving.never`, or one without a name, still rings when it goes off again while its case is deferred. The deferral says so
in `still_ring`, and so does a handover. The case's `deferral` stays on `GET /cases/{id}` while another alarm makes it loud, when its
`aside` is empty.

Dispatch keeps the limits and shows them. Nothing enforces them: to stop a command, put a
[hold](https://areed145.github.io/helm/) on the equipment in Helm.

## Who knows

Everything set aside is listed at `GET /shelved` and `GET /deferrals`, on the case and its steps (`aside`), and in every
[handover](handover.md), whoever did it. At a hub the lists have the [sites'](sites.md) too, and an answer goes back to the site.
A person's work lists what is set aside last.
