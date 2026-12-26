# 2. A big case is asked about once it is over

Proposed December 2026. Issue: [relay#59](https://github.com/areed145/relay/issues/59).

## Context

What someone learns from a bad night is lost unless it is written down soon after. But most cases teach nothing, and a form at the end of
each would be filled in without thought, or not at all. Two things had to be settled: which cases ask, and whether the case waits for the
answer.

## Decision

A rule says which cases are big: a priority and how long it lasted, a number of alerts, or a command that wasn't seen to work. It is off
until a site sets it, and a person can change it on a screen, because nobody knows the right line before they have lived with one. Every
other case ends as before.

A big case closes when it is over. It keeps the name of who is asked in `retrospective_owed_by`, for the same reasons as
[a decision](0001-closes-before-its-decision.md): a case kept open would take in the next alarm. "Nothing to learn" is an answer, and
one key.

What happened comes from the case itself, not from a model, so it costs nothing and is there when Seer is not. Dispatch keeps the
retrospective, because it is work on a case. Seer reads it and keeps the lesson, because remembering is Seer's.

## What it costs

- One that nobody answers stays listed. Nobody is paged about it.
- A rule can't tell a dull long case from an instructive short one. A person can look back on any case that has ended.
- With `unconfirmed`, a case can turn big after it closed, when Helm gives up on a command.
