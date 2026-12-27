---
id: upstream-rate-limited
title: Rate limited by an external provider (HTTP 429)
services: [notification-worker, payments-svc]
tags: [rate-limit, 429, retry, backoff, external-api]
last_reviewed: 2026-11-08
status: current
---
## Symptoms
- `HTTP 429 Too Many Requests` from a third-party API; retries exhausted; job backlog grows.

## Diagnosis
1. Is our request volume abnormal? Compare call rate with last week.
2. Look for retry storms: many retries per original request, no backoff, `Retry-After` ignored.
3. Check provider status page and our plan's quota.

## Mitigation
- Pause or slow the job queue; honor `Retry-After`.
- Exponential backoff with jitter; client-side token bucket below the provider's limit.
- Ask the provider for a temporary quota raise if volume is legitimate.

## Escalate
Payment provider limiting us → SEV1, notify finance ops.
