---
id: thread-pool-rejection
title: Thread pool queue full / rejected execution
services: [es-cluster, search-svc, api-gateway]
tags: [thread-pool, rejected-execution, 429, queue, elasticsearch, load]
last_reviewed: 2026-11-15
status: current
---
## Symptoms
- 429s or `es_rejected_execution_exception` under load spikes.
- `rejected execution ... queue capacity = 1000 ... queued tasks = 1000`.

## Diagnosis
1. `GET _cat/thread_pool/search?v&h=node_name,active,queue,rejected`.
2. Is one node hot? Uneven shard distribution concentrates load.
3. Find the expensive query (slow log): large aggregations, deep pagination, wildcard queries.

## Mitigation
- Client retries with backoff; shed load at the gateway.
- Rebalance shards; cache expensive aggregations; avoid deep `from`/`size` paging.
- Do not just raise queue size: it hides the problem and raises memory use.

## Escalate
Sustained rejections > 10 min on search-svc → page search team.
