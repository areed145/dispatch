# 5. A retired thing closes no case

Proposed December 2026. Issue: [relay#381](https://github.com/areed145/relay/issues/381).

## Context

When a thing was retired in Lattice, a case about it stayed open and nobody was told. Three things had to be settled: whether Dispatch closes such
a case, whether it hears of it or asks, and where it says so.

## Decision

Dispatch puts a note on the case and leaves it open. Being gone from Lattice doesn't say the work is done. The device may have been replaced
because of this very case, retired by mistake, or left out by a source that had a bad day.

That holds for `close_on: [cleared]` too, which nearly every process has. Sigint ends the alarms of what is retired, with the reason
`retired`, and a case that closed on that would say `cleared` when nothing was. So a last alarm that ends for that reason, or on a case about
something that is gone, is written on the case and doesn't close it, as with a repair that is put off.

Dispatch listens to Lattice's events on Relay and keeps the last word on each thing in a table of its own, by Lattice's order, and follows a
merge to what the thing is now. Asking Lattice for every case that is opened would
be a call per case per look, and a retired id answers 404, the same as one that never was. The event also carries who did it and why.

It listens without a setting. A Relay that carries nothing of Lattice's is normal at a site, so not being able to listen there isn't a
fault in `/healthz`. Dispatch tries again with each sweep.

## What it costs

- Whoever retires a thing with an open case has that case to close, and it goes on escalating until somebody does.
- A case whose thing comes back doesn't close by itself if its alarm had ended by then.
- What was retired before Dispatch first listened isn't known. Reading the past would write notes on cases about old news.
- A room whose sensor is retired is still there, so its case has no `retired`. Sigint says that its alarm ended because of it, the history
  says so, and that case waits for a person as well.
- When only an alarm is taken away or changed, and nothing was retired (`monitor_removed`), its case still closes.
- A case that ended doesn't get the note in its history. Its page shows it.
