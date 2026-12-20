# Events on Relay

Every change is written to the `dispatch_events` table in the same transaction as the change. The outbox publishes
unsent rows in order through Relay, so an event is never lost while NATS is down and never sent for a change that
rolled back. The same rows are each case's history.

Subjects are `work.<site>.<kind>.<event>`. Every event carries the case's Lattice entities and its correlation id (the
source event's id, when a trigger started it), so an alert, its case and any command it leads to can be followed
together.

| Kind | When |
|---|---|
| `work.case.opened` | A case started |
| `work.case.repeated` | An event matched an open case's key |
| `work.case.updated` | Priority changed |
| `work.case.message` | A named message reached the case |
| `work.case.closed`, `work.case.cancelled` | The case ended, with its outcome |
| `work.task.created` | A step opened as a task |
| `work.task.claimed`, `.released`, `.handed_off` | Who has it changed |
| `work.task.completed` | Finished, with its result |
| `work.task.escalated` | It ran past its SLA |

Schemas for all of them are in `examples/kinds/work.yaml`; register them at the hub.
