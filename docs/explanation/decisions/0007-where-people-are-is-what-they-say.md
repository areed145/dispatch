# 7. Where people are is what they say

Proposed December 2026. Issue: [relay#577](https://github.com/areed145/relay/issues/577).

## Context

An operator told to keep everyone out of a building couldn't see who was in it, and nobody noticed when somebody working alone went quiet. Three things
had to be settled: which piece keeps this, where the knowledge comes from, and what a missed check-in is.

## Decision

**Dispatch keeps it.** A visit is a promise with a time: somebody will say that they are safe by then, and if they don't, somebody else has work.
That is who does what, and by when. Lattice says what is at a place and nothing about people's days. Sigint judges readings, and a promise isn't one.
Helm's holds say who works on equipment, and stop commands; they don't ask after anyone. Conn shows the list and owns none of it.

**It comes from what people say**, not from phones or badges. The [UK's HSE](https://www.hse.gov.uk/lone-working/employer/training-supervision-monitoring.htm)
asks for contact at agreed intervals and for a reliable way to know that a lone worker came back, and both need only a promise and somebody who
notices. Following people would need another kind of consent, and would find those who carry a phone and leave out the rest.

**A missed check-in is a case**, like any other work, so the pages, escalation, handover and record are the ones people know. Nobody can shelve it, and closing it
while nobody has heard from the person only starts another round.

**It is off until a site turns it on.** A home has no use for a list of who is where.

## What it costs

- Somebody who forgets to say that they are out is asked for. That is the price of noticing somebody who can't.
- The list is as good as the habit. Every answer therefore says that it is what people said, and when Lattice couldn't be asked.
- While Dispatch is down nobody can check in, so it asks after everyone who was due meanwhile when it starts.
- Where a person was is on Relay for as long as its stream keeps messages.
