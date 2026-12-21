# Changelog

All notable changes to Dispatch. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- Triage: a trigger with `triage: true` opens cases in triage. A person accepts (it goes live and `accepted` is
  stamped), declines (cancelled as `declined`) or merges it into another open case, over HTTP
  (`POST /cases/{id}/accept`, `/decline`, `/merge`) and MCP. Each decision publishes `work.<site>.case.triaged` with
  a label for the source (`true`, `false`, `consequential`) and what started the case, so Sigint learns from it (#84).
- Trigger filters (`when`) and `feedback`, the source's own id for what started a case.
- `work.task.created` carries the case's title and priority, for pages.
- Causation: every event names the message that directly caused it (the Relay message a trigger handled, or the
  first event of the same step), stored in a new `causation` column of `dispatch_events` and sent in the envelope
  once relay-bus has the field. Published envelopes take the outbox row's id.
- The home deploy config runs the Release 1 `alarm` process: triage by whoever is on call, then respond (#15).

### Changed

- Older stores gain the `triage` and `accepted` columns on start.

### Fixed

- The person who accepts a case in triage is kept on it, so a step after an agent's brief goes to them and not to
  the default queue.
