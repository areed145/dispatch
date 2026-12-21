# Gaps

What Dispatch doesn't cover yet, and the questions still open. Gaps that span pieces are on the
[Ops OS gaps](https://areed145.github.io/relay/ops-os/gaps/) page.

## Not covered yet

- **No alerts to work on.** Sigint doesn't publish on Relay yet, so the `sigint-alerts` trigger has nothing to hear
  outside tests ([relay#10](https://github.com/areed145/relay/issues/10)).
- **Only straight-line processes.** The `steps` type has no gateways, timers or called processes; that waits on BPMN
  ([relay#16](https://github.com/areed145/relay/issues/16)).
- **Escalation reaches no one.** Dispatch marks a late task escalated and moves it, but nothing sends the page, text
  or Teams message ([relay#36](https://github.com/areed145/relay/issues/36)).
- **Roles are config.** Who is in which role comes from `roles:` until the shared sign-in supplies it
  ([relay#35](https://github.com/areed145/relay/issues/35)).
- **Postgres hasn't run in CI.** The SQL is the same as SQLite's, but untested on Postgres.
- **Systems of record.** Raising SAP notifications and shift logs is planned as a step through a connector, but no
  connector exists ([relay#39](https://github.com/areed145/relay/issues/39)).

## Open questions

- With the default key (`entities`, `kind`), one case collects repeated alerts. Should the close event close the case
  only when every collected alert has cleared? Today the first close closes it.
- Per-process health (running, overdue, cycle times) from Fuzer's Workflows page: in Dispatch's API, or computed by
  Conn from `work.*` events?
