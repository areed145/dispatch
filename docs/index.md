<div class="hero" markdown>

<p class="hero-eyebrow"><a href="#ops-os">Part of Ops OS</a></p>

![Dispatch logo](assets/logo.svg){ .hero-logo }

# Dispatch

<p class="hero-tag">Who does what about it, and by when.</p>

</div>

<div class="principle" markdown>

**Dispatch owns who does what about it, and by when.** **It owns nothing about what things are or how they
behave.**

[The guiding principle and what's in scope](explanation/scope.md)

</div>

Sigint opens an alert, Lattice suggests two records are the same pump, a door has been open for two hours. Each of
those needs someone to look at it, by some time, and a record of what they did. Without a work system each source
grows its own inbox, its own idea of an owner and its own way of chasing late work.

Dispatch is that work system. Events arrive on [Relay](https://areed145.github.io/relay/); **triggers** turn them
into **cases**; a case follows a **process** made of **steps**, each one a **task** for a person, a role's queue or an
agent, with an **SLA**. Every change goes back out on Relay, so the console, agents and other services see the same
work.

<div class="grid cards" markdown>

-   :material-briefcase-outline: **Cases**

    ---

    One per thing that needs handling, with priority, due date, the Lattice entities it is about and a full
    history.

    [Cases and tasks](explanation/cases.md)

-   :material-format-list-numbered: **Processes as configuration**

    ---

    Steps for people, queues and agents, each with an SLA, an escalation target and a form. Process types are
    plug-ins.

    [Processes](explanation/processes.md)

-   :material-lightning-bolt-outline: **Triggers**

    ---

    Rules on Relay subjects that open, update and close cases, deduplicated so ten alerts on one compressor are one
    case.

    [Triggers](explanation/triggers.md)

-   :material-timer-sand: **SLAs and escalation**

    ---

    A clock per step. A late task is raised in priority and, if its step says so, moved to another queue.

    [Cases and tasks](explanation/cases.md#slas-and-escalation)

-   :material-access-point-network: **Events out, reliably**

    ---

    Every change is written to an outbox with the change itself and published as `work.<site>.case.*` and
    `work.<site>.task.*`.

    [Events on Relay](reference/events.md)

-   :material-robot-outline: **API, MCP and console**

    ---

    The same operations for people over HTTP, for agents over MCP, and in a [terminal console](reference/console.md),
    also in the browser and on a phone.

    [HTTP API](reference/api.md)

</div>

## Quick start

```bash
pip install "dispatch-work[all] @ git+https://github.com/areed145/dispatch"
dispatch demo                                       # a fake alert opens a case; clearing it closes the case
dispatch -c examples/dispatch.local.yaml serve      # terminal console on http://localhost:8100
```

## Part of Ops OS { #ops-os }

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
