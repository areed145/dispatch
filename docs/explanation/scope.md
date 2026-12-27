# Principle and scope

!!! abstract "The guiding principle"
    **Dispatch owns who does what about it, and by when.** **It owns nothing about what things are or how they
    behave.**

Every feature is measured against that sentence. If a change decides who handles something, by when, in what
order, or what happens when it is late, it belongs in Dispatch. If it decides what is wrong, what a thing is, or
changes the world, it belongs to another piece.

## Deciding where something goes

Ask these in order. The first "yes" decides.

1. **Is it about what a thing is or how things connect?** It belongs to Lattice. A case carries Lattice ids; it
   never decides them.
2. **Is it a judgment about behavior** (abnormal, a cause, a forecast)? It belongs to Sigint, or to the source that
   raised it. Dispatch starts work from the judgment; it doesn't make it.
3. **Is it getting a message somewhere?** It belongs to Relay. Dispatch publishes and subscribes through it.
4. **Is it an action on equipment?** It belongs to Helm. A step can request a command; Helm approves and carries it
   out.
5. **Is it reasoning through a diagnosis, or remembering a lesson?** It belongs to Seer. An agent step hands a task to
   Seer and records its answer on the task.
6. **Is it about who does what, by when** (cases, tasks, queues, claims, hand-offs, SLAs, escalation, process
   definitions, triggers, forms)? **It belongs in Dispatch.**

A shorter test: *if it would be the same work whatever the equipment, it's Dispatch's.*

## Outside Dispatch

| Belongs elsewhere | Where |
|---|---|
| Deciding something is wrong | Sigint, or the source that raised it |
| What an asset is and what it connects to | Lattice |
| Acting on equipment | Helm. A [process step](processes.md#asking-helm-for-a-command) can request a command; Helm approves and carries it out. |
| Thinking through a diagnosis | Seer. An agent step calls Seer and records its answer on the task. |
| Official records such as SAP notifications | The system of record. A step drafts and raises them through a connector. |
| Who someone is and what they may touch | The shared sign-in (Microsoft at work, Pocket ID at home) |
