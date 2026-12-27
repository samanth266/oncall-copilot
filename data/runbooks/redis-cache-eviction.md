---
id: redis-cache-eviction
title: Redis maxmemory / cache eviction storm
services: [redis-cache, checkout-api, search-svc]
tags: [redis, cache, eviction, maxmemory, hit-ratio, database-load]
last_reviewed: 2026-10-15
status: current
---
## Symptoms
- Latency up and database load suddenly higher, with no traffic increase.
- Cache hit ratio drops; Redis logs show `evicted_keys` rising and `OOM command not allowed`.

## Diagnosis
1. `redis-cli INFO memory` (used_memory vs maxmemory) and `INFO stats` (evicted_keys, keyspace_hits/misses).
2. Find keys with no TTL: `redis-cli --bigkeys`, sample with `SCAN` + `TTL`.
3. Check for a release that started caching something big or unbounded.

## Mitigation
- Raise maxmemory or scale out; set eviction policy to `allkeys-lru` if appropriate.
- Add TTLs; add request coalescing (single-flight) for hot keys to avoid stampedes.

## Escalate
DB overloaded as a result → also follow `db-slow-query-missing-index` escalation.
