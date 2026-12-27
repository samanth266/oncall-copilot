---
id: dns-resolution-failure
title: Intermittent DNS resolution failures
services: [notification-worker, checkout-api, auth-svc]
tags: [dns, coredns, unknownhost, eai_again, kubernetes, network]
last_reviewed: 2026-10-11
status: current
---
## Symptoms
- `UnknownHostException`, `Temporary failure in name resolution`, `EAI_AGAIN`.
- Intermittent: some requests succeed. Several services affected at once.

## Diagnosis
1. Is it one hostname or all? All → DNS infrastructure. One → that record.
2. CoreDNS: pod CPU, `coredns_dns_request_duration_seconds`, error logs.
3. Check `ndots:5` amplification: short names cause several lookups per request.

## Mitigation
- Scale CoreDNS replicas; enable NodeLocal DNSCache.
- Use fully qualified names (with trailing dot) for hot dependencies.
- Add DNS caching in the client (respect TTLs).

## Escalate
Cluster-wide DNS failure → SEV1, page platform.
