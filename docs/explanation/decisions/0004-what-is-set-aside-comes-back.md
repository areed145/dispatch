# 4. What is set aside comes back

Proposed December 2026. Issues: [relay#54](https://github.com/areed145/relay/issues/54) and
[relay#68](https://github.com/areed145/relay/issues/68).

## Context

The only way to live with a known fault was to turn its alarm off and remember to turn it on again. Three things had to be settled: which
piece owns that an alarm is shelved, what happens to an alarm that goes off meanwhile, and whether one can be out of service without an end.

## Decision

Dispatch owns it. Whether an alarm is true is Sigint's to say, and it goes on saying it. Whether someone has to act on it now is about
who does what by when. Sigint, Relay and the alarm itself don't change.

An alarm that goes off while shelved opens no case. The message is kept, and handled again when the time is up, by the same trigger, if the
alarm hasn't cleared. The alternative was to open the case and hide it. Then an alarm that comes and goes would leave a row of hidden cases,
an agent would look into each, and every list would need to know what to leave out.

Nothing is out of service without an end. ISA-18.2 allows it with an approval, but a hidden alarm with no end is how a standing alarm
becomes normal. So the long way is a deferral, which has a date. `deferral.approve_by` makes it a role's to grant: whoever may approve is
who defers. There is no request that waits for an approval, because nobody has needed one yet.

A deferral is on a case, not on a thing. The case has the steps, the history and whoever answers for it, and its escalation already works.

## What it costs

- An alarm needs a name. One whose trigger finds no `record` can't be shelved.
- The limits of a deferral are words. Nothing checks them.
- An alarm that is shelved everywhere it goes off (without an `entity`) hides it on things nobody thought of. A case shelves it only on its own thing.
- The end is noticed by the sweep, so an alarm can be back up to `sla.sweep` (30s) late.
