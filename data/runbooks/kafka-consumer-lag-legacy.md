---
id: kafka-consumer-lag-legacy
title: Kafka consumer lag (legacy ZooKeeper cluster)
services: [notification-worker, ingest-pipeline]
tags: [kafka, consumer, lag, zookeeper]
last_reviewed: 2021-03-14
status: deprecated
---
> DEPRECATED: written for the old ZooKeeper-based cluster that was retired in 2024. Kept for history.

## Symptoms
- Consumer lag growing, events delayed.

## Diagnosis
1. Check consumer offsets in ZooKeeper: `zkCli.sh get /consumers/<group>/offsets/<topic>`.
2. Restart the consumer pods.

## Mitigation
- Increase `zookeeper.session.timeout.ms`.
- Reset offsets to latest if lag is too high (data loss!).
