# Roadmap

Dispatch's work is tracked in Relay's milestones for [phase 3](https://github.com/areed145/relay/milestone/3) and
[phase 4](https://github.com/areed145/relay/milestone/4), with the issues labeled `dispatch`. The
[Ops OS roadmap](https://areed145.github.io/relay/ops-os/roadmap/) has the order of every phase.

## Where things stand

| Piece | State |
|---|---|
| Cases, tasks, queues, claims, hand-offs, forms | Built, tested |
| On call, pages, handovers | Built, tested |
| Processes changed on a screen, and steps of their own for an alarm | Built, tested |
| An alarm still on after its case was closed is heard again | Built, tested |
| Decisions kept on a case | Built, tested |
| Retrospectives on big cases | Built, tested |
| Routines: cases that open at a set time, by the site's clock | Built, tested; off unless a site has one |
| A bad reading on a round opens a case of its own | Built, tested |
| Visits: who is out at a place, and a case for a missed check-in | Built, tested |
| A case waits until what it took down is back | Built, tested; off unless a trigger asks |
| Notes and reminders on a case, a thing or the shift | Built, tested |
| `steps` process type, `task` and `queue_item` built in | Built, tested |
| `rule` triggers with dedupe keys, open and close patterns | Built, tested, including over a real NATS |
| SLAs and escalation sweep | Built, tested |
| Outbox: events in the same transaction, published in order | Built, tested |
| HTTP API, MCP server, CLI (`serve`, `mcp`, `demo`, `check`), console | Built, tested; the console is a terminal one, also in the browser |
| SQLite and Postgres storage | SQLite tested; Postgres written against the same SQL, not yet run in CI |
| BPMN process type | Not started |
| Running at the houses | On at the lake house since December 22, 2026. [Where each piece stands](https://areed145.github.io/relay/ops-os/roadmap/#where-each-piece-stands) has what is on there |

## Next steps

1. **Playbooks** ([relay#53](https://github.com/areed145/relay/issues/53)): the lake's common alarms have steps agreed ahead of time. What is left is Seer citing them.
2. **Case lifecycle** ([relay#85](https://github.com/areed145/relay/issues/85)): statuses, timestamps and what happens after a case is over.
3. **A BPMN process type** ([relay#16](https://github.com/areed145/relay/issues/16)): person, agent and automated
   steps, exclusive gateways, timers, messages and called processes; drafts, checks and publishing. Port Fuzer's
   engine tests as the acceptance suite.
4. **Approvals as tasks** ([relay#23](https://github.com/areed145/relay/issues/23)): a pending Helm command becomes
   a task for the right role.
5. **Fuzer onto Dispatch** ([relay#18](https://github.com/areed145/relay/issues/18), phase 4): Fuzer's Work pages
   call Dispatch's API, and its processes become a process pack.
6. **Shared foundations** ([milestone 8](https://github.com/areed145/relay/milestone/8)): the shared sign-in
   turned on ([relay#35](https://github.com/areed145/relay/issues/35)), so that roles don't come from config, and
   connectors to systems of record ([relay#39](https://github.com/areed145/relay/issues/39)).
