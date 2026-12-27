# 5. A retired thing closes no case

Proposed December 2026. Issue: [relay#381](https://github.com/areed145/relay/issues/381).

## Context

When a thing was retired in Lattice, a case about it stayed open and nobody was told. Three things had to be settled: whether Dispatch closes such
a case, whether it hears of it or asks, and where it says so.

## Decision

Dispatch puts a note on the case and leaves it open. Being gone from Lattice doesn't say the work is done. The device may have been replaced
because of this very case, retired by mistake, or left out by a source that had a bad day.

Dispatch listens to Lattice's events on Relay and keeps what is gone in a table of its own. Asking Lattice for every case that is opened would
be a call per case per look, and a retired id answers 404, the same as one that never was. The event also carries who did it and why.

It listens without a setting. A Relay that carries nothing of Lattice's is normal at a site, so not being able to listen there isn't a
fault in `/healthz`. Dispatch tries again with each sweep.

## What it costs

- A process with `close_on: [cleared]` still closes its case when its last alarm ends. Sigint ends the alarms of what is retired, with the
  reason `retired`. Closing on that is what the process asked for, and the case says both.
- What was retired before Dispatch first listened is known only as far back as Relay keeps Lattice's events.
- A case that ended doesn't get the note in its history. Its page shows it.
