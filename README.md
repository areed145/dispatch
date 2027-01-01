<p align="center">
  <img src="docs/assets/logo.svg" alt="Dispatch" width="96">
</p>

<h1 align="center">Dispatch</h1>

<p align="center">Who does what about it, and by when.</p>

Dispatch is the work system for a stack of small services (Lattice, Relay, Sigint, Dispatch, Helm, Seer, Conn), at
two houses and in an oil and gas operations center alike. Events arrive on [Relay](https://github.com/areed145/relay);
Dispatch turns them into work:

- **Cases**, one per thing that needs handling (an alert, a review item, a request), with priority, due date, the
  Lattice entities it is about, and a full history.
- **Processes** made of steps for a person, a role's queue or an agent, each with an SLA and a form. Processes are
  configuration, not code; process types are plug-ins.
- **Triggers** that subscribe to subjects on Relay and start or close cases, deduplicated so ten alerts on one
  compressor become one case.
- **Queues and My work:** claim, release, hand off to a person, a role or an agent, complete.
- **SLAs and escalation:** a clock per step; a late task is raised in priority and can move to another queue.
- **On call and paging:** rotas say who holds a role now; new and late work pages them, then the next level.
- **Events out:** every change is published on Relay as `work.<site>.case.*` and `work.<site>.task.*`, through an
  outbox so nothing is lost while NATS is down.
- **An HTTP API, an MCP server for agents, a command line and a terminal console, also in the browser and on a phone.**

## The guiding principle

> **Dispatch owns who does what about it, and by when.** **It owns nothing about what things are or how they
> behave.**

See [Principle and scope](docs/explanation/scope.md).

## Part of Ops OS

Dispatch is one of the seven pieces of **Ops OS**, a small operating system of services where each piece owns one
question:

| Piece | Owns |
|---|---|
| [Lattice](https://areed145.github.io/lattice/) | What things exist, which records are the same thing, and how they connect |
| [Relay](https://areed145.github.io/relay/) | How the pieces reach each other: events on NATS, requests over HTTP |
| [Sigint](https://areed145.github.io/sigint/) | What's normal, what changed, why, and what comes next |
| **Dispatch** (this one) | Who does what about it, and by when |
| [Helm](https://areed145.github.io/helm/) | Changing the world safely, with approvals, interlocks, limits and a record of every command |
| [Seer](https://areed145.github.io/seer/) | Reasoning over the other pieces, and memory of lessons |
| [Conn](https://areed145.github.io/conn/) | One screen over all of it |

The pieces connect through Relay, with events on NATS and requests over HTTP, never by importing each other's code.
Lattice ids are the only keys they share.

How they work together, with one alert followed end to end: [Ops OS architecture](https://areed145.github.io/relay/ops-os/).

Dispatch's triggers turn events on Relay, such as a Sigint alert, into cases about Lattice entities, and every change
goes back out on Relay. Agent steps are worked by Seer, a change to equipment is a request to Helm, and Conn shows the
work and forwards a person's claim or complete.

## Quick start

```bash
pip install "dispatch-work[all] @ git+https://github.com/areed145/dispatch"
dispatch demo                                          # a fake alert opens a case, its clearing closes it
dispatch -c examples/dispatch.local.yaml serve         # terminal console on http://localhost:8100, web page at /web
```

```bash
curl -X POST localhost:8100/cases -H 'content-type: application/json' \
     -d '{"process": "triage", "title": "Boiler pressure high", "entities": ["ent_01JBOILER"]}'
curl 'localhost:8100/work?for=adam'
```

To join Relay, set `relay.enabled: true` (or `DISPATCH_NATS_URL`), and register `src/dispatch/kinds/work.yaml` at the hub.

## Docs

- **Tutorials:** [Getting started](docs/tutorials/index.md)
- **How-to guides:** [Run at home](docs/how-to/run-at-home.md) · [Start cases from events](docs/how-to/start-cases-from-events.md) · [Add a process type](docs/how-to/add-a-process-type.md) · [Connect an agent](docs/how-to/connect-an-agent.md)
- **Reference:** [Console](docs/reference/console.md) · [Command line](docs/reference/cli.md) · [Configuration](docs/reference/configuration.md) · [HTTP API](docs/reference/api.md) · [MCP server](docs/reference/mcp.md) · [Events on Relay](docs/reference/events.md)
- **Explanation:** [Principle and scope](docs/explanation/scope.md) · [Cases and tasks](docs/explanation/cases.md) · [Processes](docs/explanation/processes.md) · [Triggers](docs/explanation/triggers.md)
- **Project:** [Plan](docs/project/plan.md) · [Roadmap](docs/project/roadmap.md) · [Gaps](docs/project/gaps.md)

The styled site is at [areed145.github.io/dispatch](https://areed145.github.io/dispatch/). Run `mkdocs serve` to preview it.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev,docs]"
# nats-server 2.10+ on the PATH for the Relay test: https://github.com/nats-io/nats-server/releases
pytest -q && ruff check . && mypy
```
