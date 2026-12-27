---
id: high-latency-general
title: High latency triage (generic, old)
services: [checkout-api, payments-svc, search-svc]
tags: [latency, timeout, triage]
last_reviewed: 2022-06-01
status: deprecated
---
> DEPRECATED: superseded by the specific runbooks (connection pool, slow query, GC, cache). Kept because old incidents link to it.

## Symptoms
- p99 latency high, timeouts, slow responses.

## Diagnosis
1. Check the service dashboard.
2. Restart the service.

## Mitigation
- Scale up the service horizontally.
- If it keeps happening, raise all timeouts to 60s.
