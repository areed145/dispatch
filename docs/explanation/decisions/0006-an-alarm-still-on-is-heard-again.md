# 6. An alarm that is still on is heard again

Proposed December 2026. Issue: [#153](https://github.com/areed145/dispatch/issues/153).

## Context

A house's kitchen went below its limit at night, and its case was accepted and closed in the morning. The kitchen was still too cold, its alert
was still open at Sigint, and no case was left. A house that went on cooling would have paged nobody. Three things had to be settled: whether a case may close
while its alarm is on, which piece brings the alarm back, and whether a person can say that it stays closed.

## Decision

A case may close. Often the person knows more than the sensor: the heat is on, and the room needs two hours. Refusing would
teach people to decline true alarms instead, and Sigint would learn that they were false. Dispatch says what is still on before the close, on the case and on
the step that closes it, and an API caller that ignores it isn't refused.

Dispatch brings it back. It keeps the event that opened each alert, and hands it to the same trigger after `again`. Sigint sends an alert once
and doesn't know about cases, so asking it to repeat itself would put work into the piece that judges behavior. It opens a new case, not the
old one: that one's outcome, times and retrospective are about what was done then.

It is on by default, for an hour. A site that never heard of the setting is the one that needs it.

A person can say that a case stays closed, with a reason that is kept on it. That is the one place where an alarm is left alone without an
end, so an agent can't say it, and an alarm that is never shelved can't be left that way.

## What it costs

- Whoever closes a case an hour before the room is warm again is paged once more. Setting it aside for as long as that takes avoids it.
- Each case that opens again counts in the measures as one more.
- A trigger without `close` can't take part, since nobody would hear that its alarm cleared.
- An alarm whose case was closed before this was installed isn't heard again. Going through old cases would page about what is long settled.
- Dispatch keeps each alert's event with its case, so its store grows by about that much.
