---
id: kafka-under-replicated-partitions
title: Kafka broker down / under-replicated partitions
services: [kafka-cluster, ingest-pipeline, checkout-api]
tags: [kafka, broker, isr, replication, producer, acks]
last_reviewed: 2026-09-18
status: current
---
## Symptoms
- Producers fail with `NOT_ENOUGH_REPLICAS` or time out publishing.
- `UnderReplicatedPartitions` > 0; ISR shrinking in broker logs.
- A broker is unreachable or missing from the cluster.

## Diagnosis
1. Which broker is down? Check `kafka-broker-api-versions` or the controller logs for `node X could not be established`.
2. Why: disk full, OOM, or host failure. Look at the broker host before restarting.
3. Count partitions below `min.insync.replicas`. With `acks=all`, those partitions reject writes.

## Mitigation
- Recover the broker (free disk, restart). Watch ISR grow back.
- Run preferred leader election once ISR is healthy.
- Do NOT lower `min.insync.replicas` in production without approval: it risks data loss.

## Escalate
More than one broker down → SEV1, page the platform team.
