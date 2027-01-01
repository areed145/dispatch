# Processes

A process says what happens to a case, step by step. Processes are configuration; **process types** are plug-ins.

## The `steps` type

An ordered list of steps. Each completed task opens the next step; the last one closes the case with outcome `done`
(or the result's `outcome`). A result with `"close": "<outcome>"` closes the case at that step. A message whose name
is in `close_on` closes the case from outside, at whatever step it is, unless the thing it is about was
[retired in Lattice](cases.md#cases) or its repair is [put off](shelving.md).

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

A step with a `form` can have `findings`: what a field must not say, and [the case that opens](routines.md#a-round-and-what-it-finds) when it does.

## Several teams at once

Give a step a `branch`, and it is one team's part of the case. Branches that stand together open at the same time, and the next step waits for all of
them:

```yaml
  storm:
    steps:
      - {name: triage, title: Accept or decline it, role: ops}
      - {name: hold, title: Hold the ramp, role: ops}
      - {name: airlines, title: Call the airlines, role: ops, sla: 20m, branch: airlines}
      - {name: park, title: Tie down what is parked, role: tow, sla: 30m, escalate_to: manager, branch: ramp}
      - {name: chocks, title: Look at the chocks again, role: tow, branch: ramp}
      - {name: power, title: Start the standby power, role: techops, branch: power}
      - {name: resume, title: Send the ramp out again, role: ops}
```

Here `airlines`, `park` and `power` open together. `chocks` opens when `park` is done, whatever the others do, and `resume` when all three branches are.

- **Each step is a task like any other.** It waits in its own queue, [pages](paging.md) its own team, and has its own time limit and escalation.
- **Each says what else is open** (`beside`): the other teams' steps, which the case waits for as well.
- **A branch keeps to itself.** An option's `opens` and a command's `otherwise` go only to a step of the same branch, and a command in one can't `close` the
  case. An option before the branches can go past all of them, or name the first of them, which opens all.
- **What ends the case ends every branch**: its alarm clearing, with `close_on`, or a person closing it. The open steps are cancelled.
- **A decision on the case**, rather than on a step, counts for the step of whoever made it.
- **The first step of a trigger with `triage: true` has no branch**, since one person accepts the case. With `requires_decision` the last has none either, since
  one person says what was decided. Dispatch refuses both.
- **A recipient rule or an area doesn't move a branch's step** to someone else: it is that team's own part.
- Two groups of branches need a step without one between them.

[Why it works this way](decisions/0009-teams-work-side-by-side-in-branches.md).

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

### What each option costs

A step can say what the site expects of its options, so that a person sees them side by side before choosing:

```yaml
      - name: look
        title: What do we do?
        decision:
          options: [Tow it clear, Repair it where it stands, Something else]
          worth: {unit: flights/h, value: 900, money: $, every: 1h}
          estimates:
            Tow it clear: {takes: 1h, at_least: 45m, at_most: 2h, costs: 3500, works: 1, needs: [The tow crew]}
            Repair it where it stands: {takes: 40m, at_most: 90m, costs: 400, works: 0.5, otherwise: Tow it clear}
          opens: {Repair it where it stands: repair}
```

| Key | What it says |
|---|---|
| `worth` | What the case's [loss](cases.md) is worth: losing one `unit` costs `value` of `money` for each `every`. Needed with `estimates` |
| `loses` | What the site expects to lose when this happens, such as `{value: 4, unit: flights/h}`. It counts until the case's own loss is as much, because what fails next often alarms later than the decision is due |
| `takes`, `at_least`, `at_most` | How long until nothing more is lost: most likely, at best and at worst |
| `costs` | What doing it costs, beside what is lost meanwhile |
| `works` | How often it works, from 0 to 1. Below 1 it needs `otherwise`: the option that follows |
| `needs`, `risk` | What has to be there first, and what could go wrong that the cost doesn't show. Both are only words |
| `opens` | The later step that an option opens. `"*"` is for every other option, and for what a person says in their own words. Left out: the next one |

Dispatch keeps the numbers and adds nothing up. Seer works out the comparison (`GET /cases/{id}/options` there), and Conn shows it. The
site writes the estimates down beforehand, and they are only as good as that. An option without one, such as *Something else*, is
listed and not compared. An option may only skip ahead, so a case can't go round in a circle.
Deciding otherwise once the step is done is kept with the case, and doesn't move it. A step it opens can be one that
[asks Helm for a command](#asking-helm-for-a-command), with Helm's checks and approvals as always.

### What isn't safe now

The option that costs least can be the wrong one, such as starting a compressor again while there is gas in its building. A step says which alarms
make an option unsafe, by the names of their records, and why:

```yaml
          unsafe_while:
            Tow it clear: {lightning: Nobody works on the ramp with lightning near}
```

While such an alarm is on at the case's site, the open task has `unsafe`: the option, the alarm and why. Seer then leaves the option out of the
comparison, with those that fall back on it, and Conn shows the reason where the price was. Dispatch takes the option only from a person who says why, and keeps the alarm with the decision. A
command still goes through Helm.

An alarm counts from when its trigger hears it until that hears it close, whatever became of its case: also when the case was closed, when
the alarm is shelved or waits to settle, when it only sends a quiet page, and when a person turned its trigger off. One that a person declined doesn't, until
it goes off again. With no `close` on the trigger, or no such trigger any more, an alarm counts only while it is in an open case. It counts for the whole site it is about, because Dispatch doesn't know
how far gas or lightning reaches. When one goes on between a decision and the end of the step, the step isn't done before somebody decides again.

Dispatch can't tell a wrong name from an alarm that is quiet, so try each one.

## Asking Helm for a command

A step can ask Helm to change something, and wait for what comes of it:

```yaml
  kitchen-cold:
    close_on: [cleared]
    steps:
      - {name: triage, title: Accept or decline it, role: on-call}
      - name: heat
        title: Turn up the heat
        role: on-call
        sla: 15m
        command:
          action: climate.set_temperature
          params: {temperature: 68}
          otherwise: visit
          close: warm again
      - {name: visit, title: Drive out, role: on-call}
```

| Key | What it says |
|---|---|
| `action`, `params` | What to do, in Helm's words |
| `target` | The Lattice id it acts on. Left out: the first thing the case is about |
| `reason` | What whoever approves it reads. Left out: the step's title and the case's |
| `otherwise` | The step that opens when it isn't done. Left out: the step stays, for a person to do by hand |
| `close` | Close the case with this outcome once it is done. Left out: the next step opens |

- **Helm decides.** Dispatch asks as itself (`helm.name`), so Helm's policies, limits and holds apply, and a person approves it
  wherever they approve any command. Nothing in a process can get around that. A policy that needs no approval runs it at once.
- **It is asked for once.** The step's id goes along as the command's `key`, so a restart or a lost answer finds the command there is
  instead of making another. A Helm too old to know keys isn't asked at all.
- **It is done when Helm saw it take effect,** or when it succeeded and Helm has no way to tell. Dispatch then finishes the step.
- **When it isn't done, the case says who said no and why.** Rejected, refused, expired, withdrawn, failed, or sent and never seen to
  work: the step is cancelled and `otherwise` opens with the reason on it. It can name a later step, or go back to one that waits for
  someone and never goes to an agent.
- **A step that ends some other way takes its command back.** The alarm clears, the case is merged, or a person does it by hand: a
  command that still waits is cancelled. One already sent stays Helm's, and the step keeps what became of it.
- **Nothing is asked for while the case is in triage.** When it is the first step, accepting the case is what starts it.
- **It waits in a queue or for a person like any step,** with its time limit and escalation, and only a person can do it instead of
  Helm. It can't be an agent's, and has no `form` or `decision`.
- **If the case would close before a person said what was decided,** and it needs that, the step stays for them to say it. It then
  closes with the outcome in `close`.

While Helm doesn't answer, the step says so and Dispatch keeps asking. Without `helm.url` the command counts as not done, and
`/healthz` says which process needs it. Why it works this way is in
[a decision record](decisions/0003-a-step-asks-helm-once.md).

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
