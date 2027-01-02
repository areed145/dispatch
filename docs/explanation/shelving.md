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

## A second person

The quickest way around a protection is to silence what it says. So a site can list what one person can't put out of service, in the
node's file or in [its setup](../how-to/set-up-a-site.md):

```yaml
second_person:
  alarms: [gas-high, "lightning-*"]   # by their record, with wildcards
  rules: ["page:gas-alarms"]          # standing rules; with alarms listed, the site's triggers go along
  processes: [gas-alarm]              # whose steps one person doesn't change
  longest: 24h                        # how long one may be shelved, off or quiet before it is agreed again
  role: supervisor                    # who agrees, and is paged (default: whoever may set a site up, and nobody is paged)
```

Nothing is listed unless a site says so. Then these wait until two people want them, and answer `202` with what waits:

- Shelving a listed alarm, by its name or from its case, putting it off, and deferring a repair that takes it out of service.
- Turning a listed rule off, making it quiet, or sending it to others. The same of who hears about a listed alarm.
- New steps for a listed process.
- A setup that changes or leaves out any of these rules and processes, takes something off the list, or calls a real site an exercise.

Until then nothing changes, and it still rings. What makes a thing louder, or only gives it other words, is done at once. An agent or a service may
ask too, and then two people agree. `GET /waiting-changes` lists what waits. Without a yes it lapses after 24 hours, and whoever asked is told.

What was agreed shows who asked, who agreed (`agreed_by`), why and until when: on the shelved alarm, the deferral, the case (`aside`) and the rule (`weakened`). It ends by
itself. To keep it longer, somebody asks again and somebody else agrees again. A deferral lasts until the due date that both agreed on, and
new steps, other recipients and a setup are for good. Whoever asked may end it sooner. Anyone else says `override` and why, and the first person is told.

The list in the node's file counts at every real site, and one in a setup at its own. An exercise's list is only for the exercise: an alarm
there is shelved by naming the site, and what is shelved for every site leaves it alone. At a site that is reached through a hub, name a
`role`, since a hub doesn't say who may set a site up.

A case takes its knock-ons along, so one with a listed knock-on that is on waits too. When another listed alarm joins it before somebody agrees, it is asked again.

A person who merges a case into a deferred one doesn't take its listed alarms out of service. Nothing here looks at who holds a role, or at on-call overrides,
so keep a person in the role that hears.

This is for what people do through Dispatch. Whoever can edit the node's file or its database isn't stopped, and where nobody signs in, names are taken as
given. It is no physical lock, and it never replaces a site's own lockout/tagout or management of change. Sigint has
[the same for the alarm itself](https://areed145.github.io/sigint/explanation/ops-os/).

## Who knows

Everything set aside is listed at `GET /shelved` and `GET /deferrals`, on the case and its steps (`aside`), and in every
[handover](handover.md), whoever did it. At a hub the lists have the [sites'](sites.md) too, and an answer goes back to the site.
A person's work lists what is set aside last.
