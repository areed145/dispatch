# 9. Teams work side by side in branches

Proposed December 2026. Issue: [relay#579](https://github.com/areed145/relay/issues/579).

## Context

The steps of a case opened one after another, so one team had a case at a time. In a storm at the made-up airport, operations hold the ramp while a
tow crew ties down what is parked and tech ops see to the power. With one open step, two of the three hear of it only when the one before them is
done.

## Decision

A step can have a `branch`: a word for one team's part. Steps with one that stand together are worked at the same time, a branch in its own order. The
step after them waits for every branch.

The list of steps stays flat. A step keeps one place in it, so everything that goes by a step's name or place still works, such as the picture in Conn,
a change on a screen, and what an open case keeps. The other way, steps inside steps, would have changed each of those.

Every branch opens an ordinary task. So claims, time limits, escalation, handovers and who may act at a site are what they were, for each team on its
own.

A branch can't leave the others behind. It goes only to its own steps, and its command can't close the case. A person still can, and so can the alarm's end, as before.

BPMN ([relay#16](https://github.com/areed145/relay/issues/16)) will have this and more. It is a process type of its own, and this doesn't wait for it.

## What it costs

- Every branch opens each time. To leave a team out, a decision before them goes past all of them, or that team's step is finished with nothing done.
- Two groups of branches need a step between them.
- A branch can't hold a group of branches of its own.
- A case with a branch that nobody finishes doesn't go on. That step's time limit and `escalate_to` are what find somebody.
