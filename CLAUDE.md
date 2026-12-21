# Dispatch

## Guiding principle

Dispatch owns who does what about it, and by when. It owns nothing about what things are or how they behave.

Before adding a capability, place it with the test in `docs/how-it-works/scope.md`. Cases, tasks, queues, claims and
hand-offs, SLAs and escalation, process definitions, triggers that start work from events, and forms are in scope.
Deciding something is wrong (Sigint), what an asset is (Lattice), moving messages (Relay), acting on equipment
(Helm) and reasoning through a diagnosis (Seer) are not. Dispatch stays domain-free: processes, triggers, roles and
queues are configuration, never code.

## Ops OS

Dispatch is one of the seven pieces of Ops OS: Lattice (identity), Relay (messages), Sigint (behavior), Dispatch
(work), Helm (control), Seer (reasoning and lessons) and Conn (one screen). The pieces talk over HTTP, MCP and Relay,
never by importing each other's code. Lattice ids are the only keys they share.

The architecture, with the subjects each piece publishes and what is built or planned, is
https://areed145.github.io/relay/ops-os/ (source: `docs/ops-os.md` in the relay repo).
Keep it current when a link between pieces changes.

How every piece is built (repo layout, stack, APIs, messages, data, UI, security, observability, testing and
releases) is https://areed145.github.io/relay/conventions/ (source: `docs/conventions.md` in the relay repo). Follow
it in new code, fix a gap when you touch it, and change the page before changing a convention. Relay's
`tools/check_conventions.py` reports what each repo is missing.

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
