---
id: db-connection-pool-exhausted
title: Database connection pool exhausted
services: [checkout-api, payments-svc, inventory-svc]
tags: [database, hikari, connection-pool, latency, timeout]
last_reviewed: 2026-11-12
status: current
---
## Symptoms
- Latency rises, then requests time out at ~30s.
- `HikariPool-1 - Connection is not available, request timed out`, `active == total, idle=0`, threads waiting.
- The database itself looks healthy (CPU normal). The bottleneck is inside the app.

## Diagnosis
1. Confirm the pool is saturated: `active` equals `total` and `waiting` > 0 in the Hikari logs or metrics.
2. Check DB health. If the DB is slow, see the `db-slow-query-missing-index` runbook instead.
3. Look for code that holds a connection across slow work (an HTTP call inside a transaction). Thread dumps help.
4. Check for a recent deploy that changed transaction boundaries.

## Mitigation
- Short term: restart pods to release leaked connections; raise pool size slightly (check DB `max_connections` first).
- Fix: shrink transactions, never call external services while holding a connection, set `leakDetectionThreshold`.

## Escalate
Pool exhaustion on payments-svc → SEV1.
