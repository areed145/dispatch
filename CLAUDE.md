# Dispatch

## Guiding principle

Dispatch owns who does what about it, and by when. It owns nothing about what things are or how they behave.

Before adding a capability, place it with the test in `docs/how-it-works/scope.md`. Cases, tasks, queues, claims and
hand-offs, SLAs and escalation, process definitions, triggers that start work from events, and forms are in scope.
Deciding something is wrong (Sigint), what an asset is (Lattice), moving messages (Relay), acting on equipment
(Helm) and reasoning through a diagnosis (Seer) are not. Dispatch stays domain-free: processes, triggers, roles and
queues are configuration, never code.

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
