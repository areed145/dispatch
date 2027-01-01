# Gaps

What Dispatch doesn't cover yet, and the questions still open. Gaps that span pieces are on the
[Ops OS gaps](https://areed145.github.io/relay/ops-os/gaps/) page.

## Not covered yet

- **No gateways, timers or called processes.** The `steps` type goes in a line, with [branches](../explanation/processes.md#several-teams-at-once)
  that all open. Leaving one out by a rule waits on BPMN
  ([relay#16](https://github.com/areed145/relay/issues/16)).
- **Routines go by the calendar only.** Not by running hours or from when the work was last done, and a bad reading on a round opens nothing
  ([relay#524](https://github.com/areed145/relay/issues/524)).
- **Roles are config unless people sign in.** With `sign_in` on, they come from a person's groups; without it, from `roles:`
  ([relay#35](https://github.com/areed145/relay/issues/35)).
- **Postgres hasn't run in CI.** The lake house runs SQLite. The SQL is the same, but one fault, now fixed, showed up on Postgres alone
  ([#63](https://github.com/areed145/dispatch/issues/63)).
- **Systems of record.** Raising SAP notifications and shift logs is planned as a step through a connector, but no
  connector exists ([relay#39](https://github.com/areed145/relay/issues/39)).

## Open questions

- Per-process health (running, overdue, cycle times) from Fuzer's Workflows page: in Dispatch's API, or computed by
  Conn from `work.*` events?
