---
name: add-subject
description: Publish a new kind of event on Relay from an Ops OS piece - subject name, Pydantic model, registered JSON Schema, outbox write, contract test and the Ops OS architecture page. Use when a piece starts publishing or consuming a new message kind.
---

# Add a subject

Follows https://areed145.github.io/relay/conventions/#messages.

1. **Name it** `<domain>.<site>.<kind>.<event>`. The domain is the piece's own (`lattice`, `sigint`, `work`,
   `control`, `agents`); the event is a past-tense verb (`opened`, `approved`). Check `relay.subjects` for the rules.
2. **Model it.** A Pydantic model for `data`, and a JSON Schema registered with `relay.registry` under a new version.
   A version never changes once something consumes it; a breaking change is a new version.
3. **Publish through the outbox.** Write the event with `Outbox.record` in the same transaction as the change. Build
   the envelope with `relay.envelope`: Lattice ids in `entities`, and the cause's `correlation` if a message caused
   it. Never publish directly.
4. **Consumers** are idempotent on the envelope `id`, read `schema` before `data`, ignore unknown fields, and accept
   the current and previous schema version.
5. **Contract test.** Check a published sample against the registered schema; on the consumer side, parse a sample
   that matches the producer's schema.
6. **Architecture.** Add the subject to the piece's row in `docs/ops-os.md` in the relay repo (it is
   https://areed145.github.io/relay/ops-os/), in the same pull request series.
7. Run the `check` skill.
