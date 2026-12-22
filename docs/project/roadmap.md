# Roadmap

Dispatch's work is tracked in Relay's milestones for [phase 3](https://github.com/areed145/relay/milestone/3) and
[phase 4](https://github.com/areed145/relay/milestone/4), with the issues labeled `dispatch`. The
[Ops OS roadmap](https://areed145.github.io/relay/ops-os/roadmap/) has the order of every phase.

## Where things stand

| Piece | State |
|---|---|
| Cases, tasks, queues, claims, hand-offs, forms | Built, tested |
| `steps` process type, `task` and `queue_item` built in | Built, tested |
| `rule` triggers with dedupe keys, open and close patterns | Built, tested, including over a real NATS |
| SLAs and escalation sweep | Built, tested |
| Outbox: events in the same transaction, published in order | Built, tested |
| HTTP API, MCP server, CLI (`serve`, `mcp`, `demo`, `check`), console | Built, tested; the console is a terminal one, also in the browser |
| SQLite and Postgres storage | SQLite tested; Postgres written against the same SQL, not yet run in CI |
| BPMN process type | Not started |
| Running at the houses | Deploy files in `deploy/`, checked end to end against Relay's hub config; not yet started on the NUC |

## Next steps

1. **The alert-to-case flow at home** ([relay#15](https://github.com/areed145/relay/issues/15)): register
   `src/dispatch/kinds/work.yaml` at the Relay hub, run Dispatch on the lake NUC with the `sigint-alerts` trigger, and
   watch it in Relay's console. See [Run at home](../how-to/run-at-home.md). This waits on Sigint publishing its
   alerts on Relay ([relay#10](https://github.com/areed145/relay/issues/10)).
2. **The correlation rule** ([relay#12](https://github.com/areed145/relay/issues/12)): copy `correlation` from the
   alert to the case, and on to its tasks and commands.
3. **A BPMN process type** ([relay#16](https://github.com/areed145/relay/issues/16)): person, agent and automated
   steps, exclusive gateways, timers, messages and called processes; drafts, checks and publishing. Port Fuzer's
   engine tests as the acceptance suite.
4. **The web page** ([relay#17](https://github.com/areed145/relay/issues/17)): what the
   [terminal console](../reference/console.md) already does (claim, complete with a form, hand off, a case with its history), in
   the house style.
5. **Approvals as tasks** ([relay#23](https://github.com/areed145/relay/issues/23)): a pending Helm command becomes
   a task for the right role.
6. **Fuzer onto Dispatch** ([relay#18](https://github.com/areed145/relay/issues/18), phase 4): Fuzer's Work pages
   call Dispatch's API, and its processes become a process pack.
7. **Shared foundations** ([milestone 8](https://github.com/areed145/relay/milestone/8)): people and roles from the
   shared sign-in ([relay#35](https://github.com/areed145/relay/issues/35)) instead of `roles:` in config, and
   connectors to systems of record ([relay#39](https://github.com/areed145/relay/issues/39)).
