<div class="hero" markdown>

![Dispatch logo](assets/logo.svg){ .hero-logo }

# Dispatch

<p class="hero-tag">Who does what about it, and by when.</p>

</div>

<div class="principle" markdown>

**Dispatch owns who does what about it, and by when.** **It owns nothing about what things are or how they
behave.**

[The guiding principle and what's in scope](how-it-works/scope.md)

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

    [Cases and tasks](how-it-works/cases.md)

-   :material-format-list-numbered: **Processes as configuration**

    ---

    Steps for people, queues and agents, each with an SLA, an escalation target and a form. Process types are
    plug-ins.

    [Processes](how-it-works/processes.md)

-   :material-lightning-bolt-outline: **Triggers**

    ---

    Rules on Relay subjects that open, update and close cases, deduplicated so ten alerts on one compressor are one
    case.

    [Triggers](how-it-works/triggers.md)

-   :material-timer-sand: **SLAs and escalation**

    ---

    A clock per step. A late task is raised in priority and, if its step says so, moved to another queue.

    [Cases and tasks](how-it-works/cases.md#slas-and-escalation)

-   :material-access-point-network: **Events out, reliably**

    ---

    Every change is written to an outbox with the change itself and published as `work.<site>.case.*` and
    `work.<site>.task.*`.

    [Events on Relay](reference/events.md)

-   :material-robot-outline: **API, MCP and console**

    ---

    The same operations for people over HTTP, for agents over MCP, and on a keyboard console.

    [HTTP API](reference/api.md)

</div>

## Quick start

```bash
pip install "dispatch-work[all] @ git+https://github.com/areed145/dispatch"
dispatch demo                                       # a fake alert opens a case; clearing it closes the case
dispatch -c examples/dispatch.local.yaml serve      # API and console on http://localhost:8100
```
