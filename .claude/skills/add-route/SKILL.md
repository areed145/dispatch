---
name: add-route
description: Add an operation to an Ops OS piece through all its doors - service method, HTTP route, MCP tool, CLI verb, tests and reference docs. Use when adding or changing any API operation, endpoint, MCP tool or command.
---

# Add an operation

Every piece has one service class that holds every operation; the HTTP API, MCP server, CLI and consoles call it and
add nothing of their own (https://areed145.github.io/relay/conventions/#one-service-three-doors).

1. **Service.** Add the method to the service class (`service.py`, or the class named in `CLAUDE.md`). Typed
   arguments and a Pydantic return model. Any change writes its event with `Outbox.record` in the same transaction.
2. **HTTP.** Add the route in `app.py` under `/api/`, plural nouns, a `POST` to a verb for actions
   (`/api/commands/{id}/approve`). Pydantic bodies, a `summary=`, errors as `{"detail": ...}` with the status codes
   on the conventions page. Lists take `limit` (with a cap) and `offset` or `since`, and offset lists return
   `{"items": [...], "total": n}`.
3. **MCP.** Add a tool in `mcp_server.py` named as the verb (`list_cases`, `request_command`), same shapes as HTTP, and
   a description saying what it changes. Anything that needs a person's say (approving, for example) is not a tool.
4. **CLI.** Add or extend a verb in `cli.py` if a person would script it: a table by default, `--json` for programs.
5. **Tests.** Test the service method once, and add a test that pins the HTTP shape if a neighbor calls the route.
   Neighbors are faked with an httpx `MockTransport`; nothing calls a real model, historian or piece of equipment.
6. **Docs.** Add it to the HTTP, MCP and command-line reference pages under `docs/reference/`.
7. Run the `check` skill.
