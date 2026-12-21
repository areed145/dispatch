# Project status and next steps

Dispatch is phase 3 of the
[operating system build plan](https://claude.ai/artifact/LqL3gajSVf3hPoSThjQ4cm): the work system, designed fresh
from what Fuzer's workflow engine taught. This page is the handover for whoever picks it up next.

## Where things stand

| Piece | State |
|---|---|
| Cases, tasks, queues, claims, hand-offs, forms | Built, tested |
| `steps` process type, `task` and `queue_item` built in | Built, tested |
| `rule` triggers with dedupe keys, open and close patterns | Built, tested, including over a real NATS |
| SLAs and escalation sweep | Built, tested |
| Outbox: events in the same transaction, published in order | Built, tested |
| HTTP API, MCP server, CLI (`serve`, `mcp`, `demo`, `check`), console | Built; console is a read-only first cut |
| SQLite and Postgres storage | SQLite tested; Postgres written against the same SQL, not yet run in CI |
| BPMN process type | Not started |
| Running at the houses | Deploy files in `deploy/`, checked end to end against Relay's hub config; not yet started on the NUC |

## Decisions already made

- **Guiding sentence:** Dispatch owns who does what about it, and by when; nothing about what things are or how they
  behave. See [Principle and scope](../how-it-works/scope.md).
- **Separate repo, contracts not imports.** Dispatch imports only `relay` (client, envelope, registry, subjects).
  Lattice ids are the only shared keys.
- **Fuzer is a reference, not a source.** Its BPMN subset, SLA and escalation rules, task states and its tests
  against SpiffWorkflow carry over as requirements and test cases. Fuzer's domain processes (`upset`,
  `iow_breach`, `daily_report`, `shift_handover`, `source_closeout`) stay in Fuzer as a process pack.
- **Domain-free.** Processes, triggers, roles and queues are configuration.
- **Events on Relay** are `work.<site>.case.*` and `work.<site>.task.*`.

## Next steps

1. **Done when a Sigint alert opens a triage case, and the case closes when the alert clears**, at home: register
   `examples/kinds/work.yaml` at the Relay hub (`work` is already in `topology.domains`), run Dispatch on the lake
   NUC with the `sigint-alerts` trigger, and watch it in Relay's console. See [Running at home](../getting-started/home.md).
2. **A BPMN process type** (`dispatch.processes` plug-in): person, agent and automated steps, exclusive gateways,
   timers, messages and called processes; drafts, checks and publishing. Port Fuzer's engine tests as the acceptance
   suite.
3. **Agent steps through Seer:** Seer polls `my_work("agent:seer")`, answers, and completes the task.
4. **People and roles from the shared sign-in** (Authentik at home, Microsoft at work) instead of `roles:` in config.
5. **The console:** claim, complete with a form, hand off, and a case page with its history, in the house style.
6. **Fuzer onto Dispatch** (phase 4): Fuzer's Work pages call Dispatch's API, and its processes become a process pack.

## Open questions

- With the default key (`entities`, `kind`), one case collects repeated alerts. Should the close event close the case
  only when every collected alert has cleared? Today the first close closes it.
- Per-process health (running, overdue, cycle times) from Fuzer's Workflows page: in Dispatch's API, or computed by
  Conn from `work.*` events?
