# Dispatch

## Guiding principle

Dispatch owns who does what about it, and by when. It owns nothing about what things are or how they behave.

Before adding a capability, place it with the test in `docs/explanation/scope.md`. Cases, tasks, queues, claims and
hand-offs, SLAs and escalation, process definitions, triggers that start work from events, and forms are in scope.
Deciding something is wrong (Sigint), what an asset is (Lattice), moving messages (Relay), acting on equipment
(Helm) and reasoning through a diagnosis (Seer) are not. Dispatch stays domain-free: processes, triggers, roles and
queues are configuration, never code.

## Ops OS

Dispatch is one of the seven pieces of Ops OS: Lattice (identity), Relay (messages), Sigint (behavior), Dispatch
(work), Helm (control), Seer (reasoning and lessons) and Conn (one screen). The pieces connect through Relay,
with events on NATS and requests over HTTP, never by importing each other's code. Lattice ids are the only keys they
share.

The architecture, with the subjects each piece publishes and what is built or planned, is
https://areed145.github.io/relay/ops-os/ (source: `docs/ops-os.md` in the relay repo).
Keep it current when a link between pieces changes.

How every piece is built (repo layout, stack, APIs, messages, data, UI, security, observability, testing and
releases) is https://areed145.github.io/relay/conventions/ (source: `docs/conventions.md` in the relay repo). Follow
it in new code, fix a gap when you touch it, and change the page before changing a convention. Relay's
`tools/check_conventions.py` reports what each repo is missing.

Every domain word, with the piece that owns it, its class or schema name, its subjects and the words not to use, is
in the glossary at https://areed145.github.io/relay/ops-os/glossary/ (source: `docs/ops-os/glossary.md` in the
relay repo). Name classes, fields, subjects and screens from it, and add a row in the same pull request when you need
a new word.

Dispatch's triggers turn events on Relay, such as a Sigint alert, into cases about Lattice entities, and every change
goes back out on Relay. Agent steps are worked by Seer, a change to equipment is a request to Helm, and Conn shows the
work and forwards a person's claim or complete.

Keep the "Part of Ops OS" section in `README.md` and `docs/index.md` the same in all seven repos, apart from which row
is this one.

## Conventions

- Talk to other pieces over HTTP and Relay only. Import nothing from them except `relay.client`, `relay.envelope`,
  `relay.registry` and `relay.subjects` (via `relay`). Lattice ids are the only shared keys.
- Every change writes its event with `Outbox.record` in the same transaction as the change; never publish directly.
- `DispatchService` holds every operation. The HTTP API (`app.py`), MCP server (`mcp_server.py`) and CLI call it
  and add nothing of their own.
- Process types and trigger types are plug-ins under the `dispatch.processes` and `dispatch.triggers` entry-point
  groups. Fuzer's workflow engine is a reference for requirements and test cases, not code to copy.
- Python 3.11+, fully typed (`mypy` strict), `ruff` clean, American English in code, docs and UI text.
- Docs are MkDocs Material (`mkdocs build --strict` must pass), in the shared areed145 style. The console
  (`src/dispatch/static/console.html`) follows the same tokens.
- Tests: `pytest -q`. They run without NATS; `tests/test_relay.py` needs `nats-server` on the PATH (or
  `NATS_SERVER=/path/to/nats-server`) and skips without it.

## Working here

This section is the same in all seven repos; `relay/tools/sync_devkit.py` writes it, so change it there. The rest is
in the [conventions](https://areed145.github.io/relay/conventions/).

- **Setup.** The dev container, or `make install`. Clone the seven repos side by side to work across them.
- **Commands.** `make check` (lint, types, tests, docs), `make fix`, `make demo`, `make conventions`. Skills:
  `/check`, `/ship`, `/release`, `/add-route`, `/add-subject`, `/new-plugin`. Hooks run ruff after each edit and
  block a commit that fails ruff, mypy or pytest.
- **Work from an issue.** Every change has a GitHub issue, and each pull request fixes one issue in one repo and
  says `Fixes areed145/relay#N`. Cross-piece work is in Relay's repo, by phase milestone; one piece's work is in its
  own repo. File what you find as an issue with a type and a priority rather than fixing it on the side, and keep no
  other list. Drill-found bugs come before new features. See *Work tracking* in the conventions.
- **Definition of done.** For a bug, a test or drill check that failed first; `make check` passes; a change to how
  pieces work together keeps every drill in `relay/drill/` passing; reference docs cover any changed route, MCP
  tool, command or config key; `CHANGELOG.md` has a line under Unreleased; `make conventions` shows nothing new; a
  changed link between pieces is in Relay's `docs/ops-os.md`; a settled design choice has a decision record. Never
  skip a test to get green, and never merge without a review from someone who didn't write the change.
