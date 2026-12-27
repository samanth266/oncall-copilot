---
id: expired-service-credentials
title: Expired or rotated service credentials (401s)
services: [payments-svc, inventory-svc, ingest-pipeline]
tags: [auth, 401, credentials, secret-rotation, token, vault]
last_reviewed: 2026-11-25
status: current
---
## Symptoms
- `401 Unauthorized` / `invalid_token` / `authentication failed` when calling an internal dependency.
- Started right after a scheduled secret rotation.

## Diagnosis
1. Check the secret store audit log for a recent rotation of the service's secret.
2. Is the pod still holding the old secret version? Compare version in pod env/volume with the store.
3. Check the secret watcher/sidecar logs for refresh failures.

## Mitigation
- Rolling restart to load the new secret.
- Fix the refresh path so rotation doesn't need restarts; keep old+new valid during an overlap window.

## Escalate
Payments auth failing → SEV1.
