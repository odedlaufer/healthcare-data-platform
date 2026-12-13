# ADR-004: The ADT feed travels on a RabbitMQ quorum queue

- Status: Accepted
- Date: 2026-12-13
- Relates to: PRD Q4, FR-ADT2 to FR-ADT4, DQ-13, DQ-14, OBS-4

## Context

The PRD names RabbitMQ for the HL7v2 ADT feed and leaves open (Q4) whether to use a stream or a
quorum queue. The feed needs:

- invalid messages answered with a NAK and kept in a dead-letter queue (FR-ADT2);
- events applied in order per visit, each once, keyed on the message control id (FR-ADT3);
- a message the consumer cannot process set aside, not retried forever;
- nothing lost if RabbitMQ restarts.

A stream is an append-only log that consumers can replay from any offset, but it has no
dead-lettering and no per-message redelivery limit: a poison message has to be skipped and
copied to a side queue by hand, and ordering then depends on how the consumer tracks offsets.

## Decision

- The listener publishes accepted messages to the durable quorum queue `adt.events`, with
  publisher confirms, and sends the ACK only after RabbitMQ confirms. Invalid messages get a
  NAK and go to `adt.dead` with the reason.
- `adt.events` has `x-single-active-consumer`, so one consumer at a time takes messages in the
  order they were accepted, with a standby taking over if it stops.
- It dead-letters to `adt.dead` (`x-dead-letter-strategy: at-least-once`) after
  `x-delivery-limit: 5`, so a message that keeps failing is set aside.
- Replay and audit do not rely on the broker: every received message is also kept in the
  raw zone, and the generated feed itself is in `raw_phi.adt_feed`, so a replay re-sends from
  there.

## Consequences

- One consumer applies the census. That is ample for one hospital's ADT volume, and ordering
  is simpler than with several.
- Messages leave the queue once acknowledged; replaying history means re-sending the feed,
  not rewinding an offset.
- The PRD's stack table says "RabbitMQ Streams"; this ADR supersedes that line.
