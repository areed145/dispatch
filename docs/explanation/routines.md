# Work by the clock

Most work starts from an event. Some starts because it is six in the morning, because it is Monday, or because it has been 90 days. A
*routine* opens a case at such a time.

**Nothing starts by the clock unless a site has a routine.**

```yaml
routines:
  morning-round:
    title: Morning round
    at: ["06:00", "18:00"]       # one time of day, or several
    days: [mon, tue, wed]        # every day when left out
    process: round               # its steps and forms; `task`, one step, when left out
    queue: operator              # who has a step that names nobody
    within: 4h                   # every step is due this long after the case opened
  furnace-filter:
    title: Replace the furnace filter
    at: "09:00"
    every: 90d                   # days, weeks (2w), months (1mo) or years (1y), counted from since
    since: 2027-01-09
    queue: on-call
    entities: [lt-furnace]       # what it is about, by Lattice's id or a reference
```

They go in a [site's setup](../how-to/set-up-a-site.md), or in the config file for the node's own site. What opens is a case like any other: it is
claimed, pages whoever its queue's [escalation](paging.md) names, runs late and is handed over in the same way.

## When it opens

- **By the site's own clock,** the one its shifts go by (`on_call.timezone`), unless the routine has a `timezone` of its own. Six in the morning
  stays six in the morning when summer time begins or ends. A time that the clock skips that night opens an hour later, and one that it has
  twice opens once.
- **A new one counts from now.** So does one whose time was changed. Sending a setup never opens a case by itself.
- **After Dispatch was down, the last time that was missed opens late,** and those before it are passed over. One late round is work, and a
  week of them is noise.
- **One at a time.** While the case of the last time is still open, the next time opens no other. The open one counts it under
  `occurrences`.
- **A month from the 31st** is the last day of a shorter month, and the 31st again after it.

`GET /routines` and the MCP tool `list_routines` say when each opens a case next, when it last came due, and whether that case is still open.

## A round, and what it finds

A round is a routine whose process has a form for its readings. `findings` on the step says what a reading must not be, and a bad one opens
a case of its own. The round goes on.

```yaml
processes:
  round:
    steps:
      - name: walk
        title: Walk the round
        role: operator
        form:
          type: object
          required: [oil, leak]
          properties:
            oil: {type: number, title: "Oil level on P-101, %"}
            leak: {type: boolean, title: Any leak}
        findings:
          oil: {low: 20, high: 80, title: "Oil on P-101 is at {value} %", entities: [lt-p101], priority: high}
          leak: {bad: [true], queue: mechanic}
```

- **One case for one bad reading.** While it is open, the same reading that is bad on the next round is counted on it, with the new value in its history.
- **Each leads to the other.** The new case has the value, its limits and its round under `data.reading`, and the round lists its cases under `found`.
- **The limits are the site's,** as the points are. Whether a reading from a historian is normal stays Sigint's to say.

`entities` takes a thing's id in Lattice, or a reference such as `element=northfield/NCS-A`, here and on a routine. Lattice is asked when the case opens.
One that it doesn't know is left out, and the case opens all the same.

Any step with a form can have them, also one that no routine opened.

## A report every day

Tuesday's report isn't Monday's, however late Monday's is. With `each: true` every time has a case of its own, and `{date}` in the title is the day it
is for, by the site's clock. After Dispatch was down, each time that was missed gets its case too, up to a week back.

```yaml
routines:
  daily-report:
    title: "Daily report, {date}"
    at: "06:30"
    each: true
    process: daily-report
processes:
  daily-report:
    steps:
      - {name: draft, title: "Write the daily report: what happened in the last 24 hours, what is still open, and what to watch today", agent: seer, sla: 15m, escalate_to: foreman}
      - name: sign
        title: Correct the draft and sign it
        role: foreman
        sla: 2h
        form: {type: object, required: [report], properties: {report: {type: string, title: The report as it goes out}}}
```

[Seer](https://areed145.github.io/seer/explanation/dispatch/) works the first step, and its answer is on it. When it doesn't within the `sla`, the step goes to the
role under `escalate_to`. The case keeps what was signed, by whom and when.

## Whose it is

A routine is its site's: the one whose setup has it, or the one it names under `site` in a config file. So its case is part of that site's project, and an exercise's is marked as one. A site with a Dispatch of its own has
its routines there. Its hub opens nothing for it, and says so in its health check when a setup there has one.

## What it leaves out

- **Counting from when it was last done,** or by running hours ([relay#524](https://github.com/areed145/relay/issues/524)).
- **A date in a record,** such as an inspection that is overdue ([relay#516](https://github.com/areed145/relay/issues/516)).
- **A report as a page,** with figures that lead to their records ([relay#529](https://github.com/areed145/relay/issues/529)).
