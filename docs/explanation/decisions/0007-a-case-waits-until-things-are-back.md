# 7. A case waits until things are back

Proposed December 2026. Issue: [relay#578](https://github.com/areed145/relay/issues/578).

## Context

On the made-up oilfield the power dipped over a pad for a short time. The alarm on the power cleared, its case closed as `cleared`, and 23
wells were still shut. Nobody had a case for them. The first fix there was to put the alarm on the wells instead, which works for one kind of
trouble at one site. An airport after a storm is the same: the storm is over, and the gates are hours behind.

## Decision

A case can wait for what it took down. Dispatch doesn't judge whether a well is back: that is behavior, which is Sigint's, so it asks. Sigint uses
the limits that the thing has already, so nobody writes down twice what normal is.

It is a setting on a trigger, off by default. It needs an address for Sigint and limits on the things downstream, and a house's alarms are mostly
about one room each, where the alarm's end is the end.

The case closes by itself. Nobody should have to come back to close what is visibly over. It waits `back_for` first, since a well that is opened can
shut again.

The last step doesn't close it either. A person who has done their part is done, and the case says what it still waits for without giving them a step to keep.
If that takes too long, a step opens.

A person can always close it, with a reason. They may know that a well is shut in for the month.

When Sigint can't say, the case waits. A case that is open too long is seen, and one that closes too soon isn't.

## What it costs

- A thing that no limit watches is never waited for. That is a gap in the limits, and Sigint lists those things as `unwatched`.
- A case stays open for at least `back_for` after its alarm, also when nothing went down.
- Two unrelated troubles on one thing look like one while a case waits for it.
- Dispatch reads from Sigint, which it didn't before. It is one question, with Lattice ids.
