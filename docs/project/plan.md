# Plan

## Goal

Dispatch owns who does what about it, and by when. Events on Relay, such as a Sigint alert, become cases about
Lattice entities; a process turns each case into tasks for people and agents, with SLAs and escalation; every
change goes back out on Relay.

**Done when** a Sigint alert opens a triage case at home, and the case closes when the alert clears
([phase 3](https://github.com/areed145/relay/milestone/3) of the Ops OS roadmap). Then Fuzer's work moves onto
Dispatch ([phase 4](https://github.com/areed145/relay/milestone/4)).

## Decisions already made

- **Guiding sentence:** Dispatch owns who does what about it, and by when; nothing about what things are or how they
  behave. See [Principle and scope](../explanation/scope.md).
- **Separate repo, contracts not imports.** Dispatch imports only `relay` (client, envelope, registry, subjects).
  Lattice ids are the only shared keys.
- **Fuzer is a reference, not a source.** Its BPMN subset, SLA and escalation rules, task states and its tests
  against SpiffWorkflow carry over as requirements and test cases. Fuzer's domain processes (`upset`,
  `iow_breach`, `daily_report`, `shift_handover`, `source_closeout`) stay in Fuzer as a process pack.
- **Domain-free.** Processes, triggers, roles and queues are configuration.
- **Agent steps are tasks** in an `agent:<name>` queue, worked like a person would.
- **Events on Relay** are `work.<site>.case.*` and `work.<site>.task.*`, written through an outbox in the same
  transaction as the change.
