---
id: kafka-consumer-lag
title: Kafka consumer group lag growing
services: [notification-worker, ingest-pipeline]
tags: [kafka, consumer, lag, rebalance, throughput]
last_reviewed: 2026-10-02
status: current
---
## Symptoms
- Events processed late; downstream users see delayed notifications or stale data.
- Consumer lag metric climbing on one or more partitions.
- Logs show `max.poll.interval.ms` exceeded, members leaving the group, frequent rebalances.

## Diagnosis
1. `kafka-consumer-groups --describe --group <group>`: is lag on every partition or a few?
2. Lag on a few partitions → hot keys or a stuck consumer. Lag everywhere → consumers too slow overall.
3. Search the consumer logs for `poll loop took` and `rebalance`. Rebalance storms mean processing time per batch exceeds the poll interval.
4. Check the latency of whatever the consumer calls per record (DB, HTTP). A slow dependency is the usual cause.

## Mitigation
- Lower `max.poll.records` so each batch finishes inside the poll interval.
- Scale consumers up to (not past) the partition count.
- Fix or cache the slow per-record call. Move it async if possible.

## Escalate
Lag growing faster than 50k/min for 30 min → page the owning team lead.
