# How it works

```mermaid
flowchart LR
  R[(Relay)] -- sigint.*.alert.opened --> T[Triggers]
  T --> C[Case]
  C --> P[Process]
  P --> K1[Task: look<br/><small>ops queue, 4 h</small>]
  K1 -- completed --> K2[Task: fix<br/><small>eng queue, 2 d</small>]
  K2 -- completed --> X((Closed))
  R -- sigint.*.alert.closed --> T -- message: cleared --> C
  C -. outbox .-> R
```

- [Principle and scope](scope.md): what belongs in Dispatch, and what doesn't.
- [Cases and tasks](cases.md): the records, their states, queues, claims, SLAs and escalation.
- [Processes](processes.md): steps, forms and how a case moves.
- [Triggers](triggers.md): how events on Relay start and close cases.
- [Handover](handover.md): how open work moves to the next person, who has to accept it.
- [Living with a known fault](shelving.md): shelving an alarm for a while, and deferring a repair.
- [Work by the clock](routines.md): cases that open at a set time, such as a morning round.
- [Who is out there](visits.md): who said that they are at a place, and who is late to check in.
- [On call and paging](paging.md): who holds a role now, and who is told that work waits.
- [Measures](measures.md): how well alarms and cases are handled, and how to read the numbers.
