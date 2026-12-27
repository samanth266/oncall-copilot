---
id: es-cluster-red
title: Elasticsearch cluster RED / unassigned primary shards
services: [es-cluster, search-svc]
tags: [elasticsearch, shards, cluster-health, red, node-left]
last_reviewed: 2026-11-05
status: current
---
## Symptoms
- Search returns 503, partial or empty results.
- `SearchPhaseExecutionException: all shards failed`.
- Cluster health RED; unassigned primaries.

## Diagnosis
1. `GET _cluster/health` and `GET _cat/shards?v&h=index,shard,prirep,state,unassigned.reason`.
2. `GET _cluster/allocation/explain` for the first unassigned primary.
3. Reason `NODE_LEFT`: find which node left and why (GC, OOM, network, host restart) in the node logs.

## Mitigation
- Bring the node back; primaries recover from local data.
- If the node is lost and there is no replica, restore the index from snapshot.
- Afterwards make sure every production index has at least 1 replica.

## Escalate
Primary data lost with no snapshot → SEV1, involve data owners.
