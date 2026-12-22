# Changelog

All notable changes to Dispatch. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Fixed

- A case's time limit comes from its alarm (relay#112). A trigger's `sla_from` reads the alarm's time to respond (`data.respond_within_s` from Sigint), keeps it on the case as `data._respond`, and makes the steps it names due that long after the case opens, instead of after the process's SLA. `scale` compresses it for drills.
- VS Code picks this folder's own `.venv`: the dev kit no longer sets `python.defaultInterpreterPath` to `${workspaceFolder}/...`, which reported an invalid interpreter in the multi-root workspace, and the dev container writes `/workspaces/ops-os.code-workspace` (areed145/relay#133).
- One ordered life per case (relay#120). A trigger reads its open and close through one durable consumer,
  `dispatch-<trigger>`, in the order Relay stored them, so after a backlog a close no longer overtakes its open and
  leaves the case open forever; a close that still arrives first is held (`hold`, default 15m) and applied when the
  case opens (relay#108). The old consumers' names came from Python's per-process `hash()`, so each restart made new
  ones; the new names are stable. A case holds the set of its alerts (`member`, default `feedback`) and clears when the
  last one clears: a repeat or a merged case's alert keeps it open, and a merged alert's close reaches the case it was
  merged into (relay#99). `work.<site>.case.closed` and `case.message` list the alerts' states.

### Added

- One failure, one case (areed145/relay#72). A trigger's `group_by: data.root_entity` folds an alert that names its
  root into that root's open case, within `window`, with no triage, task or page of its own; declining the root gives
  the knock-ons still open a case again. `impact` asks Lattice (`lattice.url`) what a new case affects, keeps it on the
  case and can raise the priority by entity kind. `GET /cases/{id}` lists `alerts` and `impact`, and `GET /cases?entity=`
  also finds the case that holds an alert about the entity.
- The lake's config opens a case when a site goes quiet (`relay.*.site.quiet`) and closes it when the site is back, with how to add it in *Start cases from events* (areed145/relay#110). Needs a Relay hub and relay-bus with site liveness.
- The shared developer kit's work tracking: bug and gap issue forms, a pull request template that links its issue, a Triage workflow that keeps the `needs triage` label honest, a Drills workflow that runs the five drills in `relay/drill/` against each change, and a shorter "Working here" section in `CLAUDE.md`.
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

- The scope page names Pocket ID as the shared sign-in at home, not Authentik or Keycloak (relay#35).
- Older stores gain the `triage` and `accepted` columns on start.

### Fixed

- The person who accepts a case in triage is kept on it, so a step after an agent's brief goes to them and not to
  the default queue.
