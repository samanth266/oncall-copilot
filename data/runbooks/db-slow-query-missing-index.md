---
id: db-slow-query-missing-index
title: Slow database queries / missing index
services: [order-db, checkout-api, inventory-svc]
tags: [postgres, slow-query, index, seq-scan, cpu, latency]
last_reviewed: 2026-11-01
status: current
---
## Symptoms
- Latency high on services that read from order-db, often right after a release.
- Postgres slow-query log shows statements taking seconds; DB CPU near 100%.
- `seq scan` on large tables.

## Diagnosis
1. `SELECT query, mean_exec_time, calls FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 10;`
2. `EXPLAIN (ANALYZE, BUFFERS)` the worst query. Look for Seq Scan on a big table.
3. Match the query to the release that introduced it.

## Mitigation
- `CREATE INDEX CONCURRENTLY` on the filtered column(s). Never plain `CREATE INDEX` on a hot table.
- If urgent, roll back the release or put the feature behind a flag.
- Add a query-plan check to CI for new queries.

## Escalate
DB CPU above 95% for 15 min → page the DBA on call.
