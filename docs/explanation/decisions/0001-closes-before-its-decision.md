# 1. An alarm's case closes before its decision

Proposed December 2026. Issue: [relay#52](https://github.com/areed145/relay/issues/52).

## Context

At home, nobody should close a case without saying what was decided. But most of those cases aren't closed by a person: the alarm
clears, and the case closes by itself. Either the case waits for the person, or it closes and the question waits.

## Decision

The case closes. If someone had taken it and nothing was decided, it keeps their name in `decision_owed_by`, and their console lists
it until they say. A person who closes it themselves is refused until they have said.

A case kept open for its decision would still hold its key and its place as a root. The next alarm would be counted against it, with no
page and no step for anyone: a missing record is the smaller loss.

## What it costs

- A case can stay without a decision for as long as nobody answers. It is listed, and nobody is paged about it.
- Whoever answers later does so from memory, so the evidence the case holds is kept with the answer.
- When nobody had taken the case, there is no decision and nobody is asked.
