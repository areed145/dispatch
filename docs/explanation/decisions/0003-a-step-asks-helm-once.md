# 3. A step asks Helm once, and follows the answer by looking

Proposed December 2026. Issue: [relay#225](https://github.com/areed145/relay/issues/225).

## Context

A case that knows what would fix it still needed a person to open Helm, find the thing and type the command. A step can now ask for it.
Three things had to be settled: how to be sure nothing is switched twice, how Dispatch hears what became of it, and what happens to the
case when the answer is no.

## Decision

**The step's id is the command's key.** Helm gives the same command to whoever asks again with the same key. Dispatch notes that it is about
to ask before it does, so after a restart or a lost answer it asks again and gets the one command there is. To withdraw one whose answer
was lost, it looks the key up instead of asking, because asking could run it.

**Dispatch looks at Helm every two seconds while a command is open, and doesn't wait for Helm's messages.** What a case does next depends on
the answer, and a message can be late, or be read by a Dispatch that hasn't kept the command's id yet. Helm's own record is always right.
Nothing is asked when no step waits.

**A no is part of the process.** A step names where the case goes then. Without that it stays open for a person, with the reason on it. It
never asks again by itself: trying again is a person's choice.

**Dispatch asks as itself, never as the person who accepted the case.** Otherwise a person's yes to a case could count as their own request
or approval. Who may approve is Helm's policy alone.

## What it costs

- Dispatch and Helm have to reach each other. While they can't, the step says so.
- A command that needs no approval may run in the moment between a case ending and Dispatch withdrawing it.
- The command is fixed when the process is written. One worked out from the alarm is an agent's to suggest, as a request a person approves.
